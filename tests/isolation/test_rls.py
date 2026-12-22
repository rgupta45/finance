"""Isolation tests (LLD tests 25, 26, 28, 29). Required in CI on every change."""

import os
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, ProgrammingError
from sqlalchemy.ext.asyncio import AsyncEngine

from finance.core.db import UserScope, make_engine, scoped_session, shared_session
from finance.core.settings import SettingDef, SettingsRegistry, get_setting, set_setting
from finance.store.rls import private_table_sql
from tests.isolation.conftest import create_user

pytestmark = pytest.mark.integration

# Schemas whose data is shared by everyone (LLD 4.1-4.4) or belongs to Postgres itself.
SHARED_SCHEMAS = {
    "pg_catalog",
    "information_schema",
    "pg_toast",
    "public",
    "ag_catalog",
    "ref",
    "market",
    "events",
    "signals",
    "procrastinate",
}
# Tables outside shared schemas that need no RLS, and why. app_rw must have no access.
EXEMPT = {"ops.alembic_version": "migration bookkeeping"}
# Tables whose rows are partly shared by design, and the filter selecting the private rows:
# installation/company settings, and installation-wide costs (user_id NULL) in the budget.
PARTLY_SHARED = {
    "ops.setting": "scope = 'user'",
    "ops.setting_change": "scope = 'user'",
    "ops.budget_cap": "user_id IS NOT NULL",
    "ops.budget_ledger": "user_id IS NOT NULL",
}


async def _private_tables(admin_db: AsyncEngine) -> list[tuple[str, bool, bool]]:
    async with admin_db.connect() as c:
        rows = await c.execute(
            text(
                "SELECT n.nspname || '.' || c.relname, c.relrowsecurity, c.relforcerowsecurity "
                "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE c.relkind IN ('r', 'p') AND NOT (n.nspname = ANY(:shared)) "
                "AND n.nspname NOT LIKE 'pg_temp%' AND n.nspname NOT LIKE 'isolation_%'"
            ),
            {"shared": list(SHARED_SCHEMAS)},
        )
        return [(r[0], r[1], r[2]) for r in rows]


async def test_every_private_table_has_rls_enabled_and_forced(admin_db: AsyncEngine) -> None:
    tables = await _private_tables(admin_db)
    assert {"auth.app_user", "ops.setting"} <= {t for t, _, _ in tables}, "migrations not applied?"
    missing = [t for t, on, forced in tables if t not in EXEMPT and not (on and forced)]
    assert not missing, f"RLS not enabled and forced on: {missing}"


async def test_exempt_tables_are_not_reachable_by_the_app(admin_db: AsyncEngine) -> None:
    async with admin_db.connect() as c:
        for table in EXEMPT:
            granted = await c.execute(
                text("SELECT has_table_privilege('app_rw', :t, 'SELECT,INSERT,UPDATE,DELETE')"),
                {"t": table},
            )
            assert granted.scalar() is False, table


async def test_app_role_cannot_bypass_rls(admin_db: AsyncEngine) -> None:
    async with admin_db.connect() as c:
        row = (
            await c.execute(
                text("SELECT rolsuper, rolbypassrls FROM pg_roles WHERE rolname = 'app_rw'")
            )
        ).one()
        assert tuple(row) == (False, False)
        owned = await c.execute(text("SELECT count(*) FROM pg_tables WHERE tableowner = 'app_rw'"))
        assert owned.scalar() == 0


async def test_user_a_cannot_read_user_b_rows_sql(rw: AsyncEngine, admin_db: AsyncEngine) -> None:
    """For every private table: a user who owns nothing sees none of the existing rows."""
    a, b = await create_user(rw), await create_user(rw)
    async with scoped_session(UserScope(b), rw) as s:
        await s.execute(
            text(
                "INSERT INTO auth.audit_log (actor_id, subject_user_id, action) "
                "VALUES (:b, :b, 'test')"
            ),
            {"b": b},
        )
    async with scoped_session(UserScope(a), rw) as s:
        for table, _, _ in await _private_tables(admin_db):
            if table in EXEMPT:
                continue
            where = f" WHERE {PARTLY_SHARED[table]}" if table in PARTLY_SHARED else ""
            visible = await s.execute(text(f"SELECT * FROM {table}{where}"))
            foreign = [r for r in visible.mappings() if a not in r.values()]
            assert not foreign, f"{table}: user A sees rows that aren't theirs"


