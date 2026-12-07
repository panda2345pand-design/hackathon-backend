"""規則のシミュレーション(scripts/simulate_negotiation.py)と、同梱の成績表(models_ml/negotiation_sim.json)のテスト。"""
import json
import random
import statistics

from app.services import negotiation_report, negotiation_rule
from scripts import simulate_negotiation as sim


def _variant(key: str) -> dict:
    return next(v for v in sim.VARIANTS if v["key"] == key)


def test_before_rule_gives_the_numbers_first_reported():
    """直す前の規則の写しが、偏りを見つけたときの数字(2026-12-07 の協議の記録 round1_fable.md 付録 A)をそのまま出す。
    出品価格 6 種類・最低価格 60〜100%・上限 50〜100%(1 円きざみ)・10,000 回。"""
    rnd = random.Random(20261207)
    agreed = feasible = at_max = four = 0
    share, discount = [], []
    for i in range(10000):
        price = rnd.choice([1500, 3000, 4000, 6500, 12000, 30000])
        floor = int(price * rnd.uniform(0.60, 1.00))
        max_price = int(price * rnd.uniform(0.50, 1.00))
        out = sim.negotiate_before(price, floor, max_price, seed=i)
        feasible += max_price >= floor
        if out["outcome"] == "agreed":
            agreed += 1
            p = out["agreed_price"]
            discount.append(1 - p / price)
            four += len(out["rounds"]) == 4
            if max_price > floor:
                share.append((p - floor) / (max_price - floor))
                at_max += p == max_price
    assert (agreed, feasible, four) == (4072, 4072, 2780)
    assert (round(statistics.mean(share), 2), round(statistics.median(share), 2)) == (0.78, 0.77)  # 売り手の取り分
    assert round(at_max / len(share), 3) == 0.318  # 買い手の上限ちょうどの合意
    assert round(statistics.mean(discount), 3) == 0.174


def test_rules_differ_only_where_they_should():
    """3 つの規則の違い:「位置だけ直した」は、直す前と最後の往復だけが違う。いまの規則は、そこから
    「一度出した金額を取り消したことになる合意」だけを直したもの(提示の出方は 3 つとも同じ)。"""
    rnd = random.Random(3)
    for i in range(2000):
        price = rnd.choice(sim.PRICES)
        floor, max_price = rnd.randrange(100, price + 1, 100), rnd.randrange(100, price + 200, 100)
        old = sim.negotiate_before(price, floor, max_price, i)
        middle = negotiation_rule.negotiate(price, floor, max_price, i, hold_offer=False)
        now = negotiation_rule.negotiate(price, floor, max_price, i)
        assert old["outcome"] == middle["outcome"] == now["outcome"] and old["rounds"][:3] == middle["rounds"][:3] == now["rounds"][:3]
        if len(old["rounds"]) < 4 or old["outcome"] == "no_deal":
            assert old == middle
        else:  # 最後の往復で合意:どの規則でも、最低価格以上・上限以下
            assert all(floor <= x["agreed_price"] <= max_price for x in (old, middle, now))
        rounds = middle["rounds"]
        took_back = (middle["outcome"] == "agreed" and len(rounds) > 1
                     and not rounds[-2]["buyer_offer"] <= middle["agreed_price"] <= rounds[-2]["seller_ask"])
        assert (now["agreed_price"] != middle["agreed_price"]) == took_back
        if now["outcome"] == "agreed" and len(now["rounds"]) == 4:
            # 4 往復目で合意:いまの規則の記録では、買い手の 4 往復目の提示は合意額(それまでは買い手の上限)
            assert now["rounds"][3]["buyer_offer"] == now["agreed_price"] and middle["rounds"][3]["buyer_offer"] == max_price
        else:
            assert now["rounds"] == middle["rounds"]


def test_the_true_floor_is_always_among_the_candidates():
    """買い手に残る最低価格の候補(式で数える)に、本当の最低価格が必ず入っている。入っていなければ、数え方が間違っている。"""
    rnd = random.Random(11)
    for i in range(600):
        variant = rnd.choice(sim.VARIANTS)
        price = rnd.choice(sim.PRICES[:4])
        floor, max_price = rnd.randrange(100, price + 1, 100), rnd.randrange(100, price, 100)
        out = sim.run_variant(variant, price, floor, max_price, i)
        weights = sim.belief(variant, price, max_price, out)
        assert floor in weights and weights[floor] > 0, (variant["key"], price, floor, max_price, out)
        # 起こりやすさが 0 より大きい候補は、どれも「ありうる」候補(逆は、乱数がちょうど境目のときだけ起こる候補が落ちる)
        assert set(weights) <= set(sim.floor_candidates(variant, price, max_price, out))
        assert 1 <= sim.likely_count(weights) <= len(weights)


