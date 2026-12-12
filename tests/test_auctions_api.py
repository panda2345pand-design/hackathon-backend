"""AI ライブ競りの API(/auctions)のテスト。SQLite・AUTH_MODE=dev・Gemini なし(せりふは定型文)。"""
import json
from datetime import timedelta

import pytest

from app.db import SessionLocal
from app.models.auction import Auction
from app.models.entities import ACCEPTED, Offer
from app.services import auctions as auctions_service
from tests.conftest import auth
from tests.leaks import assert_no_leak

ROOM = {"title": "ヴィンテージのカメラ", "description": "動作確認済みのフィルムカメラです。", "start_price": 3000,
        "reserve_price": 3700, "duration_seconds": 90, "mode": "guest", "seed_demo_bots": False}


@pytest.fixture(autouse=True)
def _fresh_rate_limits():
    auctions_service.reset_rate_limits()
    yield
    auctions_service.reset_rate_limits()


@pytest.fixture()
def member_mode(monkeypatch):
    """本番購入モード(member)を使えるようにする(既定は使えない。AUCTION_MEMBER_MODE)。"""
    from app.config import settings
    monkeypatch.setattr(settings, "auction_member_mode", True)


def make_room(client, headers, **over):
    r = client.post("/auctions", json={**ROOM, **over}, headers=headers)
    assert r.status_code == 201, r.text
    return r.json()


def place(client, code, nickname, cap, persona="standard", note="", token=None, headers=None):
    body = {"nickname": nickname, "cap": cap, "persona": persona, "note": note, "guest_token": token}
    return client.post(f"/auctions/{code}/bids", json=body, headers=headers or {})


def close(client, code, headers):
    r = client.post(f"/auctions/{code}/close-now", headers=headers)
    assert r.status_code == 200, r.text
    return r.json()


def test_create_with_demo_bots_and_list(client, users):
    room = make_room(client, users["alice"], seed_demo_bots=True)
    assert len(room["join_code"]) == 6 and room["join_code"].isdigit()
    assert room["status"] == "open" and room["created_by_me"] is True and room["sales_pitch"]
    assert "reserve_price" not in room
    detail = client.get(f"/auctions/{room['join_code']}").json()
    bots = detail["participants"]
    assert [b["persona"] for b in bots] == ["butler", "osaka", "direct"] and all(b["is_demo_bot"] for b in bots)
    assert [b["nickname"] for b in bots] == ["アキラ(執事)", "みさき(大阪)", "たかし(マニア)"]
    assert detail["created_by_me"] is False and detail["result"] is None
    listed = client.get("/auctions/active").json()["auctions"]
    assert listed[0]["join_code"] == room["join_code"] and listed[0]["participant_count"] == 3
    assert "reserve_price" not in listed[0]


def test_demo_bots_alone_make_a_sale(client, users):
    """人が 1 人も来なくても、仕込みの 3 人で競りが成立する(上限は最低落札価格の前後)。"""
    room = make_room(client, users["alice"], seed_demo_bots=True)
    result = close(client, room["join_code"], users["alice"])["result"]
    assert result["outcome"] == "sold" and result["final_price"] >= ROOM["reserve_price"]
    assert result["source"] == "fallback" and len(result["commentary"]) == 2
    assert all(e["line"] for e in result["events"])


def test_validation(client, users):
    assert client.post("/auctions", json=ROOM).status_code == 401  # 作るのはログインが必要
    r = client.post("/auctions", json={**ROOM, "reserve_price": 2000}, headers=users["alice"])
    assert r.status_code == 422 and r.json()["detail"]["code"] == "invalid_reserve"
    assert client.post("/auctions", json={**ROOM, "duration_seconds": 10}, headers=users["alice"]).status_code == 422
    code = make_room(client, users["alice"])["join_code"]
    assert place(client, code, "ふうた", 5050).status_code == 422  # 上限は 100 円単位だけ
    r = place(client, code, "死ね", 5000)
    assert r.status_code == 422 and r.json()["detail"]["code"] == "prohibited"
    assert client.get("/auctions/000000x").status_code == 404