async def test_unscoped_session_sees_no_private_rows(rw: AsyncEngine) -> None:
    await create_user(rw)
    async with shared_session(rw) as s:
        assert (await s.execute(text("SELECT count(*) FROM auth.app_user"))).scalar() == 0
        user_settings = await s.execute(
            text("SELECT count(*) FROM ops.setting WHERE scope = 'user'")
        )
        assert user_settings.scalar() == 0


async def test_scope_does_not_leak_to_the_next_transaction_on_a_pooled_connection() -> None:
    dsn = os.environ.get("DATABASE_URL")
    if not dsn:
        pytest.skip("DATABASE_URL not set")
    engine = make_engine(dsn, pool_size=1)
    try:
        uid = await create_user(engine)
        async with scoped_session(UserScope(uid), engine) as s:
            assert (await s.execute(text("SELECT count(*) FROM auth.app_user"))).scalar() == 1
        async with shared_session(engine) as s:  # same pooled connection, no scope
            assert (await s.execute(text("SELECT count(*) FROM auth.app_user"))).scalar() == 0
    finally:
        await engine.dispose()


async def test_admin_cannot_read_member_financial_data(rw: AsyncEngine) -> None:
    """D-080: the admin role gives no extra access to another user's rows."""
    admin, member = await create_user(rw, "admin"), await create_user(rw)
    reg = SettingsRegistry()
    reg.register(SettingDef("risk.single_stock_cap", float, 0.15, frozenset({"user"}), ""))
    async with scoped_session(UserScope(member), rw) as s:
        await set_setting(
            s,
            "risk.single_stock_cap",
            0.05,
            scope="user",
            scope_id=member,
            actor_id=member,
            registry=reg,
        )
    async with scoped_session(UserScope(admin), rw) as s:
        users = await s.execute(text("SELECT user_id FROM auth.app_user"))
        assert [r[0] for r in users] == [admin]
        theirs = await s.execute(
            text("SELECT count(*) FROM ops.setting WHERE scope_id = :m"), {"m": member}
        )
        assert theirs.scalar() == 0
        # And the admin can't write into the member's settings either.
        with pytest.raises(DBAPIError, match="row-level security"):
            await set_setting(
                s,
                "risk.single_stock_cap",
                0.9,
                scope="user",
                scope_id=member,
                actor_id=admin,
                registry=reg,
            )


async def test_member_cannot_promote_themselves(rw: AsyncEngine) -> None:
    member = await create_user(rw)
    with pytest.raises(ProgrammingError, match="permission denied"):
        async with scoped_session(UserScope(member), rw) as s:
            await s.execute(
                text("UPDATE auth.app_user SET role = 'admin' WHERE user_id = :m"), {"m": member}
            )


async def test_audit_log_is_add_only(rw: AsyncEngine) -> None:
    uid = await create_user(rw)
    for stmt in ("UPDATE auth.audit_log SET action = 'x'", "DELETE FROM auth.audit_log"):
        with pytest.raises(ProgrammingError, match="permission denied"):
            async with scoped_session(UserScope(uid), rw) as s:
                await s.execute(text(stmt))


async def test_user_settings_resolve_per_user(rw: AsyncEngine) -> None:
    a, b = await create_user(rw), await create_user(rw)
    reg = SettingsRegistry()
    key = f"test.cap_{uuid4().hex[:8]}"  # unique, so installation rows from other runs don't clash
    reg.register(SettingDef(key, float, 0.15, frozenset({"installation", "user"}), ""))
    async with scoped_session(UserScope(a), rw) as s:
        await set_setting(s, key, 0.10, scope="user", scope_id=a, actor_id=a, registry=reg)
        await set_setting(s, key, 0.12, scope="user", scope_id=a, actor_id=a, registry=reg)
    async with scoped_session(UserScope(a), rw) as s:
        assert await get_setting(s, key, user_id=a, registry=reg) == 0.12
        history = await s.execute(
            text("SELECT old_value, new_value FROM ops.setting_change WHERE key = :k ORDER BY id"),
            {"k": key},
        )
        assert [tuple(r) for r in history] == [(None, 0.10), (0.10, 0.12)]
    async with scoped_session(UserScope(b), rw) as s:
        assert await get_setting(s, key, user_id=b, registry=reg) == 0.15
        # Asking for A's value from B's session finds nothing: RLS hides it.
        assert await get_setting(s, key, user_id=a, registry=reg) == 0.15


