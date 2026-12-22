"""Per-user envelope encryption and blind indexes (LLD 3.4, D-072, D-080).

- KEK: a 256-bit master key from Parameter Store (dev: `.env`). Never stored in the database.
- DEK: a random 256-bit key per user and key version, stored only wrapped by the KEK in
  `crypto.user_key`. That table is under row-level security, so a session can load a DEK
  only for its own user (or, in `shared_view` mode, for an owner who shared with it).
- Fields: AES-256-GCM under the user's current DEK.
  Blob = version(1B) | key_version(2B) | nonce(12B) | ciphertext+tag.
  The authenticated data is the 3-byte header plus the caller's AAD, normally
  `field_aad(table, column, row_id, user_id)`, so a ciphertext copied to another row, column
  or user, or relabelled with another key version, fails to decrypt.
- Blind index: HMAC-SHA256(blind_index_key, kind | normalized value), for lookups on
  encrypted emails and phone numbers without decrypting.

Every method takes the caller's session. Key access therefore runs under the caller's
user scope, and a bug elsewhere can't decrypt another user's data with a session that
isn't allowed to see that user's key.
"""

import base64
import binascii
import hashlib
import hmac
import os
import re
import struct
from dataclasses import dataclass, field
from typing import Any, Protocol
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from sqlalchemy import text

from finance.core.config import AppConfig
from finance.core.errors import ConfigError, DecryptError

BLOB_VERSION = 1
KEY_LEN = 32
NONCE_LEN = 12
TAG_LEN = 16
_HEADER = struct.Struct(">BH")  # blob version, key version
_CACHE_KEY = "finance.crypto.dek_cache"
_CACHE_MAX = 64


@dataclass(frozen=True)
class KeyMaterial:
    """The two installation-wide secrets. Never printed: repr hides both."""

    master_kek: bytes = field(repr=False)
    blind_index_key: bytes = field(repr=False)

    def __post_init__(self) -> None:
        for name, key in (
            ("MASTER_KEK", self.master_kek),
            ("BLIND_INDEX_KEY", self.blind_index_key),
        ):
            if len(key) != KEY_LEN:
                raise ConfigError(f"{name} must be {KEY_LEN} bytes (base64 of 32 random bytes)")
        if hmac.compare_digest(self.master_kek, self.blind_index_key):
            raise ConfigError("MASTER_KEK and BLIND_INDEX_KEY must be different keys")

    @classmethod
    def from_base64(cls, master_kek: str, blind_index_key: str) -> "KeyMaterial":
        return cls(_b64_key("MASTER_KEK", master_kek), _b64_key("BLIND_INDEX_KEY", blind_index_key))

    @classmethod
    def from_config(cls, config: AppConfig) -> "KeyMaterial":
        if config.master_kek is None or config.blind_index_key is None:
            raise ConfigError("MASTER_KEK and BLIND_INDEX_KEY must be set")
        return cls.from_base64(
            config.master_kek.get_secret_value(), config.blind_index_key.get_secret_value()
        )


def _b64_key(name: str, value: str) -> bytes:
    try:
        return base64.b64decode(value.strip(), validate=True)
    except (binascii.Error, ValueError):
        raise ConfigError(f"{name} is not valid base64") from None


def field_aad(table: str, column: str, row_id: object, user_id: UUID) -> str:
    """The standard AAD for an encrypted column: binds the value to its row and owner."""
    return f"{table}:{column}:{row_id}:{user_id}"


class KeyStore(Protocol):
    """Where wrapped DEKs live. Production uses `DbKeyStore`; unit tests use memory."""

    async def current(self, session: Any, user_id: UUID) -> tuple[int, bytes] | None: ...
    async def get(self, session: Any, user_id: UUID, version: int) -> bytes | None: ...
    async def lock_versions(self, session: Any, user_id: UUID) -> list[int]: ...
    async def insert(self, session: Any, user_id: UUID, version: int, wrapped: bytes) -> None: ...
    async def retire_before(self, session: Any, user_id: UUID, version: int) -> None: ...