def test_guest_bid_overwrite_and_close(client, users):
    code = make_room(client, users["alice"])["join_code"]
    r = place(client, code, "ふうた", 5000, persona="osaka", note="娘のクリスマスに!")
    assert r.status_code == 200, r.text
    me = r.json()
    assert me["updated"] is False and me["cap"] == 5000 and me["persona"] == "osaka" and len(me["guest_token"]) >= 20
    # 同じ合言葉なら上書き(新しい参加者にならない)
    r2 = place(client, code, "ふうた", 8700, persona="osaka", token=me["guest_token"]).json()
    assert r2["updated"] is True and r2["bid_id"] == me["bid_id"] and r2["guest_token"] == me["guest_token"]
    other = place(client, code, "けんじ", 6200, persona="unknown").json()
    assert other["persona"] == "standard"  # 10 種以外は standard
    assert place(client, code, "たま", 6000, persona="analyst").json()["persona"] == "analyst"  # 2026-12-12 に足したキャラ
    assert len(client.get(f"/auctions/{code}").json()["participants"]) == 3

    detail = close(client, code, users["alice"])
    assert detail["status"] == "closed" and detail["created_by_me"] is True and detail["closed_at"]
    result = detail["result"]
    assert result["winner_bid_id"] == me["bid_id"] and result["final_price"] == 6200
    assert result["winner_persona"] == "osaka"
    # 締切後は 409
    r = place(client, code, "おそい人", 9000)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "auction_closed"
    r = place(client, code, "ふうた", 9900, token=me["guest_token"])
    assert r.status_code == 409


def test_me_only_winner_won_with_saved_yen(client, users):
    code = make_room(client, users["alice"])["join_code"]
    win = place(client, code, "ふうた", 8700).json()
    lose = place(client, code, "けんじ", 6200, persona="direct").json()
    before = client.get(f"/auctions/{code}/me", headers={"X-Auction-Token": win["guest_token"]}).json()
    assert before == {**before, "joined": True, "status": "open", "won": False, "my_cap": 8700, "final_price": None}
    close(client, code, users["alice"])
    w = client.get(f"/auctions/{code}/me", headers={"X-Auction-Token": win["guest_token"]}).json()
    assert w["won"] is True and w["final_price"] == 6200 and w["saved_yen"] == 2500 and w["dropped_at_price"] is None
    assert w["can_purchase"] is False  # guest はお金が動かない
    lo = client.get(f"/auctions/{code}/me", headers={"X-Auction-Token": lose["guest_token"]}).json()
    assert lo["won"] is False and lo["saved_yen"] is None and lo["dropped_at_price"] == 6200 and lo["my_cap"] == 6200
    nobody = client.get(f"/auctions/{code}/me").json()
    assert nobody["joined"] is False and nobody["status"] == "closed"
    stranger = client.get(f"/auctions/{code}/me", headers={"X-Auction-Token": "x" * 32}).json()
    assert stranger["joined"] is False


def test_detail_never_leaks_caps_or_reserve(client, users):
    """GET /auctions/{code} には、どの状態でも、誰の上限も最低落札価格も入らない。勝者の上限 8,700 は結果にも出ない。"""
    code = make_room(client, users["alice"], reserve_price=3700)["join_code"]
    place(client, code, "ふうた", 8700)
    place(client, code, "けんじ", 6200)
    place(client, code, "さくら", 4400)
    secret_keys = ("cap", "my_cap", "reserve_price")  # second_highest_cap は落札額と同じ値(負けた人の上限)なので出てよい
    for viewer in ({}, users["alice"], users["bob"]):
        r = client.get(f"/auctions/{code}", headers=viewer)
        assert_no_leak(r.json(), {8700, 6200, 4400, 3700}, secret_keys)  # 参加番号・UUID の中の数字は見ない(tests/leaks.py)
        assert '"cap"' not in r.text and "reserve" not in r.text
    closed = close(client, code, users["alice"])
    assert_no_leak(closed, {8700, 3700}, secret_keys)
    text = json.dumps(closed, ensure_ascii=False)
    assert "reserve" not in text and '"cap"' not in text and '"my_cap"' not in text
    assert all(set(p) == {"bid_id", "nickname", "persona", "note", "is_demo_bot", "joined_at"} for p in closed["participants"])
    assert closed["result"]["final_price"] == 6200  # 2番目の上限(負けた人の上限は、時計が降りた価格として見える)


def test_lazy_close_on_get_after_deadline(client, users, monkeypatch):
    """締切を過ぎた最初の GET が締める(タイマー無し)。2 回目の GET は締め直さない。"""
    code = make_room(client, users["alice"], duration_seconds=30)["join_code"]
    place(client, code, "ふうた", 5000)
    assert client.get(f"/auctions/{code}").json()["status"] == "open"
    real_now = auctions_service._now
    monkeypatch.setattr(auctions_service, "_now", lambda: real_now() + timedelta(seconds=31))
    first = client.get(f"/auctions/{code}").json()
    assert first["status"] == "closed" and first["result"]["outcome"] == "sold" and first["result"]["final_price"] == 3700
    second = client.get(f"/auctions/{code}").json()
    assert second["closed_at"] == first["closed_at"] and second["result"] == first["result"]


