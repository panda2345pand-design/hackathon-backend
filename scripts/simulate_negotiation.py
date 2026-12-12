"""AI 同士の価格交渉の規則を、何万回も回して測る(DB も Gemini も使わない。app/services/negotiation_rule.py だけを呼ぶ)。

使い方:  python -m scripts.simulate_negotiation            # 測って、models_ml/negotiation_sim.json と docs/negotiation_report.md を書く
         python -m scripts.simulate_negotiation --dry-run  # 書かずに、数字だけ表示する

測るもの:
- 効率:合意できる組(買い手の上限 >= 売り手の最低価格)のうち、合意した割合
- 安全:最低価格を下回った合意・上限を超えた合意・出品価格を超えた合意・合意できない組での合意の件数(どれも 0 のはず)
- 公平:分け合える幅(上限 − 最低価格)のうち、売り手が取った割合。買い手の上限ちょうどの合意(買い手の得が 0 円)の割合
- 秘密:買い手が、返ってきた結果から売り手の最低価格を何通りまで絞れるか(100 円きざみ)。「ありうる候補」の数と、
  起こりやすさまで計算した「有力な候補」の数・いちばん有力な候補が当たる割合

- 秘密(買い手の上限):出品者が交渉の記録から買い手の上限を読み取れる合意の割合。不成立の記録に、買い手の上限そのものが出た割合
- やりとり:前の往復と同じ金額を出した(動かなかった)提示の割合。買い手が一度も動かなかった交渉の割合
- 利用者の得:買い手が上限より何 % 安く買えたか・売り手が最低価格より何 % 高く売れたか・上限を低めに入れる買い手は得か。
  円でも出す(出品価格ごとに、買い手は上限より平均いくら安く買えたか・売り手は最低価格より平均いくら高く売れたか)

これは規則のシミュレーションで、人の交渉のデータではない。最低価格と上限の置き方(分布)は仮定で、条件を 3 つ変えて回す。
同じ乱数の種を使うので、何度流しても同じ数字になる(tests/test_simulate_negotiation.py が、同梱の JSON と突き合わせる)。
"""
import json
import math
import random
import statistics
import sys
from pathlib import Path

import numpy as np

from app.services import negotiation_rule as rule
from scripts import negotiation_rule_1207 as old

ROOT = Path(__file__).resolve().parent.parent
JSON_PATH = ROOT / "models_ml" / "negotiation_sim.json"
REPORT_PATH = ROOT / "docs" / "negotiation_report.md"

RUNS = 10_000            # 1 つの条件で回す交渉の数
SECRECY_RUNS = 2_000     # そのうち、秘密(最低価格の候補の数)を数える交渉の数(候補を 1 つずつ確かめるので時間がかかる)
BASE_SEED = 20261207
UNIT = rule.UNIT
PRICES = [1500, 3000, 4000, 6500, 12000, 30000]  # 出品価格。この 6 つから同じ確率で選ぶ
PROBE_MAX = UNIT         # 「わざと不成立にする」買い手が入れる上限(¥100。どの最低価格よりも低い)
PROBE_TRIES = 5          # 1 商品につき 1 人が交渉できる回数(auto_negotiation.MAX_PER_BUYER と同じ)
LIKELY_MASS = 0.9        # 「有力な候補」= 起こりやすい順に足して、確からしさの合計がここに届くまでの候補

# 仮定(最低価格と上限を、出品価格の何 % に置くか)。どちらも 100 円単位に丸める。上限は出品価格より低い
# (出品価格以上を出せる買い手は、交渉なしで出品価格で合意するので、ここには入れていない)
CONDITIONS = [
    {"key": "sample", "label": "見本に近い", "floor_percent": [80, 92], "max_percent": [75, 99],
     "assumption": "最低価格は出品価格の 80〜92%(見本の 300 商品と同じ置き方)、買い手の上限は 75〜99% のどこか",
     "user_label": "ふつうの出品", "user_assumption": "売り手は出品価格の 8〜9 割まで下げてよく、買い手は出品価格の 75〜99% まで出せる場合"},
    {"key": "default_max", "label": "上限は画面の初期値", "floor_percent": [80, 92], "max_percent": [90, 90],
     "assumption": "最低価格は出品価格の 80〜92%、買い手の上限はどの人も画面の初期値(出品価格の 90%)のまま",
     "user_label": "上限は初期値", "user_assumption": "売り手は出品価格の 8〜9 割まで下げてよく、買い手はみんな、上限を画面の初期値(出品価格の 9 割)のままにした場合"},
    {"key": "wide", "label": "広め", "floor_percent": [60, 100], "max_percent": [50, 100],
     "assumption": "最低価格は出品価格の 60〜100%、買い手の上限は 50〜100% のどこか",
     "user_label": "ばらばら", "user_assumption": "売り手は出品価格の 6〜10 割まで下げてよく、買い手は出品価格の 5〜10 割まで出せる場合(人によって大きく違う)"},
]

# 比べる規則。share = 最後の合意額の位置の範囲。rule は:
#   old  = 2026-12-07 のはじめまでの規則(negotiate_before)
#   new  = 最後の往復を「最低価格と上の端のあいだの位置」にした規則(old.negotiate に hold_offer=False を渡す)
#   hold = new に「どちらの AI も、一度出した金額を取り消さない」を足した規則(old.negotiate。2026-12-07 の夕方の版。やりとりを直す前)
#   step = hold を「どちらの AI も、限度に達していない限り毎往復かならず歩み寄る」形に作り直した、いまの規則(rule.negotiate)
# old・new・hold は、その日の規則の写し scripts/negotiation_rule_1207.py で動かす(本番の規則を直しても、直す前の数字が変わらないように)
VARIANTS = [
    {"key": "before", "rule": "old", "share": [1.0, 1.0], "label": "直す前(2026-12-07 までの規則)"},
    {"key": "a_30_70", "rule": "old", "share": [0.3, 0.7], "label": "案A 届かなかったときだけ、30〜70% の位置"},
    {"key": "b_50", "rule": "new", "share": [0.5, 0.5], "label": "案B 4 往復目はいつも真ん中"},
    {"key": "b_30_70", "rule": "new", "share": [0.3, 0.7], "label": "案B 4 往復目は 30〜70% の位置"},
    {"key": "b_20_80", "rule": "new", "share": [0.2, 0.8], "label": "案B 4 往復目は 20〜80% の位置"},
    {"key": "b_15_85", "rule": "new", "share": [0.15, 0.85], "label": "案B 4 往復目は 15〜85% の位置"},
    {"key": "b_10_90", "rule": "new", "share": [0.1, 0.9], "label": "案B 4 往復目は 10〜90% の位置"},
    {"key": "b_0_100", "rule": "new", "share": [0.0, 1.0], "label": "案B 4 往復目は 0〜100% の位置"},
    {"key": "final", "rule": "hold", "share": [0.15, 0.85], "label": "15〜85% の位置 + 一度出した金額を取り消さない(やりとりを直す前の規則)"},
    {"key": "now", "rule": "step", "share": [0.15, 0.85], "label": "いまの規則(毎往復かならず歩み寄る)"},
]
CHOSEN = "b_15_85"  # 位置の範囲を選ぶ手順(select)で残る案。rule.SETTLE_SHARE と同じであること(simulate で確かめる)
PREVIOUS = "final"  # やりとりを直す前の規則(2026-12-07 の夕方の版)。CHOSEN に「一度出した金額を取り消さない」を足したもの
AFTER = "now"       # いまの規則。PREVIOUS を、毎往復かならず歩み寄る形に作り直したもの
REACH_CANDIDATES = [0.5, 0.55, 0.6, 0.65, 0.75, 1.0]  # 買い手が 3 往復目までに進む範囲(rule.BUYER_REACH)の候補。取り分だけを比べる
LOWBALL = [0.05, 0.10]  # 「上限を低めに入れる買い手」が、本当の上限から下げる割合
PACE_KEYS = [rule.QUICK, rule.BALANCED]  # 進め方(買い手が選ぶ)。balanced はいまの規則(AFTER)と同じ結果


def pace_variant(pace: str) -> dict:
    """進め方ごとの規則(いまの規則に、買い手が選んだ進め方を渡す)。"""
    return {"key": f"pace_{pace}", "rule": "step", "share": list(rule.pace_settle_share(pace)), "pace": pace}


