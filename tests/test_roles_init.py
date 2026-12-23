import argparse
import re

import manage


def test_table_permissions_are_guarded_by_relation_existence():
    sql = (manage.PROJECT_ROOT / "app" / "db" / "roles_init.sql").read_text(encoding="utf-8")
    guarded_table = None
    table_permissions = []

    for line in sql.splitlines():
        guard = re.search(r"IF to_regclass\('public\.([a-z_]+)'\) IS NOT NULL THEN", line)
        if guard:
            guarded_table = guard.group(1)
            continue
        if line.strip() == "END IF;":
            guarded_table = None
            continue

        statement = re.search(r"EXECUTE '((?:GRANT|REVOKE) .*?)';", line)
        if not statement:
            continue
        for table in re.findall(r"\bON TABLE public\.([a-z_]+)", statement.group(1)):
            table_permissions.append((table, guarded_table))

    assert table_permissions
    assert all(table == guard for table, guard in table_permissions)
    assert ("audit_log", "audit_log") in table_permissions
    assert ("deletion_ledger", "deletion_ledger") in table_permissions
    assert ("applications", "applications") in table_permissions
    assert (
        "EXECUTE 'REVOKE UPDATE, DELETE, TRUNCATE ON TABLE public.audit_log "
        "FROM app_role, worker_role, auditor_role';"
    ) in sql
    assert (
        "EXECUTE 'REVOKE UPDATE, DELETE, TRUNCATE ON TABLE public.deletion_ledger "
        "FROM app_role, worker_role';"
    ) in sql


def test_init_reapplies_roles_after_successful_alembic_upgrade(monkeypatch):
    calls = []
    monkeypatch.setattr(
        manage.subprocess,
        "call",
        lambda command, cwd: calls.append("upgrade") or 0,
    )
    monkeypatch.setattr(manage, "_apply_database_roles", lambda: calls.append("roles"))
    monkeypatch.setattr(
        manage,
        "_cmd_migrate_check",
        lambda _args: calls.append("check") or 0,
    )

    assert manage._cmd_init(argparse.Namespace()) == 0
    assert calls == ["upgrade", "roles", "check"]


def test_init_does_not_apply_roles_if_migration_fails(monkeypatch):
    calls = []
    monkeypatch.setattr(
        manage.subprocess,
        "call",
        lambda command, cwd: calls.append("upgrade") or 1,
    )
    monkeypatch.setattr(manage, "_apply_database_roles", lambda: calls.append("roles"))

    assert manage._cmd_init(argparse.Namespace()) == 1
    assert calls == ["upgrade"]