def test_only_one_request_closes(client, users):
    """open → closing の条件付き更新は、1 回目だけが通る(楽観ロック)。"""
    code = make_room(client, users["alice"])["join_code"]
    db = SessionLocal()
    try:
        a = db.query(Auction).filter_by(join_code=code).one()
        now = auctions_service._now()
        from app.repositories import auctions as repo
        assert repo.claim_closing(db, a.id, now) is True
        assert repo.claim_closing(db, a.id, now) is False
        db.commit()
    finally:
        db.close()


def test_stuck_closing_recovers_with_fallback(client, users, monkeypatch):
    """締め処理の途中で落ちて closing のまま 20 秒たった部屋は、次の GET が定型文で締め直す。"""
    code = make_room(client, users["alice"])["join_code"]
    place(client, code, "ふうた", 5000)
    db = SessionLocal()
    try:
        a = db.query(Auction).filter_by(join_code=code).one()
        a.status, a.closing_started_at = "closing", auctions_service._now()
        a.entry_closes_at = auctions_service._now()
        db.commit()
    finally:
        db.close()
    assert client.get(f"/auctions/{code}").json()["status"] == "closing"  # まだ 20 秒たっていない
    real_now = auctions_service._now
    monkeypatch.setattr(auctions_service, "_now", lambda: real_now() + timedelta(seconds=21))
    d = client.get(f"/auctions/{code}").json()
    assert d["status"] == "closed" and d["result"]["source"] == "fallback" and d["result"]["outcome"] == "sold"


def test_close_now_only_creator(client, users):
    code = make_room(client, users["alice"])["join_code"]
    r = client.post(f"/auctions/{code}/close-now", headers=users["bob"])
    assert r.status_code == 403 and r.json()["detail"]["code"] == "not_creator"
    assert client.post(f"/auctions/{code}/close-now").status_code == 401


def test_no_sale_when_all_below_reserve(client, users):
    code = make_room(client, users["alice"])["join_code"]
    t = place(client, code, "ふうた", 3500).json()["guest_token"]
    result = close(client, code, users["alice"])["result"]
    assert result["outcome"] == "no_sale" and result["winner_bid_id"] is None and result["final_price"] is None
    assert result["events"][-1]["kind"] == "no_sale"
    me = client.get(f"/auctions/{code}/me", headers={"X-Auction-Token": t}).json()
    assert me["won"] is False and me["dropped_at_price"] == 3500


def test_member_mode_win_creates_accepted_offer_and_purchase_uses_it(client, users, item, member_mode):
    """member の部屋で会員が落札すると、承諾済みの offers ができ、既存の購入がその落札額で通る。"""
    room = make_room(client, users["alice"], item_id=item["id"], mode="member", start_price=3000, reserve_price=3500)
    code = room["join_code"]
    assert place(client, code, "ゲスト", 9000).status_code == 401  # member はログインが必要
    r = place(client, code, "アリス", 9000, headers=users["alice"])
    assert r.status_code == 403 and r.json()["detail"]["code"] == "own_auction"
    bob = place(client, code, "ボブ", 6000, headers=users["bob"]).json()
    again = place(client, code, "ボブ", 6500, headers=users["bob"]).json()  # 会員は同じ人なら上書き
    assert again["updated"] is True and again["bid_id"] == bob["bid_id"]
    assert place(client, code, "キャロル", 4800, persona="butler", headers=users["carol"]).status_code == 200

    result = close(client, code, users["alice"])["result"]
    assert result["winner_bid_id"] == bob["bid_id"] and result["final_price"] == 4800
    db = SessionLocal()
    try:
        offers = db.query(Offer).filter_by(item_id=item["id"]).all()
        assert [(o.buyer.name, o.amount, o.status) for o in offers] == [("ボブ", 4800, ACCEPTED)]
    finally:
        db.close()
    me = client.get(f"/auctions/{code}/me", headers=users["bob"]).json()
    assert me["won"] is True and me["can_purchase"] is True and me["saved_yen"] == 1700 and me["item_id"] == item["id"]
    order = client.post(f"/items/{item['id']}/purchase", headers=users["bob"])
    assert order.status_code == 201 and order.json()["price"] == 4800
    assert client.get(f"/auctions/{code}/me", headers=users["bob"]).json()["can_purchase"] is False  # 売れたあと


