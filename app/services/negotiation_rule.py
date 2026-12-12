"""AI 同士の価格交渉の「数字の規則」。DB も Gemini も使わない、ただの計算(同じ入力・同じ seed なら必ず同じ結果)。

なぜ規則にしたか:合意するか・いくらで合意するかを Gemini に決めさせると、同じ条件でも結果が変わり、
「なぜこの金額になったのか」を説明できない。お金に関わる部分はこの関数だけが決め、Gemini は各往復のせりふだけを書く。

規則:
- 合意するかどうかは「買い手の上限(max_price)>= 売り手の最低価格(floor)」だけで決まる。歩み寄り方には左右されない
- 上限が出品価格以上なら、1 往復目に出品価格で合意(出品価格より高くは買わせない)
- どちらの AI も、限度に達していない限り、毎往復かならず歩み寄る(買い手は前の往復より高く、売り手は前の往復より安く。100 円単位)
  - 買い手の限度 = 上限より安い、いちばん高い 100 円単位(上限そのものは、買い手の AI が自分からは出さない)。
    出発点は上限より下(「出品価格の 70%」と「上限の 70〜90%(乱数)」の低いほう。上限まで 3 回上げられるだけの幅も残す)。
    1〜3 往復目は出発点と上限のあいだの金額を低い順に出す。不成立になるときの 4 往復目は、3 往復目より高く、限度以下の金額(どの段かは乱数)
  - 売り手の限度 = 売り手の AI が自分から見せる下限(出品価格から、最低価格との差の 60〜90% だけ下げた金額。乱数。最低価格そのものは見せない)。
    出品価格とその下限のあいだの金額を高い順に出し、4 往復目に下限まで下げる
  - 限度までの幅が 100 円単位で 3 回分に足りないとき(安い商品・最低価格が出品価格に近い商品)だけ、途中で限度に着いて、同じ金額をくり返す。
    その往復のせりふは、同じ金額をもう一度お願いする形になる(services/ai.py)
- 1〜3 往復目:買い手の提示が「売り手がその往復に出すはずの金額」以上になったら、売り手は買い手の提示額で受けて合意する
  (買い手は、売り手が前の往復に出した金額より高くは出さない。そこまで上げれば売ってもらえるので、その金額で買う)。
  記録の売り手の提示も合意額になり、売り手が出すはずだった金額は記録に出さない
- 4 往復目(最後):上限が最低価格以上なら必ず合意する。合意額は「最低価格」と「上の端」のあいだの、
  乱数で決めた位置(幅の 15〜85%。上の端 = 買い手の上限と、売り手が 3 往復目に見せた提示の低いほう)。
  ただし、買い手が 3 往復目に出した提示より 100 円以上高くする(買い手の AI も最後の往復で歩み寄る。上の端は超えない)。
  記録では、買い手の AI がその金額を 4 往復目の提示として出し、売り手の AI が同じ金額で受ける
  (買い手の上限そのものは記録に出さない。出るのは、合意額がちょうど上限になったときの合意額としてだけ)。
  上限が最低価格より低ければ不成立で、買い手の 4 往復目の提示は、上限より下の金額になる(下の「不成立でも上限を出さない理由」)
- だから、どちらの AI も一度出した金額を取り消さない:合意額は「買い手がそれまでに出した額」以上・「売り手がそれまでに見せた額」以下

毎往復歩み寄る形にした理由(2026-12-07 の夜):それまでは、歩み寄る割合(乱数)を掛けてから 100 円単位に丸めていたので、丸めた結果が前の往復と
同じ金額になることが多かった。上限が出品価格の 70% 以下の買い手は 1 往復目から上限を出し、最後まで動けなかった。乱数の組で数えると、
買い手が同じ額をくり返す交渉が 7 割、一度も動かない交渉が 5 割あり、そのまま「もう少し歩み寄って」と言っていた(ふうたが試し台で見つけた)。
いまは、出せる金額を 100 円きざみの「はしご」に並べ、その中から違う段を低い順(売り手は高い順)に選ぶ。だから同じ金額は出ない。

買い手の提示額で受ける形にした理由(2026-12-07 の夜):はじめは 2 つの中間で合意し、記録に売り手が出すはずだった金額を残していた。
「¥9,400 出す」と言う買い手に売り手が ¥9,100 で売ることになり、記録とせりふで「¥8,800 のつもりだった」と、売り手がどこまで
下げる気だったかを明かしていた(PMさんが記録を 1 本ずつ読んで見つけた)。

不成立でも上限を出さない理由(2026-12-08):それまでは、不成立のとき、買い手の 4 往復目の提示が上限そのものだった。出品者は自分の商品の
交渉の記録を全部見られるので、不成立になった買い手の上限が、そのまま出品者に見えていた(Codex のレビューで見つかった)。
不成立かどうかは「上限 < 最低価格」だけで決まり、最後の提示がいくらでも結果は変わらない。だから上限を見せる理由が無い。
「上限のすぐ下の 100 円単位」に決め打ちにもしない(規則は公開しているので、出品者は「最後の提示 + 100 円以内が上限」と分かってしまう)。
売り手の AI が最低価格の手前(差の 60〜90%)で止まるのと同じ考え方で、買い手の AI も上限の手前の、乱数で決めた段で止まる。
上限が 300 円以下(不成立になる交渉では 400 円以下)で、上げられる 100 円単位が足りない買い手も、上限の手前で止まって同じ金額をくり返す
(それまでは途中で上限を出していた)。
例外は上限が 1 円のときだけ(出せる金額が 1 円しか無い)。

最後の往復を「あいだの位置」にした理由(2026-12-07):それまでは、届けば「上限と売り手の提示の中間」、届かなければ「上限そのもの」で
合意していた。規則を 1 万回回して測ると、分け合える幅(上限 − 最低価格)の 8〜9 割を売り手が取り、合意の 3〜6 割が買い手の上限ちょうど
だった。位置を真ん中に固定すると、買い手が合意額から最低価格を計算できてしまうので、範囲の中の乱数にしている。
範囲の決め方と、直す前後の数字は docs/negotiation_report.md(scripts/simulate_negotiation.py が出す)。

歩み寄る幅を毎回変える理由:幅が一定だと、1 往復分の提示を見るだけで相手の限度額を逆算できてしまう
(はじめの版がそうだった)。どの段を選ぶかは seed から作る乱数で決める。seed が同じなら同じ結果になるので、テストでは結果を固定できる。
本番の seed は new_seed() が作る、予測できない値(買い手が知っている値から作ると、買い手が同じ乱数を作れてしまう)。
"""
import hashlib
import json
import math
import random
import secrets