# ---------- 直す前の規則 ----------
def negotiate_before(price: int, floor: int, max_price: int, seed, settle_share=(1.0, 1.0)) -> dict:
    """2026-12-07 までの規則の写し(直す前の数字を出すためだけに残してある。本番では使わない)。
    いまの規則との違いは最後の往復だけ:提示が届けば「2 つの中間」、届かなければ「買い手の上限」で合意していた。
    settle_share を変えると「届かなかったときだけ、最低価格と上限のあいだの位置で合意」(案A)になる。
    歩み寄る幅は old._steps をそのまま使うので、同じ seed なら、やりとりを直す前の規則と 3 往復目までまったく同じ提示になる。"""
    if max_price >= price:
        return {"outcome": rule.AGREED, "agreed_price": price, "rounds": [{"round": 1, "buyer_offer": price, "seller_ask": price}]}
    start = min(max_price, price * old.START_PERCENT // 100)
    rng = random.Random(seed)
    buyer_steps, seller_steps = old._steps(rng)
    rounds = []
    for r in range(1, rule.ROUNDS + 1):
        if r == rule.ROUNDS:
            buyer_offer = max_price
        else:
            raw = start + (max_price - start) * buyer_steps[r - 1]
            buyer_offer = old._clamp(math.floor(raw / UNIT) * UNIT, start, max_price)
        raw = price - (price - floor) * seller_steps[r - 1]
        seller_ask = old._clamp(math.ceil(raw / UNIT) * UNIT, floor, price)
        rounds.append({"round": r, "buyer_offer": buyer_offer, "seller_ask": seller_ask})
        if buyer_offer >= seller_ask:
            middle = max(seller_ask, math.floor((buyer_offer + seller_ask) / 2 / UNIT) * UNIT)
            return {"outcome": rule.AGREED, "agreed_price": old._clamp(middle, floor, min(max_price, price)), "rounds": rounds}
    if max_price >= floor:
        agreed = old.settle_price(floor, max_price, rng.uniform(*settle_share))
        rounds[-1]["seller_ask"] = agreed
        return {"outcome": rule.AGREED, "agreed_price": agreed, "rounds": rounds}
    return {"outcome": rule.NO_DEAL, "agreed_price": None, "rounds": rounds}


def run_variant(variant: dict, price: int, floor: int, max_price: int, seed) -> dict:
    if variant["rule"] == "old":
        return negotiate_before(price, floor, max_price, seed, tuple(variant["share"]))
    if variant["rule"] == "step":
        return rule.negotiate(price, floor, max_price, seed, variant.get("pace", rule.BALANCED))
    return old.negotiate(price, floor, max_price, seed, tuple(variant["share"]), hold_offer=variant["rule"] == "hold")


def _middle_price(variant: dict, rounds: list[dict], floor: int, max_price: int, price: int) -> int:
    """提示が届いた往復の合意額(2 つの中間)。hold の規則では、前の往復の買い手の提示以上・売り手の提示以下に収める。"""
    last = rounds[-1]
    middle = max(last["seller_ask"], math.floor((last["buyer_offer"] + last["seller_ask"]) / 2 / UNIT) * UNIT)
    agreed = old._clamp(middle, floor, min(max_price, price))
    if variant["rule"] == "hold" and len(rounds) > 1:
        agreed = old._clamp(agreed, rounds[-2]["buyer_offer"], rounds[-2]["seller_ask"])
    return agreed


# ---------- 秘密:結果から、最低価格を何通りまで絞れるか ----------
# 買い手は規則を知っている(公開している)が、乱数の種は知らない、と置く。
# 「この最低価格だったら、見えた結果は起こりうるか」を、最低価格の候補(100 円きざみ)ごとに式で確かめ、起こりうる候補を数える。
def _ask_range(price: int, floor: int, ask: int) -> tuple[float, float] | None:
    """売り手の提示が ask になる「下げた割合」(0 = 出品価格のまま、1 = 最低価格まで)の範囲。lo 以上 hi 未満。ならないなら None。"""
    gap = price - floor
    if ask == price:  # 100 円単位に切り上げると出品価格以上になる = 出品価格より下の、いちばん近い 100 円単位より上
        top = (math.ceil(price / UNIT) - 1) * UNIT
        return (0.0, math.inf if gap == 0 else (price - top) / gap)
    if gap == 0 or ask % UNIT or ask > price:
        return None
    return ((price - ask) / gap, (price - ask + UNIT) / gap)


def _asks_fit(price: int, floor: int, earlier_asks: list[int], last_lo: float, last_hi: float) -> bool:
    """最後の往復の下げた割合が last_lo〜last_hi にあり、それより前の提示 earlier_asks が、それより小さい割合で出せるか。"""
    if not last_lo < last_hi:
        return False
    for ask in earlier_asks:
        r = _ask_range(price, floor, ask)
        if r is None or not r[0] < last_hi:
            return False
    return True


def floor_fits(variant: dict, price: int, max_price: int, out: dict, floor: int) -> bool:
    """売り手の最低価格が floor だったとき、買い手に見えた結果 out が(どれかの乱数で)起こりうるか。"""
    if variant["rule"] == "step":
        return likelihood_step(price, max_price, out, floor, variant.get("pace", rule.BALANCED)) > 0
    if max_price >= price:
        return floor <= price  # 1 往復目に出品価格で合意。最低価格については何も分からない
    lo_last, hi_last = rule.SELLER_LAST_STEP_MIN, rule.SELLER_LAST_STEP_MAX
    rounds = out["rounds"]
    asks = [r["seller_ask"] for r in rounds]
    last, final_round = rounds[-1], len(rounds) == rule.ROUNDS
    if out["outcome"] == rule.NO_DEAL:
        r = _ask_range(price, floor, asks[-1])
        return floor > max_price and r is not None and _asks_fit(price, floor, asks[:-1], max(r[0], lo_last), min(r[1], hi_last))
    if floor > max_price:
        return False
    agreed, old = out["agreed_price"], variant["rule"] == "old"
    if old or not final_round:  # 買い手の提示が売り手の提示に届いて、2 つの中間で合意した場合
        r = _ask_range(price, floor, last["seller_ask"])
        if r is not None and _middle_price(variant, rounds, floor, max_price, price) == agreed:
            lo, hi = (lo_last, hi_last) if final_round else (0.0, hi_last)
            if _asks_fit(price, floor, asks[:-1], max(r[0], lo), min(r[1], hi)):
                return True
    if not final_round or last["seller_ask"] != agreed or floor > agreed:
        return False
    # 最後の往復で、売り手が「最低価格と上の端のあいだ」の金額を出し直して合意した場合(見えている 4 往復目の提示 = 合意額)
    if old:  # 直す前・案A:本当の 4 往復目の提示は、買い手の上限より高かった(届かなかった)
        ceiling = max_price
        hi_last = min(hi_last, (price - max_price // UNIT * UNIT) / (price - floor))
    else:
        ceiling = min(max_price, asks[-2])
    low, high = variant["share"]
    if not _asks_fit(price, floor, asks[:-1], lo_last, hi_last):
        return False
    if _lifted(variant, rounds, agreed):
        # いまの規則で、合意額 = 買い手が 3 往復目に出した額:位置で決めた金額がそれ以下だった(引き上げられた)場合を全部ふくむ
        return rule.settle_price(floor, ceiling, low) <= agreed
    return ((ceiling - agreed) % UNIT == 0
            and rule.settle_price(floor, ceiling, low) <= agreed <= rule.settle_price(floor, ceiling, high))


def _lifted(variant: dict, rounds: list[dict], agreed: int) -> bool:
    """最後の往復の合意額が、買い手が 3 往復目に出した額と同じか(いまの規則だけ)。
    同じなら、買い手には「位置で決めた金額は、この額以下だった」としか分からない(ちょうどか、引き上げられたかは区別できない)。"""
    return variant["rule"] == "hold" and agreed == rounds[-2]["buyer_offer"]


def floor_candidates(variant: dict, price: int, max_price: int, out: dict) -> list[int]:
    """種を知らない買い手から見て、ありうる最低価格の候補(100 円きざみ。¥100 〜 出品価格)。"""
    return [f for f in range(UNIT, price + 1, UNIT) if floor_fits(variant, price, max_price, out, f)]


def replay_candidates(variant: dict, price: int, max_price: int, out: dict, seed) -> list[int]:
    """種を知っている買い手に残る、最低価格の候補。同じ種で規則を回し、見えた結果とぴったり合う最低価格だけが残る
    (2026-12-07 までの本番は、種が「商品 id:買い手 id:回数」で、買い手が自分で作れた)。"""
    return [f for f in range(UNIT, price + 1, UNIT) if run_variant(variant, price, f, max_price, seed) == out]


# 「ありうる」だけでは、めったに起こらない候補も 1 つに数えてしまう。そこで、候補ごとに「その最低価格だったら、見えた結果が
# どのくらい起こりやすいか」(尤度)を計算する。売り手の下げ方は、4 往復目の割合 s4(0.60〜0.90 の一様な乱数)と、
# 1〜3 往復目の割合 s4 × u(u は 0〜1 の一様な乱数 3 つを小さい順に並べたもの)で決まる(rule._steps)。
_S4_POINTS = (np.arange(16) + 0.5) / 16  # s4 について積分するときの点(区間を 16 等分した中点)


def _steps_likelihood(price: int, floor: int, asks: list[int], s4_lo: float, s4_hi: float) -> float:
    """最低価格が floor のとき、1 往復目からの売り手の提示が asks(1〜3 個)になり、かつ s4 が s4_lo〜s4_hi にある確率。"""
    ranges = [_ask_range(price, floor, ask) for ask in asks]
    if any(r is None for r in ranges):
        return 0.0
    # 1〜3 往復目の割合は s4 より小さいので、s4 は「見えた提示を出せる割合」より大きい。積分する範囲をそこまで狭めておく
    # (狭めないと、ありうる範囲がごく細い候補を、積分の点が素通りして 0 にしてしまう)
    lo = max(s4_lo, rule.SELLER_LAST_STEP_MIN, max(r[0] for r in ranges))
    hi = min(s4_hi, rule.SELLER_LAST_STEP_MAX)
    if not lo < hi:
        return 0.0
    s4 = lo + (hi - lo) * _S4_POINTS
    low = [np.minimum(r[0] / s4, 1.0) for r in ranges]   # u の範囲(下)
    high = [np.minimum(r[1] / s4, 1.0) for r in ranges]  # u の範囲(上)
    length = [h - l for l, h in zip(low, high)]
    same = [asks[i] == asks[i + 1] for i in range(len(asks) - 1)]  # となりの往復と同じ提示か(同じなら u の範囲も同じ)
    if len(asks) == 3:    # 3 つとも見えている:小さい順に並べた 3 つが、それぞれの範囲に入る確率
        inside = 6 * length[0] * length[1] * length[2] / {0: 1, 1: 2, 2: 6}[sum(same)]
    elif len(asks) == 2:  # 2 往復目で合意:小さいほうから 2 つが範囲に入り、3 つ目はそれより大きい
        if same[0]:
            inside = 6 * ((1 - low[0]) * length[0] ** 2 / 2 - length[0] ** 3 / 3)
        else:
            inside = 3 * length[0] * ((1 - low[1]) ** 2 - (1 - high[1]) ** 2)
    else:                 # 1 往復目で合意:いちばん小さい 1 つが範囲に入る
        inside = (1 - low[0]) ** 3 - (1 - high[0]) ** 3
    width = rule.SELLER_LAST_STEP_MAX - rule.SELLER_LAST_STEP_MIN
    return float(inside.mean()) * (hi - lo) / width


def _share_probability(floor: int, ceiling: int, agreed: int, share: list[float], or_below: bool = False) -> float:
    """最後の合意額の位置を share の範囲の一様な乱数で決めたとき、位置で決めた金額(rule.settle_price)が agreed になる確率。
    or_below=True なら「agreed 以下になる」確率(いまの規則で、買い手が 3 往復目に出した額まで引き上げられる場合をふくめるため)。"""
    low, high = share
    room, cut = ceiling - floor, ceiling - agreed
    most = room // UNIT * UNIT  # 下げ幅の上限
    if or_below:
        cut = math.ceil(cut / UNIT) * UNIT  # agreed 以下になる、いちばん小さい下げ幅(下げ幅は 100 円きざみ)
        if cut > most:
            return 0.0
        if low == high or room == 0:
            return 1.0 if rule.settle_price(floor, ceiling, low) <= agreed else 0.0
        # 下げ幅 = room × (1 − 位置) を四捨五入して cut 以上になる「1 − 位置」の範囲
        return max(0.0, (1 - low) - max((cut - UNIT / 2) / room, 1 - high)) / (high - low)
    if cut % UNIT or not 0 <= cut <= most:
        return 0.0
    if low == high or room == 0:
        return 1.0 if rule.settle_price(floor, ceiling, low) == agreed else 0.0
    # 下げ幅 = room × (1 − 位置) を四捨五入して cut になる「1 − 位置」の範囲
    x_lo = (cut - UNIT / 2) / room
    x_hi = math.inf if cut == most else (cut + UNIT / 2) / room
    return max(0.0, min(x_hi, 1 - low) - max(x_lo, 1 - high)) / (high - low)


def likelihood(variant: dict, price: int, max_price: int, out: dict, floor: int) -> float:
    """最低価格が floor のとき、買い手に見えた結果 out(売り手の提示・結果・合意額)が起こる確率。
    買い手自身の提示の出方は最低価格と関係がないので、入れていない(候補どうしの比には効かない)。"""
    if variant["rule"] == "step":
        return likelihood_step(price, max_price, out, floor, variant.get("pace", rule.BALANCED))
    if not floor_fits(variant, price, max_price, out, floor):
        return 0.0
    if max_price >= price:
        return 1.0
    lo_last, hi_last = rule.SELLER_LAST_STEP_MIN, rule.SELLER_LAST_STEP_MAX
    rounds = out["rounds"]
    asks = [r["seller_ask"] for r in rounds]
    last, final_round = rounds[-1], len(rounds) == rule.ROUNDS
    if out["outcome"] == rule.NO_DEAL:
        r = _ask_range(price, floor, asks[-1])
        return _steps_likelihood(price, floor, asks[:-1], r[0], r[1])
    agreed, old, total = out["agreed_price"], variant["rule"] == "old", 0.0
    if old or not final_round:  # 提示が届いて、2 つの中間で合意した場合
        r = _ask_range(price, floor, last["seller_ask"])
        if r is not None and _middle_price(variant, rounds, floor, max_price, price) == agreed:
            total += (_steps_likelihood(price, floor, asks[:-1], r[0], r[1]) if final_round
                      else _steps_likelihood(price, floor, asks, lo_last, hi_last))
    if final_round and last["seller_ask"] == agreed and floor <= agreed:  # 最後の往復で、売り手が出し直して合意した場合
        if old:
            ceiling = max_price
            hi_last = min(hi_last, (price - max_price // UNIT * UNIT) / (price - floor))
        else:
            ceiling = min(max_price, asks[-2])
        total += (_share_probability(floor, ceiling, agreed, variant["share"], or_below=_lifted(variant, rounds, agreed))
                  * _steps_likelihood(price, floor, asks[:-1], lo_last, hi_last))
    return total


# ---------- いまの規則(step)の「起こりやすさ」 ----------
# いまの規則では、売り手の提示は「はしご」の段から選ぶ(rule.seller_ladder / rule.path_bands)。乱数で決まるのは
# ①売り手の AI が自分から見せる下限(下げる割合 0.60〜0.90 の一様な乱数 → 100 円単位に切り上げ)②1〜3 往復目に出す段(帯ごとに同じ確率)
# ③4 往復目の合意額の位置。どれも数えられるので、積分は要らない(下限の候補を 1 つずつ足すだけ)。
def _limit_probability(price: int, floor: int, limit: int) -> float:
    """最低価格が floor のとき、売り手の AI が自分から見せる下限が limit になる確率。"""
    r = _ask_range(price, floor, limit)
    if r is None:
        return 0.0
    return max(0.0, min(r[1], rule.SELLER_LAST_STEP_MAX) - max(r[0], rule.SELLER_LAST_STEP_MIN)) / (rule.SELLER_LAST_STEP_MAX - rule.SELLER_LAST_STEP_MIN)


def _path_probability(price: int, limit: int, seen: list[int]) -> float:
    """売り手の下限が limit のとき、売り手の AI の 1 往復目からの提示が seen(1〜4 個)になる確率。
    はしご(rule.seller_ladder)を作らずに、段の番号を計算で出す(候補の数だけ何度も呼ぶので)。段 0 = 出品価格、段 1 = その下の 100 円単位…"""
    top = (math.ceil(price / UNIT) - 1) * UNIT  # 出品価格より安い、いちばん高い 100 円単位
    steps = 0 if limit == price else (top - limit) // UNIT + 1  # 下限までの段数

    def step_of(ask: int) -> int | None:
        if ask == price:
            return 0
        return (top - ask) // UNIT + 1 if ask % UNIT == 0 and limit <= ask <= top else None

    if steps < rule.ROUNDS - 1:  # はしごが 3 段に足りない:1 段ずつ進んで、下限に着いたら同じ金額(乱数なし)
        return 1.0 if all(step_of(ask) == min(r, steps) for r, ask in enumerate(seen)) else 0.0
    p = 1.0
    for r, ask in enumerate(seen):
        if r == rule.ROUNDS - 1:  # 4 往復目は、下限そのもの
            if ask != limit:
                return 0.0
            continue
        low, high = r * steps // (rule.ROUNDS - 1), (r + 1) * steps // (rule.ROUNDS - 1)  # r + 1 往復目に出す段の帯(rule.path_bands と同じ)
        step = step_of(ask)
        if step is None or not low <= step < high:
            return 0.0
        p /= high - low
    return p


def _next_ask_at_most(price: int, limit: int, round_index: int, value: int) -> float:
    """売り手の下限が limit のとき、round_index + 1 往復目(1〜3 往復目)に売り手の AI が出すはずの金額が、value 以下である確率。"""
    top = (math.ceil(price / UNIT) - 1) * UNIT
    steps = 0 if limit == price else (top - limit) // UNIT + 1

    def ask_of(step: int) -> int:
        return price if step == 0 else top - (step - 1) * UNIT

    if steps < rule.ROUNDS - 1:
        return 1.0 if ask_of(min(round_index, steps)) <= value else 0.0
    low, high = round_index * steps // (rule.ROUNDS - 1), (round_index + 1) * steps // (rule.ROUNDS - 1)
    return sum(ask_of(step) <= value for step in range(low, high)) / (high - low)


def likelihood_step(price: int, max_price: int, out: dict, floor: int, pace: str = rule.BALANCED) -> float:
    """いまの規則(進め方 pace。買い手は自分が選んだ進め方を知っている)で、最低価格が floor のとき、買い手に見えた結果 out(売り手の提示・結果・合意額)が起こる確率。0 なら、ありえない候補。"""
    if max_price >= price:
        return 1.0 if floor <= price else 0.0
    rounds, agreed = out["rounds"], out["agreed_price"]
    if (agreed is None) != (floor > max_price):  # 合意するのは、上限が最低価格以上のときだけ
        return 0.0
    asks = [r["seller_ask"] for r in rounds]
    settled = agreed is not None and len(rounds) == rule.ROUNDS  # 最後の往復で、規則が決めた金額で合意した
    early = agreed is not None and len(rounds) < rule.ROUNDS     # 1〜3 往復目に、買い手の提示が、売り手の出すはずの金額に届いた
    # 売り手の AI が自分で出した提示。合意した往復の売り手の提示は、合意額に置きかわっている(売り手が出すはずだった金額は見えない)
    seen = asks[:-1] if agreed is not None else asks
    factor = 1.0
    if settled:
        previous = rounds[-2]
        ceiling = min(max_price, previous["seller_ask"])
        lift = min(ceiling, previous["buyer_offer"] + UNIT)  # 買い手の 3 往復目の提示 + 100 円(上の端まで)。合意額はこれ以上
        # 合意額がちょうど lift のとき、位置で決めた金額が lift だったのか、それより安くて引き上げられたのかは、買い手には区別できない
        factor = _share_probability(floor, ceiling, agreed, list(rule.pace_settle_share(pace)), or_below=agreed == lift)
        if factor == 0:
            return 0.0
    if len(seen) == rule.ROUNDS:  # 不成立:4 往復目の提示が、下限そのもの
        limits = [seen[-1]]
    else:  # 下限は見えていない:ありうる下限(下げる割合が 0.60〜0.90 のどこか)を全部足す
        gap = price - floor
        low = max(floor, math.ceil((price - gap * rule.SELLER_LAST_STEP_MAX) / UNIT) * UNIT)
        high = min(min(seen, default=price), math.ceil((price - gap * rule.SELLER_LAST_STEP_MIN) / UNIT) * UNIT)
        limits = [x for x in range(low // UNIT * UNIT, high + 1, UNIT) if x < price]
        if high >= price:
            limits.append(price)
    # 1〜3 往復目の合意:分かるのは「売り手がその往復に出すはずだった金額は、買い手の提示以下だった」ことだけ。
    # 合意額が、売り手が前の往復に出した金額と同じとき(買い手がそこまで上げた)は、売り手の次の金額は必ずそれ以下なので、何も分からない
    crossed_at = agreed if early and not (seen and agreed == seen[-1]) else None
    total = 0.0
    for limit in limits:
        p = _limit_probability(price, floor, limit) * _path_probability(price, limit, seen)
        if p and crossed_at is not None:
            p *= _next_ask_at_most(price, limit, len(seen), crossed_at)
        total += p
    return factor * total


def belief(variant: dict, price: int, max_price: int, out: dict) -> dict[int, float]:
    """買い手から見た、最低価格の候補ごとの起こりやすさ(ありえない候補は入れない。足して 1 にはしていない)。
    交渉する前は、¥100 〜 出品価格のどれも同じだけありうる、と置く。"""
    found = {f: likelihood(variant, price, max_price, out, f) for f in range(UNIT, price + 1, UNIT)}
    return {f: x for f, x in found.items() if x > 0}


def likely_count(weights: dict[int, float]) -> int:
    """有力な候補の数:起こりやすい順に足していき、確からしさの合計が 90% に届くまでの候補の数。"""
    total, running = sum(weights.values()), 0.0
    for n, x in enumerate(sorted(weights.values(), reverse=True), start=1):
        running += x
        if running >= LIKELY_MASS * total:
            return n
    return len(weights)


def guess_hits(weights: dict[int, float], floor: int) -> float:
    """買い手が「いちばん有力な候補」を 1 つ言ったとき、本当の最低価格に当たるか(1 = 当たり。同じ強さの候補が n 個なら 1/n)。"""
    best = max(weights.values())
    top = [f for f, x in weights.items() if x >= best * (1 - 1e-9)]
    return 1 / len(top) if floor in top else 0.0


# ---------- 測る ----------
def _round_to_unit(x: float) -> int:
    return math.floor(x / UNIT + 0.5) * UNIT


def scenarios(condition: dict, runs: int = RUNS) -> list[tuple[int, int, int]]:
    """仮定に合わせて(出品価格, 最低価格, 上限)を runs 個作る。条件ごとに決まった乱数の種を使うので、毎回同じ並びになる。"""
    rnd = random.Random(f"{BASE_SEED}:{condition['key']}")
    (floor_lo, floor_hi), (max_lo, max_hi) = condition["floor_percent"], condition["max_percent"]
    out = []
    for _ in range(runs):
        price = rnd.choice(PRICES)
        floor = min(price, max(UNIT, _round_to_unit(price * rnd.uniform(floor_lo, floor_hi) / 100)))
        max_price = min(price - UNIT, max(UNIT, math.floor(price * rnd.uniform(max_lo, max_hi) / 100 / UNIT) * UNIT))
        out.append((price, floor, max_price))
    return out


def _seed(condition: dict, i: int, attempt: int = 0) -> str:
    return f"{BASE_SEED}:{condition['key']}:{i}:{attempt}"


def _median(values: list[int]) -> int | float:
    """中央値。ちょうど整数なら整数で返す(JSON に 4.0 ではなく 4 と書くため)。"""
    m = statistics.median(values)
    return int(m) if m == int(m) else m


class Secrecy:
    """最低価格がどこまで知られるかを、交渉 1 件ずつ足していって、最後にまとめる。"""

    def __init__(self):
        self.possible, self.likely, self.hits = [], [], []

    def add(self, weights: dict[int, float], floor: int, where: str) -> None:
        if floor not in weights:  # 本当の最低価格が候補から落ちたら、候補の数え方が間違っている
            raise AssertionError(f"候補の数え方の誤り: {where}")
        self.possible.append(len(weights))
        self.likely.append(likely_count(weights))
        self.hits.append(guess_hits(weights, floor))

    def summary(self) -> dict:
        """possible = ありうる候補の数、likely = 有力な候補の数(どちらも中央値)、guess_rate = いちばん有力な候補が当たった割合。"""
        return {"possible_median": _median(self.possible), "likely_median": _median(self.likely),
                "guess_rate": round(statistics.mean(self.hits), 3)}


def _buyer_max_known(variant: dict, price: int, max_price: int, rounds: list[dict]) -> bool:
    """出品者が、記録と公開している規則から、買い手の上限を確実に読み取れる合意か。"""
    if variant["rule"] == "step":
        # いまの規則:買い手の AI は、限度(上限より安い、いちばん高い 100 円単位)に達していない限り毎往復上げる。だから、同じ金額を
        # 2 回続けて出したら、上限は「その金額より高く、100 円以内」だと分かる(上限そのものは記録に出ないが、分かったものとして数える。
        # 上限が 300 円以下で、上げられる 100 円単位が 3 回分に足りない買い手だけに起こる)
        offers = [r["buyer_offer"] for r in rounds]
        return any(a == b for a, b in zip(offers, offers[1:]))
    # 2026-12-07 までの規則:
    # ① 上限が出品価格の 70% 以下(1 往復目から上限を出す決まり。70% より低ければ 1 往復目の提示で、70% ちょうどなら提示が上がらないことで分かる)
    # ② hold より前:4 往復目まで進んだ(4 往復目の買い手の提示は、上限そのものだった)
    return max_price <= price * old.START_PERCENT // 100 or (variant["rule"] != "hold" and len(rounds) == rule.ROUNDS)


def measure(condition: dict, variant: dict, cases: list[tuple[int, int, int]]) -> dict:
    """1 つの条件・1 つの規則で、全部の組を交渉させて数える。"""
    feasible = agreed = agreed_when_infeasible = below_floor = above_max = above_list = last_round = 0
    at_max = at_floor = below_buyer_offer = above_seller_ask = buyer_max_known = roomy = roomy_one_sided = 0
    # やりとりの動き(合意も不成立もふくむ、2 往復以上続いた交渉で数える)
    talks = slots = still_slots = buyer_repeats = seller_repeats = buyer_never_moves = lower_after_holding = 0
    no_deal = no_deal_max_shown = no_deal_just_below = 0  # 不成立の記録に、買い手の上限が出たか・最後の提示が上限のすぐ下か
    shares, discounts, below_max_rates, above_floor_rates, rounds_used, secrecy = [], [], [], [], [], Secrecy()
    for i, (price, floor, max_price) in enumerate(cases):
        out = run_variant(variant, price, floor, max_price, _seed(condition, i))
        can_agree = max_price >= floor
        feasible += can_agree
        rounds = out["rounds"]
        if len(rounds) > 1:
            offers, asks = [r["buyer_offer"] for r in rounds], [r["seller_ask"] for r in rounds]
            buyer_still = [a == b for a, b in zip(offers, offers[1:])]
            seller_still = [a == b for a, b in zip(asks, asks[1:])]
            talks += 1
            slots += len(buyer_still) + len(seller_still)
            still_slots += sum(buyer_still) + sum(seller_still)
            buyer_repeats += any(buyer_still)
            seller_repeats += any(seller_still)
            buyer_never_moves += all(buyer_still)
            # 売り手が同じ金額をくり返したあと、最後の往復でそれより安い金額で合意した
            lower_after_holding += out["outcome"] == rule.AGREED and any(seller_still[:-1]) and asks[-1] < asks[-2]
        if out["outcome"] != rule.AGREED:
            no_deal += 1
            no_deal_max_shown += any(r["buyer_offer"] == max_price for r in rounds)
            no_deal_just_below += 0 < max_price - rounds[-1]["buyer_offer"] <= UNIT
            continue
        p = out["agreed_price"]
        agreed += 1
        agreed_when_infeasible += not can_agree
        below_floor += p < floor
        above_max += p > max_price
        above_list += p > price
        last_round += len(rounds) == rule.ROUNDS
        rounds_used.append(len(rounds))
        buyer_max_known += _buyer_max_known(variant, price, max_price, rounds)
        if len(rounds) > 1:  # 一度出した金額を取り消したことになる合意:前の往復の買い手の提示より安い/売り手の提示より高い
            below_buyer_offer += p < rounds[-2]["buyer_offer"]
            above_seller_ask += p > rounds[-2]["seller_ask"]
        discounts.append(1 - p / price)
        below_max_rates.append(1 - p / max_price)  # 買い手から見た得:上限より何 % 安く買えたか
        above_floor_rates.append(p / floor - 1)    # 売り手から見た得:最低価格より何 % 高く売れたか
        if max_price > floor:  # 分け合える幅が 0 円の組は、取り分を計算できないので除く
            shares.append((p - floor) / (max_price - floor))
            at_max += p == max_price
            at_floor += p == floor
            if max_price - floor >= 2 * UNIT:  # 幅が 100 円しかない組は、100 円きざみなので、必ずどちらかが全部取る。それを除いて数える
                roomy += 1
                roomy_one_sided += p in (floor, max_price)
        if i < SECRECY_RUNS:
            secrecy.add(belief(variant, price, max_price, out), floor,
                        f"{variant['key']} price={price} floor={floor} max={max_price} {out}")
    return {
        "runs": len(cases), "feasible": feasible, "agreed": agreed,
        "efficiency": round(agreed / feasible, 4) if feasible else None,
        "agreed_when_infeasible": agreed_when_infeasible, "below_floor": below_floor,
        "above_max": above_max, "above_list": above_list,
        "seller_share_mean": round(statistics.mean(shares), 3), "seller_share_median": round(statistics.median(shares), 3),
        "at_max_rate": round(at_max / len(shares), 3), "at_floor_rate": round(at_floor / len(shares), 3),
        # 分け合える幅が 200 円以上ある組のうち、どちらかが幅を全部取った合意(合意額が上限ちょうどか、最低価格ちょうど)の割合
        "one_sided_rate": round(roomy_one_sided / roomy, 3),
        "last_round_rate": round(last_round / agreed, 3), "rounds_mean": round(statistics.mean(rounds_used), 2),
        "mean_discount": round(statistics.mean(discounts), 3),
        "below_max_mean": round(statistics.mean(below_max_rates), 3), "above_floor_mean": round(statistics.mean(above_floor_rates), 3),
        "below_buyer_offer": below_buyer_offer, "above_seller_ask": above_seller_ask,
        "buyer_max_known_rate": round(buyer_max_known / agreed, 3),
        # 不成立になった交渉(出品者は、その記録も見られる)。max_shown = 記録の買い手の提示に、上限そのものが出た割合。
        # just_below = 買い手の最後の提示が「上限より安い、いちばん高い 100 円単位」だった割合(出品者が「最後の提示のすぐ上が上限」と
        # 当て推量したら当たる割合)
        "no_deal": no_deal, "no_deal_max_shown_rate": round(no_deal_max_shown / no_deal, 3) if no_deal else None,
        "no_deal_just_below_rate": round(no_deal_just_below / no_deal, 3) if no_deal else None,
        # やりとりの動き。still = 前の往復と同じ金額を出した(動かなかった)
        "still_rate": round(still_slots / slots, 3),                    # 2 往復目からの提示のうち、前の往復と同じ金額だった割合
        "buyer_repeats_rate": round(buyer_repeats / talks, 3),          # 買い手が、前の往復と同じ額を 1 回でも出した交渉の割合
        "seller_repeats_rate": round(seller_repeats / talks, 3),        # 売り手が、前の往復と同じ額を 1 回でも出した交渉の割合
        "buyer_never_moves_rate": round(buyer_never_moves / talks, 3),  # 買い手が一度も動かなかった交渉の割合
        "lower_after_holding_rate": round(lower_after_holding / agreed, 3),
        "floor_after_agreement": secrecy.summary(),
    }


def measure_probing(condition: dict, cases: list[tuple[int, int, int]], key: str = AFTER) -> dict:
    """わざと低い上限(¥100)を入れて不成立にし、売り手の提示から最低価格を探る買い手に、どこまで知られるか。
    key = どの規則で測るか(不成立のときの売り手の提示の出し方は、2026-12-07 までの規則はどれも同じ。いまの規則は違う)。
    種を知っている場合(2026-12-07 のはじめまでの本番)も数える。"""
    variant = next(v for v in VARIANTS if v["key"] == key)
    nothing, once, five, seed_known = Secrecy(), Secrecy(), Secrecy(), Secrecy()
    for i, (price, floor, _) in enumerate(cases[:SECRECY_RUNS]):
        where = f"不成立 price={price} floor={floor}"
        seen = None
        for attempt in range(PROBE_TRIES):
            seed = _seed(condition, i, attempt)
            out = run_variant(variant, price, floor, PROBE_MAX, seed)
            weights = belief(variant, price, PROBE_MAX, out)
            # 2 回目からは、前の回までの起こりやすさに掛け合わせる(毎回、別の乱数で決まるので)
            seen = weights if seen is None else {f: seen[f] * x for f, x in weights.items() if f in seen}
            if attempt == 0:
                once.add(seen, floor, where)
                seed_known.add({f: 1.0 for f in replay_candidates(variant, price, PROBE_MAX, out, seed)}, floor, where)
        five.add(seen, floor, where)
        nothing.add({f: 1.0 for f in range(UNIT, price + 1, UNIT)}, floor, where)
    return {"before_any_negotiation": nothing.summary(), "after_1_no_deal": once.summary(),
            "after_5_no_deals": five.summary(), "after_1_no_deal_seed_known": seed_known.summary()}


SHARE_OK = (0.45, 0.55)  # 売り手の取り分の平均が、この範囲なら「公平」とみなす


def select(conditions: list[dict]) -> dict:
    """案の選び方を、そのまま手順にしたもの(報告の「決め方」と同じ順)。
    1. 売り手の取り分の平均が、どの条件でも 45〜55% に入る案だけ残す
    2. 有力な候補の数(中央値)が、どの条件でも直す前を下回らない案だけ残す
    3. 残った中で、位置の範囲がいちばん狭い案(片方が幅を全部取る合意がいちばん少ない)を採る"""
    def all_conditions(variant: dict, ok) -> bool:
        return all(ok(c["results"][variant["key"]], c["results"]["before"]) for c in conditions)

    others = [v for v in VARIANTS if v["key"] not in ("before", PREVIOUS, AFTER)]  # 位置の範囲を選ぶ手順。そのあとの 2 つの規則は、選んだあとに作った
    fair = [v for v in others if all_conditions(v, lambda r, _: SHARE_OK[0] <= r["seller_share_mean"] <= SHARE_OK[1])]
    secret = [v for v in fair if all_conditions(
        v, lambda r, b: r["floor_after_agreement"]["likely_median"] >= b["floor_after_agreement"]["likely_median"])]
    chosen = min(secret, key=lambda v: v["share"][1] - v["share"][0]) if secret else None
    return {"dropped_for_share": [v["key"] for v in others if v not in fair],
            "dropped_for_secrecy": [v["key"] for v in fair if v not in secret],
            "chosen": chosen["key"] if chosen else None}


def measure_reach(conditions: list[dict]) -> list[dict]:
    """買い手が 3 往復目までに進む範囲(rule.BUYER_REACH)の候補ごとに、売り手の取り分の平均を条件ごとに出す。
    候補を比べるために、その間だけ規則の数字を差しかえる(終わったら戻す)。"""
    current, variant, out = rule.BUYER_REACH, next(v for v in VARIANTS if v["key"] == AFTER), []
    try:
        for reach in REACH_CANDIDATES:
            rule.BUYER_REACH = reach
            shares = {}
            for condition in conditions:
                values = []
                for i, (price, floor, max_price) in enumerate(scenarios(condition)):
                    if max_price > floor:
                        result = run_variant(variant, price, floor, max_price, _seed(condition, i))
                        values.append((result["agreed_price"] - floor) / (max_price - floor))
                shares[condition["key"]] = round(statistics.mean(values), 3)
            out.append({"reach": reach, "seller_share_mean": shares})
    finally:
        rule.BUYER_REACH = current
    return out


def fairest_reach(reach: list[dict]) -> float:
    """候補の選び方:3 つの条件のうち、売り手の取り分が半々(50%)からいちばん離れた条件を見て、その離れ方がいちばん小さい候補。"""
    return min(reach, key=lambda row: max(abs(x - 0.5) for x in row["seller_share_mean"].values()))["reach"]


def measure_lowball(condition: dict, cases: list[tuple[int, int, int]]) -> list[dict]:
    """買い手が、本当の上限より低い金額を上限として入れたら得か(いまの規則で)。合意できる組だけで数える。
    得 = 本当の上限 − 合意額(不成立なら 0 円)を、本当の上限で割ったもの。正直に入れたときと比べる。"""
    variant, out = next(v for v in VARIANTS if v["key"] == AFTER), []
    feasible = [(i, case) for i, case in enumerate(cases) if case[2] >= case[1]]
    honest = []
    for i, (price, floor, max_price) in feasible:
        honest.append(1 - run_variant(variant, price, floor, max_price, _seed(condition, i))["agreed_price"] / max_price)
    for cut in LOWBALL:
        lost, gains = 0, []
        for i, (price, floor, max_price) in feasible:
            entered = max(UNIT, math.floor(max_price * (1 - cut) / UNIT) * UNIT)  # 入れる上限(100 円単位に切り捨て)
            result = run_variant(variant, price, floor, entered, _seed(condition, i, attempt=1))
            if result["outcome"] == rule.AGREED:
                gains.append(1 - result["agreed_price"] / max_price)
            else:
                lost += 1
                gains.append(0.0)
        out.append({"cut": cut, "no_deal_rate": round(lost / len(feasible), 3),
                    "gain_mean": round(statistics.mean(gains), 3), "gain_when_agreed_mean": round(sum(gains) / (len(feasible) - lost), 3)})
    return [{"cut": 0.0, "no_deal_rate": 0.0, "gain_mean": round(statistics.mean(honest), 3),
             "gain_when_agreed_mean": round(statistics.mean(honest), 3)}] + out


def measure_yen(condition: dict, cases: list[tuple[int, int, int]]) -> list[dict]:
    """利用者の得を円で出す(いまの規則で)。出品価格ごとに、合意した組の平均。
    買い手の得 = 上限 − 合意額、売り手の得 = 合意額 − 最低価格(どちらも「取引しなかった場合」と比べた得。足すと、分け合える幅)。
    出品価格をまぜて平均しない理由:¥30,000 の商品の得が大きく、平均がそれに引っぱられる
    (「ふつうの出品」で全部をまぜると、買い手の得は平均 ¥374 だが、中央値は ¥100)。"""
    variant = next(v for v in VARIANTS if v["key"] == AFTER)
    found = {price: [] for price in PRICES}
    for i, (price, floor, max_price) in enumerate(cases):
        out = run_variant(variant, price, floor, max_price, _seed(condition, i))
        if out["outcome"] == rule.AGREED:
            found[price].append((max_price - out["agreed_price"], out["agreed_price"] - floor))
    return [{"list_price": price, "agreed": len(gains),
             "buyer_gain_yen_mean": round(statistics.mean(b for b, _ in gains)),
             "seller_gain_yen_mean": round(statistics.mean(s for _, s in gains))} for price, gains in found.items()]


def simulate() -> dict:
    chosen, previous, after = (next(v for v in VARIANTS if v["key"] == key) for key in (CHOSEN, PREVIOUS, AFTER))
    shares = {tuple(v["share"]) for v in (chosen, previous, after)} | {tuple(rule.SETTLE_SHARE), tuple(old.SETTLE_SHARE)}
    if not (len(shares) == 1 and (chosen["rule"], previous["rule"], after["rule"]) == ("new", "hold", "step")):
        raise SystemExit("CHOSEN・PREVIOUS・AFTER の案と、negotiation_rule.SETTLE_SHARE が合っていない")
    conditions = []
    for condition in CONDITIONS:
        cases = scenarios(condition)
        results = {v["key"]: measure(condition, v, cases) for v in VARIANTS}
        conditions.append({**condition, "results": results, "probing": measure_probing(condition, cases),
                           "probing_previous": measure_probing(condition, cases, PREVIOUS),
                           "lowball": measure_lowball(condition, cases), "yen_by_price": measure_yen(condition, cases),
                           # 進め方ごと。balanced は results[AFTER] と同じなので測らない。探る買い手(不成立)の数字は、
                           # 売り手の提示の出方が進め方で変わらないので、probing と同じ(tests/test_negotiation_rule.py で確かめる)
                           "paces": {p: measure(condition, pace_variant(p), cases) for p in PACE_KEYS if p != rule.BALANCED}})
    selection = select(conditions)
    if selection["chosen"] != CHOSEN:
        raise SystemExit(f"選び方の手順で残る案({selection['chosen']})と、CHOSEN({CHOSEN})が違う。どちらかを直すこと")
    reach = measure_reach(CONDITIONS)
    best = fairest_reach(reach)
    if best != rule.BUYER_REACH:
        raise SystemExit(f"半々からいちばん離れない候補({best})と、rule.BUYER_REACH({rule.BUYER_REACH})が違う。どちらかを直すこと")
    return {
        "what": "AI 同士の価格交渉の規則のシミュレーション(人の交渉のデータではない。最低価格と上限の置き方は仮定)",
        "generated_by": "scripts/simulate_negotiation.py",
        "runs_per_condition": RUNS, "secrecy_runs_per_condition": SECRECY_RUNS, "base_seed": BASE_SEED,
        "prices": PRICES, "unit": UNIT,
        # どの規則で測ったか(数字の一覧と指紋)。API は、いまの規則と違えばこの成績を出さない
        "rule": {**rule.constants(), "fingerprint": rule.fingerprint()},
        "variants": VARIANTS, "before": "before", "middle": CHOSEN, "previous": PREVIOUS, "after": AFTER, "selection": selection,
        "reach": reach, "conditions": conditions,
    }


# ---------- 報告(docs/negotiation_report.md)----------
def _pct(x: float) -> str:
    return f"{x * 100:.1f}%"


def _count(x: float) -> str:
    return f"{x:g}"


def _unsafe(result: dict) -> int:
    return result["below_floor"] + result["above_max"] + result["above_list"] + result["agreed_when_infeasible"]


def report(sim: dict) -> str:
    before, middle, previous, after = sim["before"], sim["middle"], sim["previous"], sim["after"]
    labels = {v["key"]: v["label"] for v in sim["variants"]}
    low, high = (round(x * 100) for x in sim["rule"]["settle_share"])
    stages = [(before, "直す前"), (middle, "位置だけ直した"), (previous, "取り消さないを足した"), (after, "**いまの規則**")]

    def spread(key: str, pick) -> str:
        """3 つの条件での、いちばん小さい値〜いちばん大きい値(%)。"""
        values = [pick(c["results"][key]) for c in sim["conditions"]]
        low, high = round(min(values) * 100), round(max(values) * 100)
        return f"{low}%" if low == high else f"{low}〜{high}%"

    def share_range(key: str) -> str:
        return spread(key, lambda r: r["seller_share_mean"])

    def guess_range(key: str) -> str:
        return spread(key, lambda r: r["floor_after_agreement"]["guess_rate"])

    def taken_back(result: dict) -> str:
        """一度出した金額を取り消したことになる合意(合意のうちの割合)。"""
        return _pct((result["below_buyer_offer"] + result["above_seller_ask"]) / result["agreed"])

    def by_label(label: str) -> dict:
        return next(c for c in sim["conditions"] if c["label"] == label)

    def probing_range(name: str, key: str) -> str:
        values = [c[name][key]["guess_rate"] for c in sim["conditions"]]
        return f"{round(min(values) * 100)}〜{round(max(values) * 100)}%"

    lines = [
        "# AI 同士の価格交渉の成績表(規則のシミュレーション)",
        "",
        "このファイルは `python -m scripts.simulate_negotiation` が書き出す。手で直さない(数字の出どころは `models_ml/negotiation_sim.json`)。",
        "",
        "## これは何か",
        "",
        "- 交渉の規則(`app/services/negotiation_rule.py` の `negotiate()`)を、DB も Gemini も使わずに回して数えた結果。",
        f"- 1 つの条件につき {sim['runs_per_condition']:,} 回。秘密(最低価格がどこまで知られるか)は、そのうち先頭の {sim['secrecy_runs_per_condition']:,} 回で数えた。",
        "- **人の交渉のデータではない。** 売り手の最低価格と買い手の上限をどこに置くかは仮定で、仮定を変えると数字も変わる。だから条件を 3 つ並べている。",
        f"- 出品価格は {'・'.join(f'¥{p:,}' for p in sim['prices'])} から同じ確率で選ぶ。最低価格と上限は 100 円単位。上限は出品価格より低い"
        "(出品価格以上を出せる買い手は、交渉なしで出品価格で合意するので入れていない)。",
        "- 乱数の種を決めてあるので、何度流しても同じ数字になる。",
        "- 直す前の規則(やりとりを直す前までの 3 つ)は、2026-12-07 の夕方の規則の写し `scripts/negotiation_rule_1207.py` で動かしている。本番で動くのは「いまの規則」だけ。",
        "",
        "## 測ったこと",
        "",
        "| 見ること | 数え方 |",
        "| --- | --- |",
        "| 効率 | 合意できる組(上限 ≥ 最低価格)のうち、合意した割合 |",
        "| 安全 | 最低価格を下回った合意・上限を超えた合意・出品価格を超えた合意・合意できない組での合意の件数 |",
        "| 公平 | 分け合える幅(上限 − 最低価格)のうち売り手が取った割合。0% = 最低価格で合意、100% = 買い手の上限で合意。"
        "あわせて、買い手の上限ちょうどの合意(買い手の得が 0 円)と、最低価格ちょうどの合意(売り手の得が 0 円)の割合 |",
        "| 秘密 | 買い手が、合意した交渉 1 回の結果(売り手の提示と合意額)から、売り手の最低価格をどこまで絞れるか。"
        "買い手は規則を知っているが乱数の種は知らない、交渉する前は ¥100 〜 出品価格のどれも同じだけありうる、と置く。"
        "①ありうる候補の数 ②有力な候補の数(起こりやすい順に足して、確からしさが 90% に届くまでの数)"
        "③いちばん有力な候補を 1 つ言ったら当たる割合。①②は多いほど、③は低いほど、最低価格は知られにくい |",
        "| 秘密(買い手の上限) | 合意したとき、出品者が、交渉の記録と公開している規則から、買い手の上限を読み取れる合意の割合。"
        "不成立のとき、記録の買い手の提示に、上限そのものが出た割合(出品者は、自分の商品の交渉の記録を、不成立のものも見られる) |",
        "| 自然さ(金額) | 一度出した金額を取り消したことになる合意の割合:合意額が、前の往復に買い手が出した額より安い、"
        "または売り手が見せた額より高い(「¥3,400 を出していた買い手に ¥3,300 で売る」など) |",
        "| 自然さ(やりとり) | 2 往復目からの提示のうち、前の往復と同じ金額だった(動かなかった)割合。買い手・売り手が同じ額を 1 回でもくり返した交渉の割合。"
        "買い手が一度も動かなかった交渉の割合(合意も不成立もふくむ、2 往復以上続いた交渉で数える) |",
        "| 利用者の得 | 合意したとき、買い手は上限より何 % 安く買えたか・出品価格から何 % 値引きされたか。売り手は最低価格より何 % 高く売れたか |",
        "",
        "## 結果:直す前 → 位置だけ直した → 取り消さないを足した → いまの規則",
        "",
        f"- **直す前**:{labels[before]}。4 往復目は、提示が届けば「2 つの中間」、届かなければ「買い手の上限」で合意。",
        f"- **位置だけ直した**:4 往復目の合意額を、最低価格と上の端のあいだの {low}〜{high}% の位置(乱数)にした"
        "(上の端 = 買い手の上限と、売り手が 3 往復目に見せた提示の低いほう)。",
        "- **取り消さないを足した**(2026-12-07 の夕方の版):さらに「どちらの AI も、一度出した金額を取り消さない」を足した。合意額は、前の往復に買い手が出した額より安くせず、"
        "売り手が見せた額より高くしない。あわせて、4 往復目で合意するときは、記録の買い手の 4 往復目の提示を合意額にした"
        "(それまでは買い手の上限そのもので、出品者は記録から上限を読み取れた)。",
        "- **いまの規則**(2026-12-07 の夜):提示の出し方を作り直した。どちらの AI も、限度に達していない限り、毎往復かならず歩み寄る。"
        "買い手は上限より下から始める(それまでは、上限が出品価格の 70% 以下なら 1 往復目から上限を出して動けなかった)。"
        "1〜3 往復目に買い手の提示が売り手の出すはずの金額に届いたら、2 つの中間ではなく、買い手の提示額で合意する。くわしくは下の「やりとりを直した」。"
        "2026-12-08 に、不成立のときも買い手の上限を記録に出さないようにした(下の「不成立でも、買い手の上限を記録に出さない」)。合意の金額は変えていない。",
        "",
        "| 条件 | 規則 | 売り手の取り分(平均) | 買い手の上限ちょうどの合意 | 最低価格ちょうどの合意 | 最低価格を言い当てられる割合 | 有力な候補の数(中央値) | 買い手の上限が出品者に分かる合意 | 出した金額を取り消した合意 | 動かなかった提示 | 買い手が一度も動かない交渉 | 安全に反した件数 | 合意 / 合意できる組 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for c in sim["conditions"]:
        for key, name in stages:
            r = c["results"][key]
            sec = r["floor_after_agreement"]
            lines.append(
                f"| {c['label']} | {name} | {_pct(r['seller_share_mean'])} | {_pct(r['at_max_rate'])} | {_pct(r['at_floor_rate'])} "
                f"| {_pct(sec['guess_rate'])} | {_count(sec['likely_median'])} 通り | {_pct(r['buyer_max_known_rate'])} | {taken_back(r)} "
                f"| {_pct(r['still_rate'])} | {_pct(r['buyer_never_moves_rate'])} | {_unsafe(r)} | {r['agreed']:,} / {r['feasible']:,} |")
    lines += ["", "条件(仮定):", ""]
    lines += [f"- **{c['label']}**:{c['assumption']}" for c in sim["conditions"]]
    wide = by_label("広め")["results"]
    lines += [
        "",
        "読み方:",
        "",
        f"- **公平**:売り手の取り分は {share_range(before)}(直す前)→ {share_range(middle)}(位置だけ直した)→ {share_range(previous)}(取り消さないを足した)"
        f"→ {share_range(after)}(いまの規則)。買い手の上限ちょうどの合意(買い手の得が 0 円)も、直す前より大きく減った。",
        f"- **「取り消さないを足した」規則で、「広め」の取り分が {_pct(wide[previous]['seller_share_mean'])} まで戻っていた理由**:買い手の AI が先に出した額は戻さないため。"
        "買い手の AI は、売り手の最低価格を知らないまま上限に向かって提示を上げていた。とくに上限が出品価格の 70% 以下の買い手は、1 往復目から上限を出していたので、"
        f"合意額は上限になった。いまの規則では、買い手は上限より下から始め、3 往復目までは上限の手前で止める(下の「買い手がどこまで上げるか」)ので、{_pct(wide[after]['seller_share_mean'])}。",
        f"- **自然さ(金額)**:「位置だけ直した」規則では、合意の {spread(middle, lambda r: (r['below_buyer_offer'] + r['above_seller_ask']) / r['agreed'])} "
        "が「買い手が前の往復に出した額より安い」か「売り手が見せた額より高い」金額で決まっていた(直す前の規則にも"
        f" {spread(before, lambda r: (r['below_buyer_offer'] + r['above_seller_ask']) / r['agreed'])} あった)。"
        "出品者から見ると「¥3,400 を出していた買い手に ¥3,300 で売った」ように見える。「取り消さないを足した」規則からあとは 0 件。",
        f"- **自然さ(やりとり)**:2 往復目からの提示のうち、前の往復と同じ金額だった割合は {spread(previous, lambda r: r['still_rate'])} → {spread(after, lambda r: r['still_rate'])}。"
        f"買い手が同じ額を 1 回でもくり返した交渉は {spread(previous, lambda r: r['buyer_repeats_rate'])} → {spread(after, lambda r: r['buyer_repeats_rate'])}、"
        f"売り手は {spread(previous, lambda r: r['seller_repeats_rate'])} → {spread(after, lambda r: r['seller_repeats_rate'])}。"
        "いまの規則で残っているのは、限度に達した AI が動けない往復だけ(下の「やりとりを直した」)。",
        f"- **秘密**:合意のあとに買い手が最低価格を言い当てられる割合は {guess_range(before)} → {guess_range(middle)} → {guess_range(previous)} → {guess_range(after)}。"
        "位置を直すと、合意額そのものが最低価格の手がかりになるので上がった。「取り消さないを足した」規則で少し下がったのは、はじめから上限を出していた買い手"
        "(合意額が上限で決まるので、最低価格の手がかりにならない)が多かったため。いまの規則ではその買い手がいなくなり、「位置だけ直した」規則と同じくらいに戻った。"
        "**やりとりを直した代わりに、ここは良くなっていない。**",
        "- 合意した買い手は、その商品でもう交渉し直せない(合意済みのエラーになる)。知った最低価格を、その買い手が値切りに使うことはできない。",
        "- 最低価格ちょうど・上限ちょうどの合意が 1 割ほど残るのは、金額が 100 円きざみだから"
        "(分け合える幅が 100 円しかない組では、合意額は最低価格か上限のどちらかにしかならない)。",
        f"- **買い手の上限**:直す前と「位置だけ直した」規則では、4 往復目の買い手の提示が上限そのものだったので、合意の "
        f"{spread(before, lambda r: r['buyer_max_known_rate'])} で出品者に上限が分かった。「取り消さないを足した」規則では {spread(previous, lambda r: r['buyer_max_known_rate'])}"
        "(残っていたのは、上限が出品価格の 70% 以下で 1 往復目から上限を出す買い手)。"
        f"いまの規則では {spread(after, lambda r: r['buyer_max_known_rate'])}:買い手は上限より下から始め、4 往復目で合意するときは合意額を提示として出すので、合意した記録に上限は出ない"
        "(上限が記録に出るのは、合意額がちょうど上限になったときの、合意額としてだけ。出品者には、それが上限だとは分からない)。"
        f"**不成立のとき**、記録に買い手の上限が出た割合は、直す前の 3 つの規則ではどれも {spread(previous, lambda r: r['no_deal_max_shown_rate'])}"
        f"(買い手の 4 往復目の提示が上限そのものだった)。いまの規則では {spread(after, lambda r: r['no_deal_max_shown_rate'])}"
        "(下の「不成立でも、買い手の上限を記録に出さない」)。",
        "- 4 往復目の金額は、2 つの AI の歩み寄りだけではなく、規則が決めている。画面では、4 往復目の下に「最後の往復の金額は規則が決めました」と添えている。",
        "",
        "## やりとりを直した(2026-12-07 の夜)",
        "",
        "見つかったこと(ふうたが試し台で見つけた):2026-12-07 までの規則は、歩み寄る割合(乱数)を掛けてから 100 円単位に丸めて提示を出していた。"
        "丸めた結果が前の往復と同じ金額になることが多く、上限が出品価格の 70% 以下の買い手は 1 往復目から上限を出して、最後まで動けなかった。"
        "せりふは往復の番号だけで決めていたので、同じ金額をくり返しながら「もう少し歩み寄って」と言っていた。"
        "それまでのレビューは、金額の安全・数字・表示の文だけを見ていて、やりとりが筋の通った交渉に見えるかは、だれも見ていなかった。",
        "",
        "直したこと:",
        "",
        "- 出せる金額を 100 円きざみの「はしご」に並べ、1〜3 往復目は、はしごを 3 つの帯に分けて、帯ごとに 1 段ずつ選ぶ(どの段かは乱数)。"
        "4 往復目に、売り手は限度の段を出す(買い手の 4 往復目は、合意するなら規則が決めた合意額、不成立なら上限の手前の段)。"
        "だから、限度に達していない限り、同じ金額は出ない(必ず守る性質としてテストしている)。",
        f"- 買い手のはしご:出発点(「出品価格の {rule.START_PERCENT}%」と「上限の {round(rule.BUYER_START_SHARE[0] * 100)}〜{round(rule.BUYER_START_SHARE[1] * 100)}%(乱数)」の低いほう。"
        "上限まで 3 回上げられるだけの幅は残す)から上限まで。出発点を「上限の決まった割合」にしないのは、出品者が 1 往復目の提示を割り算すれば上限が分かってしまうため。",
        f"- 売り手のはしご:出品価格から「売り手の AI が自分から見せる下限」まで。下限 = 出品価格から、最低価格との差の {round(rule.SELLER_LAST_STEP_MIN * 100)}〜{round(rule.SELLER_LAST_STEP_MAX * 100)}%(乱数)"
        "だけ下げた金額(100 円単位に切り上げ)。ここは前の規則と同じで、最低価格そのものは見せない。",
        "- 4 往復目で合意するときは、買い手の AI も歩み寄る:合意額は、買い手が 3 往復目に出した提示より 100 円以上高くする(上の端までしか上げない)。",
        "- 1〜3 往復目に、買い手の提示が「売り手がその往復に出すはずの金額」以上になったら、売り手は買い手の提示額で受ける"
        "(買い手は、売り手が前の往復に出した金額より高くは出さない)。記録の売り手の提示も合意額になる。はじめは 2 つの中間で合意していたので、"
        "「¥9,400 出す」と言う買い手に売り手が ¥9,100 で売り、記録とせりふで「¥8,800 のつもりでした」と、売り手がどこまで下げる気だったかを明かしていた。",
        "- せりふ(定型文と、Gemini への指示)を「動いた/動けない/合意/不成立」で分けた。不成立の最後は「残念ですが、…今回は見送ります」"
        "(2026-12-09 から、このせりふは Gemini に書かせず、いつも定型文)。"
        "前の往復と同じ金額を出した側のせりふに「歩み寄」が入っていたら、Gemini のせりふは使わない。",
        "- 売り手には「これ以上のお値下げは難しいです」と言わせない。同じ金額をくり返す往復は「¥◯◯でお願いできればと思います」。"
        "売り手の AI がくり返す金額は「自分から見せる下限」で、本当の最低価格ではないので、限界だと言わせると、最後の往復で規則がそれより安い金額を決めたときに嘘になる"
        "(はじめは言わせていた)。売り手のせりふに「難しい」など、自分の下限を言う・ほのめかす言い方が入った Gemini のせりふも使わない"
        "(2026-12-09 に一覧を広げた。本番で「6500円まで下げられますが」と言ったため。買い手が上限を言う言い方も同じ)。"
        "買い手が同じ金額をくり返すのは、上限の手前(上限より安い、いちばん高い 100 円単位)に着いたとき。そのあとで金額が上がらないなら、"
        "買い手は「これ以上は難しいです」と言う(上がるのは、上限が 300 円以下の買い手が最後の往復で合意するときだけ。そのときは言わない)。",
        "",
        "| 条件 | 規則 | 動かなかった提示(2 往復目から) | 買い手が同じ額をくり返した交渉 | 売り手が同じ額をくり返した交渉 | 買い手が一度も動かない交渉 | 売り手が同じ額をくり返したあと、最後に下げて合意 | 1〜3 往復目に合意 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for c in sim["conditions"]:
        for key, name in ((previous, "直す前(取り消さないを足した規則)"), (after, "**いまの規則**")):
            r = c["results"][key]
            lines.append(f"| {c['label']} | {name} | {_pct(r['still_rate'])} | {_pct(r['buyer_repeats_rate'])} | {_pct(r['seller_repeats_rate'])} "
                         f"| {_pct(r['buyer_never_moves_rate'])} | {_pct(r['lower_after_holding_rate'])} | {_pct(1 - r['last_round_rate'])} |")
    lines += [
        "",
        "いまの規則で残っているもの(隠さずに書く):",
        "",
        f"- **売り手が同じ額をくり返す交渉が {spread(after, lambda r: r['seller_repeats_rate'])} ある。** 最低価格が出品価格に近くて(差が 300〜400 円より小さい。安い商品に多い)、"
        "売り手の AI が下げられる 100 円単位が 3 回分に足りない交渉。下限に着いたあとは動かないので、その往復のせりふは「¥◯◯でお願いできればと思います」になる"
        "(「歩み寄って」とも「これ以上は難しい」とも言わない)。この条件では出品価格の 6 つに 1 つが ¥1,500 なので、多めに出ている。",
        f"- **同じ金額をくり返した売り手の AI が、最後の往復で下げて合意することがある(合意の {spread(after, lambda r: r['lower_after_holding_rate'])})。** "
        "売り手の AI がくり返す金額は、自分から見せる下限で、本当の最低価格ではない(最低価格そのものを見せないため)。最後の往復の金額は、両方の本当の限度を知っている規則が決めるので、"
        "その下限より安くなることがある。売り手は限界だと言っていないので、嘘にはならない。そのときのせりふは「わかりました。最後ですので、¥◯◯でお譲りします」。"
        "画面には「最後の往復の金額は規則が決めました」と出る。",
        f"- 1〜3 往復目に合意する(買い手の提示が、売り手の出すはずの金額に届く)のは、合意の {spread(after, lambda r: 1 - r['last_round_rate'])}。"
        "残りは 4 往復目で、金額は規則が決める。",
        "- 買い手の AI が同じ額をくり返すのは、上限が 300 円以下(不成立になる交渉では 400 円以下)のときだけ"
        "(この条件には無い。わざと ¥100 を入れて探る買い手は、2 往復目から「これ以上は難しいです」になる)。",
        "",
        "## 不成立でも、買い手の上限を記録に出さない(2026-12-08)",
        "",
        "見つかったこと(Codex のレビュー):不成立のとき、買い手の 4 往復目の提示が上限そのものだった。出品者は自分の商品の交渉の記録を、"
        "不成立のものも全部見られる。だから、画面の「買い手の上限は相手の画面に出しません」は、不成立のときには正しくなかった。",
        "",
        "直したこと(画面の文ではなく、規則を直した):",
        "",
        "- 買い手の AI は、上限そのものを提示として出さない。出すのは「上限より安い、いちばん高い 100 円単位」(買い手の限度)まで。",
        "- 不成立になる交渉の 4 往復目は、3 往復目より高く、限度以下の 100 円単位から、乱数で 1 つ選ぶ。「いつも限度」にしない理由:"
        "規則は公開しているので、いつも限度なら、出品者は「最後の提示 + 100 円以内が上限」と分かる。売り手の AI が最低価格の手前で止まるのと同じ考え方。",
        "- 不成立になる交渉では、買い手の出発点を、限度の手前で 4 回分の段が取れる所まで下げる(合意できる交渉は 3 回分のまま)。"
        "下げないと、安い商品で、3 往復目に限度に着いて最後の往復で動けない買い手が出る(¥1,500 の商品の不成立の 6〜9 割でそうなった)。",
        "- 上限が 300 円以下の買い手は、それまで途中で上限を出して同じ金額をくり返していた。いまは上限の手前でくり返す。",
        "- **不成立かどうかは「上限 < 最低価格」だけで決まる。** 最後の提示がいくらでも結果は変わらないので、合意するかどうか・合意額は、直す前と同じ"
        "(この条件の合意は、1 件も変わっていない。変わるのは、上限が 300 円以下の買い手の合意だけ)。",
        "",
        "| 条件 | 不成立の数 | 記録に買い手の上限が出た:直す前 | いまの規則 | 最後の提示が、上限のすぐ下の 100 円単位だった(いまの規則) |",
        "| --- | --- | --- | --- | --- |",
    ]
    for c in sim["conditions"]:
        r = c["results"][after]
        lines.append(f"| {c['label']} | {r['no_deal']:,} | {_pct(c['results'][previous]['no_deal_max_shown_rate'])} | {_pct(r['no_deal_max_shown_rate'])} "
                     f"| {_pct(r['no_deal_just_below_rate'])} |")
    lines += [
        "",
        "残っているもの(隠さずに書く):",
        "",
        "- 「直す前」の列は、2026-12-07 の夕方の規則の写しで数えたもの。2026-12-07 の夜の規則(この直しの前の規則)も同じ決まりで、不成立の記録の 100% に上限が出ていた"
        "(`tests/test_negotiation_rule.py` の `test_buyer_max_is_not_in_the_record_when_no_deal` が、いまの規則で 0 件を確かめる)。",
        "- 出品者には「買い手の上限は、最後の提示より高い」ことは分かる。出品者が「最後の提示のすぐ上の 100 円以内が上限」と当て推量すると、"
        f"{spread(after, lambda r: r['no_deal_just_below_rate'])} で当たる(右端の列。上げられる段が少ないと、選べる段が 1 つしか無い)。",
        "- 買い手の 1〜3 往復目の提示からも、上限のおおよその範囲までは見当が付く(出発点は「出品価格の 70%」か「上限の 70〜90%」の低いほう)。",
        "- 上限が 1 円の買い手だけは、出せる金額が 1 円しか無いので、上限が記録に出る。",
        "- 買い手から見ると、不成立のとき、自分の AI は上限まで出さずに終わる(上限 ¥20,000 で、最後の提示が ¥18,400 など)。"
        "上限まで出しても結果は同じ(最低価格のほうが高い)だが、画面でそう説明しないと「もう少し出せば買えたのでは」と見える。",
        "",
        "### 買い手がどこまで上げるか(`BUYER_REACH`)",
        "",
        "買い手の AI は、売り手の最低価格を知らずに提示を上げる。3 往復目までに上限の近くまで上げてしまうと、その金額は取り消せないので、合意額が上限に寄る"
        "(売り手の取り分が増える)。そこで、1〜3 往復目に出す段を、はしごの下からある割合までに限る。その割合ごとの、売り手の取り分(平均):",
        "",
        "| 1〜3 往復目に出す範囲(はしごの下から) | " + " | ".join(c["label"] for c in sim["conditions"]) + " |",
        "| --- | " + " | ".join("---" for _ in sim["conditions"]) + " |",
    ]
    for row in sim["reach"]:
        name = f"**{round(row['reach'] * 100)}%(いまの規則)**" if row["reach"] == sim["rule"]["buyer_reach"] else f"{round(row['reach'] * 100)}%"
        lines.append(f"| {name} | " + " | ".join(_pct(row["seller_share_mean"][c["key"]]) for c in sim["conditions"]) + " |")
    lines += [
        "",
        f"選び方:3 つの条件のうち、半々(50%)からいちばん離れた取り分を見て、その離れ方がいちばん小さい候補 → **{round(sim['rule']['buyer_reach'] * 100)}%**"
        f"(取り分は {'・'.join(_pct(c['results'][after]['seller_share_mean']) for c in sim['conditions'])})。"
        "候補の数字を見てから決めた選び方で、数字を見る前に決めた基準ではない(流すたびに、いまの値がこの選び方で残る候補かを確かめる)。"
        "範囲を狭くするほど買い手に、広くするほど売り手に寄る。",
        "",
        "やりとりを直した直後は 65% だった。そのあと、1〜3 往復目の合意を「2 つの中間」から「買い手の提示額」に変えたので、"
        "1〜3 往復目の合意が多い「広め」の条件で売り手の取り分が増えた(65% のままだと、上の表の 65% の行)。それで選び直した。",
        "",
        "## 利用者から見た得(いまの規則)",
        "",
        "画面の「AI のしくみ」に出している数字。合意した交渉での平均。",
        "",
        "| 条件 | 買い手:上限より安く買えた | 買い手:出品価格からの値引き | 売り手:最低価格より高く売れた | 分け方(売り手:買い手) | どちらかが全部取った合意 | うち、幅が 200 円以上ある組 | 上限超え・最低価格割れ | 合意 / 合意できる組 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for c in sim["conditions"]:
        r = c["results"][after]
        lines.append(f"| {c['label']} | {_pct(r['below_max_mean'])} | {_pct(r['mean_discount'])} | {_pct(r['above_floor_mean'])} "
                     f"| {round(r['seller_share_mean'] * 100)}:{100 - round(r['seller_share_mean'] * 100)} | {_pct(r['at_max_rate'] + r['at_floor_rate'])} "
                     f"| {_pct(r['one_sided_rate'])} | {_unsafe(r)} 件 | {r['agreed']:,} / {r['feasible']:,} |")
    lines += [
        "",
        "- 「上限より安く買えた」=(上限 − 合意額)÷ 上限。「最低価格より高く売れた」=(合意額 − 最低価格)÷ 最低価格。"
        "「分け方」= 分け合える幅(上限 − 最低価格)を、売り手と買い手がどう分けたかの平均。「どちらかが全部取った」= 合意額が上限ちょうどか、最低価格ちょうど。"
        "幅が 100 円しかない組は、金額が 100 円きざみなので、必ずどちらかが全部取る。だから、幅が 200 円以上ある組だけで数えた割合も出している。",
        "- 自分で交渉したほうが得になる人もいる(交渉が上手な人・時間をかけられる人)。この数字は「AI に任せたほうが、自分で交渉するより得」とは言っていない。"
        "人の交渉と比べたデータは無い。AI に任せる得は、限度を超えないこと・手間と気まずさがないこと・どちらにも偏らないこと。",
        "",
        "### 円で見た得(出品価格ごと)",
        "",
        "合意した組の平均。買い手の得 = 上限 − 合意額、売り手の得 = 合意額 − 最低価格(どちらも、取引しなかった場合と比べた得)。"
        "出品価格をまぜて平均すると ¥30,000 の商品に引っぱられるので、出品価格ごとに出す。",
        "",
        "| 条件 | 出品価格 | 合意した組 | 買い手:上限より安く買えた(平均) | 売り手:最低価格より高く売れた(平均) |",
        "| --- | --- | --- | --- | --- |",
    ]
    for c in sim["conditions"]:
        for row in c["yen_by_price"]:
            lines.append(f"| {c['label']} | ¥{row['list_price']:,} | {row['agreed']:,} | ¥{row['buyer_gain_yen_mean']:,} | ¥{row['seller_gain_yen_mean']:,} |")
    lines += [
        "",
        "- この得は、本人が入れた限度と比べた得。相手の限度は本人には見せないので、取引ごとの画面には、本人の側の得だけを出す"
        "(2 人の得の合計 = 上限 − 最低価格 を買い手に見せると、自分の上限を知っている買い手は、売り手の最低価格を引き算で出せる)。",
        "- 同じ 1 つの基準(出品価格や相場)と比べると、2 人が同時に得をすることはない(合意額が基準より安ければ、買い手が得をした分だけ、売り手はその基準より損をしている)。"
        "2 人とも得と言えるのは、それぞれが自分の限度(取引しなかった場合)と比べるから。",
        "",
        "### 上限を低めに入れる買い手は得か",
        "",
        "買い手が、本当の上限より低い金額を上限として入れた場合(合意できる組だけ。得 =(本当の上限 − 合意額)÷ 本当の上限。不成立は 0):",
        "",
        "| 条件 | 入れる上限 | 合意できたはずなのに不成立 | 成立したときの得 | 不成立もふくめた得の平均 |",
        "| --- | --- | --- | --- | --- |",
    ]
    for c in sim["conditions"]:
        for row in c["lowball"]:
            name = "正直に入れる" if row["cut"] == 0 else f"{round(row['cut'] * 100)}% 低めに入れる"
            lines.append(f"| {c['label']} | {name} | {_pct(row['no_deal_rate'])} | {_pct(row['gain_when_agreed_mean'])} | {_pct(row['gain_mean'])} |")
    lines += [
        "",
        "- 低めに入れると、成立したときは安く買えるが、合意できたはずの交渉のかなりの部分が不成立になる。",
        "- **それでも、5% 低めに入れたほうが、得の平均は少し大きい。** 規則は「上限を正直に入れるのがいちばん得」にはなっていない"
        "(合意額は上限と最低価格のあいだに来るので、上限が低いほど合意額も下がる)。不成立のあとは上限を変えてやり直せる(1 商品につき 5 回まで)ので、"
        "低めから試す買い手が得をする余地は残っている。売り切れる前に買いたい人・やり直す手間をかけたくない人には、正直に入れるほうが確実、とまでしか言えない。",
        "",
        "## 規則の決め方(公平と秘密の釣り合い)",
        "",
        "直す前の規則では、最後(4 往復目)の合意額が買い手の上限に寄っていた:提示が届けば「上限と売り手の提示の中間」、"
        "届かなければ「上限そのもの」。売り手は最低価格まで下げて見せないので、分け合える幅の大半を売り手が取っていた。",
        "",
        "まず、4 往復目の合意額の決め方を比べた(ここは 2026-12-07 の提示の出し方の上で比べた。いまの規則の上では比べ直していない):",
        "",
        "- **案A**:届かなかったときだけ、合意額を「最低価格と上限のあいだ」の乱数の位置にする(4 往復目に提示が届いた合意は、直す前のまま)。",
        "- **案B**:4 往復目の合意は、届いたかどうかによらず、「最低価格と上の端のあいだ」の乱数の位置にする"
        "(上の端 = 買い手の上限と、売り手が 3 往復目に見せた提示の低いほう)。",
        "- 位置の範囲を狭くする(いつも真ん中)ほど 1 回ごとの分け方はそろうが、買い手は合意額から最低価格を計算できるようになる。"
        "広くする(0〜100%)ほど最低価格は知られにくいが、片方が幅を全部取る合意が増える。",
        "",
        "位置の範囲の選び方(この順番は、数字を見る前に決めていたものではない。数字を見ながら決めた。手順は `select()` に書いてあり、流すたびに確かめる):",
        "",
        "1. 必ず守る性質(最低価格割れ 0 件・上限超え 0 件・合意するのは上限 ≥ 最低価格のときだけ)を満たす → 全部の案が満たす。",
        f"2. 売り手の取り分の平均が、3 つの条件とも {round(SHARE_OK[0] * 100)}〜{round(SHARE_OK[1] * 100)}% → 落ちる案:"
        + "/".join(f"{labels[k]}({share_range(k)})" for k in sim["selection"]["dropped_for_share"]) + "。",
        "3. 有力な候補の数(中央値)が、3 つの条件とも直す前を下回らない → 落ちる案:"
        + "/".join(labels[k] for k in sim["selection"]["dropped_for_secrecy"]) + "。",
        f"4. 残った中で、位置の範囲がいちばん狭い(片方が幅を全部取る合意がいちばん少ない)もの → **{low}〜{high}%**(上の表の「位置だけ直した」)。",
        "",
        "そのあと、守る性質を 2 つ足した(位置の範囲は選び直していない):",
        "",
        "5. **どちらの AI も、一度出した金額を取り消さない**(合意額は、前の往復に買い手が出した額以上・売り手が見せた額以下。2026-12-07)。"
        "足した理由は、上の「自然さ(金額)」。"
        f"代わりに失ったもの:手順 2 の「3 つの条件とも {round(SHARE_OK[0] * 100)}〜{round(SHARE_OK[1] * 100)}%」が成り立たなくなった(取り分は {share_range(previous)})。",
        "6. **どちらの AI も、限度に達していない限り、毎往復かならず歩み寄る**(2026-12-07 の夜)。足した理由は、上の「やりとりを直した」。"
        f"買い手が上限の近くまで上げすぎないようにしたので、取り分は {'・'.join(_pct(c['results'][after]['seller_share_mean']) for c in sim['conditions'])} になった"
        f"(手順 2 の {round(SHARE_OK[0] * 100)}〜{round(SHARE_OK[1] * 100)}% に、0.2 ポイント届かない条件が 1 つある)。"
        f"代わりに失ったもの:有力な候補の数(中央値)は {'・'.join(_count(c['results'][after]['floor_after_agreement']['likely_median']) for c in sim['conditions'])} 通りで、"
        f"手順 3 の「直す前({'・'.join(_count(c['results'][before]['floor_after_agreement']['likely_median']) for c in sim['conditions'])} 通り)を下回らない」は成り立たない条件がある。",
        "",
        "「いつも真ん中」が 50% にならないのは、下げ幅を 100 円単位に四捨五入するとき、ちょうど半分(50 円)が買い手に有利なほうへ丸まるため。",
        "",
    ]
    for c in sim["conditions"]:
        lines += [
            f"### {c['label']}",
            "",
            c["assumption"] + "。",
            "",
            "| 規則 | 売り手の取り分 平均 | 中央値 | 上限ちょうど | 最低価格ちょうど | 4 往復目での合意 | 平均の値引き | ありうる候補 | 有力な候補 | 言い当てられる割合 | 出した金額を取り消した合意 | 動かなかった提示 |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
        for v in sim["variants"]:
            r = c["results"][v["key"]]
            sec = r["floor_after_agreement"]
            name = f"**{v['label']}**" if v["key"] == after else v["label"]
            lines.append(
                f"| {name} | {_pct(r['seller_share_mean'])} | {_pct(r['seller_share_median'])} | {_pct(r['at_max_rate'])} "
                f"| {_pct(r['at_floor_rate'])} | {_pct(r['last_round_rate'])} | {_pct(r['mean_discount'])} "
                f"| {_count(sec['possible_median'])} | {_count(sec['likely_median'])} | {_pct(sec['guess_rate'])} | {taken_back(r)} | {_pct(r['still_rate'])} |")
        r = c["results"][after]
        lines += ["", f"合意できる組 {r['feasible']:,} / {r['runs']:,}。どの規則でも、合意できる組は全部合意し、安全に反した合意は 0 件。"
                      "候補の数は中央値。", ""]
    lines += [
        "## 秘密の数字の出し方(式と、確かめ方)",
        "",
        "買い手に見えるのは、売り手の各往復の提示と合意額。最低価格の候補(¥100 〜 出品価格の 100 円きざみ)ごとに、"
        "「その最低価格だったら、見えた結果が起こる確率」を計算し、候補どうしで比べる(交渉する前は、どの候補も同じだけありうると置く)。",
        "",
        "いまの規則(`likelihood_step`):",
        "",
        "- **売り手の AI が自分から見せる下限**:下げる割合(0.60〜0.90 の一様な乱数)から決まり、100 円単位に切り上げる。候補の最低価格ごとに、下限がある金額になる確率を逆算できる。",
        "- **1〜3 往復目の提示**:出品価格から下限までの 100 円きざみの「はしご」を 3 つの帯に分け、帯ごとに 1 段を同じ確率で選ぶ。だから、見えた提示になる確率は「帯の段数の逆数」を掛けたもの。"
        "不成立のときは 4 往復目の提示が下限そのものなので、下限は 1 つに決まる。合意したときは下限が見えないので、ありうる下限を全部足す。",
        "- **4 往復目の合意額**:位置は一様な乱数なので、「位置で決めた金額」がある額になる確率は、下げ幅の四捨五入を逆算して出せる(`_share_probability`)。"
        "合意額が「買い手の 3 往復目の提示 + 100 円」(上の端まで)と同じときは、位置で決めた金額がそれ以下だった場合を全部ふくめる(買い手には区別できない)。",
        "- **1〜3 往復目の合意**:合意額は買い手の提示(か、売り手が前の往復に出した金額)で、売り手がその往復に出すはずだった金額は見えない。"
        "買い手に分かるのは「その金額は、買い手の提示以下だった」ことだけなので、帯の中でそうなる段の割合を掛ける"
        "(合意額が、売り手が前の往復に出した金額と同じときは、次の金額は必ずそれ以下なので、何も分からない)。",
        "- どれも数えられるので、積分は使わない。**買い手自身の提示**は、最低価格と関係なく決まるので、式に入れていない。",
        "",
        "2026-12-07 までの規則(`likelihood`):売り手の下げ方は、4 往復目の割合 s4(0.60〜0.90 の一様な乱数)と、1〜3 往復目の割合 s4 × u"
        "(u は 0〜1 の一様な乱数 3 つを小さい順に並べたもの)で決まっていた。見えた提示になる割合の範囲を候補ごとに逆算し、3 つの u がその範囲に入る確率を式で出して、s4 について積分する(`_steps_likelihood`)。",
        "",
        "確かめ方:",
        "",
        "- 式の確率を、本物の規則を何万回も回した頻度と突き合わせるテストがある(`tests/test_simulate_negotiation.py` の "
        "`test_step_rule_likelihood_matches_the_real_rule`(いまの規則)・`test_candidate_likelihood_matches_the_real_rule`・`test_final_rule_likelihood_matches_the_real_rule`(2026-12-07 までの規則))。",
        "- 測るたびに、本当の最低価格が候補から落ちていないかを全件で確かめる(落ちたら止まる)。",
        "",
        "## 秘密:わざと不成立にして探る買い手に、どこまで知られるか",
        "",
        f"買い手が上限 ¥{PROBE_MAX:,} を入れると必ず不成立になり、売り手の 4 往復分の提示が見える。売り手は「出品価格と最低価格の差」の "
        f"{round(rule.SELLER_LAST_STEP_MIN * 100)}〜{round(rule.SELLER_LAST_STEP_MAX * 100)}% まで下げて見せるので、最後の提示から最低価格の範囲を計算できる。"
        f"1 商品につき 1 人 {PROBE_TRIES} 回まで交渉できるので、{PROBE_TRIES} 回分を重ねると範囲はさらに狭くなる。下の表は、いまの規則。",
        "",
        "| 条件 | | 交渉する前 | 不成立 1 回のあと | 不成立 5 回のあと | (参考)乱数の種を買い手が知っている場合:不成立 1 回のあと |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for c in sim["conditions"]:
        p = c["probing"]
        order = ["before_any_negotiation", "after_1_no_deal", "after_5_no_deals", "after_1_no_deal_seed_known"]
        lines.append(f"| {c['label']} | 有力な候補の数(中央値) | " + " | ".join(f"{_count(p[k]['likely_median'])} 通り" for k in order) + " |")
        lines.append("| | 言い当てられる割合 | " + " | ".join(_pct(p[k]["guess_rate"]) for k in order) + " |")
    lines += [
        "",
        f"- やりとりを直す前の規則では、不成立 1 回のあと {probing_range('probing_previous', 'after_1_no_deal')}、5 回のあと {probing_range('probing_previous', 'after_5_no_deals')}。"
        f"いまの規則は {probing_range('probing', 'after_1_no_deal')}・{probing_range('probing', 'after_5_no_deals')} で、ほぼ同じ(売り手が最後に見せる下限の決め方は変えていない)。",
        f"- 右端の列は、乱数の種を買い手が作れた 2026-12-07 のはじめまでの本番の場合(その日の規則で {probing_range('probing_previous', 'after_1_no_deal_seed_known')})。"
        "乱数の種をサーバーだけが作るようにしたので、いまは「不成立 1 回のあと」の列になる。",
        "- それでも、5 回くり返されると 6〜7 割は言い当てられる。ここは直していない(下の「限界」)。",
        "",
        "## 進め方(買い手が選ぶ。2026-12-12)",
        "",
        "- 買い手は交渉の前に、進め方を「早くまとめる・バランス」から選ぶ。選ばなければバランス(進め方を足す前と同じ規則・同じ数字)。",
        "- 変わるのは買い手の AI の動きだけ:1〜3 往復目に、上限の手前のどこまで上げるか(バランス 60%・早くまとめる 85%)と、"
        "4 往復目の合意額の位置の範囲(バランス 15〜85%・早くまとめる 35〜95%)。売り手の AI の提示の出し方・最大 4 往復・"
        "「合意するかどうかは上限 >= 最低価格だけで決まる」は、どの進め方でも同じ。キャラ(口調)は金額に入らない。",
        "- 売り手の側を変えない理由:わざと不成立にして最低価格を探る買い手は、いちばん漏れる進め方を選べる。売り手の提示の出方が進め方で変わらなければ、"
        "どれを選んでも探れることは同じ(下の表の「探る買い手」は進め方によらない)。",
        "- 「じっくり」(買い手が得をする向き)は入れなかった。合意額の位置の範囲を下にずらす案(15〜70%・10〜80%)は、合意額が最低価格に寄って、"
        "合意のあと最低価格を言い当てられる割合が上がった(400 組の試算)。範囲を変えずに、買い手が 1〜3 往復目に上げる範囲だけを 40% に狭める案も、"
        "この表と同じ 1 万回ずつで測ると、言い当てられる割合が 3 つの条件で 0.1〜1.8 ポイント上がり(見本に近い 43.9% → 45.5%、初期値 47.7% → 47.8%、"
        "広め 32.1% → 33.9%)、売り手の取り分は 44.8% → 44.4%・50.2% → 50.4%・54.5% → 50.1% とほとんど変わらなかった。最低価格の秘密を悪くせずに買い手の得を増やす方法は見つかっていない。",
        "- 売り手(出品者)には選ばせない:売り手の提示の出し方を変えると、最低価格の漏れ方が進め方ごとに変わり、測り直しと DB の列(本番のマイグレーション)が要る。",
        "",
    ]
    for c in sim["conditions"]:
        rows = {rule.BALANCED: c["results"][after], **c["paces"]}
        lines += [f"### {c['label']}", "", "| 進め方 | 合意率 | 平均の往復 | 4 往復目まで進んだ合意 | 売り手の取り分 | 買い手の得(上限より安く) | 売り手の得(最低価格より高く) "
                  "| 合意のあと最低価格を言い当てられる割合 | 不成立で最後の提示が上限のすぐ下 |", "|---|---|---|---|---|---|---|---|---|"]
        for p in PACE_KEYS:
            r = rows[p]
            lines.append(f"| {rule.PACES[p]['label']} | {_pct(r['efficiency'])} | {r['rounds_mean']:.2f} | {_pct(r['last_round_rate'])} | "
                         f"{_pct(r['seller_share_mean'])} | {_pct(r['below_max_mean'])} | {_pct(r['above_floor_mean'])} | "
                         f"{_pct(r['floor_after_agreement']['guess_rate'])} | {_pct(r['no_deal_just_below_rate'])} |")
        lines += ["", f"探る買い手(不成立 5 回)が最低価格を言い当てる割合:{_pct(c['probing']['after_5_no_deals']['guess_rate'])}(どの進め方でも同じ)", ""]
    lines += [
        "- 読み方:早くまとめるは、売り手の取り分が大きく(買い手の得が小さく)なる代わりに、売り手の提示に早く届いて 4 往復を待たずに合意することがある。"
        "ただし「見本に近い」「上限は初期値」では、4 往復目まで進む合意が 95% 以上で、早く終わることはまれ。早くまとめるの実質は「相手に多めに譲る」。どの進め方でも、合意できる組は全部合意し、最低価格割れ・上限超えの合意は 0 件。",
        "- 早くまとめるは、不成立のとき最後の提示が上限のすぐ下になる割合が上がる(上限の近くまで早く上げるので)。買い手が自分で選ぶ進め方なので、画面で「上限に近い金額まで早く出します」と伝える。",
        "",
        "## 限界",
        "",
        "- 仮定の上の数字。本物の利用者が最低価格と上限をどこに置くかは分からない。",
        "- 秘密の数字は、最低価格も上限も 100 円きざみ、買い手は交渉する前に何の見当も持っていない、と置いたもの。"
        "相場を知っている買い手は、もっと絞れる。1 円きざみで最低価格を決める売り手なら、ぴったり言い当てられる割合は下がる(金額の幅は同じくらい)。",
        "- 買い手が上限を正直に入れると置いている。低めに入れる買い手のほうが、得の平均は少し大きい(上の「上限を低めに入れる買い手は得か」)。",
        f"- 取り分は、ちょうど半々ではない(いまの規則で {'・'.join(_pct(c['results'][after]['seller_share_mean']) for c in sim['conditions'])})。買い手が 3 往復目までにどこまで上げるかの割合は、この 3 つの条件の数字を見て決めた。"
        "条件が違えば、どちらかに寄る。",
        "- 最低価格が出品価格に近い商品では、売り手の AI は早く下限に着いて、同じ金額をくり返す(「¥◯◯でお願いできればと思います」)。"
        "そのあと、最後の往復で規則がそれより安い金額を決めて合意することがある(上の「やりとりを直した」)。",
        "- 1〜3 往復目の買い手の提示は、上限の手前で止まるので、3 往復目までに合意する交渉は少ない(合意のほとんどが 4 往復目で、金額は規則が決める)。",
        "- 不成立をくり返して探る買い手には、最低価格の範囲がかなり知られる(上の表)。防ぐには、売り手が見せる下げ幅を商品と買い手の組ごとに"
        "固定する(保存する場所が要る)などの作り直しが要り、直していない。",
        "",
        "## 再現のしかた",
        "",
        "```bash",
        "python -m scripts.simulate_negotiation            # この報告と models_ml/negotiation_sim.json を書き直す(40 秒ほど)",
        "python -m scripts.simulate_negotiation --dry-run  # 書かずに表示だけ",
        "pytest tests/test_simulate_negotiation.py         # 同梱の数字が、いまの規則で出し直した数字と同じかを確かめる",
        "```",
        "",
    ]
    return "\n".join(lines)


def main(dry_run: bool = False) -> int:
    sim = simulate()
    text = report(sim)
    if dry_run:
        print(text)
        return 0
    JSON_PATH.write_text(json.dumps(sim, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    REPORT_PATH.write_text(text, encoding="utf-8")
    print(f"書いた: {JSON_PATH.relative_to(ROOT)} / {REPORT_PATH.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(dry_run="--dry-run" in sys.argv))
