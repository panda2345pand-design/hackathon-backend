"""規則のシミュレーション(scripts/simulate_negotiation.py)と、同梱の成績表(models_ml/negotiation_sim.json)のテスト。"""
import json
import random
import statistics

from app.services import negotiation_report, negotiation_rule
from scripts import negotiation_rule_1207 as old_rule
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
    """2026-12-07 までの 3 つの規則の違い:「位置だけ直した」は、直す前と最後の往復だけが違う。「取り消さないを足した」は、そこから
    「一度出した金額を取り消したことになる合意」だけを直したもの(提示の出方は 3 つとも同じ)。規則の写し(negotiation_rule_1207)で確かめる。"""
    rnd = random.Random(3)
    for i in range(2000):
        price = rnd.choice(sim.PRICES)
        floor, max_price = rnd.randrange(100, price + 1, 100), rnd.randrange(100, price + 200, 100)
        old = sim.negotiate_before(price, floor, max_price, i)
        middle = old_rule.negotiate(price, floor, max_price, i, hold_offer=False)
        now = old_rule.negotiate(price, floor, max_price, i)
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
            # 4 往復目で合意:この規則の記録では、買い手の 4 往復目の提示は合意額(それまでは買い手の上限)
            assert now["rounds"][3]["buyer_offer"] == now["agreed_price"] and middle["rounds"][3]["buyer_offer"] == max_price
        else:
            assert now["rounds"] == middle["rounds"]


def test_previous_rule_copy_still_gives_the_bundled_numbers_and_the_new_rule_agrees_on_the_outcome():
    """いまの規則は、提示の出し方だけを作り直したもの:合意するかどうか(上限 >= 最低価格)は、やりとりを直す前の規則とまったく同じ。"""
    rnd = random.Random(9)
    for i in range(2000):
        price = rnd.choice(sim.PRICES)
        floor, max_price = rnd.randrange(100, price + 1, 100), rnd.randrange(100, price + 200, 100)
        before, now = old_rule.negotiate(price, floor, max_price, i), negotiation_rule.negotiate(price, floor, max_price, i)
        assert before["outcome"] == now["outcome"] == ("agreed" if max_price >= floor else "no_deal")
        if now["outcome"] == "agreed":
            assert floor <= now["agreed_price"] <= min(max_price, price)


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
    """やりとりを直す前の規則(一度出した金額を取り消さない)の「起こりやすさ」の式を、その規則の写しの頻度と突き合わせる。
    買い手の提示の出方は最低価格と関係がないので、買い手の 1〜3 往復目の提示が同じだった回だけを集めて比べる。
    合意額が「買い手が 3 往復目に出した額」と同じ合意(引き上げられたかもしれない)と、それより高い合意の両方を見る。"""
    variant, price, max_price, floor = _variant(sim.PREVIOUS), 3000, 2400, 2000
    same_offers = {}
    for i in range(60000):  # 最低価格 = 出品価格なら必ず 4 往復の不成立になり、買い手の提示が全部見える
        offers = tuple(r["buyer_offer"] for r in old_rule.negotiate(price, price, max_price, i)["rounds"][:3])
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


def _buyer_plan_fits(offers: list[int], out: dict) -> bool:
    """買い手の AI の予定の提示 offers が、見えた結果 out の買い手の側と合うか(買い手の予定は、最低価格と関係なく決まる)。
    1〜3 往復目に合意した記録の最後の提示は、売り手が前の往復に出した金額までしか上がらないので、「その金額以上の予定だった」で合う。"""
    rounds = out["rounds"]
    shown = [r["buyer_offer"] for r in rounds]
    if out["outcome"] == "agreed" and len(rounds) < negotiation_rule.ROUNDS:
        last = len(rounds) - 1
        if offers[:last] != shown[:last]:
            return False
        if last > 0 and shown[last] == rounds[last - 1]["seller_ask"]:
            return offers[last] >= shown[last]
        return offers[last] == shown[last]
    return offers[:3] == shown[:3]


