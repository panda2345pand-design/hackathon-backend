"""モデル層:AI ライブ競り(Auction = 部屋、AuctionBid = 1 人分の上限)。

秘密の扱い:
- AuctionBid.cap(上限)は、入れた本人の /me にしか返さない。部屋の GET には誰の上限も入れない。
- Auction.reserve_price(最低落札価格)は、どの GET にも返さない。
- ゲストの合言葉(guest_token)は、そのものではなく SHA-256 の値だけを保存する(DB が漏れても他人になりすませない)。
ID と作成日時は、この層の生成関数 new_auction / new_auction_bid だけが作る(entities.py と同じ方針)。
"""
from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.dialects.mysql import DATETIME as MYSQL_DATETIME
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.entities import _new_id, _now

AUCTION_OPEN, AUCTION_CLOSING, AUCTION_CLOSED = "open", "closing", "closed"
# 入札の時刻。同額のときは早い人が勝つので、MySQL でもマイクロ秒まで持つ(ふつうの DATETIME は秒まで。BE レビュー指摘 13)
PRECISE_DATETIME = DateTime().with_variant(MYSQL_DATETIME(fsp=6), "mysql")
MODE_GUEST, MODE_MEMBER = "guest", "member"


class Auction(Base):
    __tablename__ = "auctions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    join_code: Mapped[str] = mapped_column(String(6), unique=True, index=True)  # 会場で口頭・QR で伝える 6 桁
    created_by: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    item_id: Mapped[str | None] = mapped_column(ForeignKey("items.id"), nullable=True, index=True)
    title: Mapped[str] = mapped_column(String(80))
    description: Mapped[str] = mapped_column(Text)
    image_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    start_price: Mapped[int] = mapped_column(Integer)
    reserve_price: Mapped[int] = mapped_column(Integer)  # 最低落札価格。どの GET にも返さない
    ai_market_price: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sales_pitch: Mapped[str] = mapped_column(Text)
    pitch_source: Mapped[str] = mapped_column(String(10))  # gemini | fallback
    mode: Mapped[str] = mapped_column(String(10))  # guest | member
    status: Mapped[str] = mapped_column(String(10))  # open | closing | closed
    entry_closes_at: Mapped[datetime] = mapped_column(DateTime)
    closing_started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 締めた結果(JSON の文字列)。画面にそのまま出してよい値だけ(勝者の上限・最低落札価格は入れない)
    result_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    winner_bid_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    final_price: Mapped[int | None] = mapped_column(Integer, nullable=True)
    offer_id: Mapped[str | None] = mapped_column(ForeignKey("offers.id"), nullable=True)  # member で落札したときの承諾済みの交渉
    created_at: Mapped[datetime] = mapped_column(DateTime)

    # 一覧(開催中を先に、次に新しい順)
    __table_args__ = (Index("ix_auctions_status_created", "status", "created_at"),)


class AuctionBid(Base):
    __tablename__ = "auction_bids"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    auction_id: Mapped[str] = mapped_column(ForeignKey("auctions.id"), index=True)
    user_id: Mapped[str | None] = mapped_column(ForeignKey("users.id"), nullable=True)  # member の部屋で入れた会員
    guest_token_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)  # 合言葉の SHA-256。仕込みの AI は NULL
    nickname: Mapped[str] = mapped_column(String(20))
    persona: Mapped[str] = mapped_column(String(10))  # せりふの口調だけに使う。金額の計算には渡さない
    # 戦略(aggressive 攻め / normal ふつう / cautious 控えめ)。せりふの口調と演出だけに使う。金額の計算には渡さない
    strategy: Mapped[str] = mapped_column(String(10), server_default="normal")
    note: Mapped[str] = mapped_column(String(60))
    cap: Mapped[int] = mapped_column(Integer)  # 上限。本人の /me にしか返さない
    is_demo_bot: Mapped[bool] = mapped_column(Boolean)
    created_at: Mapped[datetime] = mapped_column(PRECISE_DATETIME)  # 同額のときは早い人が勝つ。上書きしても変えない
    updated_at: Mapped[datetime] = mapped_column(DateTime)

    __table_args__ = (
        UniqueConstraint("auction_id", "guest_token_hash", name="uq_auction_bids_token"),
        # member の部屋で、同じ会員の入札が同時に 2 本届いても 1 席だけにする(ゲストは user_id が NULL なので重ならない。BE レビュー指摘 4)
        UniqueConstraint("auction_id", "user_id", name="uq_auction_bids_user"),
    )


def new_auction(created_by: str, join_code: str, item_id: str | None, title: str, description: str, image_url: str | None,
                start_price: int, reserve_price: int, ai_market_price: int | None, sales_pitch: str, pitch_source: str,
                mode: str, entry_closes_at: datetime) -> Auction:
    return Auction(id=_new_id(), join_code=join_code, created_by=created_by, item_id=item_id, title=title,
                   description=description, image_url=image_url, start_price=start_price, reserve_price=reserve_price,
                   ai_market_price=ai_market_price, sales_pitch=sales_pitch, pitch_source=pitch_source, mode=mode,
                   status=AUCTION_OPEN, entry_closes_at=entry_closes_at, created_at=_now())


def new_auction_bid(auction_id: str, nickname: str, persona: str, note: str, cap: int, user_id: str | None = None,
                    guest_token_hash: str | None = None, is_demo_bot: bool = False,
                    created_at: datetime | None = None, strategy: str = "normal") -> AuctionBid:
    """created_at は仕込みの AI を少しずつずらして入れるときだけ渡す。"""
    now = created_at or _now()
    return AuctionBid(id=_new_id(), auction_id=auction_id, user_id=user_id, guest_token_hash=guest_token_hash,
                      nickname=nickname, persona=persona, strategy=strategy, note=note, cap=cap, is_demo_bot=is_demo_bot,
                      created_at=now, updated_at=now)
