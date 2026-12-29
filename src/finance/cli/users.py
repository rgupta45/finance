"""Create users (D-079): the display name and email are encrypted under the user's own key,
and the email gets a blind index for lookups without decrypting (LLD 3.4)."""

import json
from typing import Literal
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

from finance.core.config import get_config
from finance.core.crypto import CryptoService, KeyMaterial, field_aad
from finance.core.db import UserScope, scoped_session

Role = Literal["admin", "member"]
TABLE = "auth.app_user"


class UserExistsError(ValueError):
    pass


async def add_user(
    name: str,
    email: str | None,
    role: Role,
    *,
    engine: AsyncEngine | None = None,
    crypto: CryptoService | None = None,
) -> UUID:
    """Create a user and their first data key; return the new user id."""
    name = name.strip()
    if not name:
        raise ValueError("a display name is required")
    crypto = crypto or CryptoService(KeyMaterial.from_config(get_config()))
    uid = uuid4()
    bidx = crypto.blind_index("email", email) if email else None  # validates the address
    try:
        async with scoped_session(UserScope(uid, "system"), engine) as s:
            # The row must exist before its key (crypto.user_key references it), so it
            # starts with a placeholder name that is replaced in the same transaction.
            await s.execute(
                text(
                    "INSERT INTO auth.app_user (user_id, role, enc_display_name) "
                    "VALUES (:u, :r, '\\x00'::bytea)"
                ),
                {"u": uid, "r": role},
            )
            enc_name = await crypto.encrypt(
                s, uid, field_aad(TABLE, "enc_display_name", uid, uid), name.encode()
            )
            enc_email = (
                await crypto.encrypt(
                    s, uid, field_aad(TABLE, "enc_email", uid, uid), email.strip().encode()
                )
                if email
                else None
            )
            await s.execute(
                text(
                    "UPDATE auth.app_user SET enc_display_name = :n, enc_email = :e, "
                    "email_bidx = :b WHERE user_id = :u"
                ),
                {"n": enc_name, "e": enc_email, "b": bidx, "u": uid},
            )
            await s.execute(
                text(
                    "INSERT INTO auth.audit_log (actor_id, subject_user_id, action, detail) "
                    "VALUES (NULL, :u, 'user.created', CAST(:d AS jsonb))"
                ),
                {"u": uid, "d": json.dumps({"role": role, "via": "cli"})},
            )
    except IntegrityError as exc:
        if "email_bidx" in str(exc.orig):
            raise UserExistsError("a user with this email already exists") from None
        raise
    return uid