def test_step_rule_likelihood_matches_the_real_rule():
    """いまの規則(毎往復かならず歩み寄る)の「起こりやすさ」の式を、本物の規則の頻度と突き合わせる。
    買い手の提示の出方は最低価格と関係がないので、買い手の予定の提示が見えた結果と合う回だけを集めて比べる。
    見る場合:4 往復目の合意額が「買い手の 3 往復目の提示 + 100 円」まで引き上げられたかもしれない合意/それより高い合意/不成立/
    売り手のはしごが 3 段に足りない商品(乱数なしで同じ金額をくり返す)/3 往復目・2 往復目に買い手の提示が売り手の出すはずの金額に届いた合意
    (買い手の提示額で合意したもの・売り手が前の往復に出した金額で合意したもの)。"""
    variant, runs, seen = _variant(sim.AFTER), 7000, set()
    cases = ((3000, 2400, 2000, 0), (3000, 2400, 2000, 4), (3000, 2000, 2600, 1), (1500, 1400, 1300, 2),
             (3000, 2900, 1500, 0), (3000, 2900, 1500, 3), (3000, 2900, 1500, 22))
    for price, max_price, floor, seed in cases:
        out = negotiation_rule.negotiate(price, floor, max_price, seed)
        rounds = out["rounds"]
        if out["outcome"] != "agreed":
            seen.add("no_deal")
        elif len(rounds) == 4:
            seen.add("lifted" if out["agreed_price"] == rounds[2]["buyer_offer"] + 100 else "free")
        else:
            seen.add(f"round {len(rounds)} " + ("met the ask" if out["agreed_price"] == rounds[-2]["seller_ask"] else "buyer's offer"))
        weights = sim.belief(variant, price, max_price, out)
        assert floor in weights
        for f in range(100, price + 1, 100):
            same = [i for i in range(runs) if _buyer_plan_fits(negotiation_rule._plan(price, f, max_price, i)[0], out)]
            assert len(same) > 150
            frequency = sum(negotiation_rule.negotiate(price, f, max_price, i) == out for i in same) / len(same)
            x = weights.get(f, 0.0)
            assert abs(x - frequency) < 4 * (x * (1 - x) / len(same)) ** 0.5 + 0.001, (price, max_price, seed, f, x, frequency)
    assert seen == {"lifted", "free", "no_deal", "round 3 buyer's offer", "round 3 met the ask", "round 2 buyer's offer"}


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
    assert (bundled["before"], bundled["middle"], bundled["previous"], bundled["after"]) == ("before", sim.CHOSEN, sim.PREVIOUS, sim.AFTER)
    assert bundled["runs_per_condition"] >= 10000
    assert [c["key"] for c in bundled["conditions"]] == [c["key"] for c in sim.CONDITIONS]
    for i, condition in enumerate(sim.CONDITIONS):
        cases = sim.scenarios(condition)
        for key in (bundled["before"], bundled["previous"], bundled["after"]):
            assert sim.measure(condition, _variant(key), cases) == bundled["conditions"][i]["results"][key], (condition["key"], key)
        assert sim.measure_lowball(condition, cases) == bundled["conditions"][i]["lowball"]
        assert sim.measure_yen(condition, cases) == bundled["conditions"][i]["yen_by_price"]
        if i == 0:  # 探る買い手の数字は、時間がかかるので 1 条件だけ測り直す
            assert sim.measure_probing(condition, cases) == bundled["conditions"][i]["probing"]
    assert sim.measure_reach(sim.CONDITIONS) == bundled["reach"]
    assert sim.REPORT_PATH.read_text(encoding="utf-8") == sim.report(bundled)  # 報告の文は、この JSON から作ったもの