def test_member_room_only_for_own_item(client, users, item, member_mode):
    r = client.post("/auctions", json={**ROOM, "item_id": item["id"], "mode": "member"}, headers=users["bob"])
    assert r.status_code == 403 and r.json()["detail"]["code"] == "not_seller"


def test_guest_mode_does_not_create_offer(client, users, item):
    code = make_room(client, users["alice"], item_id=item["id"])["join_code"]
    place(client, code, "ボブ", 9000, headers=users["bob"])
    assert close(client, code, users["alice"])["result"]["outcome"] == "sold"
    db = SessionLocal()
    try:
        assert db.query(Offer).filter_by(item_id=item["id"]).count() == 0
    finally:
        db.close()


def test_room_full_and_rate_limit(client, users, monkeypatch):
    code = make_room(client, users["alice"])["join_code"]
    monkeypatch.setattr(auctions_service, "MAX_PARTICIPANTS", 2)
    assert place(client, code, "1人目", 4000).status_code == 200
    assert place(client, code, "2人目", 4000).status_code == 200
    r = place(client, code, "3人目", 4000)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "room_full"



def test_rate_limit_per_person_and_per_ip(client, users, monkeypatch):
    """会場の Wi-Fi で全員が同じ IP に見えても、16 人目以降が 429 にならない(人ごとに 1 分 15 回、IP ごとは 1 分 300 回)。"""
    assert (auctions_service.RATE_LIMIT, auctions_service.IP_RATE_LIMIT, auctions_service.RATE_WINDOW_SECONDS) == (15, 300, 60.0)
    code = make_room(client, users["alice"])["join_code"]
    venue = {"X-Forwarded-For": "203.0.113.7"}
    # 同じ IP から 20 人(合言葉なしの初めての入札)が入れる
    tokens = [place(client, code, f"参加者{i}", 4000, headers=venue).json()["guest_token"] for i in range(20)]
    assert len(set(tokens)) == 20
    # 同じ合言葉(同じ人)は 1 分 15 回まで。ほかの人は同じ IP でも入れる
    auctions_service.reset_rate_limits()
    for _ in range(auctions_service.RATE_LIMIT):
        assert place(client, code, "連打", 4100, token=tokens[0], headers=venue).status_code == 200
    r = place(client, code, "連打", 4100, token=tokens[0], headers=venue)
    assert r.status_code == 429 and r.json()["detail"]["code"] == "rate_limited"
    assert place(client, code, "となり", 4200, token=tokens[1], headers=venue).status_code == 200
    # 会員はログインの人ごとに 1 分 15 回
    auctions_service.reset_rate_limits()
    for _ in range(auctions_service.RATE_LIMIT):
        assert place(client, code, "ボブ", 4300, headers={**users["bob"], **venue}).status_code == 200
    assert place(client, code, "ボブ", 4300, headers={**users["bob"], **venue}).status_code == 429
    assert place(client, code, "キャロル", 4300, headers={**users["carol"], **venue}).status_code == 200
    # IP ごとの上限(既定 300 回。ここでは 5 回にして確かめる)は、人が違っても効く。別の IP は止まらない
    auctions_service.reset_rate_limits()
    monkeypatch.setattr(auctions_service, "IP_RATE_LIMIT", 5)
    for i in range(5):
        assert place(client, code, f"同じIP{i}", 4000, token=tokens[2 + i], headers=venue).status_code == 200
    r = place(client, code, "同じIP5", 4000, token=tokens[7], headers=venue)
    assert r.status_code == 429 and r.json()["detail"]["code"] == "rate_limited"
    assert place(client, code, "別の場所", 4000, token=tokens[8], headers={"X-Forwarded-For": "198.51.100.9"}).status_code == 200


