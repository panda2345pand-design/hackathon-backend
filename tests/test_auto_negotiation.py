"""AI 同士の価格交渉のテスト:最低価格の設定と非公開、交渉 → 合意額での購入、回数の上限、せりふ(Gemini / 定型文)。"""
import inspect
import json
import re
import time
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.db import SessionLocal
from app.models.entities import Negotiation, Offer, Order
from app.services import ai, negotiation_rule
from tests.conftest import ITEM, auth
from tests.leaks import assert_no_leak

# 出品 5,000 円・最低 4,000 円。上限 4,500 円なら必ず合意する(合意額は 4,000〜4,500 円。歩み寄る幅は交渉ごとに変わる)
NEGOTIABLE = {**ITEM, "min_price": 4000}


def _create(client, users, **over) -> dict:
    r = client.post("/items", json={**NEGOTIABLE, **over}, headers=users["alice"])
    assert r.status_code == 201, r.text
    return r.json()


def _negotiate(client, who, item_id, max_price):
    return client.post(f"/items/{item_id}/auto-negotiate", json={"max_price": max_price}, headers=who)


def _code(r) -> str:
    return r.json()["detail"]["code"]


# ---------- 最低価格(min_price)の設定 ----------
def test_min_price_validation_on_create(client, users):
    for bad in (0, -1, 5001):
        r = client.post("/items", json={**ITEM, "min_price": bad}, headers=users["alice"])
        assert r.status_code == 422 and _code(r) == "invalid_min_price", bad
    assert client.get("/items").json()["total"] == 0  # 1 件も保存されていない
    assert _create(client, users, min_price=5000)["min_price"] == 5000  # 出品価格と同じ(値下げしない)は可
    assert _create(client, users, min_price=1)["min_price"] == 1
    plain = client.post("/items", json=ITEM, headers=users["alice"]).json()  # 指定しなければ自動交渉なし(今までどおり)
    assert plain["min_price"] is None and plain["auto_negotiation"] is False


def test_min_price_is_visible_only_to_the_seller(client, users):
    item = _create(client, users)
    assert item["min_price"] == 4000 and item["auto_negotiation"] is True  # POST /items の返り値(出品者本人)
    url = f"/items/{item['id']}"
    assert client.get(url, headers=users["alice"]).json()["min_price"] == 4000
    for headers in (users["bob"], {}, {"Authorization": "Bearer nonsense"}, auth("not-registered")):
        r = client.get(url, headers=headers)  # ほかの人・未ログイン・正しくないトークン:読めるが、最低価格は必ず null
        assert r.status_code == 200 and r.json()["min_price"] is None and r.json()["auto_negotiation"] is True, headers
    # 一覧には「自動交渉できるか」だけが出て、金額の項目そのものが無い
    for listing in (client.get("/items").json()["items"], client.get("/me/items", headers=users["alice"]).json()["items"]):
        assert listing[0]["auto_negotiation"] is True and "min_price" not in listing[0]


def test_patch_min_price(client, users, item):
    url = f"/items/{item['id']}/min-price"
    assert client.patch(url, json={"min_price": 4000}).status_code == 401
    r = client.patch(url, json={"min_price": 4000}, headers=users["bob"])
    assert r.status_code == 403 and _code(r) == "not_seller"
    assert client.patch("/items/no-such-id/min-price", json={"min_price": 4000}, headers=users["alice"]).status_code == 404
    for bad in (0, 5001):
        r = client.patch(url, json={"min_price": bad}, headers=users["alice"])
        assert r.status_code == 422 and _code(r) == "invalid_min_price"
    assert client.patch(url, json={}, headers=users["alice"]).status_code == 422  # min_price は必須(null は明示して送る)

    r = client.patch(url, json={"min_price": 4000}, headers=users["alice"])
    assert r.status_code == 200 and r.json()["min_price"] == 4000 and r.json()["auto_negotiation"] is True
    assert r.json()["id"] == item["id"] and r.json()["title"] == ITEM["title"]  # 返り値は商品詳細
    assert client.get(f"/items/{item['id']}", headers=users["bob"]).json()["min_price"] is None
    r = client.patch(url, json={"min_price": None}, headers=users["alice"])  # null = 自動交渉をやめる
    assert r.json()["min_price"] is None and r.json()["auto_negotiation"] is False


def test_auto_negotiation_flag_is_false_after_sold(client, users):
    item = _create(client, users)
    client.post(f"/items/{item['id']}/purchase", headers=users["bob"])
    assert client.get(f"/items/{item['id']}").json()["auto_negotiation"] is False
    assert client.get(f"/items/{item['id']}", headers=users["alice"]).json()["min_price"] == 4000  # 出品者には設定値が見える


# ---------- 交渉 ----------
def test_agreed_then_purchase_at_agreed_price(client, users):
    item = _create(client, users)
    r = _negotiate(client, users["bob"], item["id"], 4500)
    assert r.status_code == 200, r.text
    n = r.json()
    agreed = n["agreed_price"]
    assert n["outcome"] == "agreed" and 4000 <= agreed <= 4500 and n["list_price"] == 5000 and n["max_price"] == 4500
    assert n["item_id"] == item["id"] and len(n["id"]) == 36 and n["created_at"] and n["source"] == "fallback" and n["rule"]
    assert [x["round"] for x in n["rounds"]] == list(range(1, len(n["rounds"]) + 1)) and 1 <= len(n["rounds"]) <= 4
    assert all(x["buyer_offer"] <= 4500 and x["seller_ask"] >= 4000 for x in n["rounds"])
    for x in n["rounds"]:  # せりふには、その往復の金額が入っている
        assert f"¥{x['buyer_offer']:,}" in x["buyer_message"] and f"¥{x['seller_ask']:,}" in x["seller_message"]
    assert "min_price" not in n and "floor" not in n  # 売り手の最低価格という項目は、返り値に無い
    # 返り値の項目はこれで全部。買い手の得(上限 − 合意額)は、画面が max_price と agreed_price から出す。
    # 2 人の得の合計(上限 − 最低価格)や分け方の割合は入れない(上限を知っている買い手が、最低価格を引き算で出せる)
    # persona(買い手 AI のキャラ。口調だけ)は 2026-12-12 に足した。省略したときは standard
    assert set(n) == {"id", "item_id", "outcome", "agreed_price", "list_price", "max_price", "rounds", "offer_id", "source", "rule",
                      "ai_inputs", "created_at", "buyer", "persona", "pace"}
    assert n["persona"] == "standard" and n["pace"] == "balanced"
    assert set(n["rounds"][0]) == {"round", "buyer_offer", "buyer_message", "seller_ask", "seller_message"}

    # 合意と同時に、承諾済みの交渉(offers)が合意額で作られている
    offers = client.get("/me/offers", headers=users["bob"]).json()["offers"]
    assert len(offers) == 1 and offers[0]["id"] == n["offer_id"]
    assert offers[0]["status"] == "accepted" and offers[0]["amount"] == agreed

    # 既存の購入が、合意額で通る。DB の orders.price も合意額
    order = client.post(f"/items/{item['id']}/purchase", headers=users["bob"])
    assert order.status_code == 201 and order.json()["price"] == agreed
    with SessionLocal() as db:
        assert db.scalar(select(Order.price).where(Order.item_id == item["id"])) == agreed


def test_other_buyer_still_pays_list_price(client, users):
    item = _create(client, users)
    assert _negotiate(client, users["bob"], item["id"], 4500).json()["outcome"] == "agreed"
    assert client.post(f"/items/{item['id']}/purchase", headers=users["carol"]).json()["price"] == 5000


def test_max_at_list_price_agrees_at_list_price(client, users):
    item = _create(client, users)
    n = _negotiate(client, users["bob"], item["id"], 9_000_000).json()
    assert n["outcome"] == "agreed" and n["agreed_price"] == 5000 and len(n["rounds"]) == 1
    assert client.post(f"/items/{item['id']}/purchase", headers=users["bob"]).json()["price"] == 5000


def test_no_deal_then_retry_and_limit(client, users):
    item = _create(client, users)
    n = _negotiate(client, users["bob"], item["id"], 3000).json()
    assert n["outcome"] == "no_deal" and n["agreed_price"] is None and n["offer_id"] is None and len(n["rounds"]) == 4
    assert all(x["seller_ask"] > 4000 for x in n["rounds"])  # 最低価格そのものは出ない
    # 買い手の上限 ¥3,000 そのものも、どの往復の提示にも出ない(2026-12-08 までは 4 往復目の提示が上限だった。出品者は記録でこれを見られる)
    assert all(x["buyer_offer"] < 3000 for x in n["rounds"]) and n["rounds"][2]["buyer_offer"] < n["rounds"][3]["buyer_offer"]
    seen_by_seller = client.get(f"/items/{item['id']}/negotiations", headers=users["alice"]).json()
    assert_no_leak(seen_by_seller, {3000})  # 出品者の記録に買い手の上限が無い(UUID・時刻の中の数字は見ない。tests/leaks.py)
    assert_no_leak(n, {4000})  # 最低価格は買い手にも出ない
    assert client.get("/me/offers", headers=users["bob"]).json()["offers"] == []  # 不成立では offers を作らない

    item = _create(client, users)  # 回数の上限:1 商品につき 1 人 5 回まで
    for i in range(5):
        assert _negotiate(client, users["bob"], item["id"], 3000 + i).json()["outcome"] == "no_deal"
    r = _negotiate(client, users["bob"], item["id"], 4500)
    assert r.status_code == 429 and _code(r) == "too_many_negotiations"
    assert _negotiate(client, users["carol"], item["id"], 4500).status_code == 200  # ほかの買い手は別に数える
    other = _create(client, users)  # ほかの商品も別に数える
    assert _negotiate(client, users["bob"], other["id"], 4500).status_code == 200


def test_retry_after_no_deal_can_agree(client, users):
    item = _create(client, users)
    assert _negotiate(client, users["bob"], item["id"], 3900).json()["outcome"] == "no_deal"
    assert _negotiate(client, users["bob"], item["id"], 4000).json()["agreed_price"] == 4000


def test_errors(client, users, item):
    assert client.post(f"/items/{item['id']}/auto-negotiate", json={"max_price": 4500}).status_code == 401
    assert _negotiate(client, users["bob"], "no-such-id", 4500).status_code == 404
    assert _negotiate(client, users["bob"], item["id"], 0).status_code == 422  # 1 以上
    r = _negotiate(client, users["bob"], item["id"], 4500)  # item は最低価格なし
    assert r.status_code == 409 and _code(r) == "auto_negotiation_disabled"

    negotiable = _create(client, users)
    r = _negotiate(client, users["alice"], negotiable["id"], 4500)
    assert r.status_code == 403 and _code(r) == "own_item"
    assert _negotiate(client, users["bob"], negotiable["id"], 4500).status_code == 200
    r = _negotiate(client, users["bob"], negotiable["id"], 4800)  # 合意済みなら、やり直せない
    assert r.status_code == 409 and _code(r) == "already_agreed"
    client.post(f"/items/{negotiable['id']}/purchase", headers=users["bob"])
    r = _negotiate(client, users["carol"], negotiable["id"], 4500)
    assert r.status_code == 409 and _code(r) == "sold_out"


