"""AI 同士の価格交渉の「数字の規則」の単体テスト(DB も Gemini も使わない)。"""
import random

import pytest

from app.services import negotiation_rule
from app.services.negotiation_rule import negotiate, rule_text, settle_price

SEEDS = range(40)


@pytest.mark.parametrize("max_price", [5000, 5001, 9_999_999])
def test_max_at_or_above_list_price_agrees_in_round_1_at_list_price(max_price):
    for seed in SEEDS:
        out = negotiate(price=5000, floor=4000, max_price=max_price, seed=seed)
        assert out == {"outcome": "agreed", "agreed_price": 5000,
                       "rounds": [{"round": 1, "buyer_offer": 5000, "seller_ask": 5000}]}


def test_same_seed_same_result():
    assert negotiate(6500, 5600, 6000, seed="item:buyer:1") == negotiate(6500, 5600, 6000, seed="item:buyer:1")
    assert negotiate(6500, 5600, 6000, seed=7) == negotiate(6500, 5600, 6000, seed=7)


def test_fixed_example():
    """seed を決めれば結果は固定(乱数の列が変わっていないことの確認)。"""
    # 出品 10,000 円・最低 6,000 円・上限 9,900 円:2 往復目に提示が届く。2 つの中間は ¥8,900 だが、売り手は 1 往復目に
    # ¥8,800 を見せているので、それより高くはしない → ¥8,800 で合意
    assert negotiate(price=10000, floor=6000, max_price=9900, seed=1) == {
        "outcome": "agreed", "agreed_price": 8800,
        "rounds": [{"round": 1, "buyer_offer": 7300, "seller_ask": 8800}, {"round": 2, "buyer_offer": 9200, "seller_ask": 8700}]}
    # 出品 4,000 円・最低 3,200 円・上限 3,600 円:4 往復目まで進み、最低価格と上限のあいだの金額で合意
    assert negotiate(price=4000, floor=3200, max_price=3600, seed=3) == {
        "outcome": "agreed", "agreed_price": 3500,
        "rounds": [{"round": 1, "buyer_offer": 2900, "seller_ask": 4000}, {"round": 2, "buyer_offer": 3000, "seller_ask": 4000},
                   {"round": 3, "buyer_offer": 3200, "seller_ask": 3700}, {"round": 4, "buyer_offer": 3500, "seller_ask": 3500}]}


def test_new_seed_is_unpredictable():
    """本番の種:128 ビット以上で、呼ぶたびに違う(買い手が知っている値から作らない)。"""
    seeds = {negotiation_rule.new_seed() for _ in range(200)}
    assert len(seeds) == 200 and all(len(seed) == 32 and int(seed, 16) >= 0 for seed in seeds)


def test_settle_price():
    """最後の往復の合意額:最低価格から上の端へ share だけ進んだ金額。上の端から 100 円単位で下げた金額になる。"""
    assert settle_price(3200, 3600, 1.0) == 3600 and settle_price(3200, 3600, 0.0) == 3200
    assert [settle_price(3200, 3600, x / 100) for x in (15, 40, 50, 60, 85)] == [3300, 3400, 3400, 3400, 3500]
    # 端数のある最低価格(¥3,230)は、合意額に出てこない。いちばん下でも「上の端から 100 円単位で下げた、最低価格以上の金額」
    assert settle_price(3230, 3600, 0.0) == 3300 and settle_price(3230, 3650, 0.0) == 3250
    assert settle_price(4500, 4500, 0.5) == 4500 and settle_price(4450, 4500, 0.0) == 4500  # 幅が 100 円に満たなければ上の端
    rnd = random.Random(7)
    for _ in range(3000):
        floor = rnd.randint(1, 50_000)
        ceiling = floor + rnd.choice([0, rnd.randint(0, 99), rnd.randint(0, 5000)])
        a, b = sorted((rnd.random(), rnd.random()))
        low, high = settle_price(floor, ceiling, a), settle_price(floor, ceiling, b)
        assert floor <= low <= high <= ceiling and (ceiling - low) % 100 == 0  # 範囲の中・位置が上がれば金額も上がる(下がらない)


