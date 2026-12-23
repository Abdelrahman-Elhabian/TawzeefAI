"""Initial TawzeefAI v1.0 schema: PostgreSQL 16 + pgvector + append-only triggers + safety guards.

Revision ID: 0001_initial_v1
Revises: None
Create Date: 2026-12-23
"""

from collections.abc import Sequence

from alembic import op
from sqlalchemy import text

import app.db.models  # noqa: F401
from app.db.session import Base

revision: str = "0001_initial_v1"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_IMMUTABLE_TRIGGER_FN = """
CREATE OR REPLACE FUNCTION prevent_audit_mutation()
RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION '% is append-only: % is prohibited', TG_TABLE_NAME, TG_OP;
END;
$$ LANGUAGE plpgsql;
"""

_SYSTEM_NO_REJECT_FN = """
CREATE OR REPLACE FUNCTION prevent_system_terminal_decision()
RETURNS trigger AS $$
BEGIN
    IF NEW.entity_type = 'application'
       AND NEW.actor_role = 'system'
       AND NEW.new_status IN ('rejected', 'offer', 'hired') THEN
        RAISE EXCEPTION 'system actor cannot transition application to %', NEW.new_status;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
"""


def upgrade() -> None:
    bind = op.get_bind()
    bind.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
    Base.metadata.create_all(bind=bind)

    # Append-only triggers on audit_log (blocks UPDATE, DELETE, TRUNCATE)
    bind.execute(text(_IMMUTABLE_TRIGGER_FN))
    bind.execute(text("DROP TRIGGER IF EXISTS trg_audit_log_no_update_delete ON audit_log"))
    bind.execute(
        text(
            "CREATE TRIGGER trg_audit_log_no_update_delete "
            "BEFORE UPDATE OR DELETE ON audit_log "
            "FOR EACH ROW EXECUTE FUNCTION prevent_audit_mutation()"
        )
    )
    bind.execute(text("DROP TRIGGER IF EXISTS trg_audit_log_no_truncate ON audit_log"))
    bind.execute(
        text(
            "CREATE TRIGGER trg_audit_log_no_truncate "
            "BEFORE TRUNCATE ON audit_log "
            "FOR EACH STATEMENT EXECUTE FUNCTION prevent_audit_mutation()"
        )
    )

    # Append-only triggers on deletion_ledger
    bind.execute(text("DROP TRIGGER IF EXISTS trg_deletion_ledger_no_update_delete ON deletion_ledger"))
    bind.execute(
        text(
            "CREATE TRIGGER trg_deletion_ledger_no_update_delete "
            "BEFORE UPDATE OR DELETE ON deletion_ledger "
            "FOR EACH ROW EXECUTE FUNCTION prevent_audit_mutation()"
        )
    )
    bind.execute(text("DROP TRIGGER IF EXISTS trg_deletion_ledger_no_truncate ON deletion_ledger"))
    bind.execute(
        text(
            "CREATE TRIGGER trg_deletion_ledger_no_truncate "
            "BEFORE TRUNCATE ON deletion_ledger "
            "FOR EACH STATEMENT EXECUTE FUNCTION prevent_audit_mutation()"
        )
    )

    # Database-level never-auto-reject guard on status_history
    bind.execute(text(_SYSTEM_NO_REJECT_FN))
    bind.execute(text("DROP TRIGGER IF EXISTS trg_no_system_terminal_decision ON status_history"))
    bind.execute(
        text(
            "CREATE TRIGGER trg_no_system_terminal_decision "
            "BEFORE INSERT ON status_history "
            "FOR EACH ROW EXECUTE FUNCTION prevent_system_terminal_decision()"
        )
    )

    # Ensure PostgreSQL 'simple' TSVECTOR index stays auto-updated on knowledge_chunks
    bind.execute(
        text(
            """
            CREATE OR REPLACE FUNCTION knowledge_chunks_tsv_update()
            RETURNS trigger AS $$
            BEGIN
                NEW.content_tsv := to_tsvector('simple', coalesce(NEW.section, '') || ' ' || coalesce(NEW.content, ''));
                RETURN NEW;
            END;
            $$ LANGUAGE plpgsql;
            """
        )
    )
    bind.execute(text("DROP TRIGGER IF EXISTS trg_knowledge_chunks_tsv ON knowledge_chunks"))
    bind.execute(
        text(
            "CREATE TRIGGER trg_knowledge_chunks_tsv "
            "BEFORE INSERT OR UPDATE OF section, content ON knowledge_chunks "
            "FOR EACH ROW EXECUTE FUNCTION knowledge_chunks_tsv_update()"
        )
    )


def downgrade() -> None:
    bind = op.get_bind()
    bind.execute(text("DROP TRIGGER IF EXISTS trg_knowledge_chunks_tsv ON knowledge_chunks"))
    bind.execute(text("DROP TRIGGER IF EXISTS trg_no_system_terminal_decision ON status_history"))
    bind.execute(text("DROP TRIGGER IF EXISTS trg_deletion_ledger_no_truncate ON deletion_ledger"))
    bind.execute(text("DROP TRIGGER IF EXISTS trg_deletion_ledger_no_update_delete ON deletion_ledger"))
    bind.execute(text("DROP TRIGGER IF EXISTS trg_audit_log_no_truncate ON audit_log"))
    bind.execute(text("DROP TRIGGER IF EXISTS trg_audit_log_no_update_delete ON audit_log"))
    Base.metadata.drop_all(bind=bind)
    bind.execute(text("DROP FUNCTION IF EXISTS knowledge_chunks_tsv_update()"))
    bind.execute(text("DROP FUNCTION IF EXISTS prevent_system_terminal_decision()"))
    bind.execute(text("DROP FUNCTION IF EXISTS prevent_audit_mutation()"))
