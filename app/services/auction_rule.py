"""AI ライブ競りの規則(純粋な関数。DB にも Gemini にも触らない)。

決め方 = ヴィックリー型(2番目に高い上限で決まる)を、上がっていく時計(ジャパニーズオークション)として見せる:
- 参加者は「ここまでなら出す」上限を1回だけ入れる(あとから上書きは可)。
- 価格は開始価格から上がっていき、上限を超えた人から順に降りる(drop)。最後の1人が落札する。
- 落札額 = 2番目に高い上限(と、開始価格・最低落札価格の高いほう)を 100 円単位に切り上げた額。ただし勝者の上限は超えない。
- 最低落札価格(reserve_price)以上の上限が1つも無ければ不成立(no_sale)。

なぜこの規則か:落札額が自分の上限では決まらない(勝つか負けるかだけが決まる)ので、上限を偽っても得をしない
= 正直に「本当に出してもいい額」を入れるのがいちばん得(耐戦略性)。tests/test_auction_rule.py で全組み合わせを総当たりして確かめている。
100 円単位に切り上げても規則が崩れないよう、上限は 100 円単位でしか受け付けない(app/schemas/auction.py)。
そうすると「勝者の上限 ≥ 切り上げた額」がいつも成り立ち、min(勝者の上限, …) は実際には効かない(念のための安全柵)。

秘密:勝者の上限(cap)は返り値のどこにも入れない。負けた人の上限は、時計がそこで降りた価格として見える(競りの性質上、隠せない)。
キャラ(persona)と戦略(strategy)は金額の計算に使わない(せりふの口調と演出にだけ使う)。
"""
from dataclasses import dataclass
from datetime import datetime

SOLD, NO_SALE = "sold", "no_sale"
DROP, FINAL_DUEL, SOLD_EVENT, NO_SALE_EVENT = "drop", "final_duel", "sold", "no_sale"

# 演出の長さ(ミリ秒)。開始価格から落札額まで 14〜18 秒で駆け上がる(降りる人が多いほど少し長く)
MIN_SHOW_MS, MAX_SHOW_MS, PER_DROP_MS = 14_000, 18_000, 700
FIRST_MS, LAST_GAP_MS, MIN_GAP_MS = 1_000, 1_500, 400

RULE_SUMMARY = "2番目に高い上限をもとに決めるヴィックリー規則(勝者の上限は非公開・正直な入力が最適)"


@dataclass(frozen=True)
class Bid:
    bid_id: str
    nickname: str
    persona: str
    cap: int
    created_at: datetime | int  # 同額のときの順番(早い人が勝つ)。テストでは整数でもよい
    strategy: str = "normal"  # 攻め・ふつう・控えめ。せりふの演出だけ(price_for・run の金額と勝ち負けには使わない)