def test_last_round_settles_between_floor_and_max():
    """4 往復目まで進んだら、合意額は「最低価格と上の端のあいだ」。買い手の上限にも、最低価格にも寄らない。
    2026-12-07 までは上限に寄っていた(届けば上限と売り手の提示の中間、届かなければ上限そのもの)。"""
    prices, shares = [], []
    for seed in range(2000):
        out = negotiate(price=4000, floor=3200, max_price=3600, seed=seed)
        rounds = out["rounds"]
        if len(rounds) < 4:
            continue
        ceiling = min(3600, rounds[2]["seller_ask"])  # 上の端 = 上限と、売り手が 3 往復目に見せた提示の低いほう
        assert rounds[3] == {"round": 4, "buyer_offer": out["agreed_price"], "seller_ask": out["agreed_price"]}
        assert 3200 <= out["agreed_price"] <= ceiling and (ceiling - out["agreed_price"]) % 100 == 0
        prices.append(out["agreed_price"])
        shares.append((out["agreed_price"] - 3200) / 400)
    assert len(prices) > 1500
    assert 0.45 < sum(shares) / len(shares) < 0.60  # 分け合える幅(400 円)を、平均でほぼ半分ずつ(直す前は 8 割が売り手)
    assert prices.count(3600) == 0 and prices.count(3200) < len(prices) * 0.05  # 直す前は、上限ちょうど(¥3,600)がいちばん多かった
    assert {3300, 3400, 3500} <= set(prices)


def test_last_round_never_goes_above_what_the_seller_already_asked():
    """売り手が 3 往復目に見せた提示より高い金額では合意しない(直す前は、買い手が上限を出すと、売り手の提示より高い中間で合意することがあった)。"""
    seen = 0
    for seed in range(3000):
        out = negotiate(price=4000, floor=2400, max_price=3900, seed=seed)
        rounds = out["rounds"]
        if len(rounds) == 4 and rounds[2]["seller_ask"] < 3900:
            seen += 1
            assert out["agreed_price"] <= rounds[2]["seller_ask"]
    assert seen > 100


def test_settle_share_can_be_given_for_simulation():
    """位置の範囲を引数で渡せる(シミュレーションで案を比べるため)。(1.0, 1.0) なら上の端、(0.0, 0.0) ならいちばん下。
    いちばん下は、最低価格と「買い手が 3 往復目に出した提示」の高いほう。hold_offer=False なら最低価格。"""
    for seed in SEEDS:
        top = negotiate(4000, 3200, 3600, seed, settle_share=(1.0, 1.0))
        bottom = negotiate(4000, 3200, 3600, seed, settle_share=(0.0, 0.0))
        free = negotiate(4000, 3200, 3600, seed, settle_share=(0.0, 0.0), hold_offer=False)
        assert top["rounds"][:3] == bottom["rounds"][:3] == free["rounds"][:3]  # 3 往復目までは同じ
        if len(top["rounds"]) == 4:
            assert top["agreed_price"] == min(3600, top["rounds"][2]["seller_ask"])
            assert bottom["agreed_price"] == max(3200, bottom["rounds"][2]["buyer_offer"]) and free["agreed_price"] == 3200


def test_last_round_never_goes_below_what_the_buyer_already_offered():
    """買い手が 3 往復目に出した提示より安い金額では合意しない(「¥3,400 を出していた買い手に ¥3,300 で売る」を起こさない)。
    この決まりを足す前(hold_offer=False)は、この組で 4 往復目の合意の 2 割ほどがそうなっていた。"""
    lifted = below_before = four = 0
    for seed in range(3000):
        out = negotiate(price=4000, floor=3200, max_price=3600, seed=seed)
        before = negotiate(price=4000, floor=3200, max_price=3600, seed=seed, hold_offer=False)
        if len(out["rounds"]) < 4:
            continue
        four += 1
        offered = out["rounds"][2]["buyer_offer"]
        assert out["agreed_price"] >= offered and out["agreed_price"] == max(before["agreed_price"], offered)
        below_before += before["agreed_price"] < offered
        lifted += out["agreed_price"] != before["agreed_price"]
    assert four > 2000 and lifted == below_before and 0.15 < below_before / four < 0.35


