"""AI ライブ競りのリクエスト/レスポンスの形(pydantic)。共通契約 spec_major_contract.md の 2 章。

上限(cap)を返すのは BidOut と MeOut(どちらも入れた本人だけが受け取る)だけ。最低落札価格(reserve_price)はどの出力にも無い。
"""
from typing import Literal

from pydantic import BaseModel, Field


# ---------- 入力 ----------
class AuctionIn(BaseModel):
    item_id: str | None = Field(default=None, max_length=36)
    title: str = Field(min_length=1, max_length=80)
    description: str = Field(default="", max_length=400)
    image_url: str | None = Field(default=None, max_length=2000)
    start_price: int = Field(ge=100, le=9_999_999)
    reserve_price: int = Field(ge=100, le=9_999_999)  # 開始価格以上(services/auctions.py で確かめる)
    duration_seconds: int = Field(default=90, ge=30, le=300)
    mode: Literal["guest", "member"] = "guest"
    seed_demo_bots: bool = False


class BidIn(BaseModel):
    nickname: str = Field(min_length=1, max_length=20)
    # 100 円単位だけ受け付ける。落札額は 100 円単位に切り上げるので、上限も 100 円単位にしておくと
    # 「上限を偽っても得をしない」が端数でも崩れない(app/services/auction_rule.py の説明)
    cap: int = Field(ge=100, le=9_999_900, multiple_of=100)
    persona: str = Field(default="standard", max_length=20)  # 10 種(services/auction_ai.PERSONAS)以外は standard にする
    note: str = Field(default="", max_length=60)
    guest_token: str | None = Field(default=None, max_length=100)


# ---------- 出力 ----------
class AuctionCreatedOut(BaseModel):
    id: str
    join_code: str
    title: str
    image_url: str | None
    start_price: int
    ai_market_price: int | None
    sales_pitch: str
    mode: str
    status: str
    entry_closes_at: str
    server_now: str
    created_by_me: bool


class AuctionSummaryOut(BaseModel):
    join_code: str
    title: str
    image_url: str | None
    start_price: int
    mode: str
    status: str
    participant_count: int
    entry_closes_at: str
    server_now: str


class AuctionListOut(BaseModel):
    auctions: list[AuctionSummaryOut]


class ParticipantOut(BaseModel):
    bid_id: str
    nickname: str
    persona: str
    note: str
    is_demo_bot: bool
    joined_at: str


class EventOut(BaseModel):
    at_ms: int
    price: int
    kind: str  # drop | final_duel | sold | no_sale
    bid_id: str | None
    nickname: str | None
    persona: str | None
    line: str | None


class ResultOut(BaseModel):
    outcome: str
    winner_bid_id: str | None
    winner_nickname: str | None
    winner_persona: str | None
    final_price: int | None
    second_highest_cap: int | None
    start_price: int
    total_bidders: int
    rule_summary: str
    events: list[EventOut]
    commentary: list[str]
    source: str


class AuctionDetailOut(BaseModel):
    id: str
    join_code: str
    item_id: str | None
    title: str
    description: str
    image_url: str | None
    start_price: int
    ai_market_price: int | None
    sales_pitch: str
    mode: str
    status: str
    entry_closes_at: str
    closed_at: str | None
    server_now: str
    created_by_me: bool
    participants: list[ParticipantOut]
    result: ResultOut | None


class BidOut(BaseModel):
    bid_id: str
    guest_token: str
    nickname: str
    persona: str
    cap: int
    updated: bool


class MeOut(BaseModel):
    joined: bool
    bid_id: str | None = None
    nickname: str | None = None
    persona: str | None = None
    my_cap: int | None = None
    status: str
    won: bool = False
    final_price: int | None = None
    saved_yen: int | None = None
    dropped_at_price: int | None = None
    can_purchase: bool = False
    item_id: str | None = None
