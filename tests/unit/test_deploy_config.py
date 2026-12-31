"""Production deploy files: compose override, Caddyfile and fetch-secrets.sh (milestone 0.3).

The compose and Caddy checks need Docker and are skipped without it; the fetch-secrets
tests use a fake `aws` command and need only bash.
"""

import base64
import json
import os
import shutil
import stat
import subprocess
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
DEPLOY = ROOT / "deploy"
FAKE_ENV = {
    "POSTGRES_PASSWORD": "fake",
    "APP_MIGRATE_PASSWORD": "fake",
    "APP_RW_PASSWORD": "fake",
    "MASTER_KEK": base64.b64encode(b"k" * 32).decode(),
    "BLIND_INDEX_KEY": base64.b64encode(b"b" * 32).decode(),
    "DOMAIN": "example.duckdns.org",
    "ALPACA_KEY": "fake-alpaca-key",
    "FINNHUB_KEY": "fake-finnhub-key",
    "ALPACA_SECRET": "fake-alpaca-secret",
}
needs_docker = pytest.mark.skipif(shutil.which("docker") is None, reason="docker not installed")


def _prod_config(tmp_path: Path) -> dict[str, Any]:
    env_file = tmp_path / "app.env"
    env_file.write_text("".join(f"{k}='{v}'\n" for k, v in FAKE_ENV.items()))
    out = subprocess.run(
        [
            "docker",
            "compose",
            "-p",
            "cfgtest",
            "--env-file",
            str(env_file),
            "-f",
            str(DEPLOY / "compose.yml"),
            "-f",
            str(DEPLOY / "compose.prod.yml"),
            "config",
            "--format",
            "json",
        ],
        env={**os.environ, "FINANCE_IMAGE": "registry.example/finance-api:abc"},
        capture_output=True,
        text=True,
        check=True,
    )
    services: dict[str, Any] = json.loads(out.stdout)["services"]
    return services


@needs_docker
def test_only_caddy_faces_the_internet(tmp_path: Path) -> None:
    services = _prod_config(tmp_path)
    published = {
        name: [(p.get("host_ip", ""), p["published"]) for p in svc.get("ports", [])]
        for name, svc in services.items()
    }
    assert [port for _, port in published.pop("caddy")] == ["80", "443", "443"]
    # The database is on the server's loopback only, for the owner's SSM tunnel (D-146).
    assert published.pop("postgres") == [("127.0.0.1", "5432")]
    assert all(not ports for ports in published.values()), published


@needs_docker
def test_app_images_come_from_the_registry_and_run_in_prod_mode(tmp_path: Path) -> None:
    services = _prod_config(tmp_path)
    for name in ("migrate", "api", "worker", "stream"):
        assert services[name]["image"] == "registry.example/finance-api:abc"
        assert "build" not in services[name]
        assert services[name]["environment"]["APP_ENV"] == "prod"
    assert "@sha256:" in services["caddy"]["image"]


@needs_docker
def test_each_container_gets_only_its_own_secrets(tmp_path: Path) -> None:
    services = _prod_config(tmp_path)
    assert "MASTER_KEK" not in services["migrate"]["environment"]
    assert set(services["caddy"]["environment"]) == {"DOMAIN"}
    for name, svc in services.items():
        assert "env_file" not in svc, f"{name} would receive every secret"
    # Only the stream talks to Alpaca and Finnhub, and it gets nothing else secret
    # (D-142, D-144).
    stream_env = services["stream"]["environment"]
    assert stream_env["ALPACA_KEY"] == "fake-alpaca-key"
    assert stream_env["FINNHUB_KEY"] == "fake-finnhub-key"
    source_keys = {"ALPACA_KEY", "ALPACA_SECRET", "FINNHUB_KEY"}
    assert set(stream_env) == {"APP_ENV", "DATABASE_URL"} | source_keys
    for name, svc in services.items():
        if name != "stream":
            assert not source_keys & set(svc.get("environment") or {}), name


@needs_docker
def test_stream_is_hardened_and_limited(tmp_path: Path) -> None:
    stream = _prod_config(tmp_path)["stream"]
    assert stream["command"] == ["python", "-m", "finance.ingest.stream"]
    assert stream["read_only"] is True
    assert stream["cap_drop"] == ["ALL"]
    assert int(stream["mem_limit"]) <= 250 * 1024 * 1024
    assert "healthcheck" in stream and "ports" not in stream


@needs_docker
def test_caddyfile_is_valid() -> None:
    image = next(
        line.split("image:", 1)[1].strip()
        for line in (DEPLOY / "compose.prod.yml").read_text().splitlines()
        if "image: caddy:" in line
    )
    result = subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "-e",
            "DOMAIN=example.duckdns.org",
            "-i",
            image,
            "caddy",
            "validate",
            "--adapter",
            "caddyfile",
            "--config",
            "/dev/stdin",
        ],
        input=(DEPLOY / "Caddyfile").read_text(),
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr[-2000:]


# ---- fetch-secrets.sh, with a fake aws CLI -------------------------------------------------


