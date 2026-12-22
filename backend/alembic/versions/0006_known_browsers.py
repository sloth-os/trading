"""known browsers, growing locks and the count of failed sign-ins

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-22 23:50:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0006"
down_revision: str | Sequence[str] | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

#: Primary keys and what refers to them.
_ID = sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def upgrade() -> None:
    op.create_table(
        "known_browsers",
        sa.Column("id", _ID, nullable=False),
        sa.Column("user_id", _ID, nullable=False),
        sa.Column("token_hash", sa.String(length=64), nullable=False),
        sa.Column("failed_logins", sa.Integer(), nullable=False),
        sa.Column("lock_rounds", sa.Integer(), nullable=False),
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_known_browsers_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_known_browsers")),
        sa.UniqueConstraint("token_hash", "user_id", name=op.f("uq_known_browsers_token_hash")),
        sqlite_autoincrement=True,
    )
    op.create_index(op.f("ix_known_browsers_user_id"), "known_browsers", ["user_id"])
    op.add_column("auth_sessions", sa.Column("browser_id", _ID, nullable=True))
    op.add_column("users", sa.Column("lock_rounds", sa.Integer(), server_default="0", nullable=False))
    op.add_column("users", sa.Column("failed_since_login", sa.Integer(), server_default="0", nullable=False))


def downgrade() -> None:
    op.drop_column("users", "failed_since_login")
    op.drop_column("users", "lock_rounds")
    op.drop_column("auth_sessions", "browser_id")
    op.drop_table("known_browsers")