async def test_shared_view_is_read_only_and_scope_limited(
    rw: AsyncEngine, migrator: AsyncEngine
) -> None:
    """D-080: sharing is SELECT only, only in shared_view mode, only for the granted scope."""
    schema = f"isolation_{uuid4().hex[:8]}"
    table = f"{schema}.holding"
    async with migrator.begin() as c:
        await c.execute(text(f"CREATE SCHEMA {schema}"))
        await c.execute(text(f"GRANT USAGE ON SCHEMA {schema} TO app_rw"))
        await c.execute(
            text(f"CREATE TABLE {table} (id serial PRIMARY KEY, user_id uuid NOT NULL, qty int)")
        )
        for stmt in private_table_sql(table, share_scope="portfolio_read"):
            await c.execute(text(stmt))
        await c.execute(text(f"GRANT USAGE ON SEQUENCE {schema}.holding_id_seq TO app_rw"))
    try:
        owner, viewer = await create_user(rw), await create_user(rw)

        async def visible(mode: str) -> int:
            async with scoped_session(UserScope(viewer, mode), rw) as s:  # type: ignore[arg-type]
                return int((await s.execute(text(f"SELECT count(*) FROM {table}"))).scalar_one())

        async def grant(scope: str) -> None:
            async with scoped_session(UserScope(owner), rw) as s:
                await s.execute(
                    text(
                        "INSERT INTO auth.share_grant (owner_id, viewer_id, scope) "
                        "VALUES (:o, :v, :s)"
                    ),
                    {"o": owner, "v": viewer, "s": scope},
                )

        async with scoped_session(UserScope(owner), rw) as s:
            await s.execute(
                text(f"INSERT INTO {table} (user_id, qty) VALUES (:o, 10)"), {"o": owner}
            )

        assert await visible("shared_view") == 0  # no grant yet
        await grant("alerts_read")
        assert await visible("shared_view") == 0  # wrong scope
        await grant("portfolio_read")
        assert await visible("shared_view") == 1  # granted scope, shared_view mode
        assert await visible("self") == 0  # sharing only applies in shared_view mode

        # Read-only: no writes to the owner's rows, even with the grant.
        with pytest.raises(DBAPIError, match="read-only transaction"):
            async with scoped_session(UserScope(viewer, "shared_view"), rw) as s:
                await s.execute(text(f"UPDATE {table} SET qty = 0"))
        async with scoped_session(UserScope(viewer), rw) as s:  # not read-only, but RLS
            updated = await s.execute(text(f"UPDATE {table} SET qty = 0 RETURNING id"))
            assert updated.all() == []

        # The viewer can't revoke or widen the owner's grants; the owner can revoke.
        async with scoped_session(UserScope(viewer), rw) as s:
            res = await s.execute(
                text("UPDATE auth.share_grant SET revoked_at = now() RETURNING scope")
            )
            assert res.all() == []
        async with scoped_session(UserScope(owner), rw) as s:
            await s.execute(
                text("UPDATE auth.share_grant SET revoked_at = now() WHERE viewer_id = :v"),
                {"v": viewer},
            )
        assert await visible("shared_view") == 0  # revoked
    finally:
        async with migrator.begin() as c:
            await c.execute(text(f"DROP SCHEMA {schema} CASCADE"))


async def test_nobody_can_write_history_that_blames_another_user(rw: AsyncEngine) -> None:
    a, b = await create_user(rw), await create_user(rw)
    forged = [
        (
            "INSERT INTO auth.audit_log (actor_id, subject_user_id, action) "
            "VALUES (:b, :a, 'disabled_user')"
        ),
        (
            "INSERT INTO ops.setting_change (actor_id, scope, key, new_value) "
            "VALUES (:b, 'installation', 'risk.single_stock_cap', '0.9')"
        ),
        # A NULL ("system") actor is only allowed in system mode.
        ("INSERT INTO auth.audit_log (actor_id, subject_user_id, action) VALUES (NULL, :a, 'x')"),
    ]
    for stmt in forged:
        with pytest.raises(DBAPIError, match="row-level security"):
            async with scoped_session(UserScope(a), rw) as s:
                await s.execute(text(stmt), {"a": a, "b": b})


async def test_system_worker_records_actor_null_for_that_user_only(rw: AsyncEngine) -> None:
    a, b = await create_user(rw), await create_user(rw)
    async with scoped_session(UserScope(a, "system"), rw) as s:
        await s.execute(
            text(
                "INSERT INTO auth.audit_log (actor_id, subject_user_id, action) "
                "VALUES (NULL, :a, 'alert_sent')"
            ),
            {"a": a},
        )
    with pytest.raises(DBAPIError, match="row-level security"):
        async with scoped_session(UserScope(a, "system"), rw) as s:
            await s.execute(
                text(
                    "INSERT INTO auth.audit_log (actor_id, subject_user_id, action) "
                    "VALUES (NULL, :b, 'x')"
                ),
                {"b": b},
            )