ROUNDS = 4            # 往復の回数
START_PERCENT = 70    # 買い手の出発点の上の端(出品価格に対する %)
# 買い手の出発点(上限に対する割合。この範囲の乱数)。出発点は「出品価格の START_PERCENT %」と「上限 × この割合」の低いほう。
# 割合を決め打ちにしない理由:決め打ちだと、出品者が 1 往復目の提示を割り算するだけで買い手の上限が分かる
BUYER_START_SHARE = (0.70, 0.90)
# 買い手が 3 往復目までに進む範囲(出発点から上限までの段のうち、下からこの割合まで)。1.0 にしない理由:買い手の AI は
# 売り手の最低価格を知らずに上げる。上限の近くまで上げてしまうと、その金額は取り消せないので、合意額が上限に寄る
BUYER_REACH = 0.60
UNIT = 100            # 金額を丸める単位(円)。歩み寄るときの、いちばん小さい幅でもある
# 売り手が 4 往復目までに下げる割合(出品価格と最低価格の差に対して)。1.0 にしない = 最低価格は見せない
SELLER_LAST_STEP_MIN, SELLER_LAST_STEP_MAX = 0.60, 0.90
# 最後(4 往復目)の合意額の位置。0.0 = 売り手の最低価格、1.0 = 買い手の上限(売り手の 3 往復目の提示のほうが低ければ、その提示)。
# この範囲の乱数で決める。範囲の決め方(公平と秘密の釣り合い)は docs/negotiation_report.md
SETTLE_SHARE = (0.15, 0.85)
AGREED, NO_DEAL = "agreed", "no_deal"