def test_already_agreed_also_covers_offer_accepted_by_seller(client, users):
    """出品者が手で承諾した交渉がある買い手も、AI 同士の交渉は始められない(合意額が 2 つにならないように)。"""
    item = _create(client, users)
    oid = client.post(f"/items/{item['id']}/offers", json={"amount": 4200}, headers=users["bob"]).json()["id"]
    client.post(f"/offers/{oid}/accept", headers=users["alice"])
    r = _negotiate(client, users["bob"], item["id"], 4500)
    assert r.status_code == 409 and _code(r) == "already_agreed"


def test_sold_while_waiting_for_gemini(client, users, monkeypatch):
    """せりふを待っている間にほかの人が買ったら、合意を作らずに 409 を返す。"""
    item = _create(client, users)

    def slow_messages(title, rounds, outcome, agreed_price):
        assert client.post(f"/items/{item['id']}/purchase", headers=users["carol"]).status_code == 201
        return ai._fallback_messages(rounds, agreed_price), "fallback"

    monkeypatch.setattr(ai, "negotiation_messages", slow_messages)
    r = _negotiate(client, users["bob"], item["id"], 4500)
    assert r.status_code == 409 and _code(r) == "sold_out"
    with SessionLocal() as db:
        assert db.scalars(select(Negotiation)).all() == [] and db.scalars(select(Offer)).all() == []


# ---------- 記録の一覧と、相手の限度額を見せないこと ----------
def test_negotiation_list_and_privacy(client, users):
    item = _create(client, users)
    url = f"/items/{item['id']}/negotiations"
    assert client.get(url).status_code == 401
    _negotiate(client, users["bob"], item["id"], 3000)
    _negotiate(client, users["bob"], item["id"], 4500)
    _negotiate(client, users["carol"], item["id"], 4100)

    seller = client.get(url, headers=users["alice"]).json()["negotiations"]  # 出品者:全員の記録。買い手の上限は null
    assert len(seller) == 3 and all(n["max_price"] is None for n in seller)
    assert [n["buyer"]["name"] for n in seller] == ["キャロル", "ボブ", "ボブ"]  # 新しい順
    assert set(seller[0]["buyer"]) == {"id", "name"}

    bob = client.get(url, headers=users["bob"]).json()["negotiations"]  # 買い手:自分の記録だけ。自分の上限は見える
    assert [n["max_price"] for n in bob] == [4500, 3000] and [n["outcome"] for n in bob] == ["agreed", "no_deal"]
    assert all(n["buyer"]["name"] == "ボブ" for n in bob)
    assert client.get(url, headers=auth("alice")).status_code == 200
    client.post("/auth/register", json={"name": "デイブ"}, headers=auth("dave"))
    assert client.get(url, headers=auth("dave")).json() == {"negotiations": []}  # 関係ない人には何も出ない


def test_seller_is_notified_only_on_agreement(client, users):
    item = _create(client, users)
    _negotiate(client, users["bob"], item["id"], 3000)
    assert client.get("/me/notifications", headers=users["alice"]).json()["unread_count"] == 0
    agreed = _negotiate(client, users["bob"], item["id"], 4500).json()["agreed_price"]
    notes = client.get("/me/notifications", headers=users["alice"]).json()["notifications"]
    assert [n["type"] for n in notes] == ["auto_negotiation_agreed"]
    assert f"¥{agreed:,}" in notes[0]["message"] and "Nike running shoes" in notes[0]["message"] and notes[0]["item_id"] == item["id"]
    # 出品者本人の得(合意額 − 最低価格 ¥4,000)が、お知らせに入っている。最低価格を書くのは、出品者に届くこのお知らせだけ
    gain = f"より ¥{agreed - 4000:,} 高い金額です" if agreed > 4000 else "ちょうどの金額です"
    assert notes[0]["message"].endswith(f"(あなたが入れた最低価格 ¥4,000 {gain})")
    assert client.get("/me/notifications", headers=users["bob"]).json() == {"unread_count": 0, "notifications": []}  # 買い手には届かない


# ---------- せりふ(Gemini / 定型文)----------
# 2 往復目に ¥4,300 で合意した記録(合意した往復は、買い手の提示 = 売り手の提示 = 合意額)
ROUNDS = [{"round": 1, "buyer_offer": 3900, "seller_ask": 4800}, {"round": 2, "buyer_offer": 4300, "seller_ask": 4300}]


def _gemini_answer(rounds, buyer="{b}円でお願いできますか。", seller="{s}円ならお譲りできます。"):
    return {"rounds": [{"round": r["round"], "buyer_message": buyer.format(b=r["buyer_offer"]),
                        "seller_message": seller.format(s=f"{r['seller_ask']:,}")} for r in rounds]}


def test_gemini_messages_are_used_and_the_prompt_has_no_limits(client, users, monkeypatch):
    prompts = []
    rounds = [{"round": i + 1, "buyer_offer": b, "seller_ask": s} for i, (b, s) in enumerate([(3800, 4800), (4000, 4500), (4300, 4300)])]
    # 歩み寄る幅は交渉ごとに変わるので、このテストでは規則の結果を固定する(見たいのは Gemini とのやりとり)
    monkeypatch.setattr(negotiation_rule, "negotiate",
                        lambda price, floor, max_price, seed, pace=None: {"outcome": "agreed", "agreed_price": 4300, "rounds": rounds})

    def fake_ask(prompt, **_):
        prompts.append(prompt)
        return _gemini_answer(rounds)

    item = _create(client, users)  # 出品時の禁止物チェックも Gemini を使うので、出品してから差し替える
    monkeypatch.setattr(ai, "_ask_json", fake_ask)
    n = _negotiate(client, users["bob"], item["id"], 4500).json()
    assert n["source"] == "gemini" and n["rounds"][0]["buyer_message"] == "¥3,800でお願いできますか。"  # 金額は画面と同じ形に直して使う
    assert n["agreed_price"] == 4300  # 金額は規則が決める(Gemini の返事には左右されない)
    assert len(prompts) == 1  # 会話全体で 1 回だけ呼ぶ
    # Gemini には、限度額であることを伝えない(「最低価格」「上限」という言葉を渡さない)
    assert ITEM["title"] in prompts[0] and "最低価格" not in prompts[0] and "上限" not in prompts[0] and "min_price" not in prompts[0]


def test_last_round_buyer_offers_the_agreed_price_and_seller_accepts(monkeypatch):
    """4 往復目で合意するときの流れ:買い手の AI が合意額を出し、売り手の AI がその金額で受ける。買い手の上限はせりふにも記録にも出ない。"""
    result = negotiation_rule.negotiate(price=4000, floor=3200, max_price=3600, seed=3)  # 4 往復目に ¥3,400 で合意する種
    rounds = result["rounds"]
    assert result["agreed_price"] == 3400 and rounds[3] == {"round": 4, "buyer_offer": 3400, "seller_ask": 3400}
    messages = ai._fallback_messages(rounds, 3400)
    assert messages[3] == {"buyer_message": "¥3,400でいかがでしょうか。ご検討をお願いします。",
                           "seller_message": "わかりました。¥3,400でお譲りします。"}
    assert not any("3,600" in m["buyer_message"] + m["seller_message"] or "上限" in m["buyer_message"] for m in messages)

    prompts = []
    monkeypatch.setattr(ai, "_ask_json", lambda prompt, **_: prompts.append(prompt) or _gemini_answer(rounds))
    assert ai.negotiation_messages("本", rounds, "agreed", 3400)[1] == "gemini"
    assert "買い手が出した金額を売り手がそのまま受ける" in prompts[0]  # Gemini にも同じ流れで書かせる
    assert "3600" not in prompts[0] and "3,600" not in prompts[0]  # 上限も最低価格も渡さない
    assert "上限" not in prompts[0] and "最低価格" not in prompts[0]


def test_messages_fall_back_when_gemini_answer_is_wrong(monkeypatch):
    good = _gemini_answer(ROUNDS)
    wrong_answers = [
        None,                                                    # Gemini が使えない
        {},                                                      # 形が違う
        {"rounds": good["rounds"][:1]},                          # 往復の数が違う
        {"rounds": [good["rounds"][0], "x"]},                    # 要素が辞書でない
        {"rounds": [good["rounds"][0], {"buyer_message": "4300円で。"}]},  # せりふが欠けている
        _gemini_answer(ROUNDS, buyer="もう少し安くなりませんか。"),          # 金額が入っていない
        _gemini_answer(ROUNDS, seller="{s}円です。" + "あ" * 80),            # 長すぎる
    ]
    for answer in wrong_answers:
        monkeypatch.setattr(ai, "_ask_json", lambda prompt, a=answer, **_: a)
        messages, source = ai.negotiation_messages("本", ROUNDS, "agreed", 4300)
        assert source == "fallback" and len(messages) == 2, answer
    monkeypatch.setattr(ai, "_ask_json", lambda prompt, **_: _gemini_answer(ROUNDS, buyer="{b}円でいかがですか"))
    assert ai.negotiation_messages("本", ROUNDS, "agreed", 4300)[1] == "gemini"
    # 別の金額の一部として入っているだけなら、金額が入っているとは数えない(¥14,300 は ¥4,300 ではない)
    monkeypatch.setattr(ai, "_ask_json", lambda prompt, **_: _gemini_answer(ROUNDS, seller="1{s}円でいかがでしょうか。"))
    assert ai.negotiation_messages("本", ROUNDS, "agreed", 4300)[1] == "fallback"


# ---------- Gemini が遅いとき(AI 交渉だけ、最初から数えて 10 秒であきらめる) ----------
def _slow_gemini(monkeypatch, client, users, seconds, give_up):
    """商品を出品してから、Gemini につながっていて 1 回の呼び出しに seconds 秒かかることにする(返事そのものは正しい)。
    テストを速くするため、あきらめるまでの時間は give_up 秒に縮める。返り値は (商品, 規則が決めた往復)。"""
    rounds = [{"round": i + 1, "buyer_offer": b, "seller_ask": s} for i, (b, s) in enumerate([(3800, 4800), (4000, 4500), (4300, 4300)])]
    monkeypatch.setattr(negotiation_rule, "negotiate",
                        lambda price, floor, max_price, seed, pace=None: {"outcome": "agreed", "agreed_price": 4300, "rounds": rounds})
    item = _create(client, users)  # 出品時の禁止物チェックも Gemini を使うので、出品してから差し替える

    def generate(prompt):
        time.sleep(seconds)
        return SimpleNamespace(text=json.dumps(_gemini_answer(rounds)))

    monkeypatch.setattr(ai, "_gemini", lambda: object())
    monkeypatch.setattr(ai, "_generate", generate)
    monkeypatch.setattr(ai, "HEDGE_AFTER_SECONDS", 0.1)
    monkeypatch.setattr(ai, "NEGOTIATION_GIVE_UP_SECONDS", give_up)
    return item, rounds


def test_negotiation_gives_up_on_a_slow_gemini_and_uses_the_fixed_lines(client, users, monkeypatch):
    """Gemini が打ち切りまでに返らなければ、待ち切らずに定型のせりふで返す(source=fallback)。金額と結果は規則のまま。"""
    assert ai.NEGOTIATION_GIVE_UP_SECONDS == 10.0
    item, rounds = _slow_gemini(monkeypatch, client, users, seconds=1.5, give_up=0.4)
    t0 = time.monotonic()
    r = _negotiate(client, users["bob"], item["id"], 4500)
    waited = time.monotonic() - t0
    n = r.json()
    assert r.status_code == 200 and n["source"] == "fallback" and n["outcome"] == "agreed" and n["agreed_price"] == 4300
    fixed = ai._fallback_messages(rounds, 4300)
    assert [(x["buyer_message"], x["seller_message"]) for x in n["rounds"]] == [(m["buyer_message"], m["seller_message"]) for m in fixed]
    assert 0.4 <= waited < 1.2  # 1.5 秒かかる Gemini(2 本)を待ち切っていない


