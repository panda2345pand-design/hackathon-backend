"""AI ライブ競り:新しいテーブル auctions / auction_bids

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-12

足すもの(既存のテーブルには触らない。古いコードが動いたままでも困らない変更だけ):
- auctions … 部屋 1 つ分(最低落札価格・結果の JSON・member で落札したときの offers への参照)
- auction_bids … 参加者 1 人分の上限(上限は本人にしか返さない。ゲストの合言葉はハッシュだけを保存)。
  同じ会員は 1 部屋に 1 席(UNIQUE)。入った時刻は MySQL でもマイクロ秒まで(同額は早い人が勝つ)

0002 と同じく、途中で失敗して先頭からやり直しても止まらないよう、1 つずつ「無ければ作る」にしてある。
"""
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import mysql

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def _offline() -> bool:
    return op.get_context().as_sql


def _has_table(table: str) -> bool:
    return not _offline() and sa.inspect(op.get_bind()).has_table(table)


def _has_index(table: str, index: str) -> bool:
    return not _offline() and index in {i["name"] for i in sa.inspect(op.get_bind()).get_indexes(table)}


def _create_index(name: str, table: str, columns: list[str], unique: bool = False) -> None:
    if not _has_index(table, name):
        op.create_index(name, table, columns, unique=unique)


def _mysql_table_options() -> dict:
    """0002 と同じ:実際の users.id の文字コードと照合順序に合わせる(外部キーのエラー 3780 を避ける)。"""
    options = {"mysql_charset": "utf8mb4", "mysql_engine": "InnoDB"}
    if _offline() or op.get_bind().dialect.name != "mysql":
        return options
    row = op.get_bind().execute(sa.text(
        "SELECT CHARACTER_SET_NAME, COLLATION_NAME FROM information_schema.COLUMNS "
        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'users' AND COLUMN_NAME = 'id'")).first()
    if row and row[0] and row[1]:
        options["mysql_charset"], options["mysql_collate"] = row[0], row[1]
    return options


def upgrade() -> None:
    table_options = _mysql_table_options()
    if not _has_table("auctions"):
        op.create_table(
            "auctions",
            sa.Column("id", sa.String(36), nullable=False),
            sa.Column("join_code", sa.String(6), nullable=False),
            sa.Column("created_by", sa.String(36), nullable=False),
            sa.Column("item_id", sa.String(36), nullable=True),
            sa.Column("title", sa.String(80), nullable=False),
            sa.Column("description", sa.Text(), nullable=False),
            sa.Column("image_url", sa.Text(), nullable=True),
            sa.Column("start_price", sa.Integer(), nullable=False),
            sa.Column("reserve_price", sa.Integer(), nullable=False),
            sa.Column("ai_market_price", sa.Integer(), nullable=True),
            sa.Column("sales_pitch", sa.Text(), nullable=False),
            sa.Column("pitch_source", sa.String(10), nullable=False),
            sa.Column("mode", sa.String(10), nullable=False),
            sa.Column("status", sa.String(10), nullable=False),
            sa.Column("entry_closes_at", sa.DateTime(), nullable=False),
            sa.Column("closing_started_at", sa.DateTime(), nullable=True),
            sa.Column("closed_at", sa.DateTime(), nullable=True),
            sa.Column("result_json", sa.Text(), nullable=True),
            sa.Column("winner_bid_id", sa.String(36), nullable=True),
            sa.Column("final_price", sa.Integer(), nullable=True),
            sa.Column("offer_id", sa.String(36), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["created_by"], ["users.id"]),
            sa.ForeignKeyConstraint(["item_id"], ["items.id"]),
            sa.ForeignKeyConstraint(["offer_id"], ["offers.id"]),
            sa.PrimaryKeyConstraint("id"),
            **table_options,
        )
    _create_index("ix_auctions_join_code", "auctions", ["join_code"], unique=True)
    _create_index("ix_auctions_created_by", "auctions", ["created_by"])
    _create_index("ix_auctions_item_id", "auctions", ["item_id"])
    _create_index("ix_auctions_status_created", "auctions", ["status", "created_at"])

    if not _has_table("auction_bids"):
        op.create_table(
            "auction_bids",
            sa.Column("id", sa.String(36), nullable=False),
            sa.Column("auction_id", sa.String(36), nullable=False),
            sa.Column("user_id", sa.String(36), nullable=True),
            sa.Column("guest_token_hash", sa.String(64), nullable=True),
            sa.Column("nickname", sa.String(20), nullable=False),
            sa.Column("persona", sa.String(10), nullable=False),
            sa.Column("note", sa.String(60), nullable=False),
            sa.Column("cap", sa.Integer(), nullable=False),
            sa.Column("is_demo_bot", sa.Boolean(), nullable=False),
            # 同額のときは早い人が勝つので、MySQL でもマイクロ秒まで持つ(DATETIME(6))
            sa.Column("created_at", sa.DateTime().with_variant(mysql.DATETIME(fsp=6), "mysql"), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.ForeignKeyConstraint(["auction_id"], ["auctions.id"]),
            sa.ForeignKeyConstraint(["user_id"], ["users.id"]),
            sa.PrimaryKeyConstraint("id"),
            sa.UniqueConstraint("auction_id", "guest_token_hash", name="uq_auction_bids_token"),
            # 同じ会員は 1 部屋に 1 席(ゲストは user_id が NULL。NULL どうしは重複とみなされない)
            sa.UniqueConstraint("auction_id", "user_id", name="uq_auction_bids_user"),
            **table_options,
        )
    _create_index("ix_auction_bids_auction_id", "auction_bids", ["auction_id"])


def downgrade() -> None:
    for table in ("auction_bids", "auctions"):  # 参照している側から先に消す
        op.drop_table(table)