def _run_fetch(tmp_path: Path, params: dict[str, str]) -> subprocess.CompletedProcess[str]:
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    data = tmp_path / "params.tsv"
    data.write_text("".join(f"/finance/prod/{k}\t{v}\n" for k, v in params.items()))
    fake = bindir / "aws"
    fake.write_text(f'#!/usr/bin/env bash\ncat "{data}"\n')
    fake.chmod(0o755)
    return subprocess.run(
        ["bash", str(DEPLOY / "scripts" / "fetch-secrets.sh")],
        env={
            **os.environ,
            "PATH": f"{bindir}:{os.environ['PATH']}",
            "FINANCE_ENV_FILE": str(tmp_path / "run" / "app.env"),
        },
        capture_output=True,
        text=True,
    )


REQUIRED = {k.lower(): v for k, v in FAKE_ENV.items()}


def test_fetch_secrets_writes_a_private_env_file(tmp_path: Path) -> None:
    result = _run_fetch(tmp_path, {**REQUIRED, "anthropic_api_key": "sk-fake$with$dollars"})
    assert result.returncode == 0, result.stderr
    env_file = tmp_path / "run" / "app.env"
    assert stat.S_IMODE(env_file.stat().st_mode) == 0o600
    lines = env_file.read_text().splitlines()
    assert "ANTHROPIC_API_KEY='sk-fake$with$dollars'" in lines  # literal: no interpolation
    assert "APP_ENV='prod'" in lines
    assert "sk-fake" not in result.stderr + result.stdout  # values are never printed


def test_fetch_secrets_fails_when_a_required_secret_is_missing(tmp_path: Path) -> None:
    params = dict(REQUIRED)
    del params["master_kek"]
    result = _run_fetch(tmp_path, params)
    assert result.returncode != 0
    assert "master_kek" in result.stderr
    assert not (tmp_path / "run" / "app.env").exists()


def test_fetch_secrets_rejects_values_with_quotes(tmp_path: Path) -> None:
    result = _run_fetch(tmp_path, {**REQUIRED, "x_bearer": "a'b"})
    assert result.returncode != 0
    assert "x_bearer" in result.stderr
    assert "a'b" not in result.stderr


def test_fetch_secrets_if_missing_keeps_an_existing_file(tmp_path: Path) -> None:
    assert _run_fetch(tmp_path, REQUIRED).returncode == 0
    env_file = tmp_path / "run" / "app.env"
    before = env_file.read_text()
    result = subprocess.run(
        ["bash", str(DEPLOY / "scripts" / "fetch-secrets.sh"), "--if-missing"],
        env={**os.environ, "PATH": "/usr/bin:/bin", "FINANCE_ENV_FILE": str(env_file)},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr  # no aws on PATH: it didn't call it
    assert env_file.read_text() == before


# ---- duckdns-update.sh, with a fake curl ---------------------------------------------------

FAKE_TOKEN = "-".join(["aaaaaaaa", "1111", "2222", "3333", "bbbbbbbbbbbb"])  # fake, test-only
FAKE_CURL = r"""#!/usr/bin/env bash
# Records its arguments and stdin; answers like IMDS and DuckDNS.
log="$FAKE_LOG"
printf 'ARGS %s\n' "$*" >>"$log"
case "$*" in
  *api/token*) echo imds-token ;;
  *public-ipv4*) echo 203.0.113.7 ;;
  *) printf 'STDIN %s\n' "$(cat)" >>"$log"; printf '%s' "${FAKE_DUCKDNS_REPLY:-OK}" ;;
esac
"""


def _run_duckdns(tmp_path: Path, reply: str = "OK") -> tuple[subprocess.CompletedProcess[str], str]:
    bindir = tmp_path / "bin"
    bindir.mkdir()
    (bindir / "curl").write_text(FAKE_CURL)
    (bindir / "curl").chmod(0o755)
    env_file = tmp_path / "app.env"
    env_file.write_text(f"DOMAIN='myfin.duckdns.org'\nDUCKDNS_TOKEN='{FAKE_TOKEN}'\n")
    log = tmp_path / "curl.log"
    result = subprocess.run(
        ["bash", str(DEPLOY / "scripts" / "duckdns-update.sh")],
        env={**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}",
             "FINANCE_ENV_FILE": str(env_file), "FAKE_LOG": str(log),
             "FAKE_DUCKDNS_REPLY": reply},
        capture_output=True, text=True,
    )  # fmt: skip
    return result, log.read_text() if log.exists() else ""


def test_duckdns_token_never_on_the_command_line_or_in_output(tmp_path: Path) -> None:
    result, log = _run_duckdns(tmp_path)
    assert result.returncode == 0, result.stderr
    token = FAKE_TOKEN
    args_lines = [line for line in log.splitlines() if line.startswith("ARGS")]
    assert all(token not in line for line in args_lines)  # not in the process list
    assert any("--proto =https" in line for line in args_lines)
    stdin_line = next(line for line in log.splitlines() if line.startswith("STDIN"))
    assert "https://www.duckdns.org/update?domains=myfin&token=" in stdin_line
    assert "&ip=203.0.113.7" in stdin_line
    assert token not in result.stdout + result.stderr


def test_duckdns_rejected_update_fails(tmp_path: Path) -> None:
    result, _ = _run_duckdns(tmp_path, reply="KO")
    assert result.returncode != 0
    assert "rejected" in result.stderr
