"""WebSocket(/ws)のテスト:認証・お知らせの合図が commit の後にだけ届くこと・切れたあとの片づけ。

「何も届いていない」の確かめ方:ping を送って、次に届くのが pong であることを見る(先に合図が入っていれば、そちらが先に届く)。
"""
import time
from contextlib import contextmanager

import pytest
from starlette.websockets import WebSocketDisconnect

from app.config import settings
from app.db import SessionLocal
from app.models.entities import OFFER_RECEIVED, Item
from app.routers import realtime as realtime_router
from app.services import notifications as notifications_service
from app.services import realtime


@contextmanager
def _connect(client, uid: str, **kwargs):
    """つないで、認証して、ready を受け取ったところまで進めた接続を返す。"""
    with client.websocket_connect("/ws", **kwargs) as ws:
        ws.send_json({"type": "auth", "token": f"dev:{uid}"})
        assert ws.receive_json() == {"type": "ready"}
        yield ws


def _nothing_pending(ws) -> None:
    ws.send_json({"type": "ping"})
    assert ws.receive_json() == {"type": "pong"}


def _closed_with(ws) -> int:
    with pytest.raises(WebSocketDisconnect) as e:
        ws.receive_json()
    return e.value.code


@pytest.fixture()
def alice_ws(client, users):
    with _connect(client, "alice") as ws:
        yield ws


def test_auth_then_ready_and_ping(alice_ws):
    assert realtime.hub.count() == 1
    _nothing_pending(alice_ws)


@pytest.mark.parametrize("first", [
    {"type": "auth", "token": "wrong"},        # dev:<uid> の形でない
    {"type": "auth", "token": "dev:nobody"},   # 利用者登録をしていない
    {"type": "auth"},                          # トークンが無い
    {"type": "ping"},                          # 認証の前にほかのメッセージ
    {"token": "dev:alice"},                    # type が無い
])
def test_unauthorized_is_closed(client, users, first):
    with client.websocket_connect("/ws") as ws:
        ws.send_json(first)
        assert _closed_with(ws) == realtime_router.CLOSE_UNAUTHORIZED
    assert realtime.hub.count() == 0


def test_not_json_or_binary_is_closed(client, users):
    with client.websocket_connect("/ws") as ws:
        ws.send_text("dev:alice")
        assert _closed_with(ws) == realtime_router.CLOSE_UNAUTHORIZED
    with client.websocket_connect("/ws") as ws:
        ws.send_bytes(b'{"type": "auth", "token": "dev:alice"}')
        assert _closed_with(ws) == realtime_router.CLOSE_UNAUTHORIZED


def test_no_token_within_timeout_is_closed(client, users, monkeypatch):
    monkeypatch.setattr(realtime_router, "AUTH_TIMEOUT_SECONDS", 0.05)
    with client.websocket_connect("/ws") as ws:
        assert _closed_with(ws) == realtime_router.CLOSE_UNAUTHORIZED


def test_token_in_url_is_not_accepted(client, users):
    """URL にトークンを付けても認証にならない(最初のメッセージだけを見る)。"""
    with client.websocket_connect("/ws?token=dev:alice") as ws:
        ws.send_json({"type": "ping"})
        assert _closed_with(ws) == realtime_router.CLOSE_UNAUTHORIZED


def test_origin_is_checked_like_cors(client, users, monkeypatch):
    monkeypatch.setattr(settings, "cors_origins", "http://localhost:5173")
    monkeypatch.setattr(settings, "cors_origin_regex", r"https://nego-.*\.vercel\.app")
    for origin in ("http://localhost:5173", "https://nego-abc.vercel.app"):
        with _connect(client, "alice", headers={"origin": origin}):
            pass
    for origin in ("https://evil.example", "https://nego-abc.vercel.app.evil.example"):
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect("/ws", headers={"origin": origin}):
                pass


def test_offer_reaches_seller_only(client, users, item, alice_ws):
    with _connect(client, "bob") as bob_ws:
        r = client.post(f"/items/{item['id']}/offers", json={"amount": 4200}, headers=users["bob"])
        assert r.status_code == 201
        assert alice_ws.receive_json() == {"type": "notification", "notification_type": "offer_received", "item_id": item["id"]}
        # 合図が届いた時点で、お知らせはもう読める(commit の後に送っている)
        notes = client.get("/me/notifications", headers=users["alice"]).json()
        assert notes["unread_count"] == 1
        _nothing_pending(bob_ws)  # 送った本人には届かない