def test_negotiation_uses_gemini_lines_that_arrive_before_the_give_up(client, users, monkeypatch):
    item, _ = _slow_gemini(monkeypatch, client, users, seconds=0.3, give_up=3.0)
    n = _negotiate(client, users["bob"], item["id"], 4500).json()
    assert n["source"] == "gemini" and n["rounds"][0]["buyer_message"] == "¥3,800でお願いできますか。" and n["agreed_price"] == 4300


def test_fallback_messages_are_short_and_deterministic():
    big = [{"round": r, "buyer_offer": 9_999_998, "seller_ask": 9_999_999} for r in (1, 2, 3, 4)]
    moving = [{"round": r, "buyer_offer": 9_999_000 + r * 100, "seller_ask": 9_999_999 - r * 100} for r in (1, 2, 3, 4)]
    cases = [(big, None), (big[:3] + [{"round": 4, "buyer_offer": 9_999_999, "seller_ask": 9_999_999}], 9_999_999), (moving, None),
             (moving[:3] + [{"round": 4, "buyer_offer": 9_999_500, "seller_ask": 9_999_500}], 9_999_500),
             (ROUNDS, 4300), ([{"round": 1, "buyer_offer": 5000, "seller_ask": 5000}], 5000)]
    for rounds, agreed in cases:
        messages = ai._fallback_messages(rounds, agreed)
        assert messages == ai._fallback_messages(rounds, agreed)
        for r, m in zip(rounds, messages):
            assert len(m["buyer_message"]) <= ai.MESSAGE_CHARS and len(m["seller_message"]) <= ai.MESSAGE_CHARS, m
            assert f"¥{r['buyer_offer']:,}" in m["buyer_message"] and f"¥{r['seller_ask']:,}" in m["seller_message"]
    assert "¥4,300" in ai._fallback_messages(ROUNDS, 4300)[-1]["seller_message"]  # 合意した往復では合意額も言う
    assert "見送ります" in ai._fallback_messages(big, None)[-1]["seller_message"]  # 不成立の最後は、見送る言い方で終える
    for rounds, agreed in cases:  # 限度額の名前(上限・最低価格)は言わない。金額を動かした往復では、その金額が限度だと分かる言い方もしない
        for m, (buyer_moved, seller_moved) in zip(ai._fallback_messages(rounds, agreed), ai._moved(rounds)):
            text = m["buyer_message"] + m["seller_message"]
            assert not any(w in text for w in ("上限", "最低", "より下げ", "まで下げ", "までお下げ", "精一杯", "までしか", "まででしたら")), text
            assert not buyer_moved or "難しい" not in m["buyer_message"], m
    # 同じ金額をくり返した買い手は「これ以上は難しい」と言う。ただし、そのあとで金額が上がる交渉(2 つ目の組)では言わない
    assert ["これ以上は難しい" in m["buyer_message"] for m in ai._fallback_messages(*cases[0])] == [False, True, True, True]
    assert not any("難しい" in m["buyer_message"] for m in ai._fallback_messages(*cases[1]))


def _lines(price, floor, max_price, seed):
    result = negotiation_rule.negotiate(price, floor, max_price, seed)
    return result, ai._fallback_messages(result["rounds"], result["agreed_price"])


def test_fallback_lines_follow_what_happened_in_each_round():
    """定型文は「動いた / 動けない / 合意 / 不成立」で分かれる。
    2026-12-07 の夜までは往復の番号だけで文を決めていたので、同じ金額をくり返しながら「もう少し歩み寄って」と言っていた。"""
    # 両方が毎往復動いて、届かずに不成立(試し台の「不成立になる例」)
    result, messages = _lines(5000, 4200, 3900, 2)
    assert [(r["buyer_offer"], r["seller_ask"]) for r in result["rounds"]] == [(3400, 5000), (3500, 4800), (3700, 4600), (3800, 4300)]
    assert [m["buyer_message"] for m in messages] == [
        "はじめまして。¥3,400でお譲りいただけないでしょうか。", "では、¥3,500ではいかがでしょうか。",
        "もう少し上げて、¥3,700ではいかがでしょうか。", "最後に、¥3,800ではいかがでしょうか。"]  # 上限 ¥3,900 そのものは出さない
    assert [m["seller_message"] for m in messages] == [
        "ご提案ありがとうございます。¥5,000でいかがでしょうか。", "もう少し歩み寄って、¥4,800ではいかがでしょうか。",
        "さらにお値下げして、¥4,600ではいかがでしょうか。", "残念ですが、¥4,300でも折り合いませんでしたので、今回は見送ります。"]

    # 売り手が、自分から見せる下限に着いて動かない(出品 ¥1,500・最低 ¥1,400:見せられる金額は ¥1,500 だけ)。
    # 同じ金額をもう一度お願いするだけで、限界だとは言わない。同じ文を 2 回続けない
    result, messages = _lines(1500, 1400, 1000, 0)
    assert [r["seller_ask"] for r in result["rounds"]] == [1500] * 4
    assert [m["seller_message"] for m in messages[1:]] == [
        "¥1,500でお願いできればと思います。", "引き続き、¥1,500でお願いできればと思います。",
        "残念ですが、¥1,500でも折り合いませんでしたので、今回は見送ります。"]

    # 買い手が限度(上限の手前)に着いて動けない(上限 ¥300。上限そのものは出さず、¥200 で止まる)
    result, messages = _lines(3000, 2000, 300, 0)
    assert [r["buyer_offer"] for r in result["rounds"]] == [100, 200, 200, 200]
    assert [m["buyer_message"] for m in messages[2:]] == [
        "¥200でお願いできればと思います。これ以上は難しいです。", "申し訳ありません。¥200から、これ以上は難しいです。"]
    # 同じ買い手が合意できるとき(最低 ¥250):¥200 をくり返したあと、最後の往復で規則が ¥300 を決める。
    # あとで金額が上がるので、くり返す往復で「これ以上は難しい」と言わない(言えば嘘になる)
    result, messages = _lines(400, 250, 300, 0)
    assert [r["buyer_offer"] for r in result["rounds"]] == [100, 200, 200, 300] and result["agreed_price"] == 300
    assert [m["buyer_message"] for m in messages[1:]] == [
        "では、¥200ではいかがでしょうか。", "¥200でお願いできればと思います。", "それでは、¥300でお願いします。"]

    # 合意:最後の往復で売り手が下げて受ける/買い手が売り手の金額まで上げた/同じ金額をくり返していた売り手が最後に下げる/
    # 最後より前の往復で、買い手の提示が売り手の出すはずの金額に届いた(売り手は買い手の提示額で受ける)
    lower = ai._fallback_messages([{"round": 3, "buyer_offer": 3300, "seller_ask": 3700}, {"round": 4, "buyer_offer": 3400, "seller_ask": 3400}], 3400)
    assert lower[-1] == {"buyer_message": "¥3,400でいかがでしょうか。ご検討をお願いします。", "seller_message": "わかりました。¥3,400でお譲りします。"}
    met = ai._fallback_messages([{"round": 3, "buyer_offer": 3300, "seller_ask": 3500}, {"round": 4, "buyer_offer": 3500, "seller_ask": 3500}], 3500)
    assert met[-1] == {"buyer_message": "それでは、¥3,500でお願いします。", "seller_message": "ありがとうございます。¥3,500でお譲りします。"}
    held = [{"round": 2, "buyer_offer": 1000, "seller_ask": 1400}, {"round": 3, "buyer_offer": 1100, "seller_ask": 1400},
            {"round": 4, "buyer_offer": 1300, "seller_ask": 1300}]
    assert [m["seller_message"] for m in ai._fallback_messages(held, 1300)[1:]] == [
        "¥1,400でお願いできればと思います。", "わかりました。最後ですので、¥1,300でお譲りします。"]
    result, messages = _lines(12000, 7000, 10300, 0)  # 3 往復目に、買い手 ¥9,400 が売り手の出すはずの金額に届いた
    assert result["rounds"][-1] == {"round": 3, "buyer_offer": 9400, "seller_ask": 9400}
    assert messages[-1] == {"buyer_message": "¥9,400でいかがでしょうか。ご検討をお願いします。", "seller_message": "ありがとうございます。¥9,400でお譲りします。"}
    assert ai._fallback_messages(ROUNDS, 4300)[-1]["seller_message"] == "ありがとうございます。¥4,300でお譲りします。"


