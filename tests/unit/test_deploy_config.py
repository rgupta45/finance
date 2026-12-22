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
    "DOMAIN": "example.dedyn.io",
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
def test_only_caddy_publishes_ports(tmp_path: Path) -> None:
    services = _prod_config(tmp_path)
    published = {
        name: [p["published"] for p in svc.get("ports", [])] for name, svc in services.items()
    }
    assert published.pop("caddy") == ["80", "443", "443"]
    assert all(not ports for ports in published.values()), published


@needs_docker
def test_app_images_come_from_the_registry_and_run_in_prod_mode(tmp_path: Path) -> None:
    services = _prod_config(tmp_path)
    for name in ("migrate", "api", "worker"):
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
            "DOMAIN=example.dedyn.io",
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
