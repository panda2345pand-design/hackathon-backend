"""価格交渉のユースケース:提案する・受ける・断る。"""
from sqlalchemy.orm import Session

from app.errors import Conflict, Forbidden, NotFound, Unprocessable
from app.models.entities import (ACCEPTED, OFFER_ACCEPTED, OFFER_RECEIVED, OFFER_REJECTED, PENDING, REJECTED, SOLD,
                                 Offer, User, new_offer)
from app.repositories import offers as offers_repo
from app.services import ai
from app.services import items as items_service
from app.services import notifications as notifications_service


def create(db: Session, buyer: User, item_id: str, amount: int, message: str) -> Offer:
    item = items_service.get(db, item_id)
    if item.seller_id == buyer.id:
        raise Forbidden("自分の商品には交渉できません", "own_item")
    if item.status == SOLD:
        raise Conflict("この商品は売り切れです", "sold")
    if amount >= item.price:
        raise Unprocessable("希望額は出品価格より低くしてください", "invalid_amount")
    _, why = ai.acceptance_level(amount, item.price, item.predicted_price)
    offer = offers_repo.add(db, new_offer(item.id, buyer.id, amount, message.strip(), why))
    notifications_service.notify(db, item.seller_id, OFFER_RECEIVED, item, amount)  # 交渉と同じトランザクションで保存する
    db.commit()
    return offer


def list_for_item(db: Session, seller: User, item_id: str) -> list[Offer]:
    item = items_service.get(db, item_id)
    if item.seller_id != seller.id:
        raise Forbidden("出品者だけが見られます", "not_seller")
    return offers_repo.by_item(db, item.id)


def decide(db: Session, seller: User, offer_id: str, accept: bool) -> Offer:
    offer = offers_repo.get(db, offer_id)
    if not offer:
        raise NotFound("交渉が見つかりません", "offer_not_found")
    if offer.item.seller_id != seller.id:
        raise Forbidden("出品者だけが返事できます", "not_seller")
    if offer.status != PENDING:
        raise Conflict("この交渉にはもう返事をしています", "already_decided")
    if accept and offer.item.status == SOLD:
        raise Conflict("この商品は売り切れです", "sold")
    # 状態を読んでから書くと、同時に2回押されたとき両方が通る。保留中のときだけ書く条件付き更新にして、負けた側は 409 にする
    if not offers_repo.decide_if_pending(db, offer.id, ACCEPTED if accept else REJECTED):
        raise Conflict("この交渉にはもう返事をしています", "already_decided")
    notifications_service.notify(db, offer.buyer_id, OFFER_ACCEPTED if accept else OFFER_REJECTED, offer.item, offer.amount)
    if accept:
        # 1つ承諾すると、同じ商品のほかの保留中の交渉は自動で断る。断られた買い手にも知らせる
        for other in offers_repo.other_pending(db, offer.item_id, offer.id):
            notifications_service.notify(db, other.buyer_id, OFFER_REJECTED, offer.item, other.amount)
        offers_repo.reject_other_pending(db, offer.item_id, offer.id)
    db.commit()
    db.refresh(offer)
    return offer
