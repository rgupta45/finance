"""Backup -> restore round trip with the real scripts (LLD 10.5), no AWS needed.

Starts a throwaway Postgres + AGE from the production compose files under its own project
name, applies the real Alembic migrations (RLS policies, role grants, Procrastinate, crypto),
adds data and an AGE graph, runs backup.sh into a local restic repository, then
restore_test.sh, which restores into a fresh container and checks the schema version and
every table's row count against the backup's manifest.

The scripts run without FINANCE_IMAGE, as they do from the systemd timers. Scratch files
live under the repo (.test-tmp/) because Colima only shares $HOME with containers.
"""

import base64
import os
import shutil
import socket
import subprocess
import sys
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory


def _head_revision() -> str:
    """The newest migration, so this test needn't change with every new one."""
    root = Path(__file__).resolve().parents[2]
    cfg = Config(str(root / "alembic.ini"))
    cfg.set_main_option("script_location", str(root / "migrations"))
    head = ScriptDirectory.from_config(cfg).get_current_head()
    assert head is not None
    return head


pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(shutil.which("docker") is None, reason="docker not installed"),
]

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "deploy" / "scripts"


@dataclass
class Stack:
    env: dict[str, str]  # environment for the server scripts (no FINANCE_IMAGE)
    compose: list[str]  # docker compose command for this throwaway project
    compose_env: dict[str, str]  # environment for that command
    repo: str  # local restic repository
    secrets: dict[str, str]


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.fixture
def stack() -> Iterator[Stack]:
    work = ROOT / ".test-tmp" / f"restore-{uuid.uuid4().hex[:8]}"
    (work / "state").mkdir(parents=True)
    (work / "repo").mkdir()
    port = _free_port()
    secrets = {
        "POSTGRES_PASSWORD": uuid.uuid4().hex,
        "APP_MIGRATE_PASSWORD": uuid.uuid4().hex,
        "APP_RW_PASSWORD": uuid.uuid4().hex,
        "MASTER_KEK": base64.b64encode(b"k" * 32).decode(),
        "BLIND_INDEX_KEY": base64.b64encode(b"b" * 32).decode(),
        "DOMAIN": "example.duckdns.org",
        "RESTIC_PASSWORD": uuid.uuid4().hex,
        "RESTIC_REPOSITORY": str(work / "repo"),
    }
    env_file = work / "app.env"
    env_file.write_text("".join(f"{k}='{v}'\n" for k, v in secrets.items()))
    # Test-only: publish Postgres on a free localhost port so Alembic can run from here.
    (work / "ports.yml").write_text(
        # !override: compose adds port lists across files, and compose.yml (and prod since
        # D-146) already asks for 5432, which the dev stack or CI's service holds.
        f'services:\n  postgres:\n    ports: !override ["127.0.0.1:{port}:5432"]\n'
    )
    project = f"finance-restoretest-{uuid.uuid4().hex[:6]}"
    env = {k: v for k, v in os.environ.items() if k != "FINANCE_IMAGE"}
    env |= {
        "FINANCE_ROOT": str(ROOT),
        "FINANCE_ENV_FILE": str(env_file),
        "FINANCE_STATE_DIR": str(work / "state"),
        "FINANCE_PROJECT": project,
        "FORCE_CHECK": "1",  # also run `restic check`
    }
    compose = [
        "docker", "compose", "-p", project, "--env-file", str(env_file),
        "-f", str(ROOT / "deploy" / "compose.yml"),
        "-f", str(ROOT / "deploy" / "compose.prod.yml"),
        "-f", str(work / "ports.yml"),
    ]  # fmt: skip
    compose_env = {**env, "FINANCE_IMAGE": "unused/finance-api:test"}
    try:
        subprocess.run([*compose, "up", "-d", "--wait", "postgres"], env=compose_env,
                       check=True, capture_output=True, timeout=300)  # fmt: skip
        migrate_url = (
            f"postgresql://app_migrate:{secrets['APP_MIGRATE_PASSWORD']}@127.0.0.1:{port}/finance"
        )
        migrated = subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"],
            cwd=ROOT, env={**env, "MIGRATE_DATABASE_URL": migrate_url},
            capture_output=True, text=True, timeout=180,
        )  # fmt: skip
        assert migrated.returncode == 0, migrated.stderr[-3000:]
        yield Stack(env, compose, compose_env, secrets["RESTIC_REPOSITORY"], secrets)
    finally:
        subprocess.run([*compose, "down", "-v", "--remove-orphans"], env=compose_env,
                       capture_output=True, timeout=120)  # fmt: skip
        shutil.rmtree(work, ignore_errors=True)