def ceil100(x: int) -> int:
    return -(-x // 100) * 100


def _ranked(bids: list[Bid]) -> list[Bid]:
    """上限の高い順。同額は先に入れた人が先。"""
    return sorted(bids, key=lambda b: (-b.cap, b.created_at, b.bid_id))


def price_for(bids: list[Bid], start_price: int, reserve_price: int) -> tuple[Bid | None, int | None, int | None]:
    """(勝者, 落札額, 2番目に高い上限)。不成立なら (None, None, 2番目)。金額の決め方だけ(演出なし)。総当たりの証明もこれを使う。"""
    floor = max(start_price, reserve_price)
    ranked = _ranked(bids)
    second = ranked[1].cap if len(ranked) >= 2 else None
    if not ranked or ranked[0].cap < floor:
        return None, None, second
    winner = ranked[0]
    base = max(floor, second) if second is not None else floor
    return winner, min(winner.cap, ceil100(base)), second


def _times(prices: list[int], start_price: int, top_price: int, total_ms: int) -> list[int]:
    """価格 → 時刻(ミリ秒)。開始価格で FIRST_MS、top_price で total_ms - LAST_GAP_MS になる直線。
    同じ価格が並んでも見分けられるよう、前の出来事から MIN_GAP_MS 以上あける。"""
    end = total_ms - LAST_GAP_MS
    span = max(1, top_price - start_price)
    gap = min(MIN_GAP_MS, (total_ms - FIRST_MS) // max(1, len(prices)))  # 60 人が同じ価格で降りても、演出が長くなりすぎない
    out, last = [], 0
    for p in prices:
        t = FIRST_MS + (max(0, p - start_price) * (end - FIRST_MS)) // span
        t = max(t, last + gap)
        out.append(t)
        last = t
    # 同じ価格の人が多いと、間をあけた分だけ end を越える(60 人が全員同じ上限なら 33 秒になっていた。BE レビュー指摘 16)。
    # 越えたら、順番を保ったまま FIRST_MS〜end に縮める
    if out and out[-1] > end:
        over = out[-1] - FIRST_MS
        out = [FIRST_MS + (t - FIRST_MS) * (end - FIRST_MS) // over for t in out]
    return out


def _event(at_ms: int, price: int, kind: str, bid: Bid | None) -> dict:
    return {"at_ms": at_ms, "price": price, "kind": kind, "bid_id": bid.bid_id if bid else None,
            "nickname": bid.nickname if bid else None, "persona": bid.persona if bid else None, "line": None}


def run(bids: list[Bid], start_price: int, reserve_price: int) -> dict:
    """競りを締める。返り値は画面にそのまま出してよい値だけ(勝者の上限・最低落札価格は入れない)。"""
    winner, final_price, second = price_for(bids, start_price, reserve_price)
    ranked = _ranked(bids)
    losers = list(reversed(ranked[1:] if winner else ranked))  # 上限の低い順に降りる
    total_ms = min(MAX_SHOW_MS, max(MIN_SHOW_MS, MIN_SHOW_MS + PER_DROP_MS * max(0, len(losers) - 2)))
    # 降りる価格 = その人の上限(開始価格より低い上限は、開始と同時に降りる)。負けた人の上限は落札額以下なので、時計の範囲に収まる
    drop_prices = [max(start_price, b.cap) for b in losers]
    top = final_price if winner else max(drop_prices or [start_price])
    marks: list[tuple[int, str, Bid | None]] = []
    for i, (b, p) in enumerate(zip(losers, drop_prices)):
        remaining = len(ranked) - i  # この人が降りる直前に残っている人数
        if winner and remaining == 2:
            marks.append((marks[-1][0] if marks else start_price, FINAL_DUEL, None))
        marks.append((p, DROP, b))
    marks.append((top, SOLD_EVENT if winner else NO_SALE_EVENT, winner))
    times = _times([p for p, _, _ in marks], start_price, top, total_ms)
    events = [_event(t, p, kind, b) for t, (p, kind, b) in zip(times, marks)]
    return {
        "outcome": SOLD if winner else NO_SALE,
        "winner_bid_id": winner.bid_id if winner else None,
        "winner_nickname": winner.nickname if winner else None,
        "winner_persona": winner.persona if winner else None,
        "final_price": final_price,
        "second_highest_cap": second,
        "start_price": start_price,
        "total_bidders": len(bids),
        "rule_summary": RULE_SUMMARY,
        "events": events,
    }


def utility(true_cap: int, me: str, bids: list[Bid], start_price: int, reserve_price: int) -> int:
    """自分の得 = 本当の上限 − 支払額(勝ったとき)。負けたら 0。耐戦略性の総当たりで使う。"""
    winner, price, _ = price_for(bids, start_price, reserve_price)
    return true_cap - price if winner and winner.bid_id == me else 0


# ---------- 終わったあとの「もし上限を別の額にしていたら」 ----------
WIN, LOSE, TIE, UNKNOWN = "win", "lose", "tie", "unknown"


def what_if_row(x: int, my_cap: int, won: bool, final_price: int | None, second_highest_cap: int | None) -> dict:
    """上限を x にしていたらどうなっていたか(1 行)。

    引数は、本人がもう知っている値だけ:自分の上限・勝ったか・落札額・2番目に高い上限(結果に出ている値)。
    勝った人の上限と最低落札価格は受け取らない。だから、この行からそれらは推測できない(漏れようがない形にしてある)。
    その代わり、それらしだいで決まる場合は「分からない」(unknown)と正直に言う。
    自分の上限そのもの(と、勝った人はそれより上・負けた人はそれより下)は、実際の結果と同じ。
    - 勝った人:x > 落札額 なら勝ちで、払う額は今と同じ落札額(払う額は 2 番目の上限と最低落札価格で決まり、自分の上限では変わらない)。
      x < 落札額 なら負け。x = 落札額 は、2番目の上限と同額なら同額勝負(先に入れた人が勝ち)、そうでなければ勝ち。
    - 負けた人(だれかが落札):x < 落札額 なら負け(勝った人の上限は落札額以上)。x ≥ 落札額 は、勝った人の上限(非公開)しだい。
      勝てていても、払う額は落札額以上・x 以下(勝った人の上限で決まる)。
    - 不成立:x ≤ 自分の上限 なら同じく不成立。それより上は、最低落札価格(非公開)しだい。
    上限はどれも 100 円単位(app/schemas/auction.py)なので、x も 100 円単位で渡す。"""
    mine = x == my_cap
    if final_price is None:  # 不成立
        if x <= my_cap:
            return {"cap": x, "kind": LOSE, "pay": None, "pay_max": None, "is_mine": mine}
        return {"cap": x, "kind": UNKNOWN, "pay": None, "pay_max": None, "is_mine": mine}
    if won:
        if x > final_price or x >= my_cap:  # 自分の上限以上なら、実際と同じく勝ち
            return {"cap": x, "kind": WIN, "pay": final_price, "pay_max": None, "is_mine": mine}
        if x == final_price:
            kind = TIE if second_highest_cap == final_price else WIN
            return {"cap": x, "kind": kind, "pay": final_price, "pay_max": None, "is_mine": mine}
        return {"cap": x, "kind": LOSE, "pay": None, "pay_max": None, "is_mine": mine}
    if x < final_price or x <= my_cap:  # 自分の上限以下なら、実際と同じく負け
        return {"cap": x, "kind": LOSE, "pay": None, "pay_max": None, "is_mine": mine}
    return {"cap": x, "kind": UNKNOWN, "pay": final_price, "pay_max": x, "is_mine": mine}


def _below(v: int) -> int:
    """v より安い例の額(およそ 2 割引・100 円単位)。"""
    lower = ceil100(int(v * 0.8))
    return max(CAP_STEP, lower if lower < v else v - CAP_STEP)


def what_if_amounts(my_cap: int, final_price: int | None) -> list[int]:
    """結果の画面に並べる例の額(3〜4 個・100 円単位・安い順)。自分の上限は必ず入れる。
    落札があれば落札額ちょうどの行も入れる(勝った人には「ここより上なら、いくら上げても払う額は同じ」、
    負けた人には「勝てていたとしても、払う額はここから上」が分かるように)。どれも本人が知っている額から作る。"""
    top = max(my_cap, final_price or 0)
    higher = max(ceil100(int(top * 1.3)), top + CAP_STEP)
    values = {my_cap, higher}
    if final_price is not None:
        values |= {final_price, _below(min(my_cap, final_price))}
    else:
        values.add(_below(my_cap))
    return sorted(v for v in values if CAP_STEP <= v <= CAP_MAX)


CAP_STEP, CAP_MAX = 100, 9_999_900


def what_if(my_cap: int, won: bool, final_price: int | None, second_highest_cap: int | None) -> dict:
    """締めたあと本人にだけ返す「もし上限を別の額にしていたら」(MeOut.what_if)。"""
    rows = [what_if_row(x, my_cap, won, final_price, second_highest_cap)
            for x in what_if_amounts(my_cap, final_price)]
    return {"my_cap": my_cap, "won": won, "sold": final_price is not None, "final_price": final_price, "rows": rows}