# 進め方(買い手が交渉の前に選ぶ)。変わるのは買い手の AI の動き方だけ:1〜3 往復目にどこまで上げるか(buyer_reach)と、
# 4 往復目の合意額の位置の範囲(settle_share)。売り手の AI の動き(出品価格から自分の下限までの提示)と、
# 「合意するかどうかは上限 >= 最低価格だけで決まる」「最大 4 往復」は、どの進め方でも同じ。
# 売り手の側を変えない理由:不成立の交渉で最低価格を探る買い手は、いちばん漏れる進め方を選べる。売り手の提示の出方が同じなら、
# どの進め方を選んでも、売り手の提示から分かることは同じ(docs/negotiation_report.md の「進め方」)。
# 早くまとめるは位置の範囲を上(35〜95%)にずらす。合意額が最低価格から離れるので、合意のあと最低価格を言い当てられる割合は下がる。
# 「じっくり」(買い手が得をする向き)は入れなかった:位置の範囲を下にずらす(15〜70%・10〜80%)と、合意額が最低価格に寄って言い当てられる割合が上がり、
# 範囲を変えずに買い手がゆっくり上げるだけ(1〜3 往復目の上げ幅 40%)でも、1 万回ずつ測ると言い当てられる割合が 0.1〜1.8 ポイント上がり、
# 買い手の得はほとんど変わらなかった(2026-12-12。docs/negotiation_report.md の「進め方」)。最低価格の秘密を悪くしないで買い手の得を増やす方法は見つかっていない
# balanced の数字は進め方を足す前の規則そのもの(None = モジュールの BUYER_REACH・SETTLE_SHARE を読む。シミュレーションが差しかえるため)
QUICK, BALANCED = "quick", "balanced"
PACES = {
    QUICK: {"label": "早くまとめる", "buyer_reach": 0.85, "settle_share": (0.35, 0.95)},
    BALANCED: {"label": "バランス", "buyer_reach": None, "settle_share": None},
}


def normalize_pace(pace) -> str:
    """知らない値・省略は balanced(進め方を足す前と同じ数字)。"""
    return pace if pace in PACES else BALANCED


def pace_reach(pace: str = BALANCED) -> float:
    value = PACES[normalize_pace(pace)]["buyer_reach"]
    return BUYER_REACH if value is None else value


def pace_settle_share(pace: str = BALANCED) -> tuple[float, float]:
    value = PACES[normalize_pace(pace)]["settle_share"]
    return SETTLE_SHARE if value is None else tuple(value)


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