def test_middle_stays_between_the_previous_offers():
    """1〜3 往復目の「2 つの中間」も、前の往復に買い手が出した額より安くせず、売り手が見せた額より高くしない。
    この決まりを足す前(hold_offer=False)は、提示が一気に動いた往復で、中間がその外に出ることがあった。"""
    rnd = random.Random(5)
    low = high = 0
    for i in range(20000):
        price = rnd.choice([3000, 6500, 12000, 30000])
        floor, max_price = rnd.randrange(price // 2, price + 1, 100), rnd.randrange(price // 2, price, 100)
        out, before = negotiate(price, floor, max_price, i), negotiate(price, floor, max_price, i, hold_offer=False)
        rounds = out["rounds"]
        if out["outcome"] != "agreed" or not 2 <= len(rounds) <= 3:
            continue
        previous = rounds[-2]
        assert previous["buyer_offer"] <= out["agreed_price"] <= previous["seller_ask"]
        assert rounds[-1]["seller_ask"] <= out["agreed_price"] <= rounds[-1]["buyer_offer"]  # その往復の 2 つの提示のあいだ、も変わらない
        low += before["agreed_price"] < previous["buyer_offer"]
        high += before["agreed_price"] > previous["seller_ask"]
        if previous["buyer_offer"] <= before["agreed_price"] <= previous["seller_ask"]:
            assert out == before  # はじめから収まっている合意は、何も変わらない
    assert low > 20 and high > 20  # 足す前は、どちらの向きにも実際に起きていた


def test_buyer_max_is_not_in_the_record_when_agreed_in_the_last_round():
    """4 往復目で合意するとき、記録の買い手の 4 往復目の提示は合意額(上限そのものではない)。売り手は同じ金額で受ける。
    不成立のときだけ、買い手の 4 往復目の提示は上限になる。"""
    lower = 0
    for seed in range(500):
        out = negotiate(price=4000, floor=3200, max_price=3600, seed=seed)
        if len(out["rounds"]) == 4:
            assert out["rounds"][3]["buyer_offer"] == out["rounds"][3]["seller_ask"] == out["agreed_price"]
            lower += out["agreed_price"] < 3600
            if out["agreed_price"] < 3600:
                assert all(r["buyer_offer"] != 3600 for r in out["rounds"])  # 上限 ¥3,600 は、どの往復にも出てこない
        offers = [r["buyer_offer"] for r in out["rounds"]]
        assert offers == sorted(offers)  # 買い手の提示は、往復ごとに上がる(下がらない)
    assert lower > 300
    no_deal = negotiate(price=4000, floor=3200, max_price=3000, seed=1)
    assert no_deal["outcome"] == "no_deal" and no_deal["rounds"][3]["buyer_offer"] == 3000


def test_buyer_who_starts_at_max_pays_max_in_the_last_round():
    """上限が出品価格の 70% より低い買い手は、はじめから上限を出している。出した額より安くはしないので、4 往復目の合意額は上限になる
    (この決まりで、合意額がまた上限に寄る組。数字は docs/negotiation_report.md の「広め」の条件)。"""
    for seed in SEEDS:
        out = negotiate(price=10000, floor=5000, max_price=5500, seed=seed)
        assert len(out["rounds"]) == 4 and out["agreed_price"] == 5500


def test_buyer_never_pays_more_than_the_seller_asked():
    """合意額は、その往復の売り手の提示以上・買い手の提示以下(提示が ¥3,600 と ¥3,500 なら ¥3,500 で、¥3,600 にはしない)。"""
    for seed in range(300):
        out = negotiate(price=4000, floor=3200, max_price=3600, seed=seed)
        last = out["rounds"][-1]
        assert out["outcome"] == "agreed"
        assert last["seller_ask"] <= out["agreed_price"] <= last["buyer_offer"]


def test_different_seeds_give_different_steps():
    """歩み寄る幅は seed ごとに違う(幅が一定だと、提示から相手の限度額を逆算できてしまう)。"""
    def asks(seed):
        return tuple(r["seller_ask"] for r in negotiate(100_000, 50_000, 40_000, seed)["rounds"])

    def offers(seed):
        return tuple(r["buyer_offer"] for r in negotiate(100_000, 99_000, 90_000, seed)["rounds"])

    assert len({asks(s) for s in SEEDS}) > 30 and len({offers(s) for s in SEEDS}) > 30
    # 同じ出品価格・同じ最低価格でも、最後の提示(4 往復目)がばらつく → 最後の提示から最低価格は決まらない
    assert len({asks(s)[-1] for s in SEEDS}) > 20
    for s in SEEDS:  # 1 回の交渉の中でも、下げ幅は一定ではない
        a = asks(s)
        assert len({a[0] - a[1], a[1] - a[2], a[2] - a[3]}) > 1 or a[0] == a[3], a


def test_no_deal_when_max_is_below_floor():
    for seed in SEEDS:
        out = negotiate(price=5000, floor=4500, max_price=4400, seed=seed)
        assert out["outcome"] == "no_deal" and out["agreed_price"] is None
        assert [r["round"] for r in out["rounds"]] == [1, 2, 3, 4]
        assert out["rounds"][-1]["buyer_offer"] == 4400  # 買い手は最後に上限を出す
        assert all(r["seller_ask"] > 4500 for r in out["rounds"])  # 売り手の提示に、最低価格そのものは出てこない
        assert all(r["buyer_offer"] < r["seller_ask"] for r in out["rounds"])


def test_agrees_in_the_last_round_when_max_equals_floor():
    """上限 = 最低価格。売り手は最低価格まで下げて見せないので 3 往復目までは届かないが、最後の往復で必ず合意する(金額は 1 つしかない)。"""
    for seed in SEEDS:
        out = negotiate(price=5000, floor=4500, max_price=4500, seed=seed)
        assert out["outcome"] == "agreed" and out["agreed_price"] == 4500 and len(out["rounds"]) == 4
        assert out["rounds"][-1] == {"round": 4, "buyer_offer": 4500, "seller_ask": 4500}  # 最後の往復の売り手の提示 = 合意額
        assert all(r["seller_ask"] > 4500 for r in out["rounds"][:-1])


def test_amounts_are_rounded_to_100_yen():
    for seed in SEEDS:
        out = negotiate(price=6480, floor=5230, max_price=5990, seed=seed)
        for r in out["rounds"][:-1]:
            assert r["buyer_offer"] % 100 == 0 or r["buyer_offer"] == 6480 * 70 // 100, r  # 出発点(70%)だけは端数あり
            assert r["seller_ask"] % 100 == 0 or r["seller_ask"] == 6480, r                 # 出品価格そのものだけは端数あり
        assert out["outcome"] == "agreed"


def test_floor_equal_to_price():
    """最低価格 = 出品価格(値下げしない)。定価未満の上限では不成立、定価以上なら定価で合意。"""
    for seed in SEEDS:
        out = negotiate(price=3000, floor=3000, max_price=2999, seed=seed)
        assert out["outcome"] == "no_deal" and all(r["seller_ask"] == 3000 for r in out["rounds"])
        assert negotiate(price=3000, floor=3000, max_price=3000, seed=seed)["agreed_price"] == 3000


def test_tiny_prices():
    for seed in SEEDS:
        assert negotiate(100, 100, 100, seed)["agreed_price"] == 100
        assert negotiate(100, 100, 99, seed)["outcome"] == "no_deal"
        out = negotiate(100, 50, 60, seed)
        assert out["outcome"] == "agreed" and 50 <= out["agreed_price"] <= 60
        out = negotiate(100, 1, 1, seed)
        assert out["outcome"] == "agreed" and out["agreed_price"] == 1
        assert all(r["buyer_offer"] >= 1 for r in out["rounds"])  # 0 円の提示は出さない


def test_low_max_starts_at_max():
    """上限が出品価格の 70% より低いとき、買い手は最初から上限を出す(上限より高くは出せない)。"""
    for seed in SEEDS:
        out = negotiate(price=10000, floor=5000, max_price=5500, seed=seed)
        assert all(r["buyer_offer"] == 5500 for r in out["rounds"])
        assert out["outcome"] == "agreed" and 5000 <= out["agreed_price"] <= 5500


def _check_invariants(price, floor, max_price, seed):
    out = negotiate(price, floor, max_price, seed)
    where = f"price={price} floor={floor} max={max_price} seed={seed} -> {out}"
    rounds = out["rounds"]
    assert (out["outcome"] == "agreed") == (max_price >= floor), where  # 成立するのは 上限 >= 最低価格 のときだけ
    assert 1 <= len(rounds) <= 4 and [r["round"] for r in rounds] == list(range(1, len(rounds) + 1)), where
    for a, b in zip(rounds, rounds[1:]):  # 買い手は下げない・売り手は上げない
        assert a["buyer_offer"] <= b["buyer_offer"] and a["seller_ask"] >= b["seller_ask"], where
    for r in rounds:  # どんな結果でも、売り手は最低価格より下げず、買い手は上限(と出品価格)より高く出さない
        assert floor <= r["seller_ask"] <= price and 1 <= r["buyer_offer"] <= min(max_price, price), where
    if out["outcome"] == "agreed":
        assert floor <= out["agreed_price"] <= min(max_price, price), where
        assert rounds[-1]["buyer_offer"] >= rounds[-1]["seller_ask"], where
        assert all(r["buyer_offer"] < r["seller_ask"] for r in rounds[:-1]), where  # 合意は「はじめて届いた往復」
        assert rounds[-1]["seller_ask"] <= out["agreed_price"] <= rounds[-1]["buyer_offer"], where  # 合意額は 2 つの提示のあいだ
        if len(rounds) == 4:  # 最後の往復:売り手の最後の提示 = 合意額。それまでに売り手が見せたどの提示よりも高くない
            assert rounds[-1]["seller_ask"] == out["agreed_price"] <= min(r["seller_ask"] for r in rounds[:-1]), where
        # どちらの AI も、一度出した金額を取り消さない:合意額は、買い手がそれまでに出したどの提示よりも安くなく、
        # 売り手がそれまでに見せたどの提示よりも高くない
        assert all(r["buyer_offer"] <= out["agreed_price"] <= r["seller_ask"] for r in rounds[:-1]), where
        # 合意したとき、買い手の上限は記録に出ない。出るのは、合意額が上限と同じときと、上限が出品価格の 70% 以下の買い手
        # (1 往復目から上限を出す)が 1 往復目に合意したときだけ
        if any(r["buyer_offer"] == max_price for r in rounds):
            assert out["agreed_price"] == max_price or (len(rounds) == 1 and max_price <= price * 70 // 100), where
    else:
        assert out["agreed_price"] is None and len(rounds) == 4, where
        assert rounds[-1]["buyer_offer"] == max_price, where
        # 不成立のとき、売り手の提示に最低価格そのものは出ない(最低価格 = 出品価格のときは、出品価格として公開済み)
        assert all(r["seller_ask"] > floor or floor == price for r in rounds), where
    assert out == negotiate(price, floor, max_price, seed), where  # 同じ seed なら同じ結果


def test_invariants_on_edge_values():
    for price in (100, 300, 350, 990, 1000, 1234, 5000, 6480, 99_900, 1_234_567):
        for floor in {1, price // 2, price * 8 // 10, price - 1, price} - {0}:
            for max_price in {1, floor - 1, floor, floor + 1, price * 7 // 10, price - 1, price, price + 1} - {0, -1}:
                for seed in range(8):
                    _check_invariants(price, floor, max_price, seed)


def test_invariants_on_random_values():
    """乱数で作った 5,000 通りの 出品価格・最低価格・上限・seed で、必ず守られるはずの性質を確かめる。"""
    rnd = random.Random(2026)
    for _ in range(5000):
        price = rnd.choice([rnd.randint(1, 500), rnd.randint(300, 20_000), rnd.randint(300, 9_999_999)])
        floor = rnd.randint(1, price)
        max_price = rnd.choice([rnd.randint(1, price + 10), rnd.randint(max(1, floor - 300), floor + 300)])
        _check_invariants(price, floor, max_price, rnd.randint(0, 10**9))


def test_rule_text():
    """決め方の説明:金額を入れない。成立の条件・幅を毎回変えること・Gemini はせりふだけ、を言う。"""
    text = rule_text()
    assert "¥" not in text and not any(ch.isdigit() for ch in text.replace("2 つ", "").replace("最大 4 往復", ""))
    assert "上限" in text and "最低価格" in text and "Gemini" in text
    # 「逆算できない」とは言わない(不成立をくり返すと言い当てられることがあるので、保証に読める言い方をしない)
    assert "推測しにくく" in text and "逆算" not in text and "できない" not in text
    assert "最後の往復" in text and "あいだ" in text  # 最後の往復の決め方(2026-12-07 に変えた)
    assert "実際の交渉では、Gemini はせりふだけ" in text  # Gemini を呼ばない試し台にも出る文なので、範囲を付けて言う
    assert "一度出した金額は取り消しません" in text
    assert text.count("。") == 4


def test_fingerprint_changes_with_the_rule(monkeypatch):
    """規則の指紋:同じ規則なら同じ。規則の数字のどれを変えても、計算の中身を変えても、変わる。"""
    base = negotiation_rule.fingerprint()
    assert base == negotiation_rule.fingerprint() and len(base) == 16
    assert negotiation_rule.constants() == {"rounds": 4, "start_percent": 70, "unit": 100,
                                            "seller_last_step": [0.6, 0.9], "settle_share": [0.15, 0.85]}
    changes = [("START_PERCENT", 60), ("ROUNDS", 5), ("SELLER_LAST_STEP_MIN", 0.5), ("SELLER_LAST_STEP_MAX", 0.95), ("UNIT", 10),
               ("SETTLE_SHARE", (0.4, 0.6)), ("settle_price", lambda floor, ceiling, share: ceiling)]
    for name, value in changes:
        monkeypatch.setattr(negotiation_rule, name, value)
        assert negotiation_rule.fingerprint() != base, name
        monkeypatch.undo()
    assert negotiation_rule.fingerprint() == base