def test_bundled_numbers_keep_the_promises():
    """成績表の中身:どの条件・どの案でも、合意できる組は全部合意し、最低価格割れ・上限超えは 0 件。
    位置だけ直した規則は取り分がほぼ半分。「取り消さないを足した」規則は、一度出した金額を取り消した合意が 0 件。
    いまの規則は、それに加えて、買い手が同じ額をくり返す交渉が 0 件で、取り分が 3 つの条件とも 44〜56%(PMさんと決めた上の線は 56%)。"""
    bundled = json.loads(sim.JSON_PATH.read_text(encoding="utf-8"))
    for condition in bundled["conditions"]:
        for key, result in condition["results"].items():
            assert result["agreed"] == result["feasible"] and result["efficiency"] == 1.0, (condition["key"], key)
            assert result["below_floor"] == result["above_max"] == result["above_list"] == result["agreed_when_infeasible"] == 0
        before, middle, previous, after = (condition["results"][bundled[k]] for k in ("before", "middle", "previous", "after"))
        assert before["seller_share_mean"] > 0.75 and 0.45 <= middle["seller_share_mean"] <= 0.55
        assert middle["seller_share_mean"] <= previous["seller_share_mean"] <= 0.65 < before["seller_share_mean"]
        assert previous["at_max_rate"] < before["at_max_rate"] / 2 and after["at_max_rate"] < before["at_max_rate"] / 2
        assert previous["below_buyer_offer"] == previous["above_seller_ask"] == 0  # 一度出した金額を取り消さない
        assert after["below_buyer_offer"] == after["above_seller_ask"] == 0
        assert previous["buyer_max_known_rate"] < 0.25 < 0.7 < middle["buyer_max_known_rate"] <= before["buyer_max_known_rate"]
        assert middle["below_buyer_offer"] > 0 and before["above_seller_ask"] > 0  # 足す前は、実際に起きていた
        # いまの規則:取り分は 44〜56%。買い手は同じ額をくり返さず、合意した記録に上限は出ない。動かなかった提示は 1 割未満
        assert 0.44 <= after["seller_share_mean"] <= 0.56
        assert after["buyer_repeats_rate"] == after["buyer_never_moves_rate"] == after["buyer_max_known_rate"] == 0
        assert after["still_rate"] < 0.1 < previous["still_rate"] and previous["buyer_repeats_rate"] > 0.4
        assert after["seller_repeats_rate"] < previous["seller_repeats_rate"] / 1.5
        # 上限を低めに入れると、合意できたはずの交渉が不成立になる(低くするほど増える)
        honest, five, ten = condition["lowball"]
        assert honest["no_deal_rate"] == 0 and 0.2 < five["no_deal_rate"] < ten["no_deal_rate"]
        assert five["gain_when_agreed_mean"] > honest["gain_mean"]
        # 円で見た得(出品価格ごと):合意した組を全部数えていて、高い商品ほど得も大きい。2 人とも 0 円より大きい
        yen = condition["yen_by_price"]
        assert [row["list_price"] for row in yen] == sim.PRICES and sum(row["agreed"] for row in yen) == after["agreed"]
        assert all(row["buyer_gain_yen_mean"] > 0 and row["seller_gain_yen_mean"] > 0 for row in yen)
        assert yen[0]["buyer_gain_yen_mean"] < yen[-1]["buyer_gain_yen_mean"] and yen[0]["seller_gain_yen_mean"] < yen[-1]["seller_gain_yen_mean"]
    # 直す前の「広め」では、買い手が一度も動かない交渉が 4 割あった(上限が出品価格の 70% 以下の買い手)
    assert bundled["conditions"][2]["results"][bundled["previous"]]["buyer_never_moves_rate"] > 0.4
    # 買い手がどこまで上げるかの値は、候補の中で、半々からいちばん離れた条件の離れ方がいちばん小さいもの
    assert sim.fairest_reach(bundled["reach"]) == negotiation_rule.BUYER_REACH
    worst = {row["reach"]: max(abs(x - 0.5) for x in row["seller_share_mean"].values()) for row in bundled["reach"]}
    assert worst[negotiation_rule.BUYER_REACH] < 0.06 < worst[1.0]


