"""AI ライブ競りの規則(app/services/auction_rule.py)のテスト。DB にも Gemini にも触らない。

看板:test_honesty_is_best_exhaustive … 「上限を偽っても得をしない(正直がいちばん得)」を、全組み合わせの総当たりで確かめる。
"""
import itertools
import json

import pytest

from app.services import auction_rule as R


def bid(i, cap, persona="standard"):
    """i = 入れた順番(小さいほど早い)。"""
    return R.Bid(bid_id=f"b{i}", nickname=f"人{i}", persona=persona, cap=cap, created_at=i)


def kinds(result):
    return [e["kind"] for e in result["events"]]


def test_normal_three_bidders():
    r = R.run([bid(1, 5000), bid(2, 8700), bid(3, 6200)], start_price=3000, reserve_price=4000)
    assert r["outcome"] == R.SOLD and r["winner_bid_id"] == "b2" and r["winner_nickname"] == "人2"
    assert r["final_price"] == 6200 and r["second_highest_cap"] == 6200  # 2番目の上限で決まる(勝者の上限 8,700 ではない)
    assert r["total_bidders"] == 3
    assert kinds(r) == ["drop", "final_duel", "drop", "sold"]
    assert [e["bid_id"] for e in r["events"] if e["kind"] == "drop"] == ["b1", "b3"]  # 上限の低い順に降りる


def test_rounds_up_to_100_but_never_above_winner_cap():
    r = R.run([bid(1, 4100), bid(2, 6000)], start_price=3000, reserve_price=4050)
    assert r["final_price"] == 4100  # max(4050, 4100) = 4100
    r = R.run([bid(1, 3000), bid(2, 6000)], start_price=3000, reserve_price=4050)
    assert r["final_price"] == 4100  # 最低落札価格 4,050 を 100 円単位に切り上げ


def test_tie_goes_to_earlier_bidder():
    r = R.run([bid(1, 5000), bid(2, 6000), bid(3, 6000)], start_price=3000, reserve_price=3000)
    assert r["winner_bid_id"] == "b2" and r["final_price"] == 6000


def test_single_bidder_pays_floor():
    r = R.run([bid(1, 9000)], start_price=3000, reserve_price=4000)
    assert r["outcome"] == R.SOLD and r["final_price"] == 4000 and r["second_highest_cap"] is None
    assert kinds(r) == ["sold"]
    r = R.run([bid(1, 9000)], start_price=3000, reserve_price=3000)
    assert r["final_price"] == 3000


def test_no_bidders():
    r = R.run([], start_price=3000, reserve_price=4000)
    assert r["outcome"] == R.NO_SALE and r["winner_bid_id"] is None and r["final_price"] is None
    assert r["total_bidders"] == 0 and kinds(r) == ["no_sale"]


def test_all_below_reserve_is_no_sale():
    r = R.run([bid(1, 3500), bid(2, 3900)], start_price=3000, reserve_price=4000)
    assert r["outcome"] == R.NO_SALE and r["winner_bid_id"] is None
    assert kinds(r) == ["drop", "drop", "no_sale"]
    assert "4000" not in json.dumps(r)  # 最低落札価格は出さない


def test_cap_below_start_drops_at_start():
    r = R.run([bid(1, 1000), bid(2, 5000), bid(3, 4500)], start_price=3000, reserve_price=3000)
    first = r["events"][0]
    assert first["kind"] == "drop" and first["bid_id"] == "b1" and first["price"] == 3000  # 開始と同時に降りる
    assert r["final_price"] == 4500


def test_two_bidders_duel_from_start():
    r = R.run([bid(1, 5000), bid(2, 4500)], start_price=3000, reserve_price=3000)
    assert kinds(r) == ["final_duel", "drop", "sold"]