def test_candidate_likelihood_matches_the_real_rule():
    """候補ごとの「起こりやすさ」の式を、本物の規則を 2 万回回した頻度と突き合わせる(買い手の提示が毎回同じになる組を使う)。"""
    runs = 20000
    for key, price, floor, max_price in (("b_15_85", 3000, 1800, 2000), ("before", 3000, 1800, 2000), ("b_15_85", 3000, 2300, 2000)):
        variant = _variant(key)
        out = sim.run_variant(variant, price, floor, max_price, "a")
        weights = sim.belief(variant, price, max_price, out)
        counts = {f: sum(sim.run_variant(variant, price, f, max_price, i) == out for i in range(runs)) for f in weights}
        for f, x in weights.items():  # 式の確率と頻度の差が、数え間違いでは説明できないほど大きくないこと(標準誤差の 4 倍 + 0.0002)
            assert abs(x - counts[f] / runs) < 4 * (x / runs) ** 0.5 + 0.0002, (key, f, x, counts[f] / runs)
        impossible = [f for f in range(100, price + 1, 100) if f not in weights]
        assert not any(sim.run_variant(variant, price, f, max_price, i) == out for f in impossible for i in range(300))


def test_final_rule_likelihood_matches_the_real_rule():
    """いまの規則(一度出した金額を取り消さない)の「起こりやすさ」の式を、本物の規則の頻度と突き合わせる。
    買い手の提示の出方は最低価格と関係がないので、買い手の 1〜3 往復目の提示が同じだった回だけを集めて比べる。
    合意額が「買い手が 3 往復目に出した額」と同じ合意(引き上げられたかもしれない)と、それより高い合意の両方を見る。"""
    variant, price, max_price, floor = _variant(sim.AFTER), 3000, 2400, 2000
    same_offers = {}
    for i in range(60000):  # 最低価格 = 出品価格なら必ず 4 往復の不成立になり、買い手の提示が全部見える
        offers = tuple(r["buyer_offer"] for r in negotiation_rule.negotiate(price, price, max_price, i)["rounds"][:3])
        same_offers.setdefault(offers, []).append(i)
    seen = set()
    for seed in (0, 3):
        out = sim.run_variant(variant, price, floor, max_price, seed)
        offers = tuple(r["buyer_offer"] for r in out["rounds"][:3])
        seen.add("lifted" if out["agreed_price"] == offers[2] else "free")
        seeds = same_offers[offers]
        assert len(out["rounds"]) == 4 and len(seeds) > 5000
        weights = sim.belief(variant, price, max_price, out)
        assert floor in weights
        for f in range(100, price + 1, 100):
            x = weights.get(f, 0.0)
            frequency = sum(sim.run_variant(variant, price, f, max_price, i) == out for i in seeds) / len(seeds)
            assert abs(x - frequency) < 4 * (x / len(seeds)) ** 0.5 + 0.0005, (seed, f, x, frequency)
    assert seen == {"lifted", "free"}


def test_seed_known_buyer_pins_the_floor():
    """種を知っている買い手(2026-12-07 までの本番)は、不成立 1 回で最低価格をほぼ 1 通りに絞れる。種を知らなければ絞れない。"""
    variant = _variant(sim.AFTER)
    out = negotiation_rule.negotiate(30000, 24000, 100, "s")
    assert sim.replay_candidates(variant, 30000, 100, out, "s") == [24000]
    assert len(sim.floor_candidates(variant, 30000, 100, out)) > 5


def test_bundled_numbers_are_current():
    """同梱の成績表が、いまの規則で測り直した数字と同じ(規則を変えたら測り直すこと:python -m scripts.simulate_negotiation)。"""
    bundled = json.loads(sim.JSON_PATH.read_text(encoding="utf-8"))
    assert bundled["rule"] == {**negotiation_rule.constants(), "fingerprint": negotiation_rule.fingerprint()}
    assert (bundled["before"], bundled["middle"], bundled["after"]) == ("before", sim.CHOSEN, sim.AFTER)
    assert bundled["runs_per_condition"] >= 10000
    assert [c["key"] for c in bundled["conditions"]] == [c["key"] for c in sim.CONDITIONS]
    for i, condition in enumerate(sim.CONDITIONS):
        cases = sim.scenarios(condition)
        for key in (bundled["before"], bundled["middle"], bundled["after"]):
            assert sim.measure(condition, _variant(key), cases) == bundled["conditions"][i]["results"][key], (condition["key"], key)
        if i == 0:  # 探る買い手の数字は、時間がかかるので 1 条件だけ測り直す
            assert sim.measure_probing(condition, cases) == bundled["conditions"][i]["probing"]
    assert sim.REPORT_PATH.read_text(encoding="utf-8") == sim.report(bundled)  # 報告の文は、この JSON から作ったもの


