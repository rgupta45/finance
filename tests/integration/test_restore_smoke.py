"""Backup -> restore round trip with the real scripts (LLD 10.5), no AWS needed.

Starts a throwaway Postgres + AGE from the production compose files under its own project
name, puts data in it (tables, an RLS-free ops table and an AGE graph), runs backup.sh into
a local restic repository, then restore_test.sh, which restores into a fresh container and
checks the schema version and every table's row count against the backup's manifest.

Scratch files live under the repo (.test-tmp/) because Colima only shares $HOME with
containers.
"""

import base64
import os
import shutil
import subprocess
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import pytest

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(shutil.which("docker") is None, reason="docker not installed"),
]

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "deploy" / "scripts"


@dataclass
class Stack:
    env: dict[str, str]  # environment for the scripts
    compose: list[str]  # docker compose command for this throwaway project
    repo: str  # local restic repository path


@pytest.fixture
def stack() -> Iterator[Stack]:
    work = ROOT / ".test-tmp" / f"restore-{uuid.uuid4().hex[:8]}"
    (work / "state").mkdir(parents=True)
    (work / "repo").mkdir()
    env_file = work / "app.env"
    secrets = {
        "POSTGRES_PASSWORD": uuid.uuid4().hex,
        "APP_MIGRATE_PASSWORD": uuid.uuid4().hex,
        "APP_RW_PASSWORD": uuid.uuid4().hex,
        "MASTER_KEK": base64.b64encode(b"k" * 32).decode(),
        "BLIND_INDEX_KEY": base64.b64encode(b"b" * 32).decode(),
        "DOMAIN": "example.dedyn.io",
        "RESTIC_PASSWORD": uuid.uuid4().hex,
        "RESTIC_REPOSITORY": str(work / "repo"),
    }
    env_file.write_text("".join(f"{k}='{v}'\n" for k, v in secrets.items()))
    env = {
        **os.environ,
        "FINANCE_ROOT": str(ROOT),
        "FINANCE_ENV_FILE": str(env_file),
        "FINANCE_STATE_DIR": str(work / "state"),
        "FINANCE_PROJECT": f"finance-restoretest-{uuid.uuid4().hex[:6]}",
        "FINANCE_IMAGE": "unused/finance-api:test",  # required by compose.prod.yml
        "FORCE_CHECK": "1",  # also run `restic check`
    }
    compose = [
        "docker",
        "compose",
        "-p",
        env["FINANCE_PROJECT"],
        "--env-file",
        str(env_file),
        "-f",
        str(ROOT / "deploy" / "compose.yml"),
        "-f",
        str(ROOT / "deploy" / "compose.prod.yml"),
    ]
    try:
        subprocess.run(
            [*compose, "up", "-d", "--wait", "postgres"],
            env=env,
            check=True,
            capture_output=True,
            timeout=300,
        )
        yield Stack(env=env, compose=compose, repo=secrets["RESTIC_REPOSITORY"])
    finally:
        subprocess.run(
            [*compose, "down", "-v", "--remove-orphans"], env=env, capture_output=True, timeout=120
        )
        shutil.rmtree(work, ignore_errors=True)


def _psql(stack: Stack, sql: str) -> str:
    out = subprocess.run(
        [
            *stack.compose,
            "exec",
            "-T",
            "postgres",
            "psql",
            "-X",
            "-At",
            "-v",
            "ON_ERROR_STOP=1",
            "-U",
            "finance",
            "-d",
            "finance",
            "-c",
            sql,
        ],
        env=stack.env,
        check=True,
        capture_output=True,
        text=True,
    )
    return out.stdout.strip()


def _run(script: str, stack: Stack) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(SCRIPTS / script)], env=stack.env, capture_output=True, text=True, timeout=600
    )


def test_backup_then_restore_matches_row_counts(stack: Stack) -> None:
    _psql(stack, "CREATE SCHEMA IF NOT EXISTS ops")
    _psql(stack, "CREATE TABLE ops.alembic_version (version_num text PRIMARY KEY)")
    _psql(stack, "INSERT INTO ops.alembic_version VALUES ('0003')")
    _psql(stack, "CREATE TABLE public.sample (id int PRIMARY KEY, note text)")
    _psql(stack, "INSERT INTO public.sample SELECT g, md5(g::text) FROM generate_series(1, 250) g")
    _psql(
        stack,
        "LOAD 'age'; SET search_path = ag_catalog, public; SELECT create_graph('company_graph');",
    )
    _psql(
        stack,
        "LOAD 'age'; SET search_path = ag_catalog, public; "
        "SELECT * FROM cypher('company_graph', $$ CREATE (:Company {t: 'NVDA'})"
        "-[:SUPPLIES]->(:Company {t: 'MSFT'}) $$) AS (v agtype);",
    )

    backup = _run("backup.sh", stack)
    assert backup.returncode == 0, backup.stderr[-3000:]
    assert "backup complete" in backup.stderr

    restore = _run("restore_test.sh", stack)
    assert restore.returncode == 0, restore.stderr[-3000:]
    assert "row counts match" in restore.stderr
    assert "schema 0003" in restore.stderr


def test_restore_test_fails_when_row_counts_differ(
    stack: Stack,
) -> None:
    """The comparison is real: a manifest that doesn't match the dump must fail."""
    _psql(stack, "CREATE SCHEMA IF NOT EXISTS ops")
    _psql(stack, "CREATE TABLE ops.alembic_version (version_num text PRIMARY KEY)")
    _psql(stack, "INSERT INTO ops.alembic_version VALUES ('0003')")
    assert _run("backup.sh", stack).returncode == 0
    # Tamper with the newest snapshot's manifest by backing up a wrong one on top.
    state = Path(stack.env["FINANCE_STATE_DIR"])
    fake = state / "fake"
    fake.mkdir()
    real_dump = subprocess.run(
        [
            *stack.compose,
            "exec",
            "-T",
            "postgres",
            "pg_dump",
            "-U",
            "finance",
            "-d",
            "finance",
            "-Fc",
        ],
        env=stack.env,
        check=True,
        capture_output=True,
    ).stdout
    (fake / "finance.dump").write_bytes(real_dump)
    (fake / "row_counts.tsv").write_text("ops.alembic_version\t99\n")
    uid_gid = f"{os.getuid()}:{os.getgid()}"
    repo = stack.repo
    subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--user",
            uid_gid,
            "-e",
            "RESTIC_PASSWORD",
            "-e",
            "RESTIC_REPOSITORY",
            "-v",
            f"{repo}:{repo}",
            "-v",
            f"{fake}:/backup:ro",
            "restic/restic:0.20.0",
            "backup",
            "--quiet",
            "--host",
            "finance",
            "--no-cache",
            "/backup",
        ],
        env={**stack.env, **_secrets(stack)},
        check=True,
        capture_output=True,
    )
    restore = _run("restore_test.sh", stack)
    assert restore.returncode != 0
    assert "row counts differ" in restore.stderr


def _secrets(stack: Stack) -> dict[str, str]:
    values = {}
    for line in Path(stack.env["FINANCE_ENV_FILE"]).read_text().splitlines():
        key, _, value = line.partition("=")
        values[key] = value.strip("'")
    return values
