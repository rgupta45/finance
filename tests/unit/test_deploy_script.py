"""deploy.sh against fake git, docker and aws: shallow-clone fetch, rollback cleanup, ECR auth.

The real script and lib.sh run unchanged; only the external commands are fakes on PATH.
Every fake appends its arguments to calls.log so the tests can check what was run.
"""

import json
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
GOOD = "a" * 40  # the commit currently deployed
NEW = "b" * 40  # a commit the shallow clone doesn't have yet
REGISTRY = "123456789012.dkr.ecr.us-east-2.amazonaws.com"

pytestmark = pytest.mark.skipif(
    shutil.which("flock") is None, reason="needs flock (brew install flock)"
)

FAKE_GIT = r"""#!/usr/bin/env python3
import os, sys
args = sys.argv[1:]
while args and args[0] in ("-c", "-C"):
    args = args[2:]
state = os.environ["FAKE_STATE"]
open(os.path.join(state, "calls.log"), "a").write("git " + " ".join(args) + "\n")
known = os.path.join(state, "known_commits")
if args[0] == "fetch":
    if len(args) > 3 and args[1:3] == ["--quiet", "--depth"]:
        if args[-1] == os.environ.get("FAKE_MISSING_ON_ORIGIN"):
            sys.exit(1)
        open(known, "a").write(args[-1] + "\n")
    sys.exit(0)
if args[0] == "rev-parse":
    sha = args[-1].split("^")[0]
    have = open(known).read().split() if os.path.exists(known) else []
    if sha in have:
        print(sha)
        sys.exit(0)
    sys.exit(1)
sys.exit(0)  # checkout and anything else
"""

FAKE_DOCKER = r"""#!/usr/bin/env python3
import os, sys
state = os.environ["FAKE_STATE"]
args = sys.argv[1:]
open(os.path.join(state, "calls.log"), "a").write(
    "docker " + " ".join(args) + " IMAGE=" + os.environ.get("FINANCE_IMAGE", "") + "\n")
if args[:1] == ["compose"]:
    rest = args[1:]
    while rest and rest[0] in ("-p", "--env-file", "-f"):
        rest = rest[2:]
    if rest[:1] == ["exec"] and "psql" in rest:  # the read-only role (D-146)
        with open(os.path.join(state, "psql_stdin"), "a") as f:
            f.write(sys.stdin.read())
        sys.exit(1 if os.environ.get("FAKE_PSQL_FAIL") else 0)
    if rest[:1] == ["exec"]:  # app_ok: healthy unless the image is the broken one
        sys.exit(1 if ":broken" in os.environ.get("FINANCE_IMAGE", "") else 0)
    if rest[:2] == ["config", "--services"]:
        print("postgres\nmigrate\napi\nworker\nstream\ncaddy")
    sys.exit(0)
if args[:2] == ["image", "ls"]:
    repo = REGISTRY + "/finance-api"
    print(f"{repo}:{os.environ['FAKE_GOOD']}\n{repo}:broken")
    sys.exit(0)
if args[:1] == ["login"]:
    sys.stdin.read()
sys.exit(0)
""".replace("REGISTRY", repr(REGISTRY))

FAKE_AWS = r"""#!/usr/bin/env python3
import os, sys
log = os.path.join(os.environ["FAKE_STATE"], "calls.log")
open(log, "a").write("aws " + " ".join(sys.argv[1:]) + "\n")
if sys.argv[1:3] == ["sts", "get-caller-identity"]:
    print("123456789012")
elif sys.argv[1:3] == ["ecr", "get-login-password"]:
    print("fake-ecr-token")
"""


def _exe(path: Path, body: str) -> None:
    path.write_text(body)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


@pytest.fixture
def env(tmp_path: Path) -> dict[str, str]:
    root, state, bin_ = tmp_path / "root", tmp_path / "state", tmp_path / "bin"
    scripts = root / "deploy" / "scripts"
    scripts.mkdir(parents=True)
    state.mkdir()
    bin_.mkdir()
    for name in ("deploy.sh", "lib.sh"):
        shutil.copy(REPO / "deploy" / "scripts" / name, scripts / name)
    (root / "deploy" / "postgres").mkdir()
    shutil.copy(REPO / "deploy" / "postgres" / "03-readonly.sql", root / "deploy" / "postgres")
    envfile = tmp_path / "app.env"
    _exe(scripts / "fetch-secrets.sh", f"#!/bin/sh\necho \"DOMAIN='example.test'\" > {envfile}\n")
    _exe(scripts / "duckdns-update.sh", "#!/bin/sh\nexit 0\n")
    _exe(bin_ / "git", FAKE_GIT)
    _exe(bin_ / "docker", FAKE_DOCKER)
    _exe(bin_ / "aws", FAKE_AWS)
    _exe(bin_ / "sleep", "#!/bin/sh\nexit 0\n")  # health_ok waits 2s between 30 tries
    _exe(bin_ / "curl", "#!/bin/sh\nexit 1\n")  # tls_ok: no certificate (only a warning)
    _exe(bin_ / "docker-credential-ecr-login", "#!/bin/sh\nexit 0\n")
    (state / "known_commits").write_text(GOOD + "\n")
    finance_state = tmp_path / "finance-state"
    finance_state.mkdir()
    (finance_state / "deployed_sha").write_text(GOOD + "\n")
    (finance_state / "deployed_image").write_text(f"{REGISTRY}/finance-api:{GOOD}\n")
    return {
        "PATH": f"{bin_}:{os.environ['PATH']}",
        "FAKE_STATE": str(state),
        "FAKE_GOOD": GOOD,
        "FINANCE_ROOT": str(root),
        "FINANCE_ENV_FILE": str(envfile),
        "FINANCE_STATE_DIR": str(finance_state),
        "DOCKER_CONFIG": str(tmp_path / "docker-config"),
        "HOME": str(tmp_path),
    }


