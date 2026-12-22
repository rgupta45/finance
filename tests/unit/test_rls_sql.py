"""The standard RLS policy builder (LLD 4.8)."""

import pytest

from finance.core.config import sqlalchemy_url
from finance.store.rls import private_table_sql


def test_policy_is_forced_and_scoped_to_the_user() -> None:
    sql = private_table_sql("portfolio.position")
    joined = "\n".join(sql)
    assert "ENABLE ROW LEVEL SECURITY" in joined
    assert "FORCE ROW LEVEL SECURITY" in joined
    assert "NULLIF(current_setting('app.user_id', true), '')::uuid" in joined
    assert "shared_read" not in joined
    assert sql[-1] == "GRANT SELECT, INSERT, UPDATE, DELETE ON portfolio.position TO app_rw"


def test_add_only_tables_get_no_update_or_delete() -> None:
    sql = private_table_sql("portfolio.ledger_entry", add_only=True)
    assert sql[-1] == "GRANT SELECT, INSERT ON portfolio.ledger_entry TO app_rw"


def test_shared_read_names_the_scope() -> None:
    joined = "\n".join(private_table_sql("alerts.alert", share_scope="alerts_read"))
    assert "FOR SELECT" in joined
    assert "g.scope = 'alerts_read'" in joined
    assert "'shared_view'" in joined


@pytest.mark.parametrize("bad", ["position", "x.y; DROP TABLE z", 'a."b"', "A.B"])
def test_rejects_unsafe_table_names(bad: str) -> None:
    with pytest.raises(ValueError):
        private_table_sql(bad)


def test_rejects_unknown_share_scope() -> None:
    with pytest.raises(ValueError):
        private_table_sql("a.b", share_scope="everything")  # type: ignore[arg-type]


def test_sqlalchemy_url_selects_psycopg() -> None:
    assert sqlalchemy_url("postgresql://u@h/db") == "postgresql+psycopg://u@h/db"
    assert sqlalchemy_url("postgres://u@h/db") == "postgresql+psycopg://u@h/db"
    with pytest.raises(ValueError):
        sqlalchemy_url("mysql://u@h/db")