def test_accept_reaches_buyer_and_auto_rejected_buyer(client, users, item, alice_ws):
    with _connect(client, "bob") as bob_ws, _connect(client, "carol") as carol_ws:
        offer_id = client.post(f"/items/{item['id']}/offers", json={"amount": 4200}, headers=users["bob"]).json()["id"]
        client.post(f"/items/{item['id']}/offers", json={"amount": 3000}, headers=users["carol"])
        assert client.post(f"/offers/{offer_id}/accept", headers=users["alice"]).status_code == 200
        assert bob_ws.receive_json()["notification_type"] == "offer_accepted"
        assert carol_ws.receive_json()["notification_type"] == "offer_rejected"


def test_purchase_reaches_seller_and_failed_purchase_does_not(client, users, item, alice_ws):
    assert client.post(f"/items/{item['id']}/purchase", headers=users["bob"]).status_code == 201
    assert alice_ws.receive_json() == {"type": "notification", "notification_type": "item_sold", "item_id": item["id"]}
    assert client.post(f"/items/{item['id']}/purchase", headers=users["carol"]).status_code == 409
    _nothing_pending(alice_ws)


def test_auto_negotiation_agreed_reaches_seller(client, users, alice_ws):
    created = client.post("/items", json={"title": "Nike running shoes", "description": "ランニングシューズです。", "category": "Men",
                                          "brand": "Nike", "condition": "Good", "price": 5000, "min_price": 4000},
                          headers=users["alice"]).json()
    # 不成立(上限が最低価格より低い)ではお知らせを作らないので、合図も無い
    assert client.post(f"/items/{created['id']}/auto-negotiate", json={"max_price": 3000}, headers=users["bob"]).json()["outcome"] == "no_deal"
    _nothing_pending(alice_ws)
    assert client.post(f"/items/{created['id']}/auto-negotiate", json={"max_price": 4500}, headers=users["bob"]).json()["outcome"] == "agreed"
    assert alice_ws.receive_json() == {"type": "notification", "notification_type": "auto_negotiation_agreed", "item_id": created["id"]}


def test_every_tab_of_the_same_user_gets_it(client, users, item, alice_ws):
    with _connect(client, "alice") as second:
        client.post(f"/items/{item['id']}/offers", json={"amount": 4200}, headers=users["bob"])
        assert alice_ws.receive_json()["notification_type"] == second.receive_json()["notification_type"] == "offer_received"


def _notify_alice(db, item_id: str) -> None:
    alice_id = db.get(Item, item_id).seller_id
    notifications_service.notify(db, alice_id, OFFER_RECEIVED, db.get(Item, item_id), 4200)


def test_nothing_is_sent_before_commit_or_after_rollback(client, users, item, alice_ws):
    db = SessionLocal()
    try:
        _notify_alice(db, item["id"])
        _nothing_pending(alice_ws)  # commit の前は送らない
        db.rollback()
        db.commit()  # 取り消した分は、あとの commit でも送らない
        _nothing_pending(alice_ws)
        assert client.get("/me/notifications", headers=users["alice"]).json()["unread_count"] == 0

        _notify_alice(db, item["id"])
        db.commit()
        assert alice_ws.receive_json()["notification_type"] == "offer_received"
        db.commit()  # 同じ合図を 2 回は送らない
        _nothing_pending(alice_ws)
    finally:
        db.close()


def test_publish_failure_does_not_break_the_request(client, users, item, monkeypatch):
    def boom(*_):
        raise RuntimeError("boom")
    monkeypatch.setattr(realtime.hub, "publish", boom)
    r = client.post(f"/items/{item['id']}/offers", json={"amount": 4200}, headers=users["bob"])
    assert r.status_code == 201
    assert client.get("/me/notifications", headers=users["alice"]).json()["unread_count"] == 1


def test_disconnect_is_cleaned_up_and_later_events_are_harmless(client, users, item):
    with _connect(client, "alice"):
        assert realtime.hub.count() == 1
    for _ in range(100):  # サーバー側の片づけ(別スレッドのイベントループ)を待つ
        if realtime.hub.count() == 0:
            break
        time.sleep(0.01)
    assert realtime.hub.count() == 0
    assert client.post(f"/items/{item['id']}/offers", json={"amount": 4200}, headers=users["bob"]).status_code == 201


def test_too_many_connections_is_closed_with_4429(client, users, alice_ws, monkeypatch):
    monkeypatch.setattr(realtime, "MAX_CONNECTIONS", 1)
    with client.websocket_connect("/ws") as ws:
        ws.send_json({"type": "auth", "token": "dev:bob"})
        assert _closed_with(ws) == realtime_router.CLOSE_TOO_MANY
    assert realtime.hub.count() == 1
    _nothing_pending(alice_ws)  # 先につないでいた人はそのまま
