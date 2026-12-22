"""Envelope encryption (LLD 3.4), with an in-memory key store: no database, no env."""

import base64
import os
from typing import Any
from uuid import UUID, uuid4

import pytest

from finance.core.config import AppConfig
from finance.core.crypto import (
    BLOB_VERSION,
    CryptoService,
    KeyMaterial,
    field_aad,
    normalize_for_index,
)
from finance.core.errors import ConfigError, DecryptError


class FakeSession:
    def __init__(self) -> None:
        self.info: dict[str, Any] = {}


class MemoryKeyStore:
    def __init__(self) -> None:
        self.rows: dict[tuple[UUID, int], tuple[bytes, bool]] = {}  # -> (wrapped, retired)

    async def current(self, session: Any, user_id: UUID) -> tuple[int, bytes] | None:
        live = [
            (v, w) for (u, v), (w, retired) in self.rows.items() if u == user_id and not retired
        ]
        return max(live) if live else None

    async def get(self, session: Any, user_id: UUID, version: int) -> bytes | None:
        row = self.rows.get((user_id, version))
        return None if row is None else row[0]

    async def lock_versions(self, session: Any, user_id: UUID) -> list[int]:
        return [v for (u, v) in self.rows if u == user_id]

    async def insert(self, session: Any, user_id: UUID, version: int, wrapped: bytes) -> None:
        assert (user_id, version) not in self.rows
        self.rows[(user_id, version)] = (wrapped, False)

    async def retire_before(self, session: Any, user_id: UUID, version: int) -> None:
        for (u, v), (w, _) in list(self.rows.items()):
            if u == user_id and v < version:
                self.rows[(u, v)] = (w, True)


def _keys() -> KeyMaterial:
    return KeyMaterial(os.urandom(32), os.urandom(32))


@pytest.fixture
def svc() -> CryptoService:
    return CryptoService(_keys(), MemoryKeyStore())


def _s() -> FakeSession:
    return FakeSession()  # a fresh session: no cached keys


async def test_round_trip(svc: CryptoService) -> None:
    uid = uuid4()
    aad = field_aad("portfolio.ledger_entry", "enc_qty", 42, uid)
    blob = await svc.encrypt(_s(), uid, aad, b"150")
    assert b"150" not in blob
    assert blob[0] == BLOB_VERSION
    assert await svc.decrypt(_s(), uid, aad, blob) == b"150"


async def test_same_plaintext_encrypts_differently(svc: CryptoService) -> None:
    uid = uuid4()
    a = await svc.encrypt(_s(), uid, "t:c:1:u", b"x")
    b = await svc.encrypt(_s(), uid, "t:c:1:u", b"x")
    assert a != b


async def test_crypto_aad_binding_prevents_row_swap(svc: CryptoService) -> None:
    """LLD test 21: a ciphertext copied to another row, column or user doesn't decrypt."""
    uid = uuid4()
    blob = await svc.encrypt(_s(), uid, field_aad("t", "enc_qty", 1, uid), b"150")
    for other in (
        field_aad("t", "enc_qty", 2, uid),  # another row
        field_aad("t", "enc_price", 1, uid),  # another column
        field_aad("t2", "enc_qty", 1, uid),  # another table
    ):
        with pytest.raises(DecryptError):
            await svc.decrypt(_s(), uid, other, blob)


async def test_wrong_user_fails(svc: CryptoService) -> None:
    a, b = uuid4(), uuid4()
    await svc.ensure_user_key(_s(), b)
    blob = await svc.encrypt(_s(), a, "t:c:1", b"secret")
    with pytest.raises(DecryptError):
        await svc.decrypt(_s(), b, "t:c:1", blob)


async def test_wrapped_key_moved_to_another_user_fails() -> None:
    store = MemoryKeyStore()
    svc = CryptoService(_keys(), store)
    a, b = uuid4(), uuid4()
    blob = await svc.encrypt(_s(), a, "aad", b"secret")
    store.rows[(b, 1)] = store.rows[(a, 1)]  # attacker copies A's wrapped key to B
    with pytest.raises(DecryptError):
        await svc.decrypt(_s(), b, "aad", blob)


@pytest.mark.parametrize("position", [0, 1, 2, 5, 20, -1])
async def test_tampered_blob_fails(svc: CryptoService, position: int) -> None:
    uid = uuid4()
    blob = bytearray(await svc.encrypt(_s(), uid, "aad", b"secret value"))
    blob[position] ^= 0x01
    with pytest.raises(DecryptError):
        await svc.decrypt(_s(), uid, "aad", bytes(blob))


@pytest.mark.parametrize("blob", [b"", b"\x01\x00\x01", b"\x01" + b"\x00" * 20])
async def test_truncated_blob_fails(svc: CryptoService, blob: bytes) -> None:
    with pytest.raises(DecryptError):
        await svc.decrypt(_s(), uuid4(), "aad", blob)


async def test_unknown_blob_version_rejected(svc: CryptoService) -> None:
    uid = uuid4()
    blob = await svc.encrypt(_s(), uid, "aad", b"x")
    with pytest.raises(DecryptError):
        await svc.decrypt(_s(), uid, "aad", bytes([BLOB_VERSION + 1]) + blob[1:])


