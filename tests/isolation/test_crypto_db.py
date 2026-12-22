"""Encryption keys under row-level security, against the real database (LLD 3.4, D-080)."""

import os

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, ProgrammingError
from sqlalchemy.ext.asyncio import AsyncEngine

from finance.core.config import AppConfig
from finance.core.crypto import CryptoService, KeyMaterial, field_aad
from finance.core.db import UserScope, scoped_session
from finance.core.errors import DecryptError
from tests.isolation.conftest import create_user

pytestmark = pytest.mark.integration


@pytest.fixture
def svc() -> CryptoService:
    # Fresh random keys per test: no secrets needed from the environment.
    return CryptoService(KeyMaterial(os.urandom(32), os.urandom(32)))


async def test_round_trip_through_the_database(rw: AsyncEngine, svc: CryptoService) -> None:
    uid = await create_user(rw)
    aad = field_aad("auth.app_user", "enc_display_name", uid, uid)
    async with scoped_session(UserScope(uid), rw) as s:
        blob = await svc.encrypt(s, uid, aad, b"Rohan")
    async with scoped_session(UserScope(uid), rw) as s:
        assert await svc.decrypt(s, uid, aad, blob) == b"Rohan"
        stored = await s.execute(
            text("SELECT key_version, length(wrapped_dek) FROM crypto.user_key")
        )
        assert [tuple(r) for r in stored] == [(1, 12 + 32 + 16)]


async def test_user_a_cannot_read_user_b_keys_or_data(rw: AsyncEngine, svc: CryptoService) -> None:
    a, b = await create_user(rw), await create_user(rw)
    async with scoped_session(UserScope(b), rw) as s:
        blob = await svc.encrypt(s, b, "aad", b"B's secret")
    async with scoped_session(UserScope(a), rw) as s:
        seen = await s.execute(
            text("SELECT count(*) FROM crypto.user_key WHERE user_id = :b"), {"b": b}
        )
        assert seen.scalar() == 0
        with pytest.raises(DecryptError):  # B's key is invisible to A's session
            await svc.decrypt(s, b, "aad", blob)


async def test_admin_cannot_decrypt_member_data(rw: AsyncEngine, svc: CryptoService) -> None:
    admin, member = await create_user(rw, "admin"), await create_user(rw)
    async with scoped_session(UserScope(member), rw) as s:
        blob = await svc.encrypt(s, member, "aad", b"member data")
    async with scoped_session(UserScope(admin), rw) as s:
        with pytest.raises(DecryptError):
            await svc.decrypt(s, member, "aad", blob)


async def test_cannot_create_a_key_for_another_user(rw: AsyncEngine, svc: CryptoService) -> None:
    a, b = await create_user(rw), await create_user(rw)
    with pytest.raises(DBAPIError, match="row-level security"):
        async with scoped_session(UserScope(a), rw) as s:
            await svc.ensure_user_key(s, b)


async def test_keys_are_never_deleted_or_overwritten(rw: AsyncEngine, svc: CryptoService) -> None:
    uid = await create_user(rw)
    async with scoped_session(UserScope(uid), rw) as s:
        await svc.ensure_user_key(s, uid)
    for stmt in (
        "DELETE FROM crypto.user_key",
        "UPDATE crypto.user_key SET wrapped_dek = '\\x00'::bytea",
        "UPDATE crypto.user_key SET key_version = 9",
    ):
        with pytest.raises(ProgrammingError, match="permission denied"):
            async with scoped_session(UserScope(uid), rw) as s:
                await s.execute(text(stmt))


async def test_rotation_in_the_database(rw: AsyncEngine, svc: CryptoService) -> None:
    uid = await create_user(rw)
    async with scoped_session(UserScope(uid), rw) as s:
        old = await svc.encrypt(s, uid, "aad", b"old")
    async with scoped_session(UserScope(uid), rw) as s:
        assert await svc.rotate_user_key(s, uid) == 2
        new = await svc.encrypt(s, uid, "aad", b"new")
    async with scoped_session(UserScope(uid), rw) as s:
        assert await svc.decrypt(s, uid, "aad", old) == b"old"
        assert await svc.decrypt(s, uid, "aad", new) == b"new"
        rows = await s.execute(
            text("SELECT key_version, retired_at IS NOT NULL FROM crypto.user_key ORDER BY 1")
        )
        assert [tuple(r) for r in rows] == [(1, True), (2, False)]


async def test_shared_view_can_decrypt_only_with_a_live_grant(
    rw: AsyncEngine, svc: CryptoService
) -> None:
    owner, viewer = await create_user(rw), await create_user(rw)
    async with scoped_session(UserScope(owner), rw) as s:
        blob = await svc.encrypt(s, owner, "aad", b"portfolio")

    async def viewer_decrypts() -> bytes:
        async with scoped_session(UserScope(viewer, "shared_view"), rw) as s:
            return await svc.decrypt(s, owner, "aad", blob)

    with pytest.raises(DecryptError):
        await viewer_decrypts()  # no grant
    async with scoped_session(UserScope(owner), rw) as s:
        await s.execute(
            text(
                "INSERT INTO auth.share_grant (owner_id, viewer_id, scope) "
                "VALUES (:o, :v, 'portfolio_read')"
            ),
            {"o": owner, "v": viewer},
        )
    assert await viewer_decrypts() == b"portfolio"
    with pytest.raises(DecryptError):  # outside shared_view mode the key stays hidden
        async with scoped_session(UserScope(viewer), rw) as s:
            await svc.decrypt(s, owner, "aad", blob)
    async with scoped_session(UserScope(owner), rw) as s:
        await s.execute(
            text("UPDATE auth.share_grant SET revoked_at = now() WHERE viewer_id = :v"),
            {"v": viewer},
        )
    with pytest.raises(DecryptError):
        await viewer_decrypts()  # revoked


async def test_concurrent_first_encryptions_create_one_key(
    rw: AsyncEngine, svc: CryptoService
) -> None:
    import asyncio

    uid = await create_user(rw)

    async def encrypt_once() -> bytes:
        async with scoped_session(UserScope(uid), rw) as s:
            return await svc.encrypt(s, uid, "aad", b"x")

    blobs = await asyncio.gather(*(encrypt_once() for _ in range(5)))
    async with scoped_session(UserScope(uid), rw) as s:
        count = await s.execute(text("SELECT count(*) FROM crypto.user_key"))
        assert count.scalar() == 1
        for blob in blobs:
            assert await svc.decrypt(s, uid, "aad", blob) == b"x"


def test_keys_from_environment_are_valid() -> None:
    """In CI the fake keys come from the workflow env; locally from .env."""
    config = AppConfig()
    if config.master_kek is None:
        pytest.skip("MASTER_KEK not set")
    assert len(KeyMaterial.from_config(config).master_kek) == 32