@pytest.mark.parametrize("caps", [[5000, 8700, 6200], [8700], [3100, 8700], [8700, 1200, 4000, 3900, 7600]])
def test_winner_cap_never_in_result(caps):
    """勝者の上限は、返り値のどこにも入らない(キー名 cap も、値 8,700 も)。"""
    r = R.run([bid(i, c) for i, c in enumerate(caps)], start_price=1000, reserve_price=3000)
    text = json.dumps(r, ensure_ascii=False)
    assert r["outcome"] == R.SOLD and r["final_price"] < 8700
    assert "cap\"" not in text.replace("second_highest_cap\"", "")
    assert "8700" not in text and "8,700" not in text


def test_events_timeline_shape():
    caps = [3500, 4200, 5100, 6600, 7000, 7700]
    r = R.run([bid(i, c) for i, c in enumerate(caps)], start_price=3000, reserve_price=4000)
    times = [e["at_ms"] for e in r["events"]]
    assert times == sorted(times) and len(set(times)) == len(times)  # 時刻は順に進み、重ならない
    assert 14_000 <= times[-1] <= 18_000  # 開始から落札まで 14〜18 秒
    prices = [e["price"] for e in r["events"]]
    assert prices == sorted(prices) and prices[0] >= 3000 and prices[-1] == r["final_price"]
    assert r["events"][-1]["kind"] == "sold" and all(e["line"] is None for e in r["events"])


def test_persona_does_not_change_money():
    """キャラは金額に関係しない(同じ上限ならどのキャラでも結果は同じ)。"""
    base = R.run([bid(1, 5000), bid(2, 7000)], 3000, 4000)
    from app.services.auction_ai import PERSONAS
    assert len(PERSONAS) == 10
    for p in PERSONAS:
        r = R.run([bid(1, 5000, p), bid(2, 7000, p)], 3000, 4000)
        assert (r["winner_bid_id"], r["final_price"]) == (base["winner_bid_id"], base["final_price"])


# ---------- 看板:正直がいちばん得(耐戦略性)の総当たり ----------
GRID = list(range(1000, 5001, 500))  # ¥1,000〜¥5,000 の 500 円刻み(9 通り)
FLOORS = [(1000, 1000), (1000, 2500), (1500, 3000), (1000, 2750)]  # (開始価格, 最低落札価格)。2,750 は 100 円単位でない最低落札価格


def test_honesty_is_best_exhaustive():
    """3 人の本当の上限の全組み合わせ(9^3)× 誰が嘘をつくか(3)× どんな嘘か(9)× 開始価格・最低落札価格(4)を総当たりする。
    自分の得 = 本当の上限 − 支払額(負けたら 0)。嘘の上限を出して、正直なときより得が増える組が 1 つも無いことを確かめる。"""
    checked, gains = 0, []
    for start, reserve in FLOORS:
        for values in itertools.product(GRID, repeat=3):
            truthful = [bid(i, v) for i, v in enumerate(values)]
            for i in range(3):
                honest = R.utility(values[i], f"b{i}", truthful, start, reserve)
                for lie in GRID:
                    bids = [bid(j, lie if j == i else v) for j, v in enumerate(values)]
                    checked += 1
                    if R.utility(values[i], f"b{i}", bids, start, reserve) > honest:
                        gains.append((start, reserve, values, i, lie))
    assert checked == len(FLOORS) * len(GRID) ** 3 * 3 * len(GRID) == 78_732  # 4 × 729 × 3 × 9
    assert gains == []  # 嘘で得をする組は 0 件


def test_honesty_is_best_exhaustive_100_yen_grid():
    """100 円単位の細かい刻み(¥2,800〜¥3,400、7 通り)でも同じ。最低落札価格 3,050 は端数(切り上げが効く場面)。"""
    grid = list(range(2800, 3401, 100))
    checked = 0
    for values in itertools.product(grid, repeat=3):
        truthful = [bid(i, v) for i, v in enumerate(values)]
        for i in range(3):
            honest = R.utility(values[i], f"b{i}", truthful, 2800, 3050)
            for lie in grid:
                bids = [bid(j, lie if j == i else v) for j, v in enumerate(values)]
                assert R.utility(values[i], f"b{i}", bids, 2800, 3050) <= honest, (values, i, lie)
                checked += 1
    assert checked == 7 ** 3 * 3 * 7