def _psql(stack: Stack, sql: str) -> str:
    out = subprocess.run(
        [*stack.compose, "exec", "-T", "postgres", "psql", "-X", "-At", "-v", "ON_ERROR_STOP=1",
         "-U", "finance", "-d", "finance", "-c", sql],
        env=stack.compose_env, check=True, capture_output=True, text=True,
    )  # fmt: skip
    return out.stdout.strip()


def _run(script: str, stack: Stack) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["bash", str(SCRIPTS / script)], env=stack.env,
                          capture_output=True, text=True, timeout=600)  # fmt: skip


def _add_data(stack: Stack) -> None:
    _psql(stack, "CREATE TABLE public.sample (id serial PRIMARY KEY, note text)")
    _psql(
        stack, "INSERT INTO public.sample (note) SELECT md5(g::text) FROM generate_series(1, 250) g"
    )
    _psql(stack, "INSERT INTO auth.app_user (role, enc_display_name) VALUES ('admin', '\\x00')")
    _psql(stack, "LOAD 'age'; SET search_path = ag_catalog, public; "
                 "SELECT create_graph('company_graph');")  # fmt: skip
    _psql(stack, "LOAD 'age'; SET search_path = ag_catalog, public; "
                 "SELECT * FROM cypher('company_graph', $$ CREATE (:Company {t: 'NVDA'})"
                 "-[:SUPPLIES]->(:Company {t: 'MSFT'}) $$) AS (v agtype);")  # fmt: skip


def test_backup_then_restore_matches_row_counts_even_with_concurrent_writes(stack: Stack) -> None:
    _add_data(stack)
    # Keep writing while the backup runs: dump and manifest must still agree.
    writer = subprocess.Popen(
        [*stack.compose, "exec", "-T", "postgres", "sh", "-c",
         "for i in $(seq 1 400); do psql -X -q -U finance -d finance "
         "-c \"INSERT INTO public.sample (note) VALUES ('w')\"; done"],
        env=stack.compose_env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )  # fmt: skip
    try:
        backup = _run("backup.sh", stack)
    finally:
        writer.kill()
        writer.wait()
    assert backup.returncode == 0, backup.stderr[-3000:]
    assert "backup complete" in backup.stderr
    assert int(_psql(stack, "SELECT count(*) FROM public.sample WHERE note = 'w'")) > 0, (
        "the writer never ran during the backup, so the test proves nothing"
    )

    restore = _run("restore_test.sh", stack)
    assert restore.returncode == 0, restore.stderr[-3000:]
    assert "row counts match" in restore.stderr
    assert f"schema {_head_revision()}" in restore.stderr


def test_restore_test_fails_when_row_counts_differ(stack: Stack) -> None:
    """The comparison is real: a snapshot whose manifest doesn't match its dump must fail."""
    _add_data(stack)
    assert _run("backup.sh", stack).returncode == 0
    fake = Path(stack.env["FINANCE_STATE_DIR"]) / "fake"
    fake.mkdir()
    dump = subprocess.run(
        [*stack.compose, "exec", "-T", "postgres", "pg_dump", "-U", "finance", "-d", "finance",
         "-Fc"],
        env=stack.compose_env, check=True, capture_output=True,
    ).stdout  # fmt: skip
    (fake / "finance.dump").write_bytes(dump)
    (fake / "row_counts.tsv").write_text("ops.alembic_version\t99\n")
    subprocess.run(
        ["docker", "run", "--rm", "--user", f"{os.getuid()}:{os.getgid()}",
         "-e", "RESTIC_PASSWORD", "-e", "RESTIC_REPOSITORY",
         "-v", f"{stack.repo}:{stack.repo}", "-v", f"{fake}:/backup:ro",
         "restic/restic:0.20.0", "backup", "--quiet", "--host", "finance", "--no-cache",
         "/backup"],
        env={**stack.env, "RESTIC_PASSWORD": stack.secrets["RESTIC_PASSWORD"],
             "RESTIC_REPOSITORY": stack.repo},
        check=True, capture_output=True,
    )  # fmt: skip
    restore = _run("restore_test.sh", stack)
    assert restore.returncode != 0
    assert "row counts differ" in restore.stderr