class DbKeyStore:
    """`crypto.user_key`, read and written through the caller's (RLS-scoped) session."""

    async def current(self, session: Any, user_id: UUID) -> tuple[int, bytes] | None:
        row = (
            await session.execute(
                text(
                    "SELECT key_version, wrapped_dek FROM crypto.user_key "
                    "WHERE user_id = :u AND retired_at IS NULL "
                    "ORDER BY key_version DESC LIMIT 1"
                ),
                {"u": user_id},
            )
        ).first()
        return None if row is None else (int(row[0]), bytes(row[1]))

    async def get(self, session: Any, user_id: UUID, version: int) -> bytes | None:
        value = (
            await session.execute(
                text(
                    "SELECT wrapped_dek FROM crypto.user_key "
                    "WHERE user_id = :u AND key_version = :v"
                ),
                {"u": user_id, "v": version},
            )
        ).scalar_one_or_none()
        return None if value is None else bytes(value)

    async def lock_versions(self, session: Any, user_id: UUID) -> list[int]:
        # The advisory lock also covers a user with no key rows yet (FOR UPDATE alone
        # locks nothing then), so two first encryptions can't both create version 1.
        await session.execute(
            text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
            {"k": f"crypto.user_key:{user_id}"},
        )
        rows = await session.execute(
            text("SELECT key_version FROM crypto.user_key WHERE user_id = :u FOR UPDATE"),
            {"u": user_id},
        )
        return [int(r[0]) for r in rows]

    async def insert(self, session: Any, user_id: UUID, version: int, wrapped: bytes) -> None:
        await session.execute(
            text(
                "INSERT INTO crypto.user_key (user_id, key_version, wrapped_dek) "
                "VALUES (:u, :v, :w)"
            ),
            {"u": user_id, "v": version, "w": wrapped},
        )

    async def retire_before(self, session: Any, user_id: UUID, version: int) -> None:
        await session.execute(
            text(
                "UPDATE crypto.user_key SET retired_at = now() "
                "WHERE user_id = :u AND key_version < :v AND retired_at IS NULL"
            ),
            {"u": user_id, "v": version},
        )


