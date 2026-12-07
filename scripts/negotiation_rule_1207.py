"""2026-12-07 の交渉の規則の写し(app/services/negotiation_rule.py の、その日の夕方の版から negotiate() と、それが使う関数だけを写した)。
本番では使わない。scripts/simulate_negotiation.py が「直す前」の数字を出し直すためだけに残してある。中身は直さない。

この版の規則:買い手は「出品価格の 70%」(上限のほうが低ければ上限)から上限へ、売り手は出品価格から最低価格のほうへ、
歩み寄る割合(乱数)を掛けてから 100 円単位に丸めて提示を出す。丸めた結果が前の往復と同じ金額になることが多く、
上限が出品価格の 70% 以下の買い手は 1 往復目から上限を出して動けなかった(2026-12-07 の夜に、毎往復かならず動く形に直した)。
settle_share と hold_offer は、その前の案(最後の往復の位置の範囲/一度出した金額を取り消さない、を足す前)を比べるための引数。
"""
import math
import random

ROUNDS = 4            # 往復の回数
START_PERCENT = 70    # 買い手が最初に出す金額(出品価格に対する %)
UNIT = 100            # 金額を丸める単位(円)
# 売り手が 4 往復目までに下げる割合(出品価格と最低価格の差に対して)。1.0 にしない = 最低価格は見せない
SELLER_LAST_STEP_MIN, SELLER_LAST_STEP_MAX = 0.60, 0.90
# 最後(4 往復目)の合意額の位置。0.0 = 売り手の最低価格、1.0 = 買い手の上限(売り手の 3 往復目の提示のほうが低ければ、その提示)。
# この範囲の乱数で決める。範囲の決め方(公平と秘密の釣り合い)は docs/negotiation_report.md
SETTLE_SHARE = (0.15, 0.85)
AGREED, NO_DEAL = "agreed", "no_deal"


def _round_to_unit(x: float) -> int:
    """100 円単位に四捨五入する(50 円ちょうどは切り上げ)。
    Python の round() は「偶数への丸め」で 4550 → 4500 と 4650 → 4700 が混ざるので使わない。"""
    return math.floor(x / UNIT + 0.5) * UNIT


def _clamp(x: int, low: int, high: int) -> int:
    return max(low, min(high, x))


def _steps(rng: random.Random) -> tuple[list[float], list[float]]:
    """各往復までに歩み寄る割合(0〜1、往復が進むほど大きい)を、買い手と売り手の分だけ作る。
    買い手は 4 往復目に 1.0(上限を出す)。売り手は 4 往復目でも 0.60〜0.90(最低価格までは下げない)。"""
    buyer = sorted(rng.random() for _ in range(ROUNDS - 1)) + [1.0]
    seller_last = rng.uniform(SELLER_LAST_STEP_MIN, SELLER_LAST_STEP_MAX)
    seller = [seller_last * x for x in sorted(rng.random() for _ in range(ROUNDS - 1))] + [seller_last]
    return buyer, seller


