"""AI ライブ競りの読み書き(リポジトリ層)。commit は呼び出し側(サービス層)がする。"""
from datetime import datetime

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.models.auction import AUCTION_CLOSED, AUCTION_CLOSING, AUCTION_OPEN, Auction, AuctionBid


def add(db: Session, row):
    db.add(row)
    db.flush()
    return row


def by_code(db: Session, join_code: str) -> Auction | None:
    return db.scalar(select(Auction).where(Auction.join_code == join_code))


def code_exists(db: Session, join_code: str) -> bool:
    return db.scalar(select(Auction.id).where(Auction.join_code == join_code)) is not None


def recent(db: Session, limit: int, now: datetime) -> list[Auction]:
    """開催中を先に(締切の近い順)、次に締めた部屋の新しい順。
    締切を過ぎたのにだれも見に来ず open のまま残った部屋は、開催中に数えない(一覧の先頭を占めて、いまの部屋が出なくなっていた。
    BE レビュー指摘 6)。その部屋は、だれかが GET したときに締まる(一覧の GET では締めない。Gemini を待たせないため)。"""
    open_rows = list(db.scalars(select(Auction).where(
        (Auction.status == AUCTION_CLOSING) | ((Auction.status == AUCTION_OPEN) & (Auction.entry_closes_at > now)))
        .order_by(Auction.entry_closes_at.asc()).limit(limit)).all())
    closed = list(db.scalars(select(Auction).where(Auction.status == AUCTION_CLOSED)
                             .order_by(Auction.created_at.desc()).limit(max(0, limit - len(open_rows)))).all())
    return open_rows + closed


def participant_counts(db: Session, auction_ids: list[str]) -> dict[str, int]:
    if not auction_ids:
        return {}
    rows = db.execute(select(AuctionBid.auction_id, func.count()).where(AuctionBid.auction_id.in_(auction_ids))
                      .group_by(AuctionBid.auction_id)).all()
    return {a: n for a, n in rows}


def bids(db: Session, auction_id: str) -> list[AuctionBid]:
    return list(db.scalars(select(AuctionBid).where(AuctionBid.auction_id == auction_id)
                           .order_by(AuctionBid.created_at.asc(), AuctionBid.id.asc())).all())


def count_bids(db: Session, auction_id: str) -> int:
    return db.scalar(select(func.count()).select_from(AuctionBid).where(AuctionBid.auction_id == auction_id)) or 0


def bid_by_token(db: Session, auction_id: str, token_hash: str) -> AuctionBid | None:
    return db.scalar(select(AuctionBid).where(AuctionBid.auction_id == auction_id, AuctionBid.guest_token_hash == token_hash))


def bid_by_user(db: Session, auction_id: str, user_id: str) -> AuctionBid | None:
    return db.scalar(select(AuctionBid).where(AuctionBid.auction_id == auction_id, AuctionBid.user_id == user_id))


def hold_open(db: Session, auction_id: str, now: datetime) -> bool:
    """部屋が受付中(open かつ締切前)なら、その行に書き込みをかけて True(締めの UPDATE と順番を付けるため。値は変えない)。

    MySQL は、値が変わらない UPDATE の行数を、つなぐときの印(FOUND_ROWS)が無いと 0 と数える。
    SQLAlchemy の mysql+pymysql はこの印を付けてつなぐ(dialects/mysql/mysqldb.py の create_connect_args。2.0.44 で確認)が、
    つなぎ方が変わって印が外れても全部の入札が 409 にならないよう、0 行と返ったときは
    同じ条件の SELECT … FOR UPDATE(ロックをかけて最新の行を読む)で確かめ直す。
    UPDATE が条件に合う行をロックしているので、確かめ直すあいだに締めが割り込むことはない。SQLite は FOR UPDATE を無視するが、
    SQLite の行数は「条件に合った行」なので、ここには来ない。"""
    open_now = (Auction.id == auction_id, Auction.status == AUCTION_OPEN, Auction.entry_closes_at > now)
    r = db.execute(update(Auction).where(*open_now).values(status=AUCTION_OPEN))
    if r.rowcount == 1:
        return True
    return db.execute(select(Auction.id).where(*open_now).with_for_update()).first() is not None


def claim_closing(db: Session, auction_id: str, now: datetime) -> bool:
    """open → closing(条件付き UPDATE = 楽観ロック)。変えられた 1 リクエストだけが締め処理をする。"""
    r = db.execute(update(Auction).where(Auction.id == auction_id, Auction.status == AUCTION_OPEN)
                   .values(status=AUCTION_CLOSING, closing_started_at=now))
    return r.rowcount == 1


def reclaim_stuck(db: Session, auction_id: str, started_at: datetime, now: datetime) -> bool:
    """closing のまま止まった部屋を引き取る。止まった時刻が読んだときと同じ場合だけ(2 人が同時に引き取らない)。"""
    r = db.execute(update(Auction).where(Auction.id == auction_id, Auction.status == AUCTION_CLOSING,
                                         Auction.closing_started_at == started_at)
                   .values(closing_started_at=now))
    return r.rowcount == 1


def finish(db: Session, auction_id: str, started_at: datetime, values: dict) -> bool:
    """closing → closed。引き取った本人(closing_started_at が同じ)のときだけ書く。"""
    r = db.execute(update(Auction).where(Auction.id == auction_id, Auction.status == AUCTION_CLOSING,
                                         Auction.closing_started_at == started_at)
                   .values(status=AUCTION_CLOSED, **values))
    return r.rowcount == 1