def test_member_room_refuses_demo_bots(client, users, item, member_mode):
    """お金が動く部屋(member)に仕込みの代理人は入れない(本物の買い手の落札額を押し上げる、さくら入札になる)。"""
    r = client.post("/auctions", json={**ROOM, "item_id": item["id"], "mode": "member", "seed_demo_bots": True},
                    headers=users["alice"])
    assert r.status_code == 422 and r.json()["detail"]["code"] == "demo_bots_guest_only"
    assert "体験モード" in r.json()["detail"]["message"]
    db = SessionLocal()
    try:
        assert db.query(Auction).filter_by(mode="member").count() == 0  # 部屋も作られない
    finally:
        db.close()
    # member の部屋の参加者は、だれも is_demo_bot にならない(入札の入口からは仕込みを作れない)
    code = make_room(client, users["alice"], item_id=item["id"], mode="member")["join_code"]
    place(client, code, "ボブ", 6000, headers=users["bob"])
    parts = client.get(f"/auctions/{code}").json()["participants"]
    assert [(p["nickname"], p["is_demo_bot"]) for p in parts] == [("ボブ", False)]
    # 体験モードでは今までどおり使え、返り値の参加者に is_demo_bot: true が付く
    guest = make_room(client, users["alice"], seed_demo_bots=True)["join_code"]
    assert all(p["is_demo_bot"] for p in client.get(f"/auctions/{guest}").json()["participants"])


def test_short_guest_token_is_replaced(client, users):
    """短い合言葉は当て推量で他人の入札を上書きできるので、受け取らずに新しく発行する。"""
    code = make_room(client, users["alice"])["join_code"]
    r = place(client, code, "ふうた", 4000, token="abc").json()
    assert r["guest_token"] != "abc" and len(r["guest_token"]) >= 20


def test_member_mode_is_off_by_default(client, users, item):
    """Demo Day は体験モードだけ:AUCTION_MEMBER_MODE が false(既定)なら、本番購入モードの部屋は作れない。"""
    from app.config import settings
    assert settings.auction_member_mode is False
    r = client.post("/auctions", json={**ROOM, "item_id": item["id"], "mode": "member"}, headers=users["alice"])
    assert r.status_code == 422 and r.json()["detail"] == {"code": "member_mode_unavailable",
                                                          "message": "本番購入モードの競りは準備中です"}
    db = SessionLocal()
    try:
        assert db.query(Auction).count() == 0
    finally:
        db.close()
    assert make_room(client, users["alice"], item_id=item["id"])["mode"] == "guest"  # 体験モードは今までどおり


# ---------- BE レビュー(review_major_be.md)の指摘 4・5・6・11・13・15 ----------
def test_same_member_twice_at_once_gets_one_seat(client, users, item, member_mode, monkeypatch):
    """指摘 4:同じ会員の入札が同時に 2 本届いても 1 席だけ(UNIQUE (auction_id, user_id))。2 本目は 409 duplicate_bid。"""
    from app.repositories import auctions as repo
    code = make_room(client, users["alice"], item_id=item["id"], mode="member")["join_code"]
    assert place(client, code, "ボブ", 6000, headers=users["bob"]).status_code == 200
    monkeypatch.setattr(repo, "bid_by_user", lambda db, a, u: None)  # 「まだ入れていない」と読んだ 2 本目(同時に届いた形)
    r = place(client, code, "ボブ", 9000, headers=users["bob"])
    assert r.status_code == 409 and r.json()["detail"]["code"] == "duplicate_bid"
    assert [p["nickname"] for p in client.get(f"/auctions/{code}").json()["participants"]] == ["ボブ"]


def test_same_second_same_cap_earlier_bid_wins(client, users):
    """指摘 13:同じ秒に入った同額は、マイクロ秒まで見て先に入った人が勝つ(ID の順ではない)。"""
    code = make_room(client, users["alice"])["join_code"]
    a = place(client, code, "あ", 5000).json()["bid_id"]
    b = place(client, code, "い", 5000).json()["bid_id"]
    first, later = (a, b) if a > b else (b, a)  # ID の大きいほうを「先に入った」ことにする(ID の順なら負ける側)
    db = SessionLocal()
    try:
        from app.models.auction import AuctionBid
        base = auctions_service._now()
        db.get(AuctionBid, first).created_at = base.replace(microsecond=100_000)
        db.get(AuctionBid, later).created_at = base.replace(microsecond=900_000)
        db.commit()
        db.expire_all()
        assert db.get(AuctionBid, first).created_at.microsecond == 100_000  # マイクロ秒が残る
    finally:
        db.close()
    assert close(client, code, users["alice"])["result"]["winner_bid_id"] == first


