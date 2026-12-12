"""進め方(早くまとめる / バランス)のテスト。買い手が選ぶ「計算の決まりの違い」で、Gemini は金額に関わらない。
守ること:限度が重なれば必ず合意する・最低価格割れ / 上限超えの合意は無い・上限そのものを出さない・
売り手の提示の出し方は進め方で変わらない(不成立をくり返して最低価格を探る買い手に、進め方で漏れ方を選ばせない)・
選ばなければバランスで、進め方を足す前と 1 円も変わらない。"""
import random
import statistics

import pytest

from app.services import negotiation_rule as rule
from app.services.negotiation_rule import negotiate
from tests.conftest import ITEM

PACES = (rule.QUICK, rule.BALANCED)


def _cases(n=600, seed=11):
    rnd = random.Random(seed)
    out = []
    for i in range(n):
        price = rnd.choice([300, 1500, 3000, 4000, 6500, 12000, 30000])
        out.append((price, rnd.randrange(100, price + 1, 100), rnd.randrange(100, price, 100), f"pace:{i}"))
    return out


def test_omitted_or_unknown_pace_is_balanced_and_unchanged():
    for price, floor, max_price, seed in _cases(300):
        base = negotiate(price, floor, max_price, seed)
        assert negotiate(price, floor, max_price, seed, rule.BALANCED) == base
        assert negotiate(price, floor, max_price, seed, "turbo") == base
        assert negotiate(price, floor, max_price, seed, None) == base
    assert rule.normalize_pace("") == rule.BALANCED and rule.normalize_pace("patient") == rule.BALANCED and rule.normalize_pace("quick") == rule.QUICK


@pytest.mark.parametrize("pace", PACES)
def test_every_pace_keeps_the_promises(pace):
    for price, floor, max_price, seed in _cases():
        out = negotiate(price, floor, max_price, seed, pace)
        rounds = out["rounds"]
        assert len(rounds) <= rule.ROUNDS
        if max_price >= floor:  # 限度が重なれば必ず合意する
            p = out["agreed_price"]
            assert out["outcome"] == rule.AGREED and floor <= p <= min(max_price, price)
        else:
            assert out["outcome"] == rule.NO_DEAL and out["agreed_price"] is None
            assert all(r["buyer_offer"] != max_price for r in rounds)  # 不成立の記録に上限そのものを出さない
        offers, asks = [r["buyer_offer"] for r in rounds], [r["seller_ask"] for r in rounds]
        assert offers == sorted(offers) and asks == sorted(asks, reverse=True)  # 一度出した金額は取り消さない
        assert all(o <= max_price for o in offers)


def test_seller_side_does_not_depend_on_pace():
    """売り手の提示(合意する前の往復)は、同じ種なら進め方によらず同じ。不成立の記録の売り手の提示は全部同じ。"""
    for price, floor, max_price, seed in _cases():
        outs = {p: negotiate(price, floor, max_price, seed, p) for p in PACES}
        if max_price < floor:
            asks = {p: [r["seller_ask"] for r in o["rounds"]] for p, o in outs.items()}
            assert asks[rule.QUICK] == asks[rule.BALANCED]
        if max_price < price:  # 売り手の AI の提示の予定(4 往復分)は、進め方によらず同じ
            plans = {p: rule._plan(price, floor, max_price, seed, p)[1] for p in PACES}
            assert plans[rule.QUICK] == plans[rule.BALANCED]


def test_paces_differ_in_the_promised_direction():
    """早くまとめる:合意額は高め・往復は少なめ(同じ組で比べる)。"""
    feasible = [c for c in _cases(1500, seed=5) if c[2] >= c[1] and c[2] < c[0]]
    mean_price, mean_rounds = {}, {}
    for p in PACES:
        outs = [negotiate(*c, p) for c in feasible]
        mean_price[p] = statistics.mean(o["agreed_price"] / c[0] for o, c in zip(outs, feasible))
        mean_rounds[p] = statistics.mean(len(o["rounds"]) for o in outs)
    assert mean_price[rule.QUICK] > mean_price[rule.BALANCED]
    assert mean_rounds[rule.QUICK] < mean_rounds[rule.BALANCED]


def test_pace_settle_share_never_lower_than_balanced():
    """合意額の位置の範囲の下の端を 15% より下げない(下げると、合意額から最低価格を言い当てやすくなる)。"""
    for p in PACES:
        low, high = rule.pace_settle_share(p)
        assert low >= rule.SETTLE_SHARE[0] and high - low >= 0.6


def test_pace_options_have_no_amounts():
    options = rule.pace_options()
    assert [o["key"] for o in options] == list(PACES)
    assert all("¥" not in o["description"] and o["label"] for o in options)


# ---------- API ----------
def test_auto_negotiate_with_pace(client, users, monkeypatch):
    item = client.post("/items", json={**ITEM, "min_price": 4000}, headers=users["alice"]).json()
    seen = []
    real = rule.negotiate
    monkeypatch.setattr(rule, "negotiate", lambda *a, **k: seen.append(k.get("pace")) or real(*a, **k))
    r = client.post(f"/items/{item['id']}/auto-negotiate", json={"max_price": 4500, "pace": "quick"}, headers=users["bob"])
    assert r.status_code == 200, r.text
    assert r.json()["pace"] == "quick" and r.json()["outcome"] == "agreed" and seen == ["quick"]
    r = client.post(f"/items/{item['id']}/auto-negotiate", json={"max_price": 4500, "pace": "evil"}, headers=users["carol"])
    assert r.json()["pace"] == "balanced" and seen[-1] == "balanced"
    listed = client.get(f"/items/{item['id']}/negotiations", headers=users["alice"]).json()["negotiations"]
    assert all(n["pace"] == "balanced" for n in listed)  # DB には保存しない(出品者には買い手の進め方を見せない)


def test_preview_and_info_have_paces(client):
    r = client.post("/ai/negotiation-preview", json={"list_price": 5000, "min_price": 4000, "max_price": 4500, "pace": "quick"})
    assert r.status_code == 200 and r.json()["pace"] == "quick" and r.json()["outcome"] == "agreed"
    paces = client.get("/ai/info").json()["negotiation"]["paces"]
    assert [p["key"] for p in paces] == ["quick", "balanced"]
