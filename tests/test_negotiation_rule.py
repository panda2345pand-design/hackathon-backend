"""AI 同士の価格交渉の「数字の規則」の単体テスト(DB も Gemini も使わない)。"""
import random

import pytest

from app.services import negotiation_rule
from app.services.negotiation_rule import negotiate, rule_text, settle_price

SEEDS = range(40)


def _random_case(rnd):
    price = rnd.choice([1500, 3000, 4000, 6500, 12000, 30000])
    return price, rnd.randrange(price // 2, price + 1, 100), rnd.randrange(price // 2, price, 100)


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
    # 出品 10,000 円・最低 6,000 円・上限 9,900 円:3 往復目に買い手の提示が、売り手が出すはずだった金額(¥8,300)に届く。
    # 売り手は買い手の提示額 ¥8,500 で受ける(記録に ¥8,300 は出ない)
    assert negotiate(price=10000, floor=6000, max_price=9900, seed=1) == {
        "outcome": "agreed", "agreed_price": 8500,
        "rounds": [{"round": 1, "buyer_offer": 7300, "seller_ask": 9900}, {"round": 2, "buyer_offer": 7900, "seller_ask": 8800},
                   {"round": 3, "buyer_offer": 8500, "seller_ask": 8500}]}
    # 出品 4,000 円・最低 3,200 円・上限 3,600 円:どちらも毎往復動き、4 往復目に最低価格と上限のあいだの金額で合意
    assert negotiate(price=4000, floor=3200, max_price=3600, seed=3) == {
        "outcome": "agreed", "agreed_price": 3400,
        "rounds": [{"round": 1, "buyer_offer": 2800, "seller_ask": 4000}, {"round": 2, "buyer_offer": 3000, "seller_ask": 3800},
                   {"round": 3, "buyer_offer": 3200, "seller_ask": 3700}, {"round": 4, "buyer_offer": 3400, "seller_ask": 3400}]}
    # 出品 5,000 円・最低 4,200 円・上限 3,900 円(試し台の「不成立になる例」):両方が近づくが、届かずに不成立。
    # 買い手の 4 往復目の提示は ¥3,800(上限 ¥3,900 そのものは出さない。2026-12-08 までは ¥3,900 だった)
    assert negotiate(price=5000, floor=4200, max_price=3900, seed=2) == {
        "outcome": "no_deal", "agreed_price": None,
        "rounds": [{"round": 1, "buyer_offer": 3400, "seller_ask": 5000}, {"round": 2, "buyer_offer": 3500, "seller_ask": 4800},
                   {"round": 3, "buyer_offer": 3700, "seller_ask": 4600}, {"round": 4, "buyer_offer": 3800, "seller_ask": 4300}]}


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
    assert 0.42 < sum(shares) / len(shares) < 0.58  # 分け合える幅(400 円)を、平均でほぼ半分ずつ(直す前は 8 割が売り手)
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
    assert seen > 50


def test_buyer_also_comes_closer_in_the_last_round():
    """4 往復目の合意額は、買い手が 3 往復目に出した提示より高い(買い手の AI も最後の往復で歩み寄る。出した額より安くもしない)。
    上の端(上限か、売り手が 3 往復目に見せた提示)は超えない。位置で決めた金額がそれより安いときは、3 往復目の提示 + 100 円になる。"""
    four = lifted = 0
    for seed in range(3000):
        out = negotiate(price=4000, floor=3200, max_price=3600, seed=seed)
        rounds = out["rounds"]
        if len(rounds) < 4:
            continue
        four += 1
        offered, ceiling = rounds[2]["buyer_offer"], min(3600, rounds[2]["seller_ask"])
        assert offered < out["agreed_price"] <= ceiling
        lifted += out["agreed_price"] == offered + 100
    assert four > 2000 and 0.1 < lifted / four < 0.7


def test_buyer_max_is_not_in_the_record_when_agreed_in_the_last_round():
    """4 往復目で合意するとき、記録の買い手の 4 往復目の提示は合意額(上限そのものではない)。売り手は同じ金額で受ける。
    不成立のときも、買い手の提示に上限は出ない(下の test_buyer_max_is_not_in_the_record_when_no_deal)。"""
    lower = 0
    for seed in range(500):
        out = negotiate(price=4000, floor=3200, max_price=3600, seed=seed)
        if len(out["rounds"]) == 4:
            assert out["rounds"][3]["buyer_offer"] == out["rounds"][3]["seller_ask"] == out["agreed_price"]
            lower += out["agreed_price"] < 3600
            if out["agreed_price"] < 3600:
                assert all(r["buyer_offer"] != 3600 for r in out["rounds"])  # 上限 ¥3,600 は、どの往復にも出てこない
        offers = [r["buyer_offer"] for r in out["rounds"]]
        assert offers == sorted(set(offers))  # 買い手の提示は、往復ごとに上がる(同じ額をくり返さない)
    assert lower > 300


def test_buyer_max_is_not_in_the_record_when_no_deal():
    """不成立のとき、記録のどの提示も買い手の上限と一致しない(上限が 100 円単位でも、端数があっても)。
    2026-12-08 までは、買い手の 4 往復目の提示が上限そのものだった。出品者は自分の商品の交渉の記録を全部見られるので、
    不成立になった買い手の上限がそのまま見えていた(Codex のレビューで見つかった)。
    4 往復目の提示は、3 往復目より高く、「上限より安い、いちばん高い 100 円単位」以下。いつもその 100 円単位になるわけではない
    (いつもそこなら、出品者は「最後の提示 + 100 円以内が上限」と分かってしまう)。"""
    no_deal = negotiate(price=4000, floor=3200, max_price=3000, seed=1)
    assert no_deal["outcome"] == "no_deal" and no_deal["rounds"][2]["buyer_offer"] < no_deal["rounds"][3]["buyer_offer"] <= 2900
    rnd = random.Random(1208)
    seen = at_top = 0
    for i in range(20000):
        price = rnd.choice([1500, 3000, 4000, 6500, 12000, 30000])
        floor = rnd.randrange(price // 2, price + 1, 100)
        max_price = rnd.choice([rnd.randrange(price // 2, price, 100), rnd.randrange(price // 2, price)])  # 100 円単位と、端数あり
        if max_price >= floor:
            continue
        out = negotiate(price, floor, max_price, i)
        where = (price, floor, max_price, i, out)
        seen += 1
        offers = [r["buyer_offer"] for r in out["rounds"]]
        top = (max_price - 1) // 100 * 100  # 上限より安い、いちばん高い 100 円単位
        assert out["outcome"] == "no_deal" and len(offers) == 4, where
        assert all(offer < max_price for offer in offers) and offers[3] <= top == negotiation_rule.buyer_limit(price, max_price, i), where
        assert all(r["seller_ask"] != max_price for r in out["rounds"]), where  # 売り手の提示は、上限より高い最低価格の、さらに上
        assert offers[2] < offers[3] or offers[2] == offers[3] == top, where   # 4 往復目も上げる。上げないのは、もう限度に着いているときだけ
        at_top += offers[3] == top
    assert seen > 5000 and 0.2 < at_top / seen < 0.8  # 最後の提示は「上限のすぐ下」に決まっていない
    for seed in SEEDS:  # 上限が 300 円以下:上げられる 100 円単位が足りないので、上限の手前で止まる(それまでは 2 往復目から上限 ¥200 を出していた)
        assert [r["buyer_offer"] for r in negotiate(price=3000, floor=2000, max_price=200, seed=seed)["rounds"]] == [100] * 4
        offers = [r["buyer_offer"] for r in negotiate(price=3000, floor=2000, max_price=100, seed=seed)["rounds"]]
        assert len(set(offers)) == 1 and 70 <= offers[0] < 90  # 上限 ¥100:出発点(上限の 70〜90%)のまま
        # 上限 ¥1 だけは、出せる金額が 1 円しか無いので、上限が出る
        assert [r["buyer_offer"] for r in negotiate(price=3000, floor=2000, max_price=1, seed=seed)["rounds"]] == [1] * 4


def test_buyer_with_a_low_max_starts_below_it_and_keeps_moving():
    """上限が出品価格の 70% より低い買い手も、上限より下から始めて、毎往復上げる。合意額は上限ちょうどとは限らない。
    2026-12-07 までは、この買い手は 1 往復目から上限 ¥5,500 を出し、4 往復とも ¥5,500 のままで、合意額はいつも上限だった。"""
    agreed, starts = set(), set()
    for seed in SEEDS:
        out = negotiate(price=10000, floor=5000, max_price=5500, seed=seed)
        offers = [r["buyer_offer"] for r in out["rounds"]]
        assert len(offers) == 4 and offers == sorted(set(offers)) and offers[0] < 5500 and offers[2] < 5500
        assert out["outcome"] == "agreed" and 5000 <= out["agreed_price"] <= 5500
        agreed.add(out["agreed_price"])
        starts.add(offers[0])
    assert len(agreed) > 2 and len(starts) > 2  # 出発点も合意額も、交渉ごとに違う(出発点から上限を割り出せない)
    for seed in SEEDS:  # 不成立のときも同じ(試し台の「不成立になる例」。直す前の例は、買い手が 4 往復とも ¥3,500 だった)
        offers = [r["buyer_offer"] for r in negotiate(price=5000, floor=4000, max_price=3500, seed=seed)["rounds"]]
        assert offers == sorted(set(offers)) and offers[-1] < 3500  # 上限 ¥3,500 そのものは出さない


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
        assert out["rounds"][-1]["buyer_offer"] <= 4300  # 買い手は、最後まで上限 ¥4,400 を出さない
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
        for r in out["rounds"][:-1]:  # 最後の往復の合意額は、上の端(上限 ¥5,990 など)から 100 円きざみなので、端数が付くことがある
            assert r["buyer_offer"] % 100 == 0, r                            # 買い手の出発点も 100 円単位(2026-12-07 までは端数あり)
            assert r["seller_ask"] % 100 == 0 or r["seller_ask"] == 6480, r  # 出品価格そのものだけは端数あり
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


def _stays_put_only_at_its_limit(price, floor, max_price, seed, out):
    """限度に達していない側は、毎往復かならず動く(2026-12-07 の夜に足した性質)。
    買い手の限度 = 上限より安い、いちばん高い 100 円単位(buyer_limit)。2026-12-08 までは上限そのものだった。
    上限を出すと、出品者に記録で見られる(不成立のとき、じっさいに見えていた)。だから買い手の AI は上限の手前で止まり、
    「そこに着いたら動けない」と数える。売り手の限度 = その交渉で売り手の AI が自分から見せる下限(seller_limit)。
    売り手が同じ金額のままでよいのは、限度に着いているときと、買い手がその金額まで上げて合意したとき(売り手は受けるだけ)。"""
    rounds = out["rounds"]
    limit, buyer_limit = negotiation_rule.seller_limit(price, floor, seed), negotiation_rule.buyer_limit(price, max_price, seed)
    for before, now in zip(rounds, rounds[1:]):
        if now["buyer_offer"] <= before["buyer_offer"] and before["buyer_offer"] != buyer_limit:
            return False
        accepted = now is rounds[-1] and out["outcome"] == "agreed" and now["buyer_offer"] >= before["seller_ask"]
        if now["seller_ask"] >= before["seller_ask"] and before["seller_ask"] != limit and not accepted:
            return False
    return True


def test_side_not_at_its_limit_moves_every_round():
    """乱数の 5,000 組で、どちらの AI も、限度に達していない限り毎往復動く。ふつうの値段の商品では、買い手は一度も同じ額をくり返さない。"""
    rnd = random.Random(77)
    seller_stays = 0
    for i in range(5000):
        price, floor, max_price = _random_case(rnd)
        out = negotiate(price, floor, max_price, i)
        assert _stays_put_only_at_its_limit(price, floor, max_price, i, out), (price, floor, max_price, i, out)
        offers = [r["buyer_offer"] for r in out["rounds"]]
        asks = [r["seller_ask"] for r in out["rounds"]]
        assert offers == sorted(set(offers)), (price, floor, max_price, i, out)  # 上限が 750 円以上あるので、途中で上限に着くことはない
        seller_stays += len(asks) != len(set(asks))
    # 売り手が同じ金額をくり返すのは、最低価格が出品価格に近くて、下げられる 100 円単位が 3 回分に足りない交渉だけ
    assert 0 < seller_stays < 5000 * 0.3


def test_narrow_room_reaches_the_limit_and_stays_there():
    """限度までの幅が 100 円単位で 3 回分に足りないと、途中で限度に着いて、あとは同じ金額になる(そのときだけ、同じ額をくり返す)。"""
    for seed in SEEDS:
        # 売り手:出品 ¥1,500・最低 ¥1,400。見せられるのは ¥1,500 だけ(最低価格そのものは見せない)
        out = negotiate(price=1500, floor=1400, max_price=1000, seed=seed)
        assert [r["seller_ask"] for r in out["rounds"]] == [1500] * 4 and negotiation_rule.seller_limit(1500, 1400, seed) == 1500
        assert [r["buyer_offer"] for r in out["rounds"]] == sorted({r["buyer_offer"] for r in out["rounds"]})  # 買い手は動く
        # 買い手:上限 ¥300。¥100 → ¥200 と上げたら、あとは ¥200 のまま(上限 ¥300 そのものは出さない)
        out = negotiate(price=3000, floor=2000, max_price=300, seed=seed)
        assert [r["buyer_offer"] for r in out["rounds"]] == [100, 200, 200, 200]
        assert [r["seller_ask"] for r in out["rounds"]] == sorted({r["seller_ask"] for r in out["rounds"]}, reverse=True)  # 売り手は動く


def test_buyer_start_does_not_give_away_the_max():
    """買い手の出発点は、上限の決まった割合ではない(決まった割合だと、出品者が 1 往復目の提示を割り算すれば上限が分かる)。
    上限が同じでも出発点はばらつき、上限が違っても同じ出発点になる。"""
    def starts(max_price):
        return {negotiate(10000, 9000, max_price, seed)["rounds"][0]["buyer_offer"] for seed in range(300)}

    assert len(starts(6000)) >= 4 and starts(6000) & starts(7000)
    assert all(start < 6000 * 0.91 for start in starts(6000))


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
        # 合意したとき、買い手の上限は記録に出ない。出るのは、合意額がちょうど上限になったとき(合意額として)だけ。
        # 2026-12-08 までは、上限が 300 円以下の買い手(上げられる 100 円単位が 3 回分に足りない)も、途中で上限を出していた
        assert all(r["buyer_offer"] != max_price for r in rounds[:-1]) or max_price == 1, where
        if rounds[-1]["buyer_offer"] == max_price:
            assert out["agreed_price"] == max_price, where
        # 合意した往復より前の売り手の提示にも、最低価格そのものは出ない
        assert all(r["seller_ask"] > floor or floor == price for r in rounds[:-1]), where
    else:
        assert out["agreed_price"] is None and len(rounds) == 4, where
        # 不成立のとき、買い手の提示に上限そのものは出ない(上限が 1 円のときだけは、出せる金額が 1 円しか無い)
        assert all(r["buyer_offer"] < max_price for r in rounds) or max_price == 1, where
        # 不成立のとき、売り手の提示に最低価格そのものは出ない(最低価格 = 出品価格のときは、出品価格として公開済み)
        assert all(r["seller_ask"] > floor or floor == price for r in rounds), where
    if max_price < price:  # 限度に達していない側は、毎往復かならず動く
        assert _stays_put_only_at_its_limit(price, floor, max_price, seed, out), where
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
    """決め方の説明:金額を入れない。成立の条件・毎往復歩み寄ること・幅を毎回変えること・Gemini はせりふだけ、を言う。"""
    text = rule_text()
    assert "¥" not in text and not any(ch.isdigit() for ch in text.replace("2 つ", "").replace("最大 4 往復", ""))
    assert "上限" in text and "最低価格" in text and "Gemini" in text
    # 「逆算できない」とは言わない(不成立をくり返すと言い当てられることがあるので、保証に読める言い方をしない)
    assert "推測しにくく" in text and "逆算" not in text and "できない" not in text
    assert "最後の往復" in text and "あいだ" in text  # 最後の往復の決め方(2026-12-07 に変えた)
    assert "実際の交渉では、Gemini はせりふだけ" in text  # Gemini を呼ばない試し台にも出る文なので、範囲を付けて言う
    assert "一度出した金額は取り消しません" in text
    assert "毎往復かならず歩み寄ります" in text and "限度に達した AI" in text  # 2026-12-07 の夜に足した


def test_fingerprint_changes_with_the_rule(monkeypatch):
    """規則の指紋:同じ規則なら同じ。規則の数字のどれを変えても、計算の中身を変えても、変わる。"""
    base = negotiation_rule.fingerprint()
    assert base == negotiation_rule.fingerprint() and len(base) == 16
    paces = {"quick": {"label": "早くまとめる", "buyer_reach": 0.85, "settle_share": [0.35, 0.95]},
             "balanced": {"label": "バランス", "buyer_reach": 0.6, "settle_share": [0.15, 0.85]}}
    assert negotiation_rule.constants() == {"rounds": 4, "paces": paces, "start_percent": 70, "buyer_start_share": [0.7, 0.9], "buyer_reach": 0.6,
                                            "unit": 100, "seller_last_step": [0.6, 0.9], "settle_share": [0.15, 0.85]}
    changes = [("START_PERCENT", 60), ("BUYER_START_SHARE", (0.5, 0.6)), ("BUYER_REACH", 1.0), ("SELLER_LAST_STEP_MIN", 0.5),
               ("SELLER_LAST_STEP_MAX", 0.95), ("UNIT", 10), ("SETTLE_SHARE", (0.4, 0.6)),
               ("settle_price", lambda floor, ceiling, share: ceiling),
               ("PACES", {**negotiation_rule.PACES, "quick": {"label": "早くまとめる", "buyer_reach": 0.9, "settle_share": (0.35, 0.95)}})]
    for name, value in changes:
        monkeypatch.setattr(negotiation_rule, name, value)
        assert negotiation_rule.fingerprint() != base, name
        monkeypatch.undo()
    assert negotiation_rule.fingerprint() == base



def test_when_offers_cross_the_seller_accepts_the_buyers_offer():
    """1〜3 往復目に、買い手の提示が「売り手が次に出すはずの金額」以上になったら、売り手は買い手の提示額で受ける。
    記録の売り手の提示も、その金額になる(売り手が出すはずだった金額は、記録に出さない)。
    はじめは 2 つの中間で合意していたので、「¥9,400 出す」と言う買い手に売り手が ¥9,100 で売り、
    記録とせりふで「¥8,800 のつもりだった」と、自分がどこまで下げる気だったかを明かしていた(PMさんが記録を読んで見つけた)。
    買い手は、売り手が前の往復に出した金額より高くは出さない(そこまで上げれば売ってもらえるので、その金額で買う)。"""
    rnd = random.Random(5)
    early = met_previous_ask = 0
    for i in range(20000):
        price = rnd.choice([3000, 6500, 12000, 30000])
        floor, max_price = rnd.randrange(price // 2, price + 1, 100), rnd.randrange(price // 2, price, 100)
        out = negotiate(price, floor, max_price, i)
        rounds = out["rounds"]
        if out["outcome"] != "agreed" or len(rounds) == 4:
            continue
        early += 1
        last = rounds[-1]
        assert last["buyer_offer"] == last["seller_ask"] == out["agreed_price"], (price, floor, max_price, i, out)
        if len(rounds) > 1:
            previous = rounds[-2]
            assert previous["buyer_offer"] < out["agreed_price"] <= previous["seller_ask"], (price, floor, max_price, i, out)
            met_previous_ask += out["agreed_price"] == previous["seller_ask"]
    assert early > 500 and 0 < met_previous_ask < early
    # 報告の [合意 1] の組:買い手 ¥9,400 に、売り手は ¥9,400 で受ける(直す前は「¥8,800 のつもりでしたが、間を取って ¥9,100」)
    out = negotiate(12000, 7000, 10300, 0)
    assert out["agreed_price"] == 9400 and out["rounds"][-1] == {"round": 3, "buyer_offer": 9400, "seller_ask": 9400}