def _grid_between(low: int, high: int) -> list[int]:
    """low より高く high より安い、100 円単位の金額(安い順)。"""
    return list(range((low // UNIT + 1) * UNIT, high, UNIT))


def seller_limit_at(price: int, floor: int, last_step: float) -> int:
    """売り手の AI が自分から見せる下限(売り手の「限度」)。出品価格から、最低価格との差の last_step(0.60〜0.90)だけ下げた金額を
    100 円単位に切り上げたもの。割合が 1.0 未満で、切り上げるので、最低価格 < 出品価格 なら必ず最低価格より高い(最低価格そのものは見せない)。"""
    return _clamp(math.ceil((price - (price - floor) * last_step) / UNIT) * UNIT, floor, price)


def seller_ladder(price: int, limit: int) -> list[int]:
    """売り手の AI が出せる金額の「はしご」(高い順)。いちばん上は出品価格、いちばん下は「自分から見せる下限」limit。あいだは 100 円単位。"""
    return [price] + _grid_between(limit - 1, price)[::-1]


def buyer_ladder(price: int, max_price: int, start_share: float, raises: int = ROUNDS - 1) -> list[int]:
    """買い手の AI が出せる金額の「はしご」(安い順)。いちばん下は出発点、いちばん上は上限(max_price < price のときに使う)。
    いちばん上の段(上限そのもの)は、段を数えるために置いてあるだけで、買い手の AI が提示として出すことはない(buyer_limit_of)。
    出発点 = 「出品価格の 70%」と「上限 × start_share(0.70〜0.90)」の低いほうを、100 円単位に切り捨てたもの。
    上限のすぐ下から数えて raises 段目より上にはしない(上限に着く前に raises 回上げられるように)。足りなければ、いちばん下の段から始める。
    raises は、合意できる交渉では 3(1〜3 往復目に上限の手前の段を出し、4 往復目は規則が決めた合意額)。不成立になる交渉では 4
    (4 往復目も上限の手前の段を出すので、1 段多く要る。3 のままだと、3 往復目に限度に着いて、最後の往復で動けない買い手が出る)。
    2026-12-07 までは「出品価格の 70% と上限の低いほう」だったので、上限が出品価格の 70% 以下の買い手は 1 往復目から上限を出し、動けなかった。"""
    start = min(price * START_PERCENT // 100, int(max_price * start_share))
    below_max = (max_price - 1) // UNIT * UNIT  # 上限より安い、いちばん高い 100 円単位
    if below_max >= UNIT:
        start = min(start // UNIT * UNIT if start >= UNIT else start, max(below_max - (raises - 1) * UNIT, UNIT))
    start = max(1, start)  # 0 円の提示は出さない
    ladder = [start] + _grid_between(start, max_price)
    return ladder if ladder[-1] == max_price else ladder + [max_price]


def buyer_limit_of(ladder: list[int]) -> int:
    """買い手の AI が自分から出す、いちばん高い提示(買い手の「限度」)。はしごの上から 2 段目 = 上限より安い、いちばん高い 100 円単位
    (上限が 100 円以下なら、出発点)。上限そのものは出さない:出品者は交渉の記録を全部見られるので、出せば上限が知られる。
    はしごが 1 段しかないのは、上限が 1 円のときだけ(0 円の提示は出さないので、出せる金額が 1 円しか無い)。"""
    return ladder[-2] if len(ladder) > 1 else ladder[0]


def path_bands(steps: int, reach: int) -> list[range] | None:
    """1〜3 往復目に出す段の選び方。0〜reach 段目を、下から 3 つの帯に分ける(1 往復目は 1 つ目の帯、2 往復目は 2 つ目…から 1 段ずつ選ぶ)。
    帯に分ける理由:違う段を 3 つ選ぶだけだと、はじめの 3 段に固まって「100 円ずつ上げて、最後に一気に上げる」ような進み方が混ざる。
    はしごが 3 段に足りないとき(限度までの幅が狭い)は None。"""
    if steps < ROUNDS - 1:
        return None
    count = reach + 1
    return [range(k * count // (ROUNDS - 1), (k + 1) * count // (ROUNDS - 1)) for k in range(ROUNDS - 1)]


def _path(rng: random.Random, steps: int, reach: int) -> list[int]:
    """はしごの何段目を各往復で出すか(4 往復分)。steps = いちばん端(限度)までの段数。
    3 段以上あれば、1〜3 往復目は帯ごとに 1 段ずつ選んで順に出し、4 往復目に限度の段を出す(毎往復かならず動く)。
    3 段に足りなければ、1 段ずつ進んで、限度に着いたあとは同じ段をくり返す。"""
    bands = path_bands(steps, reach)
    if bands is None:
        return [min(r, steps) for r in range(ROUNDS)]
    return [rng.choice(band) for band in bands] + [steps]


def buyer_reach(steps: int, pace: str = BALANCED) -> int:
    """買い手が 1〜3 往復目に出す段の上の端(下から BUYER_REACH まで。進め方で変わる。少なくとも 3 段。上限の段は入れない)。"""
    return max(ROUNDS - 2, min(steps - 1, int(steps * pace_reach(pace))))


def _plan(price: int, floor: int, max_price: int, seed, pace: str = BALANCED) -> tuple[list[int], list[int], random.Random]:
    """各往復の提示の予定(買い手 4 つ・売り手 4 つ)と、そのあとの乱数。乱数を引く順番は変えない(seller_limit・buyer_limit が同じ順で引く)。
    買い手の予定は、限度(buyer_limit_of)で頭を打つ。だから 4 つ目は、いつも限度そのもの。段の選び方(はしごと帯)は 2026-12-07 の夜のまま
    変えていないので、1〜3 往復目の提示は、上限が 300 円以下の買い手を除いて、前と同じ。"""
    rng = random.Random(seed)
    sells = seller_ladder(price, seller_limit_at(price, floor, rng.uniform(SELLER_LAST_STEP_MIN, SELLER_LAST_STEP_MAX)))
    # 不成立になる交渉(上限 < 最低価格)では、買い手の出発点を、限度の手前で 4 回分の段が取れる所まで下げる(buyer_ladder の raises)。
    # 出品者は上限を知らないので、出発点から「合意できる交渉かどうか」は読み取れない
    buys = buyer_ladder(price, max_price, rng.uniform(*BUYER_START_SHARE), raises=ROUNDS - 1 if max_price >= floor else ROUNDS)
    seller_steps, buyer_steps = len(sells) - 1, len(buys) - 1
    seller_path = _path(rng, seller_steps, seller_steps - 1)
    buyer_path = _path(rng, buyer_steps, buyer_reach(buyer_steps, pace))
    limit = buyer_limit_of(buys)
    return [min(buys[i], limit) for i in buyer_path], [sells[i] for i in seller_path], rng


def seller_limit(price: int, floor: int, seed) -> int:
    """その交渉で、売り手の AI が自分から見せる、いちばん安い提示(売り手の「限度」)。テストとシミュレーションが、
    「限度に達していない側は毎往復動く」を確かめるために使う。本番では呼ばない(返り値にも入れない)。"""
    rng = random.Random(seed)
    return seller_limit_at(price, floor, rng.uniform(SELLER_LAST_STEP_MIN, SELLER_LAST_STEP_MAX))


def buyer_limit(price: int, max_price: int, seed) -> int:
    """その交渉で、買い手の AI が自分から出す、いちばん高い提示(買い手の「限度」。上限より下)。seller_limit と同じく、
    テストとシミュレーションが使う。本番では呼ばない(返り値にも入れない)。"""
    rng = random.Random(seed)
    rng.uniform(SELLER_LAST_STEP_MIN, SELLER_LAST_STEP_MAX)  # _plan と同じ順で引く(1 つ目は、売り手の下限)
    return buyer_limit_of(buyer_ladder(price, max_price, rng.uniform(*BUYER_START_SHARE)))


def settle_price(floor: int, ceiling: int, share: float) -> int:
    """最後の往復の合意額。最低価格 floor から ceiling に向かって share(0〜1)だけ進んだ金額。必ず floor 以上・ceiling 以下。
    「ceiling から、100 円単位でいくら下げるか」で決める(下げ幅は四捨五入)。
    100 円きざみの基準を ceiling に置く理由:最低価格を基準にすると、端数のある最低価格(¥3,230 など)がそのまま合意額に出て、
    買い手に知られてしまう。ceiling(買い手の上限か、売り手がすでに見せた提示)は買い手が知っている金額なので、基準にしても何も漏れない。"""
    room = ceiling - floor  # 分け合える幅
    return ceiling - min(_round_to_unit(room * (1 - share)), room // UNIT * UNIT)


def negotiate(price: int, floor: int, max_price: int, seed, pace: str = BALANCED) -> dict:
    """交渉を最後まで進める。price = 出品価格、floor = 売り手の最低価格、max_price = 買い手の上限、seed = 歩み寄り方を決める乱数の種。
    pace = 買い手が選んだ進め方(PACES。省略・知らない値は balanced = 進め方を足す前と同じ結果)。
    返り値:{"outcome": "agreed" | "no_deal", "agreed_price": int | None,
            "rounds": [{"round": 1, "buyer_offer": int, "seller_ask": int}, ...]}
    合意したら、その往復で rounds は終わる。"""
    if max_price >= price:  # 定価で買える人には定価で売る。交渉で定価より高くなることはない
        return {"outcome": AGREED, "agreed_price": price,
                "rounds": [{"round": 1, "buyer_offer": price, "seller_ask": price}]}

    pace = normalize_pace(pace)
    offers, asks, rng = _plan(price, floor, max_price, seed, pace)
    rounds = []
    for r in range(1, ROUNDS + 1):
        buyer_offer, seller_ask = offers[r - 1], asks[r - 1]
        if r < ROUNDS and buyer_offer >= seller_ask:
            # 買い手の提示が、売り手がこの往復に出すはずだった金額に届いた。売り手は、買い手の提示額で受ける。
            # はじめは 2 つの中間で合意していた:「¥9,400 出す」と言う買い手に ¥9,100 で売ることになり、
            # 売り手が出すはずだった金額(¥8,800)も記録に残って、売り手がどこまで下げる気だったかが買い手に分かった。
            # 買い手は、売り手が前の往復に出した金額より高くは出さない(その金額で売ってもらえるので、それ以上は出さない)。
            # だから合意額は、買い手がそれまでに出した額以上・売り手がそれまでに見せた額以下(一度出した金額は取り消さない)
            agreed = min(buyer_offer, rounds[-1]["seller_ask"]) if rounds else buyer_offer
            rounds.append({"round": r, "buyer_offer": agreed, "seller_ask": agreed})
            return {"outcome": AGREED, "agreed_price": agreed, "rounds": rounds}
        rounds.append({"round": r, "buyer_offer": buyer_offer, "seller_ask": seller_ask})

    if max_price < floor:
        # 不成立。売り手の 4 往復目の提示は「自分から見せる下限」。買い手の 4 往復目の提示は、3 往復目より高く、限度
        # (上限より安い、いちばん高い 100 円単位)以下の 100 円単位から、乱数で 1 つ選ぶ。上限そのものは出さない。
        # 2026-12-08 までは上限を出していたので、出品者は交渉の記録で、不成立になった買い手の上限を見られた。
        # 不成立かどうかは「上限 < 最低価格」で決まっていて、ここでいくらを出しても結果は変わらない。
        # 3 往復目がもう限度なら、同じ金額のまま(動けない。せりふも「これ以上は難しいです」になる。services/ai.py)
        shown, limit = rounds[-2]["buyer_offer"], offers[-1]
        higher = _grid_between(shown, limit + 1)
        rounds[-1]["buyer_offer"] = rng.choice(higher) if higher else shown
        return {"outcome": NO_DEAL, "agreed_price": None, "rounds": rounds}
    # 最後の往復。買い手の上限は最低価格以上なので、必ず合意する。合意額は「最低価格と上限のあいだ」の乱数の位置で決める。
    # 2026-12-07 までは、ここで買い手の上限に寄った金額になっていた:
    # 提示が届けば「上限と売り手の提示の中間」、届かなければ「上限そのもの」。売り手は最低価格まで下げて見せないので、
    # 分け合える幅(上限 − 最低価格)の 8〜9 割を売り手が取っていた(1 万回回して見つけた。docs/negotiation_report.md)。
    # 上の端は「買い手の上限」と「売り手が 3 往復目に見せた提示」の低いほう(売り手が一度見せた金額より高くは売らない)
    previous = rounds[-2]
    ceiling = min(max_price, previous["seller_ask"])
    agreed = settle_price(floor, ceiling, rng.uniform(*pace_settle_share(pace)))
    # 買い手の AI も、最後の往復で歩み寄る:3 往復目に出した提示より 100 円以上高くする(上の端までしか上げない。
    # 上限が 1 円の買い手は、1 円のまま)。前の提示より安くしない = 一度出した金額は取り消さない、もこれで守られる。
    # 売り手の側(3 往復目に見せた提示より高くしない)は、上の端の決め方でもう守られている
    agreed = max(agreed, min(ceiling, previous["buyer_offer"] + UNIT))
    # 記録では、買い手の AI が合意額を 4 往復目の提示として出し、売り手の AI がそれを受ける。買い手の上限は記録に出さない
    # (合意額がちょうど上限になったときは、合意額として出る。出品者には、それが上限だとは分からない)。
    # 上限のまま残すと、出品者は記録を見るだけで買い手の上限が分かり、「¥3,600 を出した買い手に ¥3,400 で売った」ようにも見える
    rounds[-1] = {"round": ROUNDS, "buyer_offer": agreed, "seller_ask": agreed}
    return {"outcome": AGREED, "agreed_price": agreed, "rounds": rounds}


def pace_constants() -> dict:
    """進め方ごとの数字(成績表・画面で使う)。"""
    return {k: {"label": v["label"], "buyer_reach": pace_reach(k), "settle_share": list(pace_settle_share(k))} for k, v in PACES.items()}


def constants() -> dict:
    """規則の数字の一覧(成績表に「どの規則で測ったか」を残すため)。"""
    return {"rounds": ROUNDS, "paces": pace_constants(), "start_percent": START_PERCENT, "buyer_start_share": list(BUYER_START_SHARE),
            "buyer_reach": BUYER_REACH, "unit": UNIT,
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
        out = negotiate(price, floor, max_price, seed=f"fingerprint:{i}", pace=tuple(PACES)[i % len(PACES)])
        outcomes.append([out["agreed_price"]] + [[r["buyer_offer"], r["seller_ask"]] for r in out["rounds"]])
    return hashlib.sha256(json.dumps([constants(), outcomes]).encode()).hexdigest()[:16]


def rule_text() -> str:
    """合意の決め方を画面に出すための文。金額(とくに相手の限度額)は入れない。
    Gemini を呼ばない画面(ログインなしの試し台)にも同じ文を出すので、Gemini の話は「実際の交渉では」と範囲を付けて言う。
    限度額は「逆算できない」とは言わない(不成立をくり返すと 6〜7 割で言い当てられる。docs/negotiation_report.md)。"""
    return ("合意するかどうかは、買い手の上限が売り手の最低価格以上かどうかだけで決まります。"
            f"2 つの AI は最大 {ROUNDS} 往復で、毎往復かならず歩み寄ります"
            "(歩み寄る幅は毎回変え、相手の限度額を推測しにくくします。限度に達した AI は、それ以上は動きません)。"
            "最後の往復まで進んだときは、最低価格と上限のあいだの金額を規則が決めます。"
            "買い手が選ぶ進め方(早くまとめる・バランス)で変わるのは、買い手の AI の上げ方と、最後の往復の金額の位置の範囲だけです。"
            "どちらの AI も、一度出した金額は取り消しません。"
            "実際の交渉では、Gemini はせりふだけを書きます。")


PACE_TEXT = {
    QUICK: "上限の近くまで早めに上げ、相手に多めに譲ります。合意額は高めです。売り手の提示に届けば 4 往復を待たずに合意します。",
    BALANCED: "ふだんの進め方です。合意額は、最低価格と上限のあいだのおよそ真ん中です。",
}


def pace_options() -> list[dict]:
    """画面に出す進め方の一覧(金額は入れない。数字の違いは成績表 = docs/negotiation_report.md)。"""
    return [{"key": k, "label": PACES[k]["label"], "description": PACE_TEXT[k]} for k in PACES]
