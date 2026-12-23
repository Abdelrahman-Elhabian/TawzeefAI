"""Align question-bank constraints with the API lifecycle and pilot data."""

from alembic import op
import sqlalchemy as sa


revision = "0002_question_bank_api_contract"
down_revision = "0001_initial_v1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE question_bank DROP CONSTRAINT IF EXISTS ck_question_bank_kind")
    op.execute("ALTER TABLE question_bank DROP CONSTRAINT IF EXISTS ck_question_bank_lifecycle")
    op.execute(
        """
        UPDATE question_bank
        SET lifecycle = CASE lifecycle
            WHEN 'reviewed' THEN 'review'
            WHEN 'approved' THEN 'published'
            ELSE lifecycle
        END
        """
    )
    op.alter_column(
        "question_bank",
        "difficulty",
        existing_type=sa.Integer(),
        type_=sa.String(length=32),
        postgresql_using=(
            "CASE difficulty::text "
            "WHEN '1' THEN 'easy' WHEN '2' THEN 'medium' WHEN '3' THEN 'hard' "
            "ELSE difficulty::text END"
        ),
    )
    op.create_check_constraint(
        "ck_question_bank_kind",
        "question_bank",
        "kind IN ('primary', 'followup', 'alternative', 'practical_check')",
    )
    op.create_check_constraint(
        "ck_question_bank_lifecycle",
        "question_bank",
        "lifecycle IN ('draft', 'review', 'published', 'retired')",
    )


def downgrade() -> None:
    bind = op.get_bind()
    incompatible = bind.execute(
        sa.text(
            """
            SELECT EXISTS (
                SELECT 1 FROM question_bank
                WHERE kind NOT IN ('primary', 'followup')
                   OR difficulty NOT IN ('easy', 'medium', 'hard')
            )
            """
        )
    ).scalar_one()
    if incompatible:
        raise RuntimeError(
            "Cannot downgrade question-bank alternatives or nonstandard difficulties."
        )

    op.execute("ALTER TABLE question_bank DROP CONSTRAINT IF EXISTS ck_question_bank_kind")
    op.execute("ALTER TABLE question_bank DROP CONSTRAINT IF EXISTS ck_question_bank_lifecycle")
    op.execute(
        """
        UPDATE question_bank
        SET lifecycle = CASE lifecycle
            WHEN 'review' THEN 'reviewed'
            WHEN 'published' THEN 'approved'
            ELSE lifecycle
        END
        """
    )
    op.alter_column(
        "question_bank",
        "difficulty",
        existing_type=sa.String(length=32),
        type_=sa.Integer(),
        postgresql_using=(
            "CASE difficulty "
            "WHEN 'easy' THEN 1 WHEN 'medium' THEN 2 WHEN 'hard' THEN 3 "
            "ELSE difficulty::integer END"
        ),
    )
    op.create_check_constraint(
        "ck_question_bank_kind",
        "question_bank",
        "kind IN ('primary', 'followup')",
    )
    op.create_check_constraint(
        "ck_question_bank_lifecycle",
        "question_bank",
        "lifecycle IN ('draft', 'reviewed', 'approved', 'retired')",
    )