async def test_wrong_master_key_fails() -> None:
    store = MemoryKeyStore()
    uid = uuid4()
    blob = await CryptoService(_keys(), store).encrypt(_s(), uid, "aad", b"x")
    with pytest.raises(DecryptError):
        await CryptoService(_keys(), store).decrypt(_s(), uid, "aad", blob)


async def test_rotation_keeps_old_data_readable(svc: CryptoService) -> None:
    uid = uuid4()
    old = await svc.encrypt(_s(), uid, "aad", b"old")
    assert await svc.rotate_user_key(_s(), uid) == 2
    new = await svc.encrypt(_s(), uid, "aad", b"new")
    assert int.from_bytes(old[1:3], "big") == 1
    assert int.from_bytes(new[1:3], "big") == 2
    assert await svc.decrypt(_s(), uid, "aad", old) == b"old"
    assert await svc.decrypt(_s(), uid, "aad", new) == b"new"


async def test_first_key_is_created_once(svc: CryptoService) -> None:
    uid = uuid4()
    assert await svc.ensure_user_key(_s(), uid) == 1
    assert await svc.ensure_user_key(_s(), uid) == 1


async def test_cache_is_per_session_and_bounded(svc: CryptoService) -> None:
    session = _s()
    for _ in range(100):
        await svc.ensure_user_key(session, uuid4())
    assert len(session.info["finance.crypto.dek_cache"]) <= 64


def test_blind_index_stable_normalized_and_kind_specific(svc: CryptoService) -> None:
    assert svc.blind_index("email", " Rohan@Example.COM ") == svc.blind_index(
        "email", "rohan@example.com"
    )
    assert svc.blind_index("phone", "+1 (415) 555-0100") == svc.blind_index("phone", "14155550100")
    assert svc.blind_index("phone", "14155550100") != svc.blind_index("phone", "14155550101")
    assert svc.blind_index("email", "1415555010@x.io") != svc.blind_index("phone", "1415555010")
    assert len(svc.blind_index("email", "a@b.co")) == 32
    # A different blind-index key gives different values.
    assert CryptoService(_keys()).blind_index("email", "a@b.co") != svc.blind_index(
        "email", "a@b.co"
    )


@pytest.mark.parametrize(
    ("kind", "value"), [("phone", "555-0100"), ("email", "not-an-email"), ("ssn", "x")]
)
def test_blind_index_rejects_bad_input(kind: str, value: str) -> None:
    with pytest.raises(ValueError):
        normalize_for_index(kind, value)


def _b64(n: int, fill: int = 7) -> str:
    return base64.b64encode(bytes([fill]) * n).decode()


def test_key_material_validation() -> None:
    assert len(KeyMaterial.from_base64(_b64(32, 1), _b64(32, 2)).master_kek) == 32
    with pytest.raises(ConfigError, match="32 bytes"):
        KeyMaterial.from_base64(_b64(16, 1), _b64(32, 2))
    with pytest.raises(ConfigError, match="base64"):
        KeyMaterial.from_base64("not base64!!", _b64(32, 2))
    with pytest.raises(ConfigError, match="different"):
        KeyMaterial.from_base64(_b64(32, 1), _b64(32, 1))
    with pytest.raises(ConfigError, match="must be set"):
        KeyMaterial.from_config(AppConfig(_env_file=None))  # type: ignore[call-arg]


def test_key_material_never_shows_keys() -> None:
    keys = KeyMaterial.from_base64(_b64(32, 1), _b64(32, 2))
    assert _b64(32, 1) not in repr(keys)
    assert "\\x01" not in repr(keys)


def test_app_refuses_to_start_with_bad_or_missing_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    from finance.api import app as app_module
    from finance.core.config import get_config

    monkeypatch.setenv("MASTER_KEK", _b64(16, 1))  # wrong length
    monkeypatch.setenv("BLIND_INDEX_KEY", _b64(32, 2))
    get_config.cache_clear()
    try:
        with pytest.raises(ConfigError):
            app_module.create_app()
        monkeypatch.setenv("APP_ENV", "prod")  # prod with keys missing
        monkeypatch.setenv("MASTER_KEK", "")
        monkeypatch.setenv("BLIND_INDEX_KEY", "")
        get_config.cache_clear()
        with pytest.raises(ConfigError):
            app_module.create_app()
    finally:
        get_config.cache_clear()


def test_dev_app_starts_when_keys_are_blank(monkeypatch: pytest.MonkeyPatch) -> None:
    """Compose passes blank keys in dev; only prod requires them (malformed ones always fail)."""
    from finance.api import app as app_module
    from finance.core.config import get_config

    monkeypatch.setenv("APP_ENV", "dev")
    monkeypatch.setenv("MASTER_KEK", "")
    monkeypatch.setenv("BLIND_INDEX_KEY", "")
    get_config.cache_clear()
    try:
        app_module.create_app()
    finally:
        get_config.cache_clear()
