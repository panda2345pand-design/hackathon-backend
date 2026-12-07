"""AI 同士の価格交渉の「数字の規則」。DB も Gemini も使わない、ただの計算(同じ入力・同じ seed なら必ず同じ結果)。

なぜ規則にしたか:合意するか・いくらで合意するかを Gemini に決めさせると、同じ条件でも結果が変わり、
「なぜこの金額になったのか」を説明できない。お金に関わる部分はこの関数だけが決め、Gemini は各往復のせりふだけを書く。

規則:
- 合意するかどうかは「買い手の上限(max_price)>= 売り手の最低価格(floor)」だけで決まる。歩み寄り方には左右されない
- 上限が出品価格以上なら、1 往復目に出品価格で合意(出品価格より高くは買わせない)
- 買い手は「出品価格の 70%」(上限のほうが低ければ上限)から上限に向けて上げ、4 往復目に上限を出す
- 売り手は出品価格から最低価格に向けて下げるが、最低価格までは下げない(4 往復目でも、下げ幅全体の 60〜90% まで)
- 1〜3 往復目:買い手の提示が売り手の提示以上になった往復で合意。合意額は 2 つの中間
  (前の往復に買い手が出した額より安くなる・売り手が見せた額より高くなるときは、その額に寄せる)
- 4 往復目(最後):上限が最低価格以上なら必ず合意する。合意額は「最低価格」と「上の端」のあいだの、
  乱数で決めた位置(幅の 15〜85%。上の端 = 買い手の上限と、売り手が 3 往復目に見せた提示の低いほう)。
  ただし、買い手が 3 往復目に出した提示より安くはしない(安くなるときは、その提示の額で合意する)。
  記録では、買い手の AI がその金額を 4 往復目の提示として出し、売り手の AI が同じ金額で受ける
  (買い手の上限そのものは、合意したときは記録に出さない)。上限が最低価格より低ければ不成立で、買い手の 4 往復目の提示は上限になる
- だから、どちらの AI も一度出した金額を取り消さない:合意額は「買い手がそれまでに出した額」以上・「売り手がそれまでに見せた額」以下

最後の往復を「あいだの位置」にした理由(2026-12-07):それまでは、届けば「上限と売り手の提示の中間」、届かなければ「上限そのもの」で
合意していた。規則を 1 万回回して測ると、分け合える幅(上限 − 最低価格)の 8〜9 割を売り手が取り、合意の 3〜6 割が買い手の上限ちょうど
だった。位置を真ん中に固定すると、買い手が合意額から最低価格を計算できてしまうので、範囲の中の乱数にしている。
範囲の決め方と、直す前後の数字は docs/negotiation_report.md(scripts/simulate_negotiation.py が出す)。
「買い手が 3 往復目に出した提示より安くしない」は、そのあとに足した(同じ日)。足す前は、4 往復目の合意の 1〜3 割が
「買い手が ¥3,400 を出していたのに ¥3,300 で合意」のようになり、出品者から見て不具合に見えた。足した代わりに、買い手の上限が
低い組(はじめから上限を出す買い手)では合意額が上限に寄り、売り手の取り分がまた増える。その数字も同じ報告にある。

歩み寄る幅を毎回変える理由:幅が一定だと、1 往復分の提示を見るだけで相手の限度額を逆算できてしまう
(はじめの版がそうだった)。幅は seed から作る乱数で決める。seed が同じなら同じ幅になるので、テストでは結果を固定できる。
本番の seed は new_seed() が作る、予測できない値(買い手が知っている値から作ると、買い手が同じ乱数を作れてしまう)。
売り手の提示は切り上げ、最低価格そのものは出さない。
"""
import hashlib
import json
import math
import random
import secrets

ROUNDS = 4            # 往復の回数
START_PERCENT = 70    # 買い手が最初に出す金額(出品価格に対する %)
UNIT = 100            # 金額を丸める単位(円)
# 売り手が 4 往復目までに下げる割合(出品価格と最低価格の差に対して)。1.0 にしない = 最低価格は見せない
SELLER_LAST_STEP_MIN, SELLER_LAST_STEP_MAX = 0.60, 0.90
# 最後(4 往復目)の合意額の位置。0.0 = 売り手の最低価格、1.0 = 買い手の上限(売り手の 3 往復目の提示のほうが低ければ、その提示)。
# この範囲の乱数で決める。範囲の決め方(公平と秘密の釣り合い)は docs/negotiation_report.md
SETTLE_SHARE = (0.15, 0.85)
AGREED, NO_DEAL = "agreed", "no_deal"


def new_seed() -> str:
    """本番の交渉で使う乱数の種。OS の乱数から作る 128 ビットの値で、外から予測も再現もできない。
    種を買い手が知っている値(商品 id・買い手 id・回数)から作ると、買い手が同じ乱数を作って最低価格を言い当てられる。
    negotiate() が種を引数で受け取る形は変えない(テストとシミュレーションでは、種を決めて結果を固定する)。"""
    return secrets.token_hex(16)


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


def constants() -> dict:
    """規則の数字の一覧(成績表に「どの規則で測ったか」を残すため)。"""
    return {"rounds": ROUNDS, "start_percent": START_PERCENT, "unit": UNIT,
            "seller_last_step": [SELLER_LAST_STEP_MIN, SELLER_LAST_STEP_MAX], "settle_share": list(SETTLE_SHARE)}


def fingerprint() -> str:
    """いまの規則の指紋。規則の数字と、決まった 60 組の交渉の結果から作る。数字を変えても、計算の中身を変えても、指紋が変わる。
    同梱の成績表(models_ml/negotiation_sim.json)は、測ったときの指紋を持っている。いまの指紋と違えば、その成績は
    いまの規則のものではないので、画面に出さない(services/negotiation_report.py)。"""
    outcomes = []
    for i in range(60):
        price = (1500, 3000, 4000, 6500, 12000, 30000)[i % 6]
        floor = price * (55 + 9 * (i % 5)) // 100      # 出品価格の 55〜91%
        max_price = price * (50 + 7 * (i % 8)) // 100  # 出品価格の 50〜99%
        out = negotiate(price, floor, max_price, seed=f"fingerprint:{i}")
        outcomes.append([out["agreed_price"]] + [[r["buyer_offer"], r["seller_ask"]] for r in out["rounds"]])
    return hashlib.sha256(json.dumps([constants(), outcomes]).encode()).hexdigest()[:16]


def rule_text() -> str:
    """合意の決め方を画面に出すための文。金額(とくに相手の限度額)は入れない。
    Gemini を呼ばない画面(ログインなしの試し台)にも同じ文を出すので、Gemini の話は「実際の交渉では」と範囲を付けて言う。
    限度額は「逆算できない」とは言わない(不成立をくり返すと 6〜7 割で言い当てられる。docs/negotiation_report.md)。"""
    return ("合意するかどうかは、買い手の上限が売り手の最低価格以上かどうかだけで決まります。"
            f"2 つの AI は最大 {ROUNDS} 往復で歩み寄り(歩み寄る幅は毎回変え、相手の限度額を推測しにくくします)、"
            "最後の往復まで進んだときは、最低価格と上限のあいだの金額を規則が決めます。"
            "どちらの AI も、一度出した金額は取り消しません。"
            "実際の交渉では、Gemini はせりふだけを書きます。")
