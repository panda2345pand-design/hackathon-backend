"""AI 同士の価格交渉の規則を、何万回も回して測る(DB も Gemini も使わない。app/services/negotiation_rule.py だけを呼ぶ)。

使い方:  python -m scripts.simulate_negotiation            # 測って、models_ml/negotiation_sim.json と docs/negotiation_report.md を書く
         python -m scripts.simulate_negotiation --dry-run  # 書かずに、数字だけ表示する

測るもの(4 つ):
- 効率:合意できる組(買い手の上限 >= 売り手の最低価格)のうち、合意した割合
- 安全:最低価格を下回った合意・上限を超えた合意・出品価格を超えた合意・合意できない組での合意の件数(どれも 0 のはず)
- 公平:分け合える幅(上限 − 最低価格)のうち、売り手が取った割合。買い手の上限ちょうどの合意(買い手の得が 0 円)の割合
- 秘密:買い手が、返ってきた結果から売り手の最低価格を何通りまで絞れるか(100 円きざみ)。「ありうる候補」の数と、
  起こりやすさまで計算した「有力な候補」の数・いちばん有力な候補が当たる割合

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
     "assumption": "最低価格は出品価格の 80〜92%(見本の 300 商品と同じ置き方)、買い手の上限は 75〜99% のどこか"},
    {"key": "default_max", "label": "上限は画面の初期値", "floor_percent": [80, 92], "max_percent": [90, 90],
     "assumption": "最低価格は出品価格の 80〜92%、買い手の上限はどの人も画面の初期値(出品価格の 90%)のまま"},
    {"key": "wide", "label": "広め", "floor_percent": [60, 100], "max_percent": [50, 100],
     "assumption": "最低価格は出品価格の 60〜100%、買い手の上限は 50〜100% のどこか"},
]

# 比べる規則。share = 最後の合意額の位置の範囲。rule は:
#   old  = 2026-12-07 までの規則(negotiate_before)
#   new  = 最後の往復を「最低価格と上の端のあいだの位置」にした規則(rule.negotiate に hold_offer=False を渡す)
#   hold = new に「どちらの AI も、一度出した金額を取り消さない」を足した、いまの規則(rule.negotiate)
VARIANTS = [
    {"key": "before", "rule": "old", "share": [1.0, 1.0], "label": "直す前(2026-12-07 までの規則)"},
    {"key": "a_30_70", "rule": "old", "share": [0.3, 0.7], "label": "案A 届かなかったときだけ、30〜70% の位置"},
    {"key": "b_50", "rule": "new", "share": [0.5, 0.5], "label": "案B 4 往復目はいつも真ん中"},
    {"key": "b_30_70", "rule": "new", "share": [0.3, 0.7], "label": "案B 4 往復目は 30〜70% の位置"},
    {"key": "b_20_80", "rule": "new", "share": [0.2, 0.8], "label": "案B 4 往復目は 20〜80% の位置"},
    {"key": "b_15_85", "rule": "new", "share": [0.15, 0.85], "label": "案B 4 往復目は 15〜85% の位置"},
    {"key": "b_10_90", "rule": "new", "share": [0.1, 0.9], "label": "案B 4 往復目は 10〜90% の位置"},
    {"key": "b_0_100", "rule": "new", "share": [0.0, 1.0], "label": "案B 4 往復目は 0〜100% の位置"},
    {"key": "final", "rule": "hold", "share": [0.15, 0.85], "label": "いまの規則(15〜85% の位置 + 一度出した金額を取り消さない)"},
]
CHOSEN = "b_15_85"  # 位置の範囲を選ぶ手順(select)で残る案。rule.SETTLE_SHARE と同じであること(simulate で確かめる)
AFTER = "final"     # いまの規則。CHOSEN に「一度出した金額を取り消さない」を足したもの


# ---------- 直す前の規則 ----------
def negotiate_before(price: int, floor: int, max_price: int, seed, settle_share=(1.0, 1.0)) -> dict:
    """2026-12-07 までの規則の写し(直す前の数字を出すためだけに残してある。本番では使わない)。
    いまの規則との違いは最後の往復だけ:提示が届けば「2 つの中間」、届かなければ「買い手の上限」で合意していた。
    settle_share を変えると「届かなかったときだけ、最低価格と上限のあいだの位置で合意」(案A)になる。
    歩み寄る幅は rule._steps をそのまま使うので、同じ seed なら、いまの規則と 3 往復目までまったく同じ提示になる。"""
    if max_price >= price:
        return {"outcome": rule.AGREED, "agreed_price": price, "rounds": [{"round": 1, "buyer_offer": price, "seller_ask": price}]}
    start = min(max_price, price * rule.START_PERCENT // 100)
    rng = random.Random(seed)
    buyer_steps, seller_steps = rule._steps(rng)
    rounds = []
    for r in range(1, rule.ROUNDS + 1):
        if r == rule.ROUNDS:
            buyer_offer = max_price
        else:
            raw = start + (max_price - start) * buyer_steps[r - 1]
            buyer_offer = rule._clamp(math.floor(raw / UNIT) * UNIT, start, max_price)
        raw = price - (price - floor) * seller_steps[r - 1]
        seller_ask = rule._clamp(math.ceil(raw / UNIT) * UNIT, floor, price)
        rounds.append({"round": r, "buyer_offer": buyer_offer, "seller_ask": seller_ask})
        if buyer_offer >= seller_ask:
            middle = max(seller_ask, math.floor((buyer_offer + seller_ask) / 2 / UNIT) * UNIT)
            return {"outcome": rule.AGREED, "agreed_price": rule._clamp(middle, floor, min(max_price, price)), "rounds": rounds}
    if max_price >= floor:
        agreed = rule.settle_price(floor, max_price, rng.uniform(*settle_share))
        rounds[-1]["seller_ask"] = agreed
        return {"outcome": rule.AGREED, "agreed_price": agreed, "rounds": rounds}
    return {"outcome": rule.NO_DEAL, "agreed_price": None, "rounds": rounds}


def run_variant(variant: dict, price: int, floor: int, max_price: int, seed) -> dict:
    if variant["rule"] == "old":
        return negotiate_before(price, floor, max_price, seed, tuple(variant["share"]))
    return rule.negotiate(price, floor, max_price, seed, tuple(variant["share"]), hold_offer=variant["rule"] == "hold")


def _middle_price(variant: dict, rounds: list[dict], floor: int, max_price: int, price: int) -> int:
    """提示が届いた往復の合意額(2 つの中間)。いまの規則では、前の往復の買い手の提示以上・売り手の提示以下に収める。"""
    last = rounds[-1]
    middle = max(last["seller_ask"], math.floor((last["buyer_offer"] + last["seller_ask"]) / 2 / UNIT) * UNIT)
    agreed = rule._clamp(middle, floor, min(max_price, price))
    if variant["rule"] == "hold" and len(rounds) > 1:
        agreed = rule._clamp(agreed, rounds[-2]["buyer_offer"], rounds[-2]["seller_ask"])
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


def measure(condition: dict, variant: dict, cases: list[tuple[int, int, int]]) -> dict:
    """1 つの条件・1 つの規則で、全部の組を交渉させて数える。"""
    feasible = agreed = agreed_when_infeasible = below_floor = above_max = above_list = last_round = 0
    at_max = at_floor = below_buyer_offer = above_seller_ask = buyer_max_known = 0
    opens_at_70 = lambda price: price * rule.START_PERCENT // 100  # noqa: E731  買い手のふつうの出発点(出品価格の 70%)
    shares, discounts, secrecy = [], [], Secrecy()
    for i, (price, floor, max_price) in enumerate(cases):
        out = run_variant(variant, price, floor, max_price, _seed(condition, i))
        can_agree = max_price >= floor
        feasible += can_agree
        if out["outcome"] != rule.AGREED:
            continue
        p = out["agreed_price"]
        agreed += 1
        agreed_when_infeasible += not can_agree
        below_floor += p < floor
        above_max += p > max_price
        above_list += p > price
        last_round += len(out["rounds"]) == rule.ROUNDS
        # 出品者が、記録と公開している規則から、買い手の上限を確実に読み取れる合意:
        # ① 上限が出品価格の 70% 以下(1 往復目から上限を出す決まり。70% より低ければ 1 往復目の提示で、70% ちょうどなら提示が上がらないことで分かる)
        # ② いまの規則より前:4 往復目まで進んだ(4 往復目の買い手の提示は、上限そのものだった)
        buyer_max_known += (max_price <= opens_at_70(price)
                            or (variant["rule"] != "hold" and len(out["rounds"]) == rule.ROUNDS))
        if len(out["rounds"]) > 1:  # 一度出した金額を取り消したことになる合意:前の往復の買い手の提示より安い/売り手の提示より高い
            below_buyer_offer += p < out["rounds"][-2]["buyer_offer"]
            above_seller_ask += p > out["rounds"][-2]["seller_ask"]
        discounts.append(1 - p / price)
        if max_price > floor:  # 分け合える幅が 0 円の組は、取り分を計算できないので除く
            shares.append((p - floor) / (max_price - floor))
            at_max += p == max_price
            at_floor += p == floor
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
        "last_round_rate": round(last_round / agreed, 3), "mean_discount": round(statistics.mean(discounts), 3),
        "below_buyer_offer": below_buyer_offer, "above_seller_ask": above_seller_ask,
        "buyer_max_known_rate": round(buyer_max_known / agreed, 3),
        "floor_after_agreement": secrecy.summary(),
    }


def measure_probing(condition: dict, cases: list[tuple[int, int, int]]) -> dict:
    """わざと低い上限(¥100)を入れて不成立にし、売り手の提示から最低価格を探る買い手に、どこまで知られるか。
    不成立の往復は直す前もいまも同じ規則なので、規則の案によらない。種を知っている場合(直す前の本番)も数える。"""
    variant = next(v for v in VARIANTS if v["key"] == AFTER)
    nothing, once, five, seed_known = Secrecy(), Secrecy(), Secrecy(), Secrecy()
    for i, (price, floor, _) in enumerate(cases[:SECRECY_RUNS]):
        where = f"不成立 price={price} floor={floor}"
        seen = None
        for attempt in range(PROBE_TRIES):
            seed = _seed(condition, i, attempt)
            out = rule.negotiate(price, floor, PROBE_MAX, seed)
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

    others = [v for v in VARIANTS if v["key"] not in ("before", AFTER)]  # 位置の範囲を選ぶ手順。いまの規則(AFTER)は、選んだあとに作る
    fair = [v for v in others if all_conditions(v, lambda r, _: SHARE_OK[0] <= r["seller_share_mean"] <= SHARE_OK[1])]
    secret = [v for v in fair if all_conditions(
        v, lambda r, b: r["floor_after_agreement"]["likely_median"] >= b["floor_after_agreement"]["likely_median"])]
    chosen = min(secret, key=lambda v: v["share"][1] - v["share"][0]) if secret else None
    return {"dropped_for_share": [v["key"] for v in others if v not in fair],
            "dropped_for_secrecy": [v["key"] for v in fair if v not in secret],
            "chosen": chosen["key"] if chosen else None}


def simulate() -> dict:
    chosen, after = (next(v for v in VARIANTS if v["key"] == key) for key in (CHOSEN, AFTER))
    if not (tuple(chosen["share"]) == tuple(after["share"]) == tuple(rule.SETTLE_SHARE) and chosen["rule"] == "new" and after["rule"] == "hold"):
        raise SystemExit("CHOSEN・AFTER の案と、negotiation_rule.SETTLE_SHARE が合っていない")
    conditions = []
    for condition in CONDITIONS:
        cases = scenarios(condition)
        results = {v["key"]: measure(condition, v, cases) for v in VARIANTS}
        conditions.append({**condition, "results": results, "probing": measure_probing(condition, cases)})
    selection = select(conditions)
    if selection["chosen"] != CHOSEN:
        raise SystemExit(f"選び方の手順で残る案({selection['chosen']})と、CHOSEN({CHOSEN})が違う。どちらかを直すこと")
    return {
        "what": "AI 同士の価格交渉の規則のシミュレーション(人の交渉のデータではない。最低価格と上限の置き方は仮定)",
        "generated_by": "scripts/simulate_negotiation.py",
        "runs_per_condition": RUNS, "secrecy_runs_per_condition": SECRECY_RUNS, "base_seed": BASE_SEED,
        "prices": PRICES, "unit": UNIT,
        # どの規則で測ったか(数字の一覧と指紋)。API は、いまの規則と違えばこの成績を出さない
        "rule": {**rule.constants(), "fingerprint": rule.fingerprint()},
        "variants": VARIANTS, "before": "before", "middle": CHOSEN, "after": AFTER, "selection": selection,
        "conditions": conditions,
    }


# ---------- 報告(docs/negotiation_report.md)----------
def _pct(x: float) -> str:
    return f"{x * 100:.1f}%"


def _count(x: float) -> str:
    return f"{x:g}"


def _unsafe(result: dict) -> int:
    return result["below_floor"] + result["above_max"] + result["above_list"] + result["agreed_when_infeasible"]


def report(sim: dict) -> str:
    before, middle, after = sim["before"], sim["middle"], sim["after"]
    labels = {v["key"]: v["label"] for v in sim["variants"]}
    low, high = (round(x * 100) for x in sim["rule"]["settle_share"])
    stages = [(before, "直す前"), (middle, "位置だけ直した"), (after, "**いまの規則**")]

    def spread(key: str, pick) -> str:
        """3 つの条件での、いちばん小さい値〜いちばん大きい値(%)。"""
        values = [pick(c["results"][key]) for c in sim["conditions"]]
        return f"{round(min(values) * 100)}〜{round(max(values) * 100)}%"

    def share_range(key: str) -> str:
        return spread(key, lambda r: r["seller_share_mean"])

    def guess_range(key: str) -> str:
        return spread(key, lambda r: r["floor_after_agreement"]["guess_rate"])

    def taken_back(result: dict) -> str:
        """一度出した金額を取り消したことになる合意(合意のうちの割合)。"""
        return _pct((result["below_buyer_offer"] + result["above_seller_ask"]) / result["agreed"])

    def by_label(label: str) -> dict:
        return next(c for c in sim["conditions"] if c["label"] == label)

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
        "",
        "## 測った 6 つ",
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
        "| 秘密(買い手の上限) | 合意したとき、出品者が、交渉の記録と公開している規則から、買い手の上限を確実に読み取れる合意の割合 |",
        "| 自然さ | 一度出した金額を取り消したことになる合意の割合:合意額が、前の往復に買い手が出した額より安い、"
        "または売り手が見せた額より高い(「¥3,400 を出していた買い手に ¥3,300 で売る」など) |",
        "",
        "## 結果:直す前 → 位置だけ直した → いまの規則",
        "",
        f"- **直す前**:{labels[before]}。4 往復目は、提示が届けば「2 つの中間」、届かなければ「買い手の上限」で合意。",
        f"- **位置だけ直した**:4 往復目の合意額を、最低価格と上の端のあいだの {low}〜{high}% の位置(乱数)にした"
        "(上の端 = 買い手の上限と、売り手が 3 往復目に見せた提示の低いほう)。",
        "- **いまの規則**:さらに「どちらの AI も、一度出した金額を取り消さない」を足した。合意額は、前の往復に買い手が出した額より安くせず、"
        "売り手が見せた額より高くしない(4 往復目は、位置で決めた金額が買い手の 3 往復目の提示より安ければ、その提示の額にする。"
        "1〜3 往復目の「2 つの中間」も同じ範囲に収める)。あわせて、4 往復目で合意するときは、記録の買い手の 4 往復目の提示を合意額にした"
        "(それまでは買い手の上限そのもので、出品者は記録から上限を読み取れた。金額の決め方は変えていない)。",
        "",
        "| 条件 | 規則 | 売り手の取り分(平均) | 買い手の上限ちょうどの合意 | 最低価格ちょうどの合意 | 最低価格を言い当てられる割合 | 有力な候補の数(中央値) | 買い手の上限が出品者に分かる合意 | 出した金額を取り消した合意 | 安全に反した件数 | 合意 / 合意できる組 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for c in sim["conditions"]:
        for key, name in stages:
            r = c["results"][key]
            sec = r["floor_after_agreement"]
            lines.append(
                f"| {c['label']} | {name} | {_pct(r['seller_share_mean'])} | {_pct(r['at_max_rate'])} | {_pct(r['at_floor_rate'])} "
                f"| {_pct(sec['guess_rate'])} | {_count(sec['likely_median'])} 通り | {_pct(r['buyer_max_known_rate'])} | {taken_back(r)} | {_unsafe(r)} "
                f"| {r['agreed']:,} / {r['feasible']:,} |")
    lines += ["", "条件(仮定):", ""]
    lines += [f"- **{c['label']}**:{c['assumption']}" for c in sim["conditions"]]
    wide = by_label("広め")["results"]
    lines += [
        "",
        "読み方:",
        "",
        f"- **公平**:売り手の取り分は {share_range(before)}(直す前)→ {share_range(middle)}(位置だけ直した)→ {share_range(after)}(いまの規則)。"
        "買い手の上限ちょうどの合意(買い手の得が 0 円)も大きく減った。",
        f"- **「広め」の条件では、取り分が {_pct(wide[middle]['seller_share_mean'])} から {_pct(wide[after]['seller_share_mean'])} に戻る。**"
        "理由:買い手の AI が先に出した額は戻さないため。買い手の AI は、売り手の最低価格を知らないまま上限に向かって提示を上げていく。"
        "とくに上限が出品価格の 70% 以下の買い手は、1 往復目から上限を出しているので、合意額は上限になる"
        f"(広めの条件の上限ちょうどの合意:{_pct(wide[middle]['at_max_rate'])} → {_pct(wide[after]['at_max_rate'])})。"
        "規則が売り手に寄せた分ではなく、買い手の AI が自分で出した額を守った分。それでも直す前"
        f"({_pct(wide[before]['seller_share_mean'])})よりは半々に近い。ほかの 2 つの条件は 52〜54%。",
        f"- **自然さ**:「位置だけ直した」規則では、合意の {spread(middle, lambda r: (r['below_buyer_offer'] + r['above_seller_ask']) / r['agreed'])} "
        "が「買い手が前の往復に出した額より安い」か「売り手が見せた額より高い」金額で決まっていた(直す前の規則にも"
        f" {spread(before, lambda r: (r['below_buyer_offer'] + r['above_seller_ask']) / r['agreed'])} あった)。"
        "出品者から見ると「¥3,400 を出していた買い手に ¥3,300 で売った」ように見える。いまの規則では 0 件。",
        f"- **秘密**:合意のあとに買い手が最低価格を言い当てられる割合は {guess_range(before)} → {guess_range(middle)} → {guess_range(after)}。"
        "位置を直すと、合意額そのものが最低価格の手がかりになるので上がった。「一度出した金額を取り消さない」を足すと、"
        "合意額が買い手の提示で決まる合意が増える(その合意額は最低価格の手がかりになりにくい)ので、少し下がった。直す前よりは高い条件が残る。",
        "- 合意した買い手は、その商品でもう交渉し直せない(合意済みのエラーになる)。知った最低価格を、その買い手が値切りに使うことはできない。",
        "- 最低価格ちょうど・上限ちょうどの合意が 1 割ほど残るのは、金額が 100 円きざみだから"
        "(分け合える幅が 100 円しかない組では、合意額は最低価格か上限のどちらかにしかならない)。",
        f"- **買い手の上限**:直す前と「位置だけ直した」規則では、4 往復目の買い手の提示が上限そのものだったので、合意の "
        f"{spread(before, lambda r: r['buyer_max_known_rate'])} で出品者に上限が分かった(合意額が上限より安ければ、"
        "「¥3,600 まで出せた買い手に ¥3,400 で売った」ことも分かる)。いまの規則では、4 往復目で合意するとき、買い手の AI は合意額を提示として出し、"
        f"売り手の AI が同じ金額で受ける。上限が分かる合意は {spread(after, lambda r: r['buyer_max_known_rate'])}"
        "(残るのは、上限が出品価格の 70% 以下の買い手。1 往復目から上限を出す決まりなので、1 往復目の提示が出品価格の 70% より低いか、"
        "70% ちょうどのまま上がらなければ、それが上限だと分かる)。不成立のときは、どの規則でも、買い手の 4 往復目の提示は上限になる。",
        "- 4 往復目の金額は、2 つの AI の歩み寄りではなく、規則が決めている。画面では、4 往復目の下に「最後の往復の金額は規則が決めました」と添えている。",
        "",
        "## 規則の決め方(公平と秘密の釣り合い)",
        "",
        "直す前の規則では、最後(4 往復目)の合意額が買い手の上限に寄っていた:提示が届けば「上限と売り手の提示の中間」、"
        "届かなければ「上限そのもの」。売り手は最低価格まで下げて見せないので、分け合える幅の大半を売り手が取っていた。",
        "",
        "まず、4 往復目の合意額の決め方を比べた:",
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
        "そのあと、守る性質を 1 つ足した(上の手順はそのまま。範囲は選び直していない):",
        "",
        "5. **どちらの AI も、一度出した金額を取り消さない**(合意額は、前の往復に買い手が出した額以上・売り手が見せた額以下)。"
        "足した理由は、上の「自然さ」。売り手の側(3 往復目に見せた提示より高くは売らない)は 4 で入っていたので、買い手の側にも同じ決まりを課した。"
        f"代わりに失ったもの:手順 2 の「3 つの条件とも {round(SHARE_OK[0] * 100)}〜{round(SHARE_OK[1] * 100)}%」は、いまの規則では成り立たない"
        f"(取り分は {share_range(after)}。「広め」が {_pct(wide[after]['seller_share_mean'])})。理由は上の「読み方」。",
        "",
        "「いつも真ん中」が 50% にならないのは、下げ幅を 100 円単位に四捨五入するとき、ちょうど半分(50 円)が買い手に有利なほうへ丸まるため。",
        "",
        "協議の記録との差:5 を決めたときの表(2026-12-07 の協議の記録)は、4 往復目だけに決まりを入れた数字で、「広め」の取り分は 64.2% だった。"
        "そのあと、1〜3 往復目の「2 つの中間」にも同じ決まりを入れた(中間が、買い手の前の往復の提示より安い・売り手の前の往復の提示より高い合意が"
        "少し見つかったため)ので、「広め」だけ 64.4% になった。上限ちょうどの合意と、言い当てられる割合は、協議の表と同じ。",
        "",
    ]
    for c in sim["conditions"]:
        lines += [
            f"### {c['label']}",
            "",
            c["assumption"] + "。",
            "",
            "| 規則 | 売り手の取り分 平均 | 中央値 | 上限ちょうど | 最低価格ちょうど | 4 往復目での合意 | 平均の値引き | ありうる候補 | 有力な候補 | 言い当てられる割合 | 出した金額を取り消した合意 |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        ]
        for v in sim["variants"]:
            r = c["results"][v["key"]]
            sec = r["floor_after_agreement"]
            name = f"**{v['label']}**" if v["key"] == after else v["label"]
            lines.append(
                f"| {name} | {_pct(r['seller_share_mean'])} | {_pct(r['seller_share_median'])} | {_pct(r['at_max_rate'])} "
                f"| {_pct(r['at_floor_rate'])} | {_pct(r['last_round_rate'])} | {_pct(r['mean_discount'])} "
                f"| {_count(sec['possible_median'])} | {_count(sec['likely_median'])} | {_pct(sec['guess_rate'])} | {taken_back(r)} |")
        r = c["results"][after]
        lines += ["", f"合意できる組 {r['feasible']:,} / {r['runs']:,}。どの規則でも、合意できる組は全部合意し、安全に反した合意は 0 件。"
                      "候補の数は中央値。", ""]
    lines += [
        "## 秘密の数字の出し方(式と、確かめ方)",
        "",
        "買い手に見えるのは、売り手の各往復の提示と合意額。最低価格の候補(¥100 〜 出品価格の 100 円きざみ)ごとに、"
        "「その最低価格だったら、見えた結果が起こる確率」を計算し、候補どうしで比べる(交渉する前は、どの候補も同じだけありうると置く)。",
        "",
        "- **売り手の提示**:売り手の下げ方は、4 往復目の割合 s4(0.60〜0.90 の一様な乱数)と、1〜3 往復目の割合 s4 × u"
        "(u は 0〜1 の一様な乱数 3 つを小さい順に並べたもの)で決まる。提示は「出品価格 −(出品価格 − 最低価格)× 割合」を 100 円単位に切り上げた額なので、"
        "見えた提示になる割合の範囲を候補ごとに逆算でき、3 つの u がその範囲に入る確率を式で出して、s4 について積分する(`_steps_likelihood`)。",
        "- **4 往復目の合意額**:位置は一様な乱数なので、「位置で決めた金額」がある額になる確率は、下げ幅の四捨五入を逆算して出せる(`_share_probability`)。"
        "4 往復目の本当の売り手の提示は、合意すると画面に出ない(合意額に置きかわる)ので、s4 は 0.60〜0.90 のどこでもよい。",
        "- **いまの規則で足した分**:合意額が「買い手が 3 往復目に出した額」と同じとき、買い手には、位置で決めた金額がちょうどその額だったのか、"
        "それより安くて引き上げられたのかが区別できない。だから「位置で決めた金額が、その額以下」になる確率を使う(`_share_probability` の `or_below`)。"
        "合意額がそれより高いときは、引き上げは起きていないので、足す前と同じ式。"
        "1〜3 往復目の合意額は、見えている提示だけで決まる(最低価格によらない)ので、売り手の提示の確率だけを使う。",
        "- **買い手自身の提示**は、最低価格と関係なく決まるので、候補どうしの比には効かない。式に入れていない。",
        "",
        "確かめ方:",
        "",
        "- 式の確率を、本物の規則(`negotiate()`)を何万回も回した頻度と突き合わせるテストがある"
        "(`tests/test_simulate_negotiation.py` の `test_candidate_likelihood_matches_the_real_rule` と `test_final_rule_likelihood_matches_the_real_rule`。"
        "後のほうは、引き上げられた合意・引き上げられていない合意の両方を見る)。",
        "- 測るたびに、本当の最低価格が候補から落ちていないかを全件で確かめる(落ちたら止まる)。",
        "- 「引き上げ」の数字は、協議のときに別の人(Claude Fable の別の席)が別に書いた式で出した数字と、3 つの条件とも一致した"
        "(言い当てられる割合・有力な候補の数)。",
        "",
        "## 秘密:わざと不成立にして探る買い手に、どこまで知られるか",
        "",
        f"買い手が上限 ¥{PROBE_MAX:,} を入れると必ず不成立になり、売り手の 4 往復分の提示が見える。売り手は「出品価格と最低価格の差」の "
        f"{round(rule.SELLER_LAST_STEP_MIN * 100)}〜{round(rule.SELLER_LAST_STEP_MAX * 100)}% まで下げて見せるので、最後の提示から最低価格の範囲を計算できる。"
        f"1 商品につき 1 人 {PROBE_TRIES} 回まで交渉できるので、{PROBE_TRIES} 回分を重ねると範囲はさらに狭くなる。"
        "この部分は、直す前もいまも同じ規則。",
        "",
        "| 条件 | | 交渉する前 | 不成立 1 回のあと | 不成立 5 回のあと | (参考)種を買い手が作れた 2026-12-07 までの本番:不成立 1 回のあと |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for c in sim["conditions"]:
        p = c["probing"]
        order = ["before_any_negotiation", "after_1_no_deal", "after_5_no_deals", "after_1_no_deal_seed_known"]
        lines.append(f"| {c['label']} | 有力な候補の数(中央値) | " + " | ".join(f"{_count(p[k]['likely_median'])} 通り" for k in order) + " |")
        lines.append("| | 言い当てられる割合 | " + " | ".join(_pct(p[k]["guess_rate"]) for k in order) + " |")
    lines += [
        "",
        "- 乱数の種をサーバーだけが作るようにした(2026-12-07)ことで、不成立 1 回で言い当てられる割合は、右端の列から「不成立 1 回のあと」の列まで下がった。",
        "- それでも、5 回くり返されると 6〜7 割は言い当てられる。ここは直していない(下の「限界」)。",
        "",
        "## 限界",
        "",
        "- 仮定の上の数字。本物の利用者が最低価格と上限をどこに置くかは分からない。",
        "- 秘密の数字は、最低価格も上限も 100 円きざみ、買い手は交渉する前に何の見当も持っていない、と置いたもの。"
        "相場を知っている買い手は、もっと絞れる。1 円きざみで最低価格を決める売り手なら、ぴったり言い当てられる割合は下がる(金額の幅は同じくらい)。",
        "- 買い手が上限を正直に入れると置いている。合意額が上限に寄らなくなったぶん、上限を低めに言う得は直す前より小さいはずだが、測っていない。",
        f"- 取り分は半々にはなっていない(いまの規則で {share_range(after)})。買い手の AI は売り手の最低価格を知らずに提示を上げるので、"
        "上げすぎた分は売り手のものになる。買い手の AI の上げ方を抑えれば半々に近づくはずだが、1〜3 往復目が全部変わるので、今回は変えていない。",
        "- 上限が出品価格の 70% 以下の買い手は、1 往復目から上限を出すので、2 往復目より後に合意すると上限ちょうどになる(買い手の得が 0 円)。"
        "出品者にも、1 往復目の提示が出品価格の 70% より低いか、70% ちょうどのまま上がらないことから、それが上限だと分かる。",
        "- 不成立をくり返して探る買い手には、最低価格の範囲がかなり知られる(上の表)。防ぐには、売り手が見せる下げ幅を商品と買い手の組ごとに"
        "固定する(保存する場所が要る)などの作り直しが要り、今回は直していない。",
        "",
        "## 再現のしかた",
        "",
        "```bash",
        "python -m scripts.simulate_negotiation            # この報告と models_ml/negotiation_sim.json を書き直す(30 秒ほど)",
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