def run(env: dict[str, str], sha: str, **extra: str) -> subprocess.CompletedProcess[str]:
    script = Path(env["FINANCE_ROOT"]) / "deploy" / "scripts" / "deploy.sh"
    return subprocess.run(
        ["bash", str(script), sha], env={**env, **extra}, capture_output=True, text=True, timeout=60
    )


def calls(env: dict[str, str]) -> list[str]:
    return (Path(env["FAKE_STATE"]) / "calls.log").read_text().splitlines()


def test_commit_missing_from_the_shallow_clone_is_fetched_by_id(env: dict[str, str]) -> None:
    result = run(env, NEW)
    assert result.returncode == 0, result.stderr
    assert f"git fetch --quiet --depth 1 origin {NEW}" in calls(env)
    assert (Path(env["FINANCE_STATE_DIR"]) / "deployed_sha").read_text().strip() == NEW


def test_short_unknown_commit_asks_for_the_full_id(env: dict[str, str]) -> None:
    result = run(env, "bbbbbbb")
    assert result.returncode == 1
    assert "full 40-character id" in result.stderr
    assert not any(c.startswith("git fetch --quiet --depth") for c in calls(env))


def test_commit_not_on_origin_fails_clearly(env: dict[str, str]) -> None:
    result = run(env, NEW, FAKE_MISSING_ON_ORIGIN=NEW)
    assert result.returncode == 1
    assert "not on origin" in result.stderr


def test_ecr_credentials_come_from_the_helper_not_a_stored_token(env: dict[str, str]) -> None:
    config = Path(env["DOCKER_CONFIG"]) / "config.json"
    config.parent.mkdir()
    config.write_text(
        json.dumps({"auths": {REGISTRY: {"auth": "c3RvcmVkLXRva2Vu"}}})
    )  # an old docker login
    result = run(env, NEW)
    assert result.returncode == 0, result.stderr
    assert json.loads(config.read_text()) == {"credHelpers": {REGISTRY: "ecr-login"}}
    assert oct(config.stat().st_mode & 0o777) == "0o600"
    assert not any(c.startswith("docker login") for c in calls(env))
    assert not any("get-login-password" in c for c in calls(env))


def test_without_the_helper_it_falls_back_to_docker_login(env: dict[str, str]) -> None:
    # The name is overridable because CI runners ship the real helper on PATH.
    result = run(env, NEW, ECR_CREDENTIAL_HELPER="docker-credential-not-installed")
    assert result.returncode == 0, result.stderr
    assert "docker-credential-ecr-login missing" in result.stderr
    assert any(c.startswith("docker login") for c in calls(env))


FAKE_DNF = r"""#!/usr/bin/env python3
import os, sys
state = os.environ["FAKE_STATE"]
open(os.path.join(state, "calls.log"), "a").write("dnf " + " ".join(sys.argv[1:]) + "\n")
if "install" in sys.argv and "amazon-ecr-credential-helper" in sys.argv:
    helper = os.path.join(os.environ["FAKE_BIN"], os.environ["ECR_CREDENTIAL_HELPER"])
    open(helper, "w").write("#!/bin/sh\nexit 0\n")
    os.chmod(helper, 0o755)
"""


def test_a_missing_helper_is_installed_instead_of_storing_a_password(
    env: dict[str, str], tmp_path: Path
) -> None:
    bin_ = Path(env["PATH"].split(":")[0])
    _exe(bin_ / "dnf", FAKE_DNF)
    config = Path(env["DOCKER_CONFIG"]) / "config.json"
    config.parent.mkdir()
    config.write_text(json.dumps({"auths": {REGISTRY: {"auth": "c3RvcmVkLXRva2Vu"}}}))
    result = run(
        env, NEW, ECR_CREDENTIAL_HELPER="docker-credential-test-helper", FAKE_BIN=str(bin_)
    )
    assert result.returncode == 0, result.stderr
    assert "dnf install -y -q amazon-ecr-credential-helper" in calls(env)
    # The stored password from the earlier fallback login is gone.
    assert json.loads(config.read_text()) == {"credHelpers": {REGISTRY: "ecr-login"}}
    assert not any(c.startswith("docker login") for c in calls(env))


