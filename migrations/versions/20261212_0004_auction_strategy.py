"""AI ライブ競り:auction_bids に「戦略」(strategy)の列を足す

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-12

戦略(攻め・ふつう・控えめ)は、AI 代理人のせりふの口調と演出だけに使う(金額・勝ち負けの計算には渡さない)。
既にある行は「ふつう」(normal)にする(server_default)。列を足すだけなので、古いコードが動いたままでも困らない。
0002・0003 と同じく、途中で失敗してやり直しても止まらないよう「無ければ足す」にしてある。
"""
import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def _has_column(table: str, column: str) -> bool:
    if op.get_context().as_sql:
        return False
    return column in {c["name"] for c in sa.inspect(op.get_bind()).get_columns(table)}


def upgrade() -> None:
    if not _has_column("auction_bids", "strategy"):
        op.add_column("auction_bids", sa.Column("strategy", sa.String(10), nullable=False, server_default="normal"))


def downgrade() -> None:
    with op.batch_alter_table("auction_bids") as batch:
        batch.drop_column("strategy")
