"""終わったあとの「もし上限を別の額にしていたら」(auction_rule.what_if)のテスト。

確かめること:
1. 正しさ:勝ち・負け・払う額を言い切った行は、実際にその上限で入れ直して規則で決め直した結果と同じ(総当たり)
2. 漏れない:勝った人の上限・最低落札価格が違っても、表に出る結果が同じなら、本人に返す what_if は同じ(総当たり)
   = what_if からそれらを推測できない。API でも、本人の /me にだけ出て、部屋の GET には出ないことを見る
"""
import itertools
from collections import defaultdict

from app.services import auction_rule as R
from tests.leaks import assert_no_leak

GRID = list(range(1000, 5001, 500))
FLOORS = [(1000, 1000), (1000, 2500), (1500, 3000), (1000, 2700)]


def bid(i, cap, at=None):
    return R.Bid(bid_id=f"b{i}", nickname=f"人{i}", persona="standard", cap=cap, created_at=i if at is None else at)


def public_view(result):
    """だれでも見られる結果(大画面・部屋の GET に出るもの)。"""
    return (result["outcome"], result["final_price"], result["second_highest_cap"], result["winner_bid_id"],
            tuple((e["kind"], e["bid_id"], e["price"]) for e in result["events"]))


def worlds():
    for start, reserve in FLOORS:
        for caps in itertools.product(GRID, repeat=3):
            bids = [bid(i, c) for i, c in enumerate(caps)]
            yield start, reserve, caps, bids, R.run(bids, start, reserve)


def my_what_if(i, caps, result):
    won = result["winner_bid_id"] == f"b{i}"
    return R.what_if(caps[i], won, result["final_price"], result["second_highest_cap"])


def test_definite_rows_match_rerunning_the_rule():
    """言い切った行(勝ち・負け・同額)は、その上限で入れ直したときの本当の結果と一致する。分からない行は、払う額の幅が正しい。"""
    checked = 0
    for start, reserve, caps, bids, result in worlds():
        for i in range(3):
            for row in my_what_if(i, caps, result)["rows"]:
                x = row["cap"]
                again = [bid(j, x if j == i else c) for j, c in enumerate(caps)]
                winner, price, _ = R.price_for(again, start, reserve)
                i_win = bool(winner and winner.bid_id == f"b{i}")
                if row["kind"] == R.WIN:
                    assert i_win and price == row["pay"], (caps, i, row)
                elif row["kind"] == R.LOSE:
                    assert not i_win, (caps, i, row)
                elif row["kind"] == R.TIE:  # 同額:先に入れていれば勝ち、後なら負け
                    first = [bid(j, x if j == i else c, at=-1 if j == i else j) for j, c in enumerate(caps)]
                    last = [bid(j, x if j == i else c, at=99 if j == i else j) for j, c in enumerate(caps)]
                    w1, p1, _ = R.price_for(first, start, reserve)
                    w2, _, _ = R.price_for(last, start, reserve)
                    assert w1.bid_id == f"b{i}" and p1 == row["pay"] and w2.bid_id != f"b{i}", (caps, i, row)
                elif i_win and row["pay"] is not None:  # 分からない行:勝てたなら、払う額は幅の中
                    assert row["pay"] <= price <= row["pay_max"], (caps, i, row)
                if row["is_mine"]:  # 自分の上限の行は、実際の結果と同じ
                    assert row["kind"] == (R.WIN if result["winner_bid_id"] == f"b{i}" else R.LOSE)
                checked += 1
    assert checked > 10_000


def test_what_if_reveals_nothing_beyond_the_public_result():
    """勝った人の上限・最低落札価格・ほかの人の順番が違っても、表に出る結果と自分の上限が同じなら、what_if は同じ。
    = what_if を見ても、表に出ていない金額は 1 円も絞り込めない。"""
    seen: dict[tuple, dict] = {}
    groups = defaultdict(set)
    for start, reserve, caps, bids, result in worlds():
        for i in range(3):
            key = (start, i, caps[i], public_view(result))
            got = my_what_if(i, caps, result)
            if key in seen:
                assert got == seen[key], (key, caps, reserve)
            seen[key] = got
            groups[key].add((reserve, caps))
    assert any(len(v) > 1 for v in groups.values())  # 秘密だけが違う世界が実際に何組もある(検査が空回りしていない)


def test_winner_pays_the_same_whatever_cap_above_price():
    """勝った人:上限をいくら上げても、払う額は今の落札額のまま(自分の上限が変えるのは勝ち負けだけ)。"""
    w = R.what_if(6000, True, 5400, 5400)
    assert [r["cap"] for r in w["rows"]] == [4400, 5400, 6000, 7800]
    assert [(r["kind"], r["pay"]) for r in w["rows"]] == [("lose", None), ("tie", 5400), ("win", 5400), ("win", 5400)]
    assert [r["is_mine"] for r in w["rows"]] == [False, False, True, False]


def test_loser_higher_cap_is_unknown_not_a_threshold():
    """負けた人:落札額より上は「勝った人の上限しだい」とだけ言う(勝てた境目を出すと、勝った人の上限が分かる)。"""
    w = R.what_if(4000, False, 5400, 5400)
    assert [(r["cap"], r["kind"]) for r in w["rows"]] == [(3200, "lose"), (4000, "lose"), (5400, "unknown"), (7100, "unknown")]
    assert w["rows"][3]["pay"] == 5400 and w["rows"][3]["pay_max"] == 7100
    assert_no_leak(w, {8700})  # 勝った人の上限(8,700)はどこにも無い(受け取っていないので出しようがない)


def test_no_sale_higher_cap_is_unknown():
    w = R.what_if(3000, False, None, None)
    assert [(r["cap"], r["kind"]) for r in w["rows"]] == [(2400, "lose"), (3000, "lose"), (3900, "unknown")]