def test_deploy_output_never_names_the_domain(env: dict[str, str]) -> None:
    result = run(env, NEW)  # the fake curl fails, so the certificate warning is printed
    assert result.returncode == 0, result.stderr
    assert "no valid certificate" in result.stderr
    assert "example.test" not in result.stdout + result.stderr


def test_no_script_logs_the_domain() -> None:
    """Deploy output is copied into the public Actions log; the name stays out (D-137)."""
    import re

    pattern = re.compile(r"\b(log|echo|printf|die)\b.*\$\{?DOMAIN\b")
    for script in sorted((REPO / "deploy" / "scripts").glob("*.sh")):
        for n, line in enumerate(script.read_text().splitlines(), 1):
            assert not pattern.search(line), f"{script.name}:{n} prints the domain"


def test_a_stuck_helper_install_times_out_and_falls_back(env: dict[str, str]) -> None:
    bin_ = Path(env["PATH"].split(":")[0])
    _exe(bin_ / "dnf", "#!/bin/sh\nexit 1\n")  # e.g. killed by the timeout
    fake_timeout = '#!/bin/sh\necho "timeout $*" >> "$FAKE_STATE/calls.log"\nshift\nexec "$@"\n'
    _exe(bin_ / "timeout", fake_timeout)
    result = run(env, NEW, ECR_CREDENTIAL_HELPER="docker-credential-not-installed")
    assert result.returncode == 0, result.stderr
    assert any(c.startswith("timeout 120 dnf install") for c in calls(env))
    assert "could not install the ECR credential helper" in result.stderr
    assert any(c.startswith("docker login") for c in calls(env))


def test_failed_deploy_rolls_back_and_cleans_up_the_failed_image(env: dict[str, str]) -> None:
    result = run(env, NEW, IMAGE_TAG="broken")
    assert result.returncode == 1
    assert f"rolled back to {GOOD}" in result.stderr
    log = calls(env)
    rm_migrate = next(i for i, c in enumerate(log) if " rm -f -s migrate " in c)
    rollback_up = next(i for i, c in enumerate(log) if " up -d --wait --no-deps " in c)
    assert rm_migrate < rollback_up  # the stopped migrate container no longer pins the failed image
    # Every service of the good commit comes back (stream too), migrate excepted.
    up = log[rollback_up].split(" IMAGE=")[0].split()
    assert "--remove-orphans" in up
    assert {"postgres", "api", "worker", "stream", "caddy"} <= set(up) and "migrate" not in up
    assert any(c.startswith(f"docker image rm {REGISTRY}/finance-api:broken") for c in log)
    assert not any(c.startswith(f"docker image rm {REGISTRY}/finance-api:{GOOD}") for c in log)
    assert (Path(env["FINANCE_STATE_DIR"]) / "deployed_sha").read_text().strip() == GOOD


RO_PASSWORD = "ro-Secret-Value-123"  # noqa: S105 (a fake, for the test)


def _with_ro_password(env: dict[str, str]) -> None:
    script = Path(env["FINANCE_ROOT"]) / "deploy" / "scripts" / "fetch-secrets.sh"
    lines = f"DOMAIN='example.test'\nAPP_RO_PASSWORD='{RO_PASSWORD}'\n"
    _exe(script, f"#!/bin/sh\ncat > {env['FINANCE_ENV_FILE']} <<'X'\n{lines}X\n")


def _psql_input(env: dict[str, str]) -> str:
    path = Path(env["FAKE_STATE"]) / "psql_stdin"
    return path.read_text() if path.exists() else ""


def test_deploy_sets_up_the_read_only_role_with_its_password(env: dict[str, str]) -> None:
    _with_ro_password(env)
    result = run(env, NEW)
    assert result.returncode == 0, result.stderr
    sent = _psql_input(env)
    assert f"\nSET finance.ro_password TO '{RO_PASSWORD}';\n" in sent
    assert sent.startswith("\\set VERBOSITY terse\n")  # errors never echo the password
    assert "CREATE ROLE app_ro" in sent
    psql = [c for c in calls(env) if "psql" in c]
    assert psql and " exec -T postgres psql " in psql[0] and "-U finance" in psql[0]
    # The password goes on stdin only: never in a command line or the log.
    assert not any(RO_PASSWORD in c for c in calls(env))
    assert RO_PASSWORD not in result.stdout + result.stderr


def test_without_a_password_the_role_is_set_up_locked(env: dict[str, str]) -> None:
    result = run(env, NEW)
    assert result.returncode == 0, result.stderr
    sent = _psql_input(env)
    assert "\nSET finance.ro_password" not in sent and "ALTER ROLE app_ro NOLOGIN" in sent


def test_a_failing_read_only_step_warns_but_keeps_the_deploy(env: dict[str, str]) -> None:
    result = run(env, NEW, FAKE_PSQL_FAIL="1")
    assert result.returncode == 0, result.stderr
    assert "could not update the read-only database role" in result.stderr
    assert "rolling back" not in result.stderr
    assert (Path(env["FINANCE_STATE_DIR"]) / "deployed_sha").read_text().strip() == NEW