def settle_price(floor: int, ceiling: int, share: float) -> int:
    """最後の往復の合意額。最低価格 floor から ceiling に向かって share(0〜1)だけ進んだ金額。必ず floor 以上・ceiling 以下。
    「ceiling から、100 円単位でいくら下げるか」で決める(下げ幅は四捨五入)。
    100 円きざみの基準を ceiling に置く理由:最低価格を基準にすると、端数のある最低価格(¥3,230 など)がそのまま合意額に出て、
    買い手に知られてしまう。ceiling(買い手の上限か、売り手がすでに見せた提示)は買い手が知っている金額なので、基準にしても何も漏れない。"""
    room = ceiling - floor  # 分け合える幅
    return ceiling - min(_round_to_unit(room * (1 - share)), room // UNIT * UNIT)


def negotiate(price: int, floor: int, max_price: int, seed, settle_share: tuple[float, float] | None = None,
              hold_offer: bool = True) -> dict:
    """交渉を最後まで進める。price = 出品価格、floor = 売り手の最低価格、max_price = 買い手の上限、seed = 歩み寄る幅を決める乱数の種。
    settle_share は、最後の往復の合意額の位置の範囲(省くと SETTLE_SHARE)。hold_offer=False にすると「一度出した金額を取り消さない」
    (前の往復に買い手が出した額より安くしない・売り手が見せた額より高くしない)を外す。
    どちらも、シミュレーションで規則の案を比べるための引数で、本番では渡さない。
    返り値:{"outcome": "agreed" | "no_deal", "agreed_price": int | None,
            "rounds": [{"round": 1, "buyer_offer": int, "seller_ask": int}, ...]}
    合意したら、その往復で rounds は終わる。"""
    if max_price >= price:  # 定価で買える人には定価で売る。交渉で定価より高くなることはない
        return {"outcome": AGREED, "agreed_price": price,
                "rounds": [{"round": 1, "buyer_offer": price, "seller_ask": price}]}

    start = min(max_price, price * START_PERCENT // 100)
    rng = random.Random(seed)
    buyer_steps, seller_steps = _steps(rng)
    rounds = []
    for r in range(1, ROUNDS + 1):
        if r == ROUNDS:
            buyer_offer = max_price  # 最後は上限まで上げる。合意するときは、下で合意額に置きかえる(不成立のときだけ、上限が記録に残る)
        else:
            # 買い手は切り捨て(上限より高く出さない)。出発点より下にもしない
            raw = start + (max_price - start) * buyer_steps[r - 1]
            buyer_offer = _clamp(math.floor(raw / UNIT) * UNIT, start, max_price)
        # 売り手は切り上げ(最低価格より下げない)。割合が 1.0 未満なので、最低価格 < 出品価格 なら必ず最低価格より高い
        raw = price - (price - floor) * seller_steps[r - 1]
        seller_ask = _clamp(math.ceil(raw / UNIT) * UNIT, floor, price)
        rounds.append({"round": r, "buyer_offer": buyer_offer, "seller_ask": seller_ask})
        if r == ROUNDS:
            break
        if buyer_offer >= seller_ask:
            # 2つの提示の中間で合意する。100円単位には切り捨てる(売り手の提示を下回らない範囲で)。
            # なぜ切り捨てか:四捨五入だと、提示が ¥3,600 と ¥3,500 のとき中間 ¥3,550 が ¥3,600 に上がり、
            # 売り手が ¥3,500 でよいと言っているのに買い手が ¥3,600 払う、というおかしな結果になった(2026-11-15 に本番で確認)
            middle = max(seller_ask, math.floor((buyer_offer + seller_ask) / 2 / UNIT) * UNIT)
            agreed = _clamp(middle, floor, min(max_price, price))
            if hold_offer and r > 1:
                # どちらの AI も、一度出した金額を取り消さない:前の往復に買い手が出した額より安くせず、売り手が見せた額より高くしない。
                # 提示が一気に動いた往復では、中間がその外に出ることがあった(買い手 ¥6,000 の次の往復に ¥5,900 で合意、など)
                agreed = _clamp(agreed, rounds[-2]["buyer_offer"], rounds[-2]["seller_ask"])
            return {"outcome": AGREED, "agreed_price": agreed, "rounds": rounds}

    if max_price < floor:
        return {"outcome": NO_DEAL, "agreed_price": None, "rounds": rounds}
    # 最後の往復。買い手の上限は最低価格以上なので、必ず合意する。合意額は「最低価格と上限のあいだ」の乱数の位置で決める。
    # 2026-12-07 までは、ここで買い手の上限に寄った金額になっていた:
    # 提示が届けば「上限と売り手の提示の中間」、届かなければ「上限そのもの」。売り手は最低価格まで下げて見せないので、
    # 分け合える幅(上限 − 最低価格)の 8〜9 割を売り手が取っていた(1 万回回して見つけた。docs/negotiation_report.md)。
    # 上の端は「買い手の上限」と「売り手が 3 往復目に見せた提示」の低いほう(売り手が一度見せた金額より高くは売らない)
    ceiling = min(max_price, rounds[-2]["seller_ask"])
    low, high = settle_share or SETTLE_SHARE
    agreed = settle_price(floor, ceiling, rng.uniform(low, high))
    if hold_offer:
        # 買い手が 3 往復目に出した提示より安くはしない(一度出した金額は取り消さない)。その提示は上の端以下なので、範囲からは出ない。
        # 売り手の側(3 往復目に見せた提示より高くしない)は、上の端の決め方でもう守られている
        agreed = max(agreed, rounds[-2]["buyer_offer"])
        # 記録では、買い手の AI が合意額を 4 往復目の提示として出し、売り手の AI がそれを受ける。買い手の上限は記録に出さない。
        # 上限のまま残すと、出品者は記録を見るだけで買い手の上限が分かり、「¥3,600 を出した買い手に ¥3,400 で売った」ようにも見える。
        # 合意額は買い手の 3 往復目の提示以上なので、買い手の提示は往復ごとに上がっていく(下がらない)
        rounds[-1]["buyer_offer"] = agreed
    rounds[-1]["seller_ask"] = agreed
    return {"outcome": AGREED, "agreed_price": agreed, "rounds": rounds}