def test_bundled_numbers_keep_the_promises():
    """成績表の中身:どの条件・どの案でも、合意できる組は全部合意し、最低価格割れ・上限超えは 0 件。
    位置だけ直した規則は取り分がほぼ半分。いまの規則は、一度出した金額を取り消した合意が 0 件で、取り分は直す前より半々に近い。"""
    bundled = json.loads(sim.JSON_PATH.read_text(encoding="utf-8"))
    for condition in bundled["conditions"]:
        for key, result in condition["results"].items():
            assert result["agreed"] == result["feasible"] and result["efficiency"] == 1.0, (condition["key"], key)
            assert result["below_floor"] == result["above_max"] == result["above_list"] == result["agreed_when_infeasible"] == 0
        before, middle, after = (condition["results"][bundled[k]] for k in ("before", "middle", "after"))
        assert before["seller_share_mean"] > 0.75 and 0.45 <= middle["seller_share_mean"] <= 0.55
        assert middle["seller_share_mean"] <= after["seller_share_mean"] <= 0.65 < before["seller_share_mean"]
        assert after["at_max_rate"] < before["at_max_rate"] / 2
        assert after["below_buyer_offer"] == after["above_seller_ask"] == 0  # いまの規則は、一度出した金額を取り消さない
        # 買い手の上限が出品者に分かる合意:いまの規則では、上限が出品価格の 70% より低い買い手の分だけ(見本に近い 2 つの条件では 0)
        assert after["buyer_max_known_rate"] < 0.25 < 0.7 < middle["buyer_max_known_rate"] <= before["buyer_max_known_rate"]
        assert middle["below_buyer_offer"] > 0 and before["above_seller_ask"] > 0  # 足す前は、実際に起きていた


def test_ai_info_returns_the_report(client):
    data = client.get("/ai/info").json()["negotiation"]
    assert data["rule"] == negotiation_rule.rule_text()
    report = data["simulation"]
    assert report["available"] is True and report["runs_per_condition"] == 10000
    assert report["settle_share"] == list(negotiation_rule.SETTLE_SHARE)
    assert [c["key"] for c in report["conditions"]] == ["sample", "default_max", "wide"]
    for c in report["conditions"]:
        assert c["agreed"] == c["feasible"] and c["before"]["unsafe"] == c["after"]["unsafe"] == 0
        assert c["before"]["seller_share_mean"] > c["after"]["seller_share_mean"] and c["assumption"]
        assert set(c["after"]) == {"seller_share_mean", "at_max_rate", "at_floor_rate", "guess_rate", "likely_candidates",
                                   "buyer_max_known_rate", "unsafe"}
        assert c["after"]["buyer_max_known_rate"] < c["before"]["buyer_max_known_rate"]


def test_report_is_hidden_when_numbers_are_for_another_rule(monkeypatch, tmp_path):
    """規則を変えたのに測り直していない・ファイルが無い → 古い数字を出さずに「無い」と返す。"""
    negotiation_report.summary.cache_clear()
    monkeypatch.setattr(negotiation_rule, "SETTLE_SHARE", (0.4, 0.6))
    assert negotiation_report.summary() == {"available": False}
    negotiation_report.summary.cache_clear()
    monkeypatch.undo()
    monkeypatch.setattr(negotiation_report, "PATH", tmp_path / "none.json")
    assert negotiation_report.summary() == {"available": False}
    negotiation_report.summary.cache_clear()
    monkeypatch.undo()
    assert negotiation_report.summary()["available"] is True
    negotiation_report.summary.cache_clear()


def test_report_is_hidden_when_any_part_of_the_rule_changed(monkeypatch):
    """成績表は、測ったときの規則といまの規則が同じときだけ出す。位置の範囲だけでなく、どの定数を変えても・計算の中身を変えても隠す。
    (はじめは位置の範囲 SETTLE_SHARE しか比べていなかったので、ほかの定数を変えても古い成績を「いまの成績」として返した。レビューで見つかった)"""
    changes = [("START_PERCENT", 60), ("ROUNDS", 5), ("SELLER_LAST_STEP_MIN", 0.5), ("SELLER_LAST_STEP_MAX", 0.95), ("UNIT", 10),
               ("SETTLE_SHARE", (0.4, 0.6)), ("settle_price", lambda floor, ceiling, share: ceiling)]
    for name, value in changes:
        negotiation_report.summary.cache_clear()
        monkeypatch.setattr(negotiation_rule, name, value)
        assert negotiation_report.summary() == {"available": False}, name
        monkeypatch.undo()
    negotiation_report.summary.cache_clear()
    assert negotiation_report.summary()["available"] is True  # 元に戻せば、また出る
    negotiation_report.summary.cache_clear()