class CryptoService:
    """Envelope encryption for user data. One instance per process."""

    def __init__(self, keys: KeyMaterial, store: KeyStore | None = None) -> None:
        self._kek = AESGCM(keys.master_kek)
        self._blind_key = keys.blind_index_key
        self._store: KeyStore = store or DbKeyStore()

    # ---- fields -------------------------------------------------------------------------

    async def encrypt(self, session: Any, user_id: UUID, aad: str, plaintext: bytes) -> bytes:
        """Encrypt under the user's current key, creating the first key if needed."""
        version, dek = await self._current_dek(session, user_id)
        header = _HEADER.pack(BLOB_VERSION, version)
        nonce = os.urandom(NONCE_LEN)
        return header + nonce + AESGCM(dek).encrypt(nonce, plaintext, header + aad.encode())

    async def decrypt(self, session: Any, user_id: UUID, aad: str, blob: bytes) -> bytes:
        """Decrypt a blob; raises DecryptError for any problem, without saying which."""
        if len(blob) < _HEADER.size + NONCE_LEN + TAG_LEN:
            raise DecryptError
        header = blob[: _HEADER.size]
        blob_version, key_version = _HEADER.unpack(header)
        if blob_version != BLOB_VERSION:
            raise DecryptError
        dek = await self._dek(session, user_id, key_version)
        nonce = blob[_HEADER.size : _HEADER.size + NONCE_LEN]
        try:
            return AESGCM(dek).decrypt(
                nonce, blob[_HEADER.size + NONCE_LEN :], header + aad.encode()
            )
        except InvalidTag:
            raise DecryptError from None

    # ---- keys ---------------------------------------------------------------------------

    async def ensure_user_key(self, session: Any, user_id: UUID) -> int:
        """Create the user's first key if there is none; return the current version."""
        version, _ = await self._current_dek(session, user_id)
        return version

    async def rotate_user_key(self, session: Any, user_id: UUID) -> int:
        """Start a new key version. Older versions are retired but still decrypt;
        a batch job re-encrypts old rows lazily (LLD 3.4)."""
        existing = await self._store.lock_versions(session, user_id)
        version = max(existing, default=0) + 1
        await self._store.insert(
            session, user_id, version, self._wrap(user_id, version, _new_key())
        )
        await self._store.retire_before(session, user_id, version)
        return version

    # ---- blind index --------------------------------------------------------------------

    def blind_index(self, kind: str, value: str) -> bytes:
        """Keyed hash of a normalized value, for equality lookups on encrypted columns."""
        normalized = normalize_for_index(kind, value)
        return hmac.new(
            self._blind_key, f"{kind}\x00{normalized}".encode(), hashlib.sha256
        ).digest()

    # ---- internals ----------------------------------------------------------------------

    def _wrap(self, user_id: UUID, version: int, dek: bytes) -> bytes:
        nonce = os.urandom(NONCE_LEN)
        return nonce + self._kek.encrypt(nonce, dek, _dek_aad(user_id, version))

    def _unwrap(self, user_id: UUID, version: int, wrapped: bytes) -> bytes:
        try:
            return self._kek.decrypt(
                wrapped[:NONCE_LEN], wrapped[NONCE_LEN:], _dek_aad(user_id, version)
            )
        except (InvalidTag, ValueError):
            raise DecryptError from None

    async def _current_dek(self, session: Any, user_id: UUID) -> tuple[int, bytes]:
        found = await self._store.current(session, user_id)
        if found is None:
            # First key for this user. Re-check under the lock: a concurrent transaction
            # may have created it while we waited.
            if not await self._store.lock_versions(session, user_id):
                await self._store.insert(session, user_id, 1, self._wrap(user_id, 1, _new_key()))
            found = await self._store.current(session, user_id)
            if found is None:  # every version retired: should never happen
                raise DecryptError
        version, wrapped = found
        dek = self._unwrap(user_id, version, wrapped)
        _cache(session)[(user_id, version)] = dek
        return version, dek

    async def _dek(self, session: Any, user_id: UUID, version: int) -> bytes:
        cache = _cache(session)
        dek = cache.get((user_id, version))
        if dek is None:
            wrapped = await self._store.get(session, user_id, version)
            if wrapped is None:  # no such key, or RLS hides it from this session
                raise DecryptError
            dek = self._unwrap(user_id, version, wrapped)
            cache[(user_id, version)] = dek
        return dek


def _new_key() -> bytes:
    return os.urandom(KEY_LEN)


def _dek_aad(user_id: UUID, version: int) -> bytes:
    """Binds a wrapped DEK to its user and version, so it can't be moved to another row."""
    return b"dek:" + user_id.bytes + version.to_bytes(2, "big")


def _cache(session: Any) -> dict[tuple[UUID, int], bytes]:
    """Unwrapped DEKs, cached per session only.

    A process-wide cache would hand out keys without the row-level security check that
    loading them through the session performs, so the cache lives and dies with the
    session (one request or one job step) and is bounded.
    """
    cache: dict[tuple[UUID, int], bytes] = session.info.setdefault(_CACHE_KEY, {})
    if len(cache) >= _CACHE_MAX:
        cache.clear()
    return cache


_NON_DIGITS = re.compile(r"\D")


def normalize_for_index(kind: str, value: str) -> str:
    """Canonical form used for blind indexes. Unknown kinds are rejected."""
    if kind == "email":
        normalized = value.strip().lower()
        if "@" not in normalized:
            raise ValueError("not an email address")
        return normalized
    if kind == "phone":
        # E.164 digits without the '+': "+1 (415) 555-0100" and "14155550100" match.
        # Callers must include the country code; WhatsApp webhooks always do.
        digits = _NON_DIGITS.sub("", value)
        if not 8 <= len(digits) <= 15:
            raise ValueError("phone number must have 8 to 15 digits, including country code")
        return digits
    raise ValueError(f"unknown blind index kind: {kind!r}")
