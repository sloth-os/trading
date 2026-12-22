"""agent trials: repetitions of an agent in hidden worlds, and the training date of a provider's model

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-22 23:30:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0005"
down_revision: str | Sequence[str] | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_JSON = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")
#: Primary keys and what refers to them.
_ID = sa.BigInteger().with_variant(sa.Integer(), "sqlite")


def upgrade() -> None:
    op.create_table(
        "agent_trials",
        sa.Column("id", _ID, nullable=False),
        sa.Column("user_id", _ID, nullable=False),
        sa.Column("agent_id", _ID, nullable=True),
        sa.Column("job_id", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("error", sa.Text(), nullable=False),
        sa.Column("current_repetition", sa.Integer(), nullable=False),
        sa.Column("current_session", sa.Integer(), nullable=False),
        sa.Column("agent_name", sa.String(length=100), nullable=False),
        sa.Column("instructions", sa.Text(), nullable=False),
        sa.Column("provider_id", _ID, nullable=True),
        sa.Column("provider_name", sa.String(length=64), nullable=False),
        sa.Column("protocol", sa.String(length=16), nullable=False),
        sa.Column("model", sa.String(length=128), nullable=False),
        sa.Column("training_until", sa.String(length=7), nullable=True),
        sa.Column("config", _JSON, nullable=False),
        sa.Column("account_kind", sa.String(length=16), nullable=False),
        sa.Column("account_settings", _JSON, nullable=False),
        sa.Column("starting_cash", sa.String(length=40), nullable=False),
        sa.Column("market", sa.String(length=16), nullable=False),
        sa.Column("calendar", sa.String(length=16), nullable=False),
        sa.Column("start_ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("end_ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("sessions", sa.Integer(), nullable=False),
        sa.Column("decide_every", sa.Integer(), nullable=False),
        sa.Column("market_seed", sa.String(length=64), nullable=True),
        sa.Column("comparison_key", sa.String(length=64), nullable=False),
        sa.Column("repetitions", sa.Integer(), nullable=False),
        sa.Column("strategy", _JSON, nullable=True),
        sa.Column("alternatives", _JSON, nullable=True),
        sa.Column("usage", _JSON, nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_agent_trials_user_id_users"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["agent_id"], ["agents.id"], name=op.f("fk_agent_trials_agent_id_agents"), ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["provider_id"],
            ["llm_providers.id"],
            name=op.f("fk_agent_trials_provider_id_llm_providers"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_agent_trials")),
        sqlite_autoincrement=True,
    )
    op.create_index("ix_agent_trials_user_id_id", "agent_trials", ["user_id", "id"])
    op.create_index(op.f("ix_agent_trials_agent_id"), "agent_trials", ["agent_id"])
    op.create_index(op.f("ix_agent_trials_comparison_key"), "agent_trials", ["comparison_key"])
    op.create_table(
        "agent_trial_repetitions",
        sa.Column("id", _ID, nullable=False),
        sa.Column("trial_id", _ID, nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("figures", _JSON, nullable=False),
        sa.Column("curve", _JSON, nullable=False),
        sa.Column("orders", _JSON, nullable=False),
        sa.Column("runs", _JSON, nullable=False),
        sa.Column("usage", _JSON, nullable=False),
        sa.Column("note", sa.Text(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["trial_id"],
            ["agent_trials.id"],
            name=op.f("fk_agent_trial_repetitions_trial_id_agent_trials"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_agent_trial_repetitions")),
        sa.UniqueConstraint("trial_id", "number", name=op.f("uq_agent_trial_repetitions_trial_id")),
        sqlite_autoincrement=True,
    )
    op.add_column("worlds", sa.Column("trial_id", sa.Integer(), nullable=True))
    op.create_index(op.f("ix_worlds_trial_id"), "worlds", ["trial_id"])
    op.add_column("llm_providers", sa.Column("training_until", sa.String(length=7), nullable=True))


def downgrade() -> None:
    # Without the column the world of a trial and the account in it would look like any other. SQLite cascades only
    # when foreign keys are enforced, which they are not while a migration runs, so every row is named here.
    accounts = (
        "SELECT accounts.id FROM accounts JOIN worlds ON worlds.id = accounts.world_id WHERE trial_id IS NOT NULL"
    )
    for table in ("agent_runs", "agent_memories"):
        op.execute(f"DELETE FROM {table} WHERE agent_id IN (SELECT id FROM agents WHERE account_id IN ({accounts}))")  # noqa: S608 (constants)
    op.execute(f"DELETE FROM order_events WHERE order_id IN (SELECT id FROM orders WHERE account_id IN ({accounts}))")  # noqa: S608 (constants)
    for table in ("agents", "fills", "orders", "positions", "cash_transactions", "equity_snapshots"):
        op.execute(f"DELETE FROM {table} WHERE account_id IN ({accounts})")  # noqa: S608 (constants)
    op.execute("DELETE FROM accounts WHERE world_id IN (SELECT id FROM worlds WHERE trial_id IS NOT NULL)")
    op.execute("DELETE FROM worlds WHERE trial_id IS NOT NULL")
    op.drop_column("llm_providers", "training_until")
    op.drop_index(op.f("ix_worlds_trial_id"), table_name="worlds")
    op.drop_column("worlds", "trial_id")
    op.drop_table("agent_trial_repetitions")
    op.drop_table("agent_trials")