def test_exhaustive_check_would_catch_a_first_price_rule(monkeypatch):
    """総当たりが本当に「嘘で得する」を見つけられること(テスト自体が空振りしていないこと)の確認。
    規則を「1番目の上限をそのまま払う(1位価格)」に差し替えると、上限を下げる嘘で得をする組が見つかる。"""
    def first_price(bids, start_price, reserve_price):
        floor = max(start_price, reserve_price)
        ranked = R._ranked(bids)
        if not ranked or ranked[0].cap < floor:
            return None, None, None
        return ranked[0], ranked[0].cap, None
    monkeypatch.setattr(R, "price_for", first_price)
    values = (1000, 3000, 5000)
    truthful = [bid(i, v) for i, v in enumerate(values)]
    honest = R.utility(5000, "b2", truthful, 1000, 1000)
    lied = R.utility(5000, "b2", [bid(0, 1000), bid(1, 3000), bid(2, 3500)], 1000, 1000)
    assert lied > honest


def test_why_caps_must_be_100_yen_units():
    """上限を 100 円単位に限る理由:端数の上限を許すと、切り上げの隙間で嘘が得になる(API は 422 で弾く)。
    本当の上限 5,000・相手 4,050 のとき、正直なら 4,100 を払う(得 900)が、4,060 と偽ると 4,060 で済む(得 940)。"""
    other = bid(1, 4050)
    honest = R.utility(5000, "b0", [bid(0, 5000), other], 1000, 1000)
    lied = R.utility(5000, "b0", [bid(0, 4060), other], 1000, 1000)
    assert (honest, lied) == (900, 940)


def test_many_equal_caps_still_fit_the_show_length():
    """BE レビュー指摘 16:60 人が全員同じ上限でも、演出は MAX_SHOW_MS に収まり、時刻は前後しない。"""
    bids = [R.Bid(f"b{i:02d}", f"人{i}", "standard", 5000, i) for i in range(60)]
    r = R.run(bids, 3000, 4000)
    times = [e["at_ms"] for e in r["events"]]
    assert times == sorted(times) and times[-1] <= R.MAX_SHOW_MS - R.LAST_GAP_MS and times[0] >= R.FIRST_MS


def test_persona_mix_does_not_change_money():
    """BE レビュー指摘 18(c):キャラの組み合わせを変えても、勝者・落札額・降りる順は同じ(キャラは並べ替えに使わない)。"""
    import itertools
    caps = [(4400, 1), (8700, 2), (6200, 3), (6200, 4)]
    base = None
    for personas in itertools.product(("standard", "osaka", "butler", "direct"), repeat=4):
        r = R.run([R.Bid(f"b{i}", f"人{i}", p, c, t) for i, ((c, t), p) in enumerate(zip(caps, personas))], 3000, 3700)
        key = (r["winner_bid_id"], r["final_price"], [(e["kind"], e["bid_id"], e["price"], e["at_ms"]) for e in r["events"]])
        base = base or key
        assert key == base


def test_strategy_does_not_change_money():
    """戦略(攻め・ふつう・控えめ)も金額に関係しない(同じ上限ならどの戦略でも結果は同じ)。せりふの演出だけ。"""
    def sbid(i, cap, strategy):
        return R.Bid(bid_id=f"b{i}", nickname=f"人{i}", persona="standard", cap=cap, created_at=i, strategy=strategy)
    base = R.run([sbid(1, 5000, "normal"), sbid(2, 7000, "normal")], 3000, 4000)
    for s1, s2 in itertools.product(("aggressive", "normal", "cautious"), repeat=2):
        r = R.run([sbid(1, 5000, s1), sbid(2, 7000, s2)], 3000, 4000)
        assert (r["winner_bid_id"], r["final_price"], r["events"]) == (base["winner_bid_id"], base["final_price"], base["events"])