def test_ai_info_returns_the_report(client):
    data = client.get("/ai/info").json()["negotiation"]
    assert data["rule"] == negotiation_rule.rule_text()
    report = data["simulation"]
    assert set(report) == {"available", "what", "runs_per_condition", "secrecy_runs_per_condition", "conditions"}
    assert report["available"] is True and report["runs_per_condition"] == 10000
    assert [c["key"] for c in report["conditions"]] == ["sample", "default_max", "wide"]
    for c in report["conditions"]:
        assert set(c) == {"key", "label", "assumption", "runs", "feasible", "agreed", "unsafe", "buyer_saving_mean", "discount_mean",
                          "seller_gain_mean", "seller_share_mean", "at_max_rate", "at_floor_rate", "one_sided_rate", "lowball", "still_rate",
                          "guess_rate", "yen_by_price",
                          "buyer_max_known_rate", "probing", "paces"}
        # 進め方ごとの数字(2026-12-12)。どの進め方でも合意できる組は全部合意し、早くまとめるは売り手の取り分が大きく、言い当てられる割合は上がらない
        paces = {p["key"]: p for p in c["paces"]}
        assert list(paces) == ["quick", "balanced"] and all(p["efficiency"] == 1.0 for p in paces.values())
        assert paces["balanced"]["guess_rate"] == c["guess_rate"] and paces["balanced"]["seller_share_mean"] == c["seller_share_mean"]
        assert paces["quick"]["seller_share_mean"] > paces["balanced"]["seller_share_mean"]
        assert paces["quick"]["guess_rate"] <= paces["balanced"]["guess_rate"]
        assert c["agreed"] == c["feasible"] and c["unsafe"] == 0 and c["label"] and c["assumption"]
        assert 0 < c["buyer_saving_mean"] < c["discount_mean"] < 0.3 and 0 < c["seller_gain_mean"] < 0.2
        assert 0.44 <= c["seller_share_mean"] <= 0.56 and c["buyer_max_known_rate"] == 0
        assert c["one_sided_rate"] < 0.1 < c["at_max_rate"] + c["at_floor_rate"]
        assert [row["cut"] for row in c["lowball"]] == [0.0, 0.05, 0.1] and c["lowball"][0]["no_deal_rate"] == 0
        assert set(c["probing"]) == {"after_1_no_deal", "after_5_no_deals"}
        assert [row["list_price"] for row in c["yen_by_price"]] == [1500, 3000, 4000, 6500, 12000, 30000]
        assert all(set(row) == {"list_price", "agreed", "buyer_gain_yen_mean", "seller_gain_yen_mean"} for row in c["yen_by_price"])
    # 「ふつうの出品」の ¥4,000 の商品:買い手は上限より平均 ¥133 安く、売り手は最低価格より平均 ¥104 高く(画面の例に使う数字)
    assert report["conditions"][0]["yen_by_price"][2] == {"list_price": 4000, "agreed": 965, "buyer_gain_yen_mean": 133, "seller_gain_yen_mean": 104}
    assert "直す前" not in str(report)  # 直す前の規則との比べは、画面には返さない(開発の記録は docs/negotiation_report.md)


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
    changes = [("START_PERCENT", 60), ("BUYER_START_SHARE", (0.5, 0.6)), ("BUYER_REACH", 1.0), ("SELLER_LAST_STEP_MIN", 0.5),
               ("SELLER_LAST_STEP_MAX", 0.95), ("UNIT", 10), ("SETTLE_SHARE", (0.4, 0.6)),
               ("settle_price", lambda floor, ceiling, share: ceiling)]
    for name, value in changes:
        negotiation_report.summary.cache_clear()
        monkeypatch.setattr(negotiation_rule, name, value)
        assert negotiation_report.summary() == {"available": False}, name
        monkeypatch.undo()
    negotiation_report.summary.cache_clear()
    assert negotiation_report.summary()["available"] is True  # 元に戻せば、また出る
    negotiation_report.summary.cache_clear()
