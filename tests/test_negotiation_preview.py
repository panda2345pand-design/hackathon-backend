"""規則の試し台(POST /ai/negotiation-preview)。

規則の具体的な金額には依存させない(規則は今後も直すことがある)。どの規則でも必ず守る性質だけを確かめる:
最低価格を下回らない・上限を超えない・出品価格を超えない・合意するのは上限 >= 最低価格のときだけ・入力の検証・ログインなし・
本番と同じ関数を呼ぶ・DB と Gemini に触らない・乱数の種が毎回違う。"""
import random

import pytest

from app.services import ai, negotiation_rule

URL = "/ai/negotiation-preview"


def body(list_price, min_price, max_price):
    return {"list_price": list_price, "min_price": min_price, "max_price": max_price}


def test_works_without_login(client):
    r = client.post(URL, json=body(5000, 4000, 4500))  # Authorization ヘッダーなし
    assert r.status_code == 200, r.text
    out = r.json()
    assert set(out) == {"outcome", "agreed_price", "list_price", "rounds", "source", "rule", "ai_inputs", "pace"}
    assert out["pace"] == "balanced"  # 進め方を送らなければバランス(2026-12-12)
    assert out["ai_inputs"] == ai.negotiation_inputs()  # 本番の交渉で Gemini に渡す項目の名前(試し台は Gemini を呼ばない)
    assert out["list_price"] == 5000 and out["source"] == "fallback" and out["rule"] == negotiation_rule.rule_text()
    for rnd in out["rounds"]:
        assert set(rnd) == {"round", "buyer_offer", "buyer_message", "seller_ask", "seller_message"}
        assert rnd["buyer_message"] and rnd["seller_message"]
    # 入れた最低価格・上限は返さない(画面が持っている。返り値をそのまま共有されても漏れないように)
    assert "min_price" not in out and "max_price" not in out


def test_properties_hold_for_random_inputs(client):
    """ランダムな 300 組で、最低価格割れ 0・上限超え 0・出品価格超え 0、合意するのは上限 >= 最低価格のときだけ。"""
    rng = random.Random(20261207)
    for _ in range(300):
        list_price = rng.randint(1, 200_000)
        min_price = rng.randint(1, list_price)
        max_price = rng.randint(1, 250_000)
        r = client.post(URL, json=body(list_price, min_price, max_price))
        assert r.status_code == 200, r.text
        out = r.json()
        rounds = out["rounds"]
        assert 1 <= len(rounds) <= negotiation_rule.ROUNDS
        assert [x["round"] for x in rounds] == list(range(1, len(rounds) + 1))
        assert all(x["buyer_offer"] <= max_price for x in rounds)
        assert all(min_price <= x["seller_ask"] <= list_price for x in rounds)
        if max_price >= min_price:
            assert out["outcome"] == "agreed", (list_price, min_price, max_price)
            assert min_price <= out["agreed_price"] <= min(max_price, list_price)
        else:
            assert out["outcome"] == "no_deal" and out["agreed_price"] is None, (list_price, min_price, max_price)


@pytest.mark.parametrize("payload", [
    body(0, 1, 1), body(1, 0, 1), body(1, 1, 0),                       # 1 円未満
    body(10_000_000, 1, 1), body(5000, 1, 10_000_000),                 # 上限 9,999,999 を超える
    body(5000.5, 4000, 4500), body("5000", 4000, 4500), body(5000.0, 4000, 4500),  # 整数ではない(strict)
    body(-1, 1, 1), {"list_price": 5000, "min_price": 4000},            # 負・項目が足りない
])
def test_rejects_invalid_numbers(client, payload):
    r = client.post(URL, json=payload)
    assert r.status_code == 422
    assert isinstance(r.json()["detail"], list)  # FastAPI 標準の 422


def test_rejects_min_price_above_list_price(client):
    r = client.post(URL, json=body(5000, 5001, 6000))
    assert r.status_code == 422
    assert r.json()["detail"]["code"] == "invalid_min_price"


def test_edges_are_accepted(client):
    for payload in (body(1, 1, 1), body(9_999_999, 9_999_999, 9_999_999), body(5000, 5000, 4999), body(5000, 1, 1)):
        r = client.post(URL, json=payload)
        assert r.status_code == 200, (payload, r.text)


def test_calls_the_production_rule_with_a_fresh_server_seed(client, monkeypatch):
    """本番と同じ negotiation_rule.negotiate() を、入れた数字そのままで呼ぶ。種はリクエストごとに違い、入力から作らない。"""
    calls = []
    real = negotiation_rule.negotiate

    def spy(price, floor, max_price, seed, pace=None):
        calls.append((price, floor, max_price, seed))
        return real(price, floor, max_price, seed, pace)

    monkeypatch.setattr(negotiation_rule, "negotiate", spy)
    for _ in range(5):
        assert client.post(URL, json=body(10_000, 6000, 8000)).status_code == 200
    assert [c[:3] for c in calls] == [(10_000, 6000, 8000)] * 5
    seeds = [c[3] for c in calls]
    assert len(set(seeds)) == 5
    assert all(isinstance(s, str) and len(s) >= 32 for s in seeds)


def test_does_not_touch_gemini_or_db(client, monkeypatch):
    def boom(*_args, **_kwargs):
        raise AssertionError("試し台は Gemini を呼ばない")

    monkeypatch.setattr(ai, "_ask_json", boom)
    monkeypatch.setattr(ai, "_gemini", boom)

    from app import db as app_db

    def no_db():
        raise AssertionError("試し台は DB を使わない")
        yield  # pragma: no cover

    client.app.dependency_overrides[app_db.get_db] = no_db
    monkeypatch.setattr(app_db, "SessionLocal", boom)
    try:
        r = client.post(URL, json=body(5000, 4000, 3500))
        assert r.status_code == 200, r.text
        assert r.json()["outcome"] == "no_deal"
    finally:
        client.app.dependency_overrides.pop(app_db.get_db, None)
