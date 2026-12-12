"""AI ライブ競りのコントローラー層(共通契約 spec_major_contract.md の 2-1〜2-6)。処理は services/auctions.py。"""
from fastapi import APIRouter, Depends, Header, Request
from sqlalchemy.orm import Session

from app.auth import current_user, optional_user
from app.db import get_db
from app.models.auction import Auction
from app.models.entities import User
from app.schemas import auction as A
from app.services import auctions as auctions_service

router = APIRouter(prefix="/auctions", tags=["auctions"])


def _client_ip(request: Request) -> str:
    """入札の回数制限に使う IP。Cloud Run は X-Forwarded-For の最後に、実際につないできた相手の IP を足す。
    先頭は利用者が自由に書けるので使わない。"""
    forwarded = request.headers.get("x-forwarded-for", "")
    last = forwarded.split(",")[-1].strip() if forwarded else ""
    return last or (request.client.host if request.client else "unknown")


def _detail(db: Session, a: Auction, viewer: User | None) -> A.AuctionDetailOut:
    return A.AuctionDetailOut(
        id=a.id, join_code=a.join_code, item_id=a.item_id, title=a.title, description=a.description,
        image_url=a.image_url, start_price=a.start_price, ai_market_price=a.ai_market_price, sales_pitch=a.sales_pitch,
        mode=a.mode, status=a.status, entry_closes_at=auctions_service.iso(a.entry_closes_at),
        closed_at=auctions_service.iso(a.closed_at), server_now=auctions_service.server_now(),
        created_by_me=bool(viewer and viewer.id == a.created_by),
        participants=[A.ParticipantOut(bid_id=b.id, nickname=b.nickname, persona=b.persona, note=b.note,
                                       is_demo_bot=b.is_demo_bot, joined_at=auctions_service.iso(b.created_at))
                      for b in auctions_service.bids(db, a)],
        result=auctions_service.result_of(a))


@router.post("", response_model=A.AuctionCreatedOut, status_code=201)
def create_auction(body: A.AuctionIn, user: User = Depends(current_user), db: Session = Depends(get_db)):
    a = auctions_service.create(db, user, body.item_id, body.title, body.description, body.image_url, body.start_price,
                                body.reserve_price, body.duration_seconds, body.mode, body.seed_demo_bots)
    return A.AuctionCreatedOut(
        id=a.id, join_code=a.join_code, title=a.title, image_url=a.image_url, start_price=a.start_price,
        ai_market_price=a.ai_market_price, sales_pitch=a.sales_pitch, mode=a.mode, status=a.status,
        entry_closes_at=auctions_service.iso(a.entry_closes_at), server_now=auctions_service.server_now(),
        created_by_me=True)


@router.get("/active", response_model=A.AuctionListOut)
def active_auctions(db: Session = Depends(get_db)):
    rows, counts = auctions_service.recent(db)
    now = auctions_service.server_now()
    return A.AuctionListOut(auctions=[
        A.AuctionSummaryOut(join_code=a.join_code, title=a.title, image_url=a.image_url, start_price=a.start_price,
                            mode=a.mode, status=a.status, participant_count=counts.get(a.id, 0),
                            entry_closes_at=auctions_service.iso(a.entry_closes_at), server_now=now)
        for a in rows])


@router.get("/{join_code}", response_model=A.AuctionDetailOut)
def get_auction(join_code: str, viewer: User | None = Depends(optional_user), db: Session = Depends(get_db)):
    return _detail(db, auctions_service.refresh(db, join_code), viewer)


@router.post("/{join_code}/bids", response_model=A.BidOut)
def place_bid(join_code: str, body: A.BidIn, request: Request, user: User | None = Depends(optional_user),
              db: Session = Depends(get_db)):
    bid, token, updated = auctions_service.place_bid(db, join_code, user, _client_ip(request), body.nickname, body.cap,
                                                     body.persona, body.note, body.guest_token, body.strategy)
    return A.BidOut(bid_id=bid.id, guest_token=token, nickname=bid.nickname, persona=bid.persona,
                    strategy=bid.strategy, cap=bid.cap, updated=updated)


@router.get("/{join_code}/me", response_model=A.MeOut)
def my_result(join_code: str, x_auction_token: str | None = Header(default=None),
              user: User | None = Depends(optional_user), db: Session = Depends(get_db)):
    return auctions_service.me(db, join_code, x_auction_token, user)


@router.post("/{join_code}/close-now", response_model=A.AuctionDetailOut)
def close_now(join_code: str, user: User = Depends(current_user), db: Session = Depends(get_db)):
    return _detail(db, auctions_service.close_now(db, join_code, user), user)