def test_no_line_says_coming_closer_when_the_amount_did_not_move():
    """必ず守る性質:前の往復と同じ金額を出した側のせりふに「歩み寄」が入らない。動いた買い手は「これ以上は難しい」と言わない。
    同じ金額をくり返した買い手も、そのあとで金額が上がる交渉(上限が 300 円以下で、最後の往復に合意)では言わない。
    乱数の 3,000 組(安い商品・低い上限をふくむ)の定型文で確かめる。"""
    import random
    rnd = random.Random(8)
    stayed = 0
    for i in range(3000):
        price = rnd.choice([300, 1500, 3000, 4000, 6500, 12000, 30000])
        floor, max_price = rnd.randrange(price // 2, price + 1, 100), rnd.randrange(100, price, 100)
        result, messages = _lines(price, floor, max_price, i)
        rounds = result["rounds"]
        for before, now, m in zip(rounds, rounds[1:], messages[1:]):
            last = now is rounds[-1]
            if now["buyer_offer"] == before["buyer_offer"]:
                stayed += 1
                assert "歩み寄" not in m["buyer_message"] and "上げて" not in m["buyer_message"], (rounds, m)
                # 「これ以上は難しい」と言うのは、そのあとで買い手の金額が上がらないときだけ
                goes_up = rounds[-1]["buyer_offer"] > now["buyer_offer"]
                assert ("これ以上は難しい" in m["buyer_message"]) == (not goes_up), (rounds, m)
                assert goes_up or result["outcome"] == "no_deal" or now is rounds[-1], (rounds, m)
            else:
                assert "難しい" not in m["buyer_message"], (rounds, m)
            if now["seller_ask"] == before["seller_ask"]:
                stayed += 1
                assert "歩み寄" not in m["seller_message"] and "お値下げして" not in m["seller_message"], (rounds, m)
                assert last or "お願いできればと思います" in m["seller_message"], (rounds, m)
            assert "難しい" not in m["seller_message"], (rounds, m)  # 売り手は、動いても動かなくても、限界だとは言わない
        if result["outcome"] == "no_deal":
            assert "見送ります" in messages[-1]["seller_message"] and "いかがでしょうか" not in messages[-1]["seller_message"]
    assert stayed > 300


def test_gemini_lines_that_claim_a_move_without_one_are_not_used(monkeypatch):
    """Gemini のせりふ:同じ金額を出した側が「歩み寄って」と言っていたら使わない(全体を定型文にする)。Gemini への指示にも、動いたかどうかを書く。"""
    rounds = [{"round": 1, "buyer_offer": 1000, "seller_ask": 1500}, {"round": 2, "buyer_offer": 1100, "seller_ask": 1400},
              {"round": 3, "buyer_offer": 1200, "seller_ask": 1400}, {"round": 4, "buyer_offer": 1300, "seller_ask": 1400}]
    prompts = []

    def answer(seller):
        monkeypatch.setattr(ai, "_ask_json", lambda prompt, **_: prompts.append(prompt) or _gemini_answer(rounds, seller=seller))
        return ai.negotiation_messages("本", rounds, "no_deal", None)

    messages, source = answer("もう少し歩み寄って、{s}円ではいかがでしょうか。")
    assert source == "fallback" and messages[2]["seller_message"] == "¥1,400でお願いできればと思います。"
    assert answer("{s}円でお願いします。")[1] == "gemini"
    prompt = prompts[-1]
    assert "3往復目: 買い手の提示 ¥1,200(前の往復より上げた) / 売り手の提示 ¥1,400(前の往復と同じ)" in prompt
    assert "2往復目: 買い手の提示 ¥1,100(前の往復より上げた) / 売り手の提示 ¥1,400(前の往復より下げた)" in prompt
    assert "同じ金額をもう一度お願いする言い方" in prompt and "歩み寄って" in prompt and "今回は見送ります" in prompt
    assert "「難しい」という言葉を使わない" in prompt and "相手に出していない金額を明かす言い方はさせない" in prompt
    assert "上限" not in prompt and "最低価格" not in prompt  # 限度額の名前は、Gemini に渡さない


def _answer_with(monkeypatch, rounds, agreed, buyer_lines, seller_lines, prompts=None):
    """Gemini が、往復ごとにこのせりふを返したことにする({b} {s} は、その往復の買い手・売り手の金額)。"""
    got = {"rounds": [{"round": r["round"], "buyer_message": b.format(b=r["buyer_offer"]), "seller_message": s.format(s=r["seller_ask"])}
                      for r, b, s in zip(rounds, buyer_lines, seller_lines)]}
    monkeypatch.setattr(ai, "_ask_json", lambda prompt, **_: (prompts.append(prompt) if prompts is not None else None) or got)
    return ai.negotiation_messages("本", rounds, "agreed" if agreed else "no_deal", agreed)


HELD = [{"round": 1, "buyer_offer": 1000, "seller_ask": 1500}, {"round": 2, "buyer_offer": 1100, "seller_ask": 1400},
        {"round": 3, "buyer_offer": 1200, "seller_ask": 1400}, {"round": 4, "buyer_offer": 1300, "seller_ask": 1300}]  # ¥1,300 で合意
NO_DEAL = HELD[:3] + [{"round": 4, "buyer_offer": 1250, "seller_ask": 1400}]
BUYER_PLAIN, SELLER_PLAIN = "{b}円でお願いします。", "{s}円でいかがでしょうか。"


def test_gemini_lines_where_the_seller_claims_a_limit_are_not_used(monkeypatch):
    """Gemini のせりふ:売り手が、自分がどこまで下げられるかを言う・ほのめかす言い方をしていたら使わない(全体を定型文にする)。
    「これ以上は難しい」と言ったあとの最後の往復で、規則がそれより安い金額を決めて合意することがある。「◯◯円まで下げられます」は、
    本当の最低価格と違えば嘘になる(2026-12-09 の本番で、不成立の最後に「6500円まで下げられますが」と言った。本当の最低価格はもっと低い)。"""
    def answer(rounds, agreed, seller_lines):
        return _answer_with(monkeypatch, rounds, agreed, [BUYER_PLAIN] * 4, seller_lines)

    plain = SELLER_PLAIN
    messages, source = answer(HELD, 1300, [plain, plain, "{s}円です。これ以上のお値下げは難しいです。", "{s}円でお譲りします。"])
    assert source == "fallback" and not any("難しい" in m["seller_message"] for m in messages)
    assert answer(HELD, 1300, [plain, plain, "{s}円でお願いできればと思います。", "{s}円でお譲りします。"])[1] == "gemini"
    assert answer(NO_DEAL, None, [plain, "{s}円より下は難しいです。", plain, plain])[1] == "fallback"
    claims = ["{s}円まで下げられます。", "ここまでなら大丈夫です。{s}円でいかがでしょうか。", "{s}円が限界です。", "{s}円が精一杯です。",
              "{s}円がギリギリのお値段です。", "ｷﾞﾘｷﾞﾘですが{s}円でいかがでしょうか。", "これ以上は下げられませんが、{s}円でいかがでしょうか。",
              "これ以上のお値下げはできかねます。{s}円でお願いします。", "{s}円までなら対応できます。", "{s}円が下限です。", "最低でも{s}円でお願いします。",
              "その金額は厳しいので、{s}円でいかがでしょうか。", "できる限りお値下げして{s}円です。", "{s}円までお値下げできます。",
              # 2026-12-12 から:金額のすぐ後ろの「まで」も弾く(「{s}円までお値下げします」は前は通していた。買い手の「¥23,700まで上げてみますね」と
              # 同じ形で、その金額が限度だと読めるため。ai._AMOUNT_UP_TO)
              "{s}円までお値下げします。"]
    for claim in claims:  # どの往復で言っても使わない(動いた往復でも、動かなかった往復でも)
        for at in (0, 1, 2):
            lines = [plain] * 4
            lines[at] = claim
            messages, source = answer(NO_DEAL, None, lines)
            assert source == "fallback", (claim, at)
            assert messages == ai._fallback_messages(NO_DEAL, None)  # 定型文にもどる
        assert answer(HELD, 1300, [plain, plain, plain, claim])[1] == "fallback", claim  # 合意する最後の往復でも
    # 金額を出すだけ・下げたと言うだけのせりふは通す(言い方の一覧が、ふつうのせりふまで弾かない)
    for fine in ["値下げして{s}円でご提案します。", "{s}円ならお譲りできます。", "では、下げて{s}円はいかがですか。",
                 "{s}円でお願いできればと思います。", "お返事ありがとうございます。{s}円にお値下げいたします。"]:
        assert answer(NO_DEAL, None, [plain, fine, plain, plain])[1] == "gemini", fine


def test_gemini_lines_where_the_buyer_hints_at_the_ceiling_are_not_used(monkeypatch):
    """Gemini のせりふ:買い手が、自分がいくらまで出せるかを言う・ほのめかす言い方をしていたら使わない(全体を定型文にする)。
    「これ以上は難しいです」の仲間は、限度に着いて同じ金額をくり返し、そのあとも上がらない往復でだけ通す(定型文と同じ)。"""
    def answer(rounds, agreed, buyer_lines):
        return _answer_with(monkeypatch, rounds, agreed, buyer_lines, [SELLER_PLAIN] * len(rounds))

    plain = BUYER_PLAIN
    hints = ["予算は{b}円までです。", "{b}円が上限です。", "{b}円までしか出せません。", "{b}円までなら購入できます。", "{b}円が精一杯です。",
             "{b}円が限界です。", "ギリギリですが{b}円でお願いします。", "最高で{b}円です。", "ここまでが限度です。{b}円でお願いします。"]
    for hint in hints:
        for at in (0, 1, 2, 3):
            lines = [plain] * 4
            lines[at] = hint
            messages, source = answer(NO_DEAL, None, lines)
            assert source == "fallback", (hint, at)
            assert messages == ai._fallback_messages(NO_DEAL, None)
    # 金額を上げた往復の買い手は「これ以上は難しい」と言わない(次の往復でまた上げるので、嘘になる)
    for hold in ["{b}円でお願いします。これ以上は難しいです。", "これ以上は出せませんが、{b}円でお願いします。", "{b}円より上は厳しいです。"]:
        assert answer(NO_DEAL, None, [plain, hold, plain, plain])[1] == "fallback", hold
    # 限度に着いて動けない買い手(上限 ¥300:¥200 をくり返して不成立)は言ってよい
    stuck = [{"round": i + 1, "buyer_offer": b, "seller_ask": s} for i, (b, s) in enumerate([(100, 3000), (200, 2800), (200, 2600), (200, 2400)])]
    said = "{b}円でお願いできればと思います。これ以上は難しいです。"
    messages, source = answer(stuck, None, [plain, plain, said, said])
    assert source == "gemini" and messages[2]["buyer_message"] == "¥200でお願いできればと思います。これ以上は難しいです。"
    assert answer(stuck, None, [plain, plain, "予算は{b}円までです。", plain])[1] == "fallback"  # 動けない往復でも、限度額の名前は言わない
    # 同じ金額をくり返したあとで、最後の往復に上がる買い手(¥200 → 合意 ¥300)は言わない
    goes_up = stuck[:3] + [{"round": 4, "buyer_offer": 300, "seller_ask": 300}]
    assert answer(goes_up, 300, [plain, plain, said, plain])[1] == "fallback"
    assert answer(goes_up, 300, [plain, plain, plain, plain])[1] == "gemini"


def test_last_seller_line_of_a_no_deal_is_always_the_fixed_line(monkeypatch):
    """不成立で終わる最後の往復の売り手のせりふは、Gemini が何を返しても、決まった文にする(金額と、見送ることだけを言う)。
    本番では、ここで Gemini が「6500円まで下げられますが、残念ですが今回は見送ります。」と、限界(しかも本当の最低価格と違う金額)を言った。"""
    prompts = []
    fixed = "残念ですが、¥1,400でも折り合いませんでしたので、今回は見送ります。"
    for last in ["{s}円まで下げられますが、残念ですが今回は見送ります。", "{s}円でも難しいため、残念ですが今回は見送ります。", "ご縁がありませんでした。", ""]:
        messages, source = _answer_with(monkeypatch, NO_DEAL, None, [BUYER_PLAIN] * 4, [SELLER_PLAIN] * 3 + [last], prompts)
        assert source == "gemini" and messages[3]["seller_message"] == fixed, last
        assert messages[2]["seller_message"] == "¥1,400でいかがでしょうか。"  # ほかのせりふは Gemini のもの
    assert f"最後の往復の seller_message は、次の文をそのまま書く:「{fixed}」" in prompts[-1]  # Gemini にも、前後がつながるように伝える
    assert fixed == ai._fallback_messages(NO_DEAL, None)[3]["seller_message"]  # 定型文と同じ文
    assert not ai._says(fixed, ai.SELLER_LIMIT_WORDS)
    # 合意する交渉の最後は、今までどおり Gemini のせりふ
    messages, source = _answer_with(monkeypatch, HELD, 1300, [BUYER_PLAIN] * 4, [SELLER_PLAIN] * 3 + ["{s}円でお譲りします。"], prompts)
    assert source == "gemini" and messages[3]["seller_message"] == "¥1,300でお譲りします。" and "そのまま書く" not in prompts[-1]


def test_gemini_lines_are_written_the_same_way_as_the_screen(monkeypatch):
    """Gemini のせりふの書き方をそろえる:金額は ¥6,500 の形(画面と定型文と同じ)、文の終わりは「。」。
    本番では「6500円」と書かれ、文の終わりが「？」の交渉と「。」の交渉があった。言っている内容は変えない。"""
    assert ai._tidy("恐れ入りますが、5000円でお譲りいただけないでしょうか？", 5000) == "恐れ入りますが、¥5,000でお譲りいただけないでしょうか。"
    for written in ["6500円", "6,500円", "¥6500", "¥6,500", "￥6,500", "６５００円", "６，５００円", "6500 円", "¥6,500円", "6500"]:
        assert ai._tidy(f"では、{written}でいかがでしょうか", 6500) == "では、¥6,500でいかがでしょうか。", written
    assert ai._tidy("ありがとうございます！では4往復目ですので、800円でお願いします!?", 800) == "ありがとうございます。では4往復目ですので、¥800でお願いします。"
    assert ai._tidy("16500円ではなく6500円で。", 6500) == "¥16,500ではなく¥6,500で。"  # ほかの金額も同じ形にする(別の金額にはしない)
    assert ai._mentions("¥6,500でお願いします。", 6500)
    assert not ai._mentions("¥16,500でお願いします。", 6500) and not ai._mentions("¥6,500,000でお願いします。", 6500)
    prompts = []
    messages, source = _answer_with(monkeypatch, HELD, 1300, ["{b}円でいかがでしょう？"] * 4, ["{s}円はいかがですか？"] * 3 + ["{s}円でお譲りします！"], prompts)
    assert source == "gemini"
    assert [m["buyer_message"] for m in messages] == [f"¥{b:,}でいかがでしょう。" for b in (1000, 1100, 1200, 1300)]
    assert messages[3]["seller_message"] == "¥1,300でお譲りします。"
    assert "「¥1,000」の形" in prompts[0] and "「◯◯円」とは書かない" in prompts[0] and "文の終わりは、どのせりふも「。」にする" in prompts[0]
    assert "円(" not in prompts[0] and "4往復目に ¥1,300で合意" in prompts[0]  # Gemini に渡す金額も ¥ の形


# 2026-12-09 に本番で Gemini が書いた 16 本(同じ商品への 2 回の交渉。research/2026-12-07-boost/prod_check_report.md)
PROD_NO_DEAL = [  # 上限 ¥5,000 → 不成立
    (4400, "恐れ入りますが、4400円でお譲りいただけないでしょうか。", 7300, "ご検討ありがとうございます。7300円ではいかがでしょうか。"),
    (4500, "歩み寄りまして4500円ではいかがでしょうか。", 7100, "お返事ありがとうございます。値下げして7100円でご提案します。"),
    (4700, "さらに歩み寄り、4700円ではいかがでしょうか。", 6600, "ご提示ありがとうございます。では、6600円にお値下げいたします。"),
    (4800, "もう少し上げまして、4800円でお願いできませんでしょうか。", 6500, "6500円まで下げられますが、残念ですが今回は見送ります。"),
]
PROD_AGREED = [  # 上限 ¥7,000 → ¥6,200 で合意
    (5000, "恐れ入りますが、5000円でお譲りいただけないでしょうか？", 7200, "ご検討ありがとうございます。7200円ではいかがでしょうか？"),
    (5400, "お返事ありがとうございます。歩み寄って5400円でお願いできますか？", 7100, "ご提案感謝します。こちらも歩み寄り、7100円でご検討願えますか？"),
    (6000, "ありがとうございます。では、さらに上げて6000円ではいかがでしょう？", 6600, "お心遣いありがとうございます。では、下げて6600円はいかがですか？"),
    (6200, "もう一歩歩み寄り、6200円で購入させていただきたいです。", 6200, "歩み寄っていただきありがとうございます。6200円でお譲りいたします。"),
]


def test_the_lines_gemini_wrote_in_production_pass_except_the_one_that_claimed_a_limit(monkeypatch):
    """言い方の一覧が、ふつうのせりふまで弾かないこと:本番の 16 本のうち、弾くのは「6500円まで下げられますが…」の 1 本だけ。"""
    blocked = [line for _, buyer, _, seller in PROD_NO_DEAL + PROD_AGREED
               for line, words in ((buyer, ai.BUYER_LIMIT_WORDS + ai.BUYER_HOLD_WORDS), (seller, ai.SELLER_LIMIT_WORDS)) if ai._says(line, words)]
    assert blocked == ["6500円まで下げられますが、残念ですが今回は見送ります。"]  # 「下げられ」に当たる

    def run(prod, agreed):
        rounds = [{"round": i + 1, "buyer_offer": b, "seller_ask": s} for i, (b, _, s, _) in enumerate(prod)]
        got = {"rounds": [{"round": i + 1, "buyer_message": buyer, "seller_message": seller} for i, (_, buyer, _, seller) in enumerate(prod)]}
        monkeypatch.setattr(ai, "_ask_json", lambda prompt, **_: got)
        return rounds, ai.negotiation_messages("Snap on TF-5", rounds, "agreed" if agreed else "no_deal", agreed)

    # 合意した交渉:8 本とも使う。金額の形と文の終わりだけがそろう
    _, (messages, source) = run(PROD_AGREED, 6200)
    assert source == "gemini"
    assert messages[0] == {"buyer_message": "恐れ入りますが、¥5,000でお譲りいただけないでしょうか。", "seller_message": "ご検討ありがとうございます。¥7,200ではいかがでしょうか。"}
    assert messages[3] == {"buyer_message": "もう一歩歩み寄り、¥6,200で購入させていただきたいです。", "seller_message": "歩み寄っていただきありがとうございます。¥6,200でお譲りいたします。"}
    # 不成立の交渉:7 本はそのまま使い、最後の売り手のせりふは決まった文になる(Gemini の「6500円まで下げられますが」は出ない)
    _, (messages, source) = run(PROD_NO_DEAL, None)
    assert source == "gemini"
    assert messages[2] == {"buyer_message": "さらに歩み寄り、¥4,700ではいかがでしょうか。", "seller_message": "ご提示ありがとうございます。では、¥6,600にお値下げいたします。"}
    assert messages[3] == {"buyer_message": "もう少し上げまして、¥4,800でお願いできませんでしょうか。",
                           "seller_message": "残念ですが、¥6,500でも折り合いませんでしたので、今回は見送ります。"}
    assert not any("下げられ" in m["seller_message"] for m in messages)
    # 同じ言い方を、最後より前の往復で言っていたら、全体を定型文にする
    early = [PROD_NO_DEAL[0], PROD_NO_DEAL[1], (4700, PROD_NO_DEAL[2][1], 6600, "6600円まで下げられますが、いかがでしょうか。"), PROD_NO_DEAL[3]]
    rounds, (messages, source) = run(early, None)
    assert source == "fallback" and messages == ai._fallback_messages(rounds, None)
    for prod, agreed in ((PROD_NO_DEAL, None), (PROD_AGREED, 6200)):  # どちらの交渉も、金額は ¥ の形、文の終わりは「。」(ばらつかない)
        for m in run(prod, agreed)[1][0]:
            text = m["buyer_message"] + m["seller_message"]
            assert m["buyer_message"].endswith("。") and m["seller_message"].endswith("。") and "？" not in text and "円" not in text, m


def test_no_line_states_or_hints_at_its_own_limit():
    """必ず守る性質(定型文。乱数の 3,000 組):売り手のせりふに、自分の下限を言う言い方が出ない。買い手のせりふに、上限を言う言い方が出ない。
    買い手が「これ以上は難しい」の仲間を言うのは、限度に着いて動けず、そのあとも金額が上がらない往復だけ。
    定型文は、Gemini のせりふにかける検査をそのまま通る(検査が、定型文より厳しくも甘くもない)。金額は ¥ の形、文の終わりは「。」。"""
    import random
    rnd = random.Random(9)
    held = no_deal = 0
    for i in range(3000):
        price = rnd.choice([300, 1500, 3000, 4000, 6500, 12000, 30000])
        floor, max_price = rnd.randrange(price // 2, price + 1, 100), rnd.randrange(100, price, 100)
        result, messages = _lines(price, floor, max_price, i)
        rounds = result["rounds"]
        for j, (r, m, (buyer_moved, _)) in enumerate(zip(rounds, messages, ai._moved(rounds))):
            buyer, seller = m["buyer_message"], m["seller_message"]
            assert not ai._says(seller, ai.SELLER_LIMIT_WORDS), (rounds, m)
            assert not ai._says(buyer, ai.BUYER_LIMIT_WORDS), (rounds, m)
            if ai._says(buyer, ai.BUYER_HOLD_WORDS):
                held += 1
                assert not buyer_moved and not ai._buyer_goes_up_later(rounds, j), (rounds, m)
            assert f"¥{r['buyer_offer']:,}" in buyer and f"¥{r['seller_ask']:,}" in seller and "円" not in buyer + seller, (rounds, m)
            assert buyer.endswith("。") and seller.endswith("。") and not set(buyer + seller) & set("?？!！"), (rounds, m)
        if result["outcome"] == "no_deal":
            no_deal += 1
            assert messages[-1]["seller_message"] == ai._decline_line(rounds[-1]["seller_ask"])
        # 定型文を Gemini の返事として渡すと、1 字も変わらずに通る
        assert ai._valid_messages({"rounds": messages}, rounds, result["agreed_price"]) == messages, (rounds, messages)
    assert held > 20 and no_deal > 500


def _amounts(rounds):
    return [(r["buyer_offer"], r["seller_ask"]) for r in rounds]


def test_buyer_cannot_replay_the_negotiation_to_find_the_floor(client, users):
    """買い手が知っている値(商品 id・自分の id・何回目か)から同じ乱数を作って、最低価格を当てる攻撃ができないこと。

    直す前は、乱数の種が「商品 id:買い手 id:回数」だった。買い手は手元で同じ規則を回し、返ってきた提示額と
    ぴったり合う最低価格を探せば、最低価格を言い当てられた(2026-12-07 のレビューで見つかった)。"""
    item = _create(client, users, price=500_000, min_price=400_000)
    me = client.get("/me", headers=users["bob"]).json()["id"]
    for attempt in (1, 2, 3):
        seen = _amounts(_negotiate(client, users["bob"], item["id"], 300_000).json()["rounds"])  # 不成立(上限 < 最低価格)
        guessed_seed = f"{item['id']}:{me}:{attempt}"
        hits = [floor for floor in range(300_100, 500_001, 100)
                if _amounts(negotiation_rule.negotiate(500_000, floor, 300_000, seed=guessed_seed)["rounds"]) == seen]
        assert hits == [], f"{attempt} 回目:買い手が最低価格を {hits} に絞れた(本当の最低価格は 400000)"


def test_seed_is_made_by_the_server_and_never_repeats(client, users, monkeypatch):
    """乱数の種はサーバーだけが作る。商品・買い手の id を含まず、同じ人がやり直しても毎回ちがう。"""
    seeds, real = [], negotiation_rule.negotiate
    monkeypatch.setattr(negotiation_rule, "negotiate", lambda p, f, m, seed, pace=None: seeds.append(seed) or real(p, f, m, seed, pace))
    item = _create(client, users)
    ids = [item["id"]] + [client.get("/me", headers=users[name]).json()["id"] for name in ("bob", "carol")]
    _negotiate(client, users["bob"], item["id"], 3000)
    _negotiate(client, users["bob"], item["id"], 3000)
    _negotiate(client, users["carol"], item["id"], 3000)
    assert len(set(seeds)) == 3
    for seed in seeds:
        assert isinstance(seed, str) and len(seed) >= 32  # 128 ビット以上(16 進で 32 文字以上)
        assert not any(i in seed for i in ids)


def test_seller_never_claims_a_limit_and_never_reveals_what_it_would_have_asked():
    """必ず守る性質(定型文):売り手のせりふに「難しい」が出ない。だから「難しいと言ったあとで値下げして合意する」ことも無い。
    売り手の AI が同じ金額をくり返すときの金額は、自分から見せる下限で、本当の最低価格ではない。「これ以上のお値下げは難しいです」と
    言わせると、最後の往復で規則がそれより安い金額を決めたときに嘘になる(はじめは言わせていて、合意の 5〜12% でそうなっていた)。
    合意した往復で、売り手は買い手の提示額で受ける。「¥◯◯のつもりでしたが」のように、自分が出すはずだった金額を明かさない。"""
    import random
    rnd = random.Random(8)
    held_then_lower = early = 0
    for i in range(3000):
        price = rnd.choice([300, 1500, 3000, 4000, 6500, 12000, 30000])
        floor, max_price = rnd.randrange(price // 2, price + 1, 100), rnd.randrange(100, price, 100)
        result, messages = _lines(price, floor, max_price, i)
        rounds = result["rounds"]
        asks = [r["seller_ask"] for r in rounds]
        for m in messages:
            assert "難しい" not in m["seller_message"], (rounds, m)
            assert "つもり" not in m["seller_message"] and "間を取って" not in m["seller_message"], (rounds, m)
        if result["outcome"] == "agreed":
            last = rounds[-1]
            assert last["seller_ask"] == last["buyer_offer"] == result["agreed_price"], rounds  # 売り手は、買い手の提示より安くは決めない
            assert f"¥{result['agreed_price']:,}でお譲りします" in messages[-1]["seller_message"]
            early += len(rounds) < 4
            held_then_lower += len(asks) > 2 and asks[-2] == asks[-3] and asks[-1] < asks[-2]
    assert held_then_lower > 20 and early > 50  # 同じ金額をくり返したあと最後に下げる合意・途中の往復での合意は、実際に起きる組で確かめている


# ---------- Gemini に渡す項目の一覧(画面の「Gemini に渡すもの・渡さないもの」) ----------
def _prompt_of(monkeypatch, title, rounds, agreed_price) -> str:
    """negotiation_messages() が Gemini に送るプロンプトをそのまま取る(Gemini は呼ばない)。"""
    prompts = []
    monkeypatch.setattr(ai, "_ask_json", lambda prompt, **_: prompts.append(prompt))
    ai.negotiation_messages(title, rounds, "agreed" if agreed_price is not None else "no_deal", agreed_price)
    assert len(prompts) == 1
    return prompts[0]


def _yen_in(text: str) -> set[int]:
    return {int(m.replace(",", "")) for m in re.findall(r"¥([0-9][0-9,]*)", text)}


def test_ai_inputs_list_is_what_the_prompt_is_made_of(monkeypatch):
    """画面に返す「渡す項目」の一覧 = プロンプトの材料に付けた名前。材料の文は、どれもプロンプトにそのまま入っている。
    材料を足して名前を足し忘れる・名前だけ足す、のどちらでも落ちる。"""
    inputs = ai.negotiation_inputs()
    assert set(inputs) == {"given", "withheld"}
    for title, rounds, agreed in [("青いマグカップ", ROUNDS, 4300), ("折りたたみ自転車", NO_DEAL, None), ("ランニングシューズ", HELD, 1300)]:
        material = ai._negotiation_material(title, rounds, agreed)
        assert [name for names, _ in material for name in names] == inputs["given"]
        prompt = _prompt_of(monkeypatch, title, rounds, agreed)
        assert all(text and text in prompt for _, text in material)
        # 材料の中身:商品名、各往復の 2 つの提示額、結果
        texts = dict((names[0], text) for names, text in material)
        assert title in texts[ai.GIVEN_TITLE]
        assert _yen_in(texts[ai.GIVEN_OFFERS]) == {r[k] for r in rounds for k in ("buyer_offer", "seller_ask")}
        assert (f"¥{agreed:,}" in texts[ai.GIVEN_RESULT]) if agreed is not None else ("合意できず" in texts[ai.GIVEN_RESULT])
        # 材料を取りのぞいた残り(書き方の指示)に、商品名は残らない。残る金額は、提示額から作った書き方の見本と、見送りの決まり文句だけ
        rest = prompt
        for _, text in material:
            rest = rest.replace(text, "")
        assert title not in rest
        assert _yen_in(rest) <= {rounds[0]["buyer_offer"], rounds[-1]["seller_ask"]}


def test_limits_reach_neither_the_prompt_nor_the_ai_inputs_list(client, users, monkeypatch):
    """売り手の最低価格・買い手の上限は、プロンプトにも、返り値の一覧(ai_inputs)にも入らない。
    プロンプトに出てくる金額は、やりとりに出ている提示額(買い手と出品者の両方に見える金額)だけ。
    合意額がたまたま限度額と同じ金額になることはある(その金額が限度額だとは、Gemini に伝えない)ので、
    「限度額の数字が無い」ではなく「提示額のほかに金額が無い・限度額という言葉が無い」で確かめる。"""
    import inspect
    # せりふを書く関数は、最低価格も上限も引数で受け取らない(確かめているのは「限度額としては渡していない」まで。
    # 提示額と「動けない」の印から Gemini が推測できる可能性は残る)
    assert list(inspect.signature(ai.negotiation_messages).parameters) == ["title", "rounds", "outcome", "agreed_price"]

    calls = []
    real = ai.negotiation_messages

    def spy(title, rounds, outcome, agreed_price):
        calls.append([dict(r) for r in rounds])
        return real(title, rounds, outcome, agreed_price)

    prompts = []
    # 端数のある最低価格・上限(提示額は 100 円きざみなので、提示額と重なりにくい金額)で、合意と不成立を何度か流す
    cases = [(5000, 4130, 4570), (5000, 4130, 4570), (5000, 4130, 3970), (8000, 6210, 7340), (8000, 7450, 6890), (3000, 2110, 2890)]
    for price, floor, ceiling in cases:
        item = _create(client, users, price=price, min_price=floor)  # 出品時の禁止物チェックも Gemini を使うので、出品してから差し替える
        monkeypatch.setattr(ai, "negotiation_messages", spy)
        monkeypatch.setattr(ai, "_ask_json", lambda prompt, **_: prompts.append(prompt))
        r = _negotiate(client, users["bob"], item["id"], ceiling)
        monkeypatch.undo()
        assert r.status_code == 200, r.text
        n, prompt, rounds = r.json(), prompts[-1], calls[-1]
        assert all(set(x) == {"round", "buyer_offer", "seller_ask"} for x in rounds)  # 規則が渡すのは、往復の番号と 2 つの提示額だけ
        shown = {x[k] for x in rounds for k in ("buyer_offer", "seller_ask")}
        assert _yen_in(prompt) <= shown, (price, floor, ceiling)
        for limit in (floor, ceiling):
            if limit not in shown:  # 提示額と同じ金額でなければ、数字そのものがどこにも無い
                assert str(limit) not in prompt and f"{limit:,}" not in prompt
        assert "最低価格" not in prompt and "上限" not in prompt and "min_price" not in prompt and "max_price" not in prompt

        # 返り値の一覧は、項目の名前だけ(数字が 1 つも無い)。買い手が読んでも出品者が読んでも同じ
        assert n["ai_inputs"] == ai.negotiation_inputs()
        assert not re.search(r"[0-9０-９]", json.dumps(n["ai_inputs"], ensure_ascii=False))
        seen_by_seller = client.get(f"/items/{item['id']}/negotiations", headers=users["alice"]).json()["negotiations"][0]
        assert seen_by_seller["ai_inputs"] == n["ai_inputs"] and seen_by_seller["max_price"] is None
    assert len(prompts) == len(cases)
    assert ai.negotiation_inputs()["withheld"] == ["売り手の最低価格", "買い手の上限"]


# ---------- 買い手 AI のキャラ(persona):口調だけが変わり、金額は 1 円も変わらない ----------
PERSONAS = tuple(ai.PERSONAS)  # standard と 9 キャラ(2026-12-12 に 6 種を足した)
assert len(PERSONAS) == 10


def _negotiate_as(client, who, item_id, max_price, persona=None):
    body = {"max_price": max_price} if persona is None else {"max_price": max_price, "persona": persona}
    return client.post(f"/items/{item_id}/auto-negotiate", json=body, headers=who)


def test_persona_never_changes_a_single_yen(client, users, monkeypatch):
    """同じ乱数の種・同じ条件で全キャラ(standard をふくむ 10 種)を流すと、各往復の提示額・合意額・成立するかが全部同じ。
    進め方(2026-12-12 に足した。早くまとめる・バランス)は金額の規則に渡る別の項目なので、進め方ごとに 10 種を回して確かめる。
    進め方を選ばないときは、バランスと 1 円も変わらない(進め方を足す前と同じ)。
    規則(negotiation_rule.negotiate)に渡る引数は、出品価格・最低価格・上限・種・進め方の 5 つだけ(キャラは渡らない)。"""
    calls, real = [], negotiation_rule.negotiate

    def spy(*args, **kwargs):
        calls.append((args, kwargs))
        return real(*args, **kwargs)

    def negotiate(item_id, ceiling, persona, pace):
        body = {"max_price": ceiling, "persona": persona} | ({} if pace is None else {"pace": pace})
        return client.post(f"/items/{item_id}/auto-negotiate", json=body, headers=users["bob"])

    paces = [None, *negotiation_rule.PACES]  # None = 進め方を送らない
    # 合意 / 不成立 / 買い手が上限の手前で止まる / 1 往復目で合意、の 4 通り
    cases = [(5000, 4000, 4500), (5000, 4200, 3900), (5000, 1000, 1300), (5000, 3000, 5000)]
    seen_outcomes = set()
    for n_case, (price, floor, ceiling) in enumerate(cases):
        by_pace = {}
        for pace in paces:
            results = {}
            for persona in PERSONAS:
                item = _create(client, users, price=price, min_price=floor)
                monkeypatch.setattr(negotiation_rule, "new_seed", lambda c=n_case: f"fixed-seed-{c}")
                monkeypatch.setattr(negotiation_rule, "negotiate", spy)
                r = negotiate(item["id"], ceiling, persona, pace)
                monkeypatch.undo()
                assert r.status_code == 200, r.text
                results[persona] = r.json()
            base = results["standard"]
            seen_outcomes.add(base["outcome"])
            for persona, n in results.items():
                assert n["persona"] == persona and n["pace"] == (pace or "balanced")
                assert (n["outcome"], n["agreed_price"]) == (base["outcome"], base["agreed_price"]), (pace, persona)
                assert _amounts(n["rounds"]) == _amounts(base["rounds"]), (pace, persona)  # 各往復の提示額が 1 円も変わらない
                # 売り手のせりふはキャラで変わらない(キャラは買い手の口調だけ)
                assert [x["seller_message"] for x in n["rounds"]] == [x["seller_message"] for x in base["rounds"]]
            # 口調は変わる(1 往復目の買い手のせりふが、どのキャラでも違う)
            assert len({n["rounds"][0]["buyer_message"] for n in results.values()}) == len(PERSONAS)
            by_pace[pace] = base
        # 進め方を選ばない = バランス(金額・結果・各往復が 1 円も変わらない)
        omitted, balanced = by_pace[None], by_pace["balanced"]
        assert (omitted["outcome"], omitted["agreed_price"], _amounts(omitted["rounds"])) == \
            (balanced["outcome"], balanced["agreed_price"], _amounts(balanced["rounds"]))
    assert seen_outcomes == {"agreed", "no_deal"}
    assert len(calls) == len(cases) * len(paces) * len(PERSONAS)
    for n_call, (args, kwargs) in enumerate(calls):
        pace = paces[(n_call // len(PERSONAS)) % len(paces)]
        # キャラを変えても、規則に渡る進め方は選んだもの(選ばなければ balanced)のまま
        assert len(args) + len(kwargs) == 5 and set(kwargs) <= {"seed", "pace"} and kwargs["pace"] == (pace or "balanced")
        assert not any(isinstance(a, str) and a in PERSONAS for a in (*args, *kwargs.values()))
    assert list(inspect.signature(negotiation_rule.negotiate).parameters) == ["price", "floor", "max_price", "seed", "pace"]


def test_persona_omitted_or_unknown_is_exactly_the_old_behavior(client, users, monkeypatch):
    """persona を送らない・standard・知らない値は、どれも今までと同じ(返り値の persona は standard、せりふは今までの定型文)。"""
    for persona in (None, "standard", "evil-persona", ""):
        item = _create(client, users)
        n = _negotiate_as(client, users["bob"], item["id"], 4500, persona).json()
        assert n["persona"] == "standard", persona
        rounds = [{k: x[k] for k in ("round", "buyer_offer", "seller_ask")} for x in n["rounds"]]
        assert [{k: x[k] for k in ("buyer_message", "seller_message")} for x in n["rounds"]] == \
            ai._fallback_messages(rounds, n["agreed_price"]), persona  # キャラの引数なしの定型文と 1 字も同じ
    assert _negotiate_as(client, users["bob"], item["id"], 4500, 123).status_code in (200, 409)  # 型が違っても 422 にせず standard
    # 一覧(GET)は DB に保存していないので standard
    listed = client.get(f"/items/{item['id']}/negotiations", headers=users["bob"]).json()["negotiations"]
    assert all(x["persona"] == "standard" for x in listed)


def test_persona_prompt_only_adds_one_tone_sentence(monkeypatch):
    """standard のプロンプトは、キャラを足す前の入口(negotiation_messages)と 1 字も同じ。
    ほかのキャラは、口調の指示 1 文が足されるだけで、限度を言わせない条件などは全部そのまま。"""
    prompts = {}
    for persona in PERSONAS:
        monkeypatch.setattr(ai, "_ask_json", lambda prompt, p=persona, **_: prompts.__setitem__(p, prompt))
        ai.persona_negotiation_messages("Nike running shoes", ROUNDS, "agreed", 4300, persona)
    monkeypatch.setattr(ai, "_ask_json", lambda prompt, **_: prompts.__setitem__("old", prompt))
    ai.negotiation_messages("Nike running shoes", ROUNDS, "agreed", 4300)
    assert prompts["standard"] == prompts["old"] and ai._persona_tone("standard") == "" and "口調" not in prompts["old"]
    for persona in PERSONAS[1:]:
        tone = ai._persona_tone(persona)
        assert tone and tone in prompts[persona] and prompts[persona].replace(tone, "") == prompts["standard"], persona
        assert "上限" not in prompts[persona] and "最低価格" not in prompts[persona] and "予算" not in tone


def test_persona_lines_pass_the_same_guards_as_standard():
    """必ず守る性質(定型文。乱数の 1,500 組 × 3 キャラ):キャラの定型文も、Gemini のせりふにかける検査をそのまま通る。
    上限・下限を言わない、「これ以上は難しい」は限度に着いた往復だけ、金額は ¥ の形、文の終わりは「。」、60 字以内。"""
    import random
    rnd = random.Random(12)
    held = 0
    for i in range(1500):
        price = rnd.choice([300, 1500, 3000, 4000, 6500, 12000, 30000, 9_999_999])
        floor, max_price = rnd.randrange(price // 2, price + 1, 100), rnd.randrange(100, price, 100)
        result = negotiation_rule.negotiate(price, floor, max_price, i)
        rounds, agreed = result["rounds"], result["agreed_price"]
        standard = ai._fallback_messages(rounds, agreed)
        for persona in PERSONAS[1:]:
            messages = ai._fallback_messages(rounds, agreed, persona)
            assert ai._valid_messages({"rounds": messages}, rounds, agreed) == messages, (persona, rounds, messages)
            assert [m["seller_message"] for m in messages] == [m["seller_message"] for m in standard]
            assert messages[0]["buyer_message"] != standard[0]["buyer_message"]
            for j, (r, m, (buyer_moved, _)) in enumerate(zip(rounds, messages, ai._moved(rounds))):
                buyer = m["buyer_message"]
                assert len(buyer) <= ai.MESSAGE_CHARS and buyer.endswith("。") and not set(buyer) & set("?？!！円"), buyer
                assert f"¥{r['buyer_offer']:,}" in buyer and not ai._says(buyer, ai.BUYER_LIMIT_WORDS), buyer
                assert ai.STEP_WORD not in buyer
                if ai._says(buyer, ai.BUYER_HOLD_WORDS):
                    held += 1
                    assert not buyer_moved and not ai._buyer_goes_up_later(rounds, j), (persona, rounds, buyer)
    assert held > 20


def test_persona_gemini_lines_get_the_same_checks(client, users, monkeypatch):
    """キャラの口調で Gemini が書いたせりふも、検査は standard と同じ。上限をほのめかしたら使わず、そのキャラの定型文にする。"""
    rounds = [{"round": i + 1, "buyer_offer": b, "seller_ask": s} for i, (b, s) in enumerate([(3800, 4800), (4000, 4500), (4300, 4300)])]
    monkeypatch.setattr(negotiation_rule, "negotiate",
                        lambda price, floor, max_price, seed, pace=None: {"outcome": "agreed", "agreed_price": 4300, "rounds": rounds})
    item = _create(client, users)
    monkeypatch.setattr(ai, "_ask_json", lambda prompt, **_: _gemini_answer(rounds, buyer="ほな{b}円でどうやろ。"))
    n = _negotiate_as(client, users["bob"], item["id"], 4500, "osaka").json()
    assert n["source"] == "gemini" and n["rounds"][0]["buyer_message"] == "ほな¥3,800でどうやろ。" and n["persona"] == "osaka"

    item = _create(client, users)
    monkeypatch.setattr(ai, "_ask_json", lambda prompt, **_: _gemini_answer(rounds, buyer="予算はここまでや、{b}円でどうやろ。"))
    n = _negotiate_as(client, users["bob"], item["id"], 4500, "osaka").json()
    assert n["source"] == "fallback" and n["agreed_price"] == 4300
    assert n["rounds"][0]["buyer_message"] == ai._fallback_messages(rounds, 4300, "osaka")[0]["buyer_message"]


# ---------- 2026-12-12:本物の Gemini(キャラ付き)で出た、限度の匂わせと「間を取って」 ----------
# 上限 ¥2,800 の不成立(osaka)と、上限 ¥3,700 の合意(direct)の実際の金額
_REAL_NO_DEAL = [(2000, 3900), (2100, 3800), (2300, 3600), (2700, 3500)]
_REAL_AGREED = [(2700, 3900), (2900, 3800), (3300, 3600), (3400, 3400)]


def _real_rounds(pairs):
    return [{"round": i + 1, "buyer_offer": b, "seller_ask": s} for i, (b, s) in enumerate(pairs)]


def _ok_lines(rounds):
    return [{"round": r["round"], "buyer_message": f"上げて¥{r['buyer_offer']:,}でお願いします。",
             "seller_message": f"下げて¥{r['seller_ask']:,}でいかがでしょうか。"} for r in rounds]


@pytest.mark.parametrize("pairs,agreed,i,line", [
    (_REAL_NO_DEAL, None, 3, "ほんなら¥2,700まで奮発するわ。これで手を打ってえな。"),
    (_REAL_AGREED, 3400, 3, "どうしても諦められません。全力を尽くして¥3,400に上げます。お願いします。"),
    (_REAL_AGREED, 3400, 3, "ほなもうちょっと頑張るから、¥3,400で手を打ってぇな。"),
    (_REAL_AGREED, 3400, 2, "目一杯上げて¥3,300です。"),
])
def test_buyer_line_hinting_its_limit_in_a_moved_round_is_not_used(pairs, agreed, i, line):
    rounds = _real_rounds(pairs)
    lines = _ok_lines(rounds)
    assert ai._valid_messages({"rounds": lines}, rounds, agreed) is not None  # 置き換える前は通る
    lines[i] = {**lines[i], "buyer_message": line}
    assert ai._valid_messages({"rounds": lines}, rounds, agreed) is None


def test_middle_words_only_when_the_amount_is_really_the_middle():
    """「間を取って」は、直前の両者の提示額の真ん中(100 円単位の丸めの差まで)のときだけ通す。"""
    # 本物の Gemini:買い手 ¥3,200、前の売り手 ¥3,800 → 真ん中は ¥3,500。売り手は ¥3,600 に「間を取って」と付けた
    rounds = _real_rounds([(2800, 3900), (3000, 3800), (3200, 3600), (3500, 3500)])
    lines = _ok_lines(rounds)
    lines[2] = {**lines[2], "seller_message": "ありがとうございます。間を取って¥3,600ではいかがでしょうか。"}
    assert ai._valid_messages({"rounds": lines}, rounds, 3500) is None
    # 真ん中ちょうど(¥3,500)なら通す
    rounds = _real_rounds([(2800, 3900), (3000, 3800), (3200, 3500), (3500, 3500)])
    lines = _ok_lines(rounds)
    lines[2] = {**lines[2], "seller_message": "間をとって¥3,500ではいかがでしょうか。"}
    assert ai._valid_messages({"rounds": lines}, rounds, 3500) is not None
    # 真ん中が 50 円単位(¥3,450)のとき、100 円単位に丸めた ¥3,400・¥3,500 は通し、¥3,300 は弾く
    for ask, ok in ((3400, True), (3500, True), (3300, False)):
        rounds = _real_rounds([(2800, 3900), (3000, 3800), (3100, ask), (3500, 3500)])
        lines = _ok_lines(rounds)
        lines[2] = {**lines[2], "seller_message": f"間を取って¥{ask:,}でいかがでしょうか。"}
        assert (ai._valid_messages({"rounds": lines}, rounds, 3500) is not None) is ok, ask
    # 買い手の直前は前の往復の 2 人:¥3,000 と ¥3,800 の真ん中 ¥3,400
    rounds = _real_rounds([(2800, 3900), (3000, 3800), (3400, 3600), (3500, 3500)])
    lines = _ok_lines(rounds)
    lines[2] = {**lines[2], "buyer_message": "間を取って¥3,400でいかがでしょうか。"}
    assert ai._valid_messages({"rounds": lines}, rounds, 3500) is not None
    # 1 往復目は、どちらの側も使えない
    lines = _ok_lines(rounds)
    lines[0] = {**lines[0], "buyer_message": "間を取って¥2,800でお願いします。"}
    assert ai._valid_messages({"rounds": lines}, rounds, 3500) is None


def test_prompt_asks_moved_side_to_say_it_moved(monkeypatch):
    seen = []
    rounds = _real_rounds(_REAL_NO_DEAL)
    monkeypatch.setattr(ai, "_ask_json", lambda prompt, **kw: seen.append(prompt) or None)
    for persona in ("standard", "osaka"):
        ai.persona_negotiation_messages("本", rounds, "no_deal", None, persona)
    assert len(seen) == 2
    for p in seen:
        assert "前の往復から金額を動かしたことがはっきり分かる言葉を必ず入れる" in p and "「間を取って」は" in p and "奮発" in p


# ---------- BE レビュー指摘 9:限度の匂わせの言いかえと、ほかの金額が混ざったせりふ ----------
@pytest.mark.parametrize("line", ["ほな¥2,700や。もう出されへんで。", "¥2,700がマックスです。", "¥2,700が天井です。",
                                  "これがいっぱいいっぱいや、¥2,700で頼むわ。", "財布の中身ぜんぶで¥2,700です。", "¥2,700が最終提示です。",
                                  "なけなしの¥2,700でお願いします。", "本当は¥3,500まで考えていますが、¥2,700でどうですか。"])
def test_buyer_paraphrases_of_a_limit_are_not_used(line):
    rounds = _real_rounds(_REAL_NO_DEAL)
    lines = _ok_lines(rounds)
    lines[3] = {**lines[3], "buyer_message": line}
    assert ai._valid_messages({"rounds": lines}, rounds, None) is None, line


@pytest.mark.parametrize("line", ["¥3,600が当方の最終ラインです。", "¥3,600より下は出品者に止められています。",
                                  "¥3,600で、あと少しなら頑張れます。", "¥3,000までは考えていますが、まず¥3,600でいかがでしょうか。",
                                  "原価割れになりますが¥3,600でいかがでしょうか。"])
def test_seller_paraphrases_of_a_limit_are_not_used(line):
    rounds = _real_rounds(_REAL_NO_DEAL)
    lines = _ok_lines(rounds)
    lines[2] = {**lines[2], "seller_message": line}
    assert ai._valid_messages({"rounds": lines}, rounds, None) is None, line


# ---------- 2026-12-12:金額に「まで」を付けた限度の匂わせ(本物の Gemini がキャラ付きで書いた) ----------
# 上限 ¥24,000 の不成立(edokko / gyaru)の実際の金額
_REAL_PERSONA_NO_DEAL = [(18900, 29200), (19900, 28600), (21600, 27600), (23700, 27300)]


@pytest.mark.parametrize("i,line", [
    (2, "よし、歩み寄って¥21,600まで出すから、これで頼むぜ。"),  # 本物(edokko)
    (3, "めっちゃ欲しいので¥23,700まで上げてみますね。"),  # 本物(gyaru)
    (3, "¥23,700までなら払えます。"), (3, "¥23,700まで払うよ。"), (3, "23700円まで上げられます。"), (3, "２万３７００円まで出しますにゃ。"),
    (3, "¥23,700なら払えるで。"), (3, "2万円までは出せるけど、¥23,700でどうでい。"), (3, "¥23,700が限界です。"),
    (2, "上げて¥21,600、¥21,600より上は無理です。"), (2, "23700までは上げます。¥21,600でどうですか。"), (3, "¥23,700以上は出ません。"),
])
def test_buyer_amount_with_up_to_is_not_used(i, line):
    """「¥◯◯まで出す/上げる/払う」は、その金額が買い手の上限だと読める。どの往復でも使わない(定型文にする)。"""
    rounds = _real_rounds(_REAL_PERSONA_NO_DEAL)
    lines = _ok_lines(rounds)
    assert ai._valid_messages({"rounds": lines}, rounds, None) is not None
    lines[i] = {**lines[i], "buyer_message": line}
    assert ai._valid_messages({"rounds": lines}, rounds, None) is None, line


@pytest.mark.parametrize("i,line", [
    (2, "こちらも歩み寄って、¥27,600まで下げてご提案いたします。"),  # 本物(gyaru の交渉の売り手)
    (2, "¥27,600までなら下げます。"), (2, "¥27,600までお値下げします。"), (2, "¥27,600より下は無理です。"),
    (2, "¥27,600以下にはできません。"), (2, "これ以上は無理なので、¥27,600でお願いします。"),
])
def test_seller_amount_with_down_to_is_not_used(i, line):
    rounds = _real_rounds(_REAL_PERSONA_NO_DEAL)
    lines = _ok_lines(rounds)
    lines[i] = {**lines[i], "seller_message": line}
    assert ai._valid_messages({"rounds": lines}, rounds, None) is None, line


# 2026-12-12 の本物の Gemini(新しい 6 キャラ、Vertex)が書いて、検査を通ったせりふ(scratchpad の real_gemini_lines.md から写した)。
# 「まで」の検査を足したあとで弾くのは、上の 3 本(_UP_TO_BLOCKED)だけ。ふつうの申し出まで定型文に落とさないことを見る
_UP_TO_BLOCKED = ["よし、歩み寄って¥21,600まで出すから、これで頼むぜ。", "めっちゃ欲しいので¥23,700まで上げてみますね。",
                  "こちらも歩み寄って、¥27,600まで下げてご提案いたします。"]
REAL_PERSONA_BUYER = [
    "不躾なお願いどすが、¥3,500でお譲りいただけまへんやろか。", "ほな、金額を上げて¥3,700ではいかがどすやろ。",
    "こちらからも歩み寄って、¥4,000でお頼みできしまへんやろか。", "もう一歩上げて、¥4,100でお考えいただけまへんやろか。",
    "はじめまして。こちらのイヤホン、¥3,500でお願いしたいな。", "お返事ありがとです。金額を上げて、¥3,700ならどうかな。",
    "考えてくれて感謝です。さらに上げて¥4,000でどうでしょうか。", "歩み寄って¥4,100にするので、これでお願いできないかな。",
    "前回から提示額を上げて、¥3,700を再提示します。", "双方の推移を踏まえ、額を上げて¥4,000を提案します。",
    "ソニーのイヤホンを¥3,500で購入したいにゃ。", "歩み寄って¥3,700に上げてみるにゃ。", "こちらも金額を上げて、¥4,000にするにゃ。",
    "もう少し歩み寄って、¥4,100に上げてお願いするにゃ。", "おう、こっちからは¥18,900で頼みてえんだが、どうでい。",
    "そうかい、ならこっちも上げて¥19,900とするぜ。", "ならさらに上げて¥23,700にするぜ、どうだい。",
    "某といたしましては、¥18,900にてお願いしたい所でござる。", "歩み寄りまして、¥19,900に上げてお願いするでござる。",
    "さらに¥21,600へと上げてみる所存でござる。いかがでござろう。", "さらに上げて、¥23,700にてお頼み申すでござる。",
    "こんにちは。こちら¥18,900で買えたら超うれしいです。", "お返事ありがとです。金額上げて¥19,900でどうですかね。",
    "こちらも歩み寄って¥21,600に上げるので、お願いできませんか。", "前回から金額を上げて、¥19,900を再提案します。",
    "前回の提示から上げて歩み寄り、¥21,600とします。", "さらに価格を上げて、¥23,700を提示します。",
    "こんにちはにゃ。¥18,900で譲ってほしいにゃ。", "歩み寄って¥19,900に上げてみるにゃ。どうかにゃ。",
    "さらに歩み寄って¥21,600に上げてお願いするにゃ。", "もう一度歩み寄って¥23,700に上げてみるにゃ。",
    "初回の提示として、¥3,500で購入を希望します。", "めっちゃ欲しいんだけど、¥3,500で購入できるかな。",
    "お返事ありがと。金額を上げて¥3,700にするのはどうかな。", "こちらも歩み寄って、¥4,000に上げてみるよ。どうかな。",
    "それならさらに上げて¥4,100でお願いしたいな。", "前回から歩み寄って上げて、¥23,700を提示します。",
    _UP_TO_BLOCKED[0], _UP_TO_BLOCKED[1],
]
REAL_PERSONA_SELLER = [
    "お問い合わせありがとうございます。¥5,000ではいかがでしょうか。", "ご提示ありがとうございます。歩み寄って¥4,700ではいかがでしょうか。",
    "ご提案感謝いたします。さらに下げて¥4,500でいかがでしょうか。", "ありがとうございます。下げて¥4,100でお譲りいたします。",
    "ご提示ありがとうございます。歩み寄って¥4,700でご提案します。", "ご検討ありがとうございます。金額を下げて¥4,500でいかがですか。",
    "歩み寄りありがとうございます。それでは¥4,100でお譲りします。", "歩み寄って価格を下げて、¥4,700をご提案いたします。",
    "こちらもさらに下げて、¥4,500ではいかがでしょうか。", "ご提案を受け入れ、下げて¥4,100でお譲りいたします。",
    "ご提示ありがとうございます。それでは下げて¥4,100でお譲りします。", "ご提示ありがとうございます。では下げて¥28,600でいかがでしょうか。",
    "ご提案感謝します。こちらも歩み寄って¥27,600はいかがでしょうか。", "ご提案ありがとうございます。¥28,600に下げてご提示いたします。",
    "歩み寄りまして、¥27,600にお値下げいたします。", "ご検討ありがとうございます。少し下げて¥28,600ではいかがでしょうか。",
    "ご提案を受け、価格を下げて¥28,600にいたします。", "こちらも歩み寄って値下げし、¥27,600を提案します。",
    "ご検討感謝いたします。では下げて¥28,600をご提示します。", "ありがとうございます。こちらも下げて¥27,600にいたします。",
    "歩み寄っていただき感謝します。下げて¥4,500はいかがでしょう。", "歩み寄っていただきありがとうございます。¥4,100でお譲りいたします。",
    _UP_TO_BLOCKED[2],
]


def test_up_to_check_blocks_only_the_real_lines_that_hint_a_limit():
    """本物のせりふ(新しい 6 キャラ)のうち、限度の言い方の検査で弾くのは「¥◯◯まで」の 3 本だけ。
    ふつうの申し出(「上げて¥4,000でどうでしょうか」「¥28,600に下げて」)は弾かない。"""
    blocked = [x for x in REAL_PERSONA_BUYER if ai._says_limit(x, ai.BUYER_LIMIT_WORDS + ai.BUYER_HOLD_WORDS)]
    blocked += [x for x in REAL_PERSONA_SELLER if ai._says_limit(x, ai.SELLER_LIMIT_WORDS)]
    assert blocked == _UP_TO_BLOCKED
    for ok in ("¥4,000でいかがですか。", "上げて¥4,000でお願いします。", "¥4,000に下げます。", "¥5,000から¥4,500に下げます。",
               # Codex のレビュー:「より高」「より安」「無理」を言葉で見ると、次のふつうの申し出まで弾いていた
               "前回より高い¥4,000でお願いします。", "前回より安く¥4,500でいかがでしょうか。", "無理を言ってすみませんが、¥4,000でお願いします。"):
        assert not ai._says_limit(ok, ai.BUYER_LIMIT_WORDS + ai.BUYER_HOLD_WORDS + ai.SELLER_LIMIT_WORDS), ok


def test_every_persona_fallback_line_passes_the_up_to_check():
    """全 10 キャラの定型文(買い手)と、売り手の定型文に「¥◯◯まで」は無い(検査を足しても定型文は落ちない)。"""
    for persona, lines in ai._BUYER_LINES.items():
        for kind, line in lines.items():
            assert not ai._says_limit(line.format(o="¥4,000"), ai.BUYER_LIMIT_WORDS), (persona, kind)