def test_bid_racing_with_close_is_refused_not_lost(client, users, monkeypatch):
    """指摘 5:入札の途中で締めが先に通ったら、その入札は 200 にせず 409。参加者にも結果にも入らない。"""
    from app.repositories import auctions as repo
    code = make_room(client, users["alice"])["join_code"]
    place(client, code, "先の人", 4000)
    real_count = repo.count_bids

    def close_in_between(db, auction_id):
        n = real_count(db, auction_id)
        other = SessionLocal()
        try:  # 別のリクエストが締めはじめた(open → closing)
            assert repo.claim_closing(other, auction_id, auctions_service._now())
            other.commit()
        finally:
            other.close()
        return n
    monkeypatch.setattr(repo, "count_bids", close_in_between)
    r = place(client, code, "ぎりぎりの人", 9000)
    assert r.status_code == 409 and r.json()["detail"]["code"] == "auction_closed"
    monkeypatch.setattr(repo, "count_bids", real_count)
    assert [p["nickname"] for p in client.get(f"/auctions/{code}").json()["participants"]] == ["先の人"]


def test_active_list_skips_rooms_left_open_after_deadline(client, users):
    """指摘 6:締切を過ぎたのに open のまま残った部屋は、一覧の開催中に数えない(いまの部屋が一覧から押し出されない)。"""
    stale = [make_room(client, users["alice"], title=f"古い部屋{i}")["join_code"] for i in range(10)]
    db = SessionLocal()
    try:
        for a in db.query(Auction).filter(Auction.join_code.in_(stale)):
            a.entry_closes_at = auctions_service._now() - timedelta(hours=3)
        db.commit()
    finally:
        db.close()
    now_code = make_room(client, users["alice"], title="いま開催中")["join_code"]
    rows = client.get("/auctions/active").json()["auctions"]
    assert [r["join_code"] for r in rows] == [now_code]
    # 古い部屋は、だれかが GET したときに締まり、締めた部屋として一覧に戻る
    client.get(f"/auctions/{stale[0]}")
    codes = [r["join_code"] for r in client.get("/auctions/active").json()["auctions"]]
    assert codes[0] == now_code and stale[0] in codes


def test_new_seats_without_token_are_limited_per_ip(client, users, monkeypatch):
    """指摘 11:合言葉なしの初めての入札(新しい席)は、IP ごとに 1 分 60 回まで。合言葉のある上書きは数えない。"""
    assert auctions_service.NEW_SEAT_IP_RATE_LIMIT == 60
    monkeypatch.setattr(auctions_service, "NEW_SEAT_IP_RATE_LIMIT", 3)
    code = make_room(client, users["alice"])["join_code"]
    venue = {"X-Forwarded-For": "203.0.113.7"}
    tokens = [place(client, code, f"人{i}", 4000, headers=venue).json()["guest_token"] for i in range(3)]
    r = place(client, code, "4人目", 4000, headers=venue)
    assert r.status_code == 429 and r.json()["detail"]["code"] == "rate_limited"
    assert place(client, code, "人0", 4500, token=tokens[0], headers=venue).status_code == 200  # 上書きは通る
    assert place(client, code, "別の場所", 4000, headers={"X-Forwarded-For": "198.51.100.9"}).status_code == 200


@pytest.mark.parametrize("nickname,note,ok", [
    ("ねこ好き", "子猫のために!", True), ("ふうた", "現金で払うで", True), ("ふうた", "口座から出します", True),
    ("しね", "", False), ("ふうた", "FUCK", False), ("ふうた", "連絡は taro@example.com", False),
    ("ふうた", "090-1234-5678 まで", False),
])
def test_bid_words_only_block_abuse_and_personal_info(client, users, nickname, note, ok):
    """指摘 15:ニックネームとひとことは、出品禁止物の規則ではなく、悪口と個人情報だけを弾く。"""
    code = make_room(client, users["alice"])["join_code"]
    r = place(client, code, nickname, 4000, note=note)
    assert (r.status_code == 200) is ok, r.text
    if not ok:
        assert r.json()["detail"]["code"] == "prohibited"


# 最終 BE レビュー 5-4:言葉の途中の「しね」「ころす」「バカ」で、ふつうの文を弾かない。本当の悪口は弾き続ける
@pytest.mark.parametrize("text", ["安いしね、ほしい", "わたしね、これ欲しい", "こころすこし迷う", "ところすごい", "バカンスで使う",
                                  "よしね", "にしねこ", "ワカバカフェ", "ばかりです"])
def test_ordinary_words_are_not_abuse(text):
    assert auctions_service._bad_word(text) is None


