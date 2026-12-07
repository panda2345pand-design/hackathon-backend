"""交渉の承諾・見送りを同時に2回押したとき、2回目は 409 になる(#2)。

2つのリクエストが両方「保留中」を読んだあとに書きにいく競合を、2つのセッションで順番に再現する。
セッション B は承諾前に交渉を読んでいるので、手元の状態は「保留中」のまま古い。"""
import pytest
from sqlalchemy import select

from app.db import SessionLocal
from app.errors import Conflict
from app.models.entities import Notification, Offer, User
from app.services import offers as offers_service


def _offer(client, users, item, uid="bob", amount=4200):
    r = client.post(f"/items/{item['id']}/offers", json={"amount": amount}, headers=users[uid])
    assert r.status_code == 201, r.text
    return r.json()["id"]


@pytest.mark.parametrize("second_accept", [True, False])
def test_second_decision_on_stale_read_is_conflict(client, users, item, second_accept):
    oid = _offer(client, users, item)
    a, b = SessionLocal(), SessionLocal()
    try:
        seller_a = a.scalar(select(User).where(User.auth_uid == "alice"))
        seller_b = b.scalar(select(User).where(User.auth_uid == "alice"))
        read_a, read_b = a.get(Offer, oid), b.get(Offer, oid)  # 両方が保留中を読む(B の読みを持ったままにする)
        assert read_a.status == "pending" and read_b.status == "pending"

        assert offers_service.decide(a, seller_a, oid, True).status == "accepted"
        with pytest.raises(Conflict) as e:
            offers_service.decide(b, seller_b, oid, second_accept)
        assert e.value.code == "already_decided"
        b.rollback()
    finally:
        a.close()
        b.close()

    # 最終状態は1回目の承諾のまま。買い手へのお知らせも1通だけ
    assert client.get("/me/offers", headers=users["bob"]).json()["offers"][0]["status"] == "accepted"
    with SessionLocal() as s:
        bob = s.scalar(select(User).where(User.auth_uid == "bob"))
        assert len(s.scalars(select(Notification).where(Notification.user_id == bob.id)).all()) == 1


def test_double_click_accept_via_api_is_409(client, users, item):
    oid = _offer(client, users, item)
    assert client.post(f"/offers/{oid}/accept", headers=users["alice"]).status_code == 200
    r = client.post(f"/offers/{oid}/accept", headers=users["alice"])
    assert r.status_code == 409 and r.json()["detail"]["code"] == "already_decided"