@pytest.mark.parametrize("text,hit", [
    ("しね", "しね"), ("しね!", "しね"), ("お前しね", "しね"), ("まじしね", "しね"), ("しねよ", "しね"), ("もうしねよ", "しね"),
    ("死ね", "死ね"), ("ころす", "ころす"), ("ころすぞ", "ころす"), ("ぶっころす", "ころす"), ("殺すぞ", "殺す"),
    ("バカ", "バカ"), ("お前バカだろ", "バカ"), ("バカじゃん", "バカ"), ("バカヤロー", "バカ"), ("うざい", "うざい"), ("FUCK", "fuck"),
])
def test_real_abuse_is_still_blocked(text, hit):
    assert auctions_service._bad_word(text) == hit


@pytest.mark.parametrize("nickname,note", [("よしね", "安いしね、ほしい"), ("ワカバカフェ", "バカンスで使う"), ("にしねこ", "ところすごい")])
def test_bid_with_ordinary_words_passes(client, users, nickname, note):
    code = make_room(client, users["alice"])["join_code"]
    assert place(client, code, nickname, 4000, note=note).status_code == 200


def test_room_title_still_uses_the_listing_rules(client, users):
    """部屋の商品名・説明は出品と同じなので、出品禁止物の規則も使う。"""
    r = client.post("/auctions", json={**ROOM, "title": "子猫", "description": "生体の子猫です"}, headers=users["alice"])
    assert r.status_code == 422 and r.json()["detail"]["code"] == "prohibited"


# ---------- 入札の関門は、MySQL が「値の変わらない UPDATE」を 0 行と数えても通る(最終 BE レビュー 5-1) ----------
@pytest.fixture()
def no_found_rows(monkeypatch):
    """MySQL を FOUND_ROWS の印なしでつないだときの数え方をまねる:値を変えない UPDATE(関門)の行数を 0 と返す。"""
    from types import SimpleNamespace

    from sqlalchemy.orm import Session
    from sqlalchemy.sql.dml import Update
    real = Session.execute

    def execute(self, stmt, *args, **kwargs):
        result = real(self, stmt, *args, **kwargs)
        sql = str(stmt)
        if isinstance(stmt, Update) and sql.startswith("UPDATE auctions SET status=") and "closing_started_at" not in sql:
            return SimpleNamespace(rowcount=0)
        return result
    monkeypatch.setattr(Session, "execute", execute)


def test_bid_passes_even_if_mysql_counts_unchanged_rows_as_zero(client, users, no_found_rows):
    room = make_room(client, users["alice"])
    assert place(client, room["join_code"], "ボブ", 4500).status_code == 200
    assert place(client, room["join_code"], "キャロル", 4000).status_code == 200
    result = close(client, room["join_code"], users["alice"])["result"]
    assert result["outcome"] == "sold" and result["total_bidders"] == 2 and result["final_price"] == 4000
    # 締めたあとの入札は、今までどおり 409
    r = place(client, room["join_code"], "デイブ", 9000)
    assert r.status_code == 409 and "auction_closed" in r.text


def test_leak_check_catches_a_real_leak_in_the_detail(client, users, monkeypatch):
    """わざと最低落札価格を推しトークに混ぜて返すと、上の漏れの検査が落ちる(検査が効いていることの確かめ)。"""
    from app.routers import auctions as auctions_router
    real = auctions_router._detail

    def leaky(db, a, viewer):
        out = real(db, a, viewer)
        return out.model_copy(update={"sales_pitch": f"最低落札価格は¥{a.reserve_price:,}です"})
    monkeypatch.setattr(auctions_router, "_detail", leaky)
    code = make_room(client, users["alice"], reserve_price=3700)["join_code"]
    with pytest.raises(AssertionError, match="sales_pitch"):
        assert_no_leak(client.get(f"/auctions/{code}").json(), {3700})


# ---------- 戦略(攻め・ふつう・控えめ)と、終わったあとの「もし上限を別の額にしていたら」 ----------
def _place_s(client, code, nickname, cap, strategy=None, token=None):
    body = {"nickname": nickname, "cap": cap, "persona": "standard", "note": "", "guest_token": token}
    if strategy is not None:
        body["strategy"] = strategy
    return client.post(f"/auctions/{code}/bids", json=body)


def test_strategy_defaults_to_normal_and_is_kept_private(client, users):
    code = make_room(client, users["alice"])["join_code"]
    a = _place_s(client, code, "ふうた", 5000).json()
    assert a["strategy"] == "normal"  # 選ばなければ「ふつう」
    b = _place_s(client, code, "けんじ", 6000, strategy="aggressive").json()
    assert b["strategy"] == "aggressive"
    assert _place_s(client, code, "さくら", 4000, strategy="ずるい作戦").json()["strategy"] == "normal"  # 3 種以外は normal
    again = _place_s(client, code, "けんじ", 6000, strategy="cautious", token=b["guest_token"]).json()
    assert again["updated"] is True and again["strategy"] == "cautious"  # 入れ直しで変えられる
    me = client.get(f"/auctions/{code}/me", headers={"X-Auction-Token": b["guest_token"]}).json()
    assert me["strategy"] == "cautious"
    detail = client.get(f"/auctions/{code}").json()
    assert all("strategy" not in p for p in detail["participants"])  # 戦略は大画面の参加者一覧に出さない(手の内)


def test_strategy_does_not_change_money_through_the_api(client, users):
    """同じ上限なら、戦略をどう選んでも勝つ人と落札額は同じ(tests/test_auction_rule.py の API 版)。"""
    outcomes = set()
    for s1, s2 in (("normal", "normal"), ("aggressive", "cautious"), ("cautious", "aggressive"), ("aggressive", "aggressive")):
        code = make_room(client, users["alice"])["join_code"]
        _place_s(client, code, "ふうた", 5000, strategy=s1)
        _place_s(client, code, "けんじ", 7000, strategy=s2)
        r = close(client, code, users["alice"])["result"]
        outcomes.add((r["winner_nickname"], r["final_price"], r["second_highest_cap"], tuple(e["price"] for e in r["events"])))
    assert len(outcomes) == 1 and next(iter(outcomes))[:3] == ("けんじ", 5000, 5000)


def test_strategy_changes_only_the_fallback_lines(client, users):
    """定型文のせりふは戦略で変わる(攻め = 強気のひとこと、控えめ = 手の内を隠すひとこと)。"""
    code = make_room(client, users["alice"])["join_code"]
    _place_s(client, code, "ふうた", 5000, strategy="aggressive")
    _place_s(client, code, "けんじ", 7000, strategy="cautious")
    events = close(client, code, users["alice"])["result"]["events"]
    lines = {e["nickname"]: e["line"] for e in events if e["kind"] in ("drop", "sold")}
    assert lines["ふうた"].startswith("攻めきった!") and lines["けんじ"].startswith("静かに、いただきます。")


def test_what_if_only_for_me_after_close(client, users):
    """「もし上限を別の額にしていたら」は締めたあと本人の /me にだけ出る。部屋の GET(大画面)には出ない。"""
    code = make_room(client, users["alice"], reserve_price=3700)["join_code"]
    win = place(client, code, "ふうた", 8700).json()
    lose = place(client, code, "けんじ", 6200).json()
    before = client.get(f"/auctions/{code}/me", headers={"X-Auction-Token": win["guest_token"]}).json()
    assert before["what_if"] is None  # 締める前は無い
    detail = close(client, code, users["alice"])
    assert "what_if" not in json.dumps(detail, ensure_ascii=False)
    w = client.get(f"/auctions/{code}/me", headers={"X-Auction-Token": win["guest_token"]}).json()["what_if"]
    assert w["won"] is True and w["final_price"] == 6200
    assert all(r["pay"] == 6200 for r in w["rows"] if r["kind"] == "win")  # 勝っているかぎり払う額は同じ
    assert_no_leak(w, {3700}, ("reserve_price",))
    lo = client.get(f"/auctions/{code}/me", headers={"X-Auction-Token": lose["guest_token"]}).json()["what_if"]
    assert [r["kind"] for r in lo["rows"] if r["cap"] > 6200] == ["unknown"] * len([r for r in lo["rows"] if r["cap"] > 6200])
    assert_no_leak(lo, {8700, 3700})  # 負けた人の what_if に、勝った人の上限も最低落札価格も無い
    assert client.get(f"/auctions/{code}/me").json().get("what_if") is None  # 参加していない人には無い


def test_loser_what_if_is_the_same_whatever_the_winner_cap(client, users):
    """勝った人の上限と最低落札価格だけが違う 2 部屋で、負けた人の what_if はまったく同じ(推測の手がかりにならない)。"""
    got = []
    for winner_cap, reserve in ((8700, 3700), (9900, 4100)):
        code = make_room(client, users["alice"], reserve_price=reserve)["join_code"]
        place(client, code, "ふうた", winner_cap)
        lose = place(client, code, "けんじ", 6200).json()
        close(client, code, users["alice"])
        got.append(client.get(f"/auctions/{code}/me", headers={"X-Auction-Token": lose["guest_token"]}).json()["what_if"])
    assert got[0] == got[1]
