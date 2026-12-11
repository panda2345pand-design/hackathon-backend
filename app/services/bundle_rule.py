"""セット価格の規則(POST /ai/bundle-price と、写真でまとめて査定のセット価格)。

純粋な関数だけ。DB にも Gemini にも触らない。値段を決めるのは AI ではなくこの規則(「値段は規則に」)。
割引の率と 4 倍の線は、データで決めた値ではない(採決の記録に書いた。オーナーが変えてよい)。
"""

MIN_ITEMS, MAX_ITEMS = 2, 10
# 点数 → 割引の %。4 点以上は 10%
_DISCOUNT_PERCENT = {2: 5, 3: 8}
_DISCOUNT_PERCENT_MAX = 10
# 出品価格の下限(既存の出品・オファーと同じ 300 円)
FLOOR_PRICE = 300
# いちばん高い品が、いちばん安い品のこの倍以上なら「値段の差が大きい」と知らせる
MIXED_RATIO = 4

RULE_TEXT = ("セット価格 = 単品の目安の合計 ×(1 − 割引率)。割引率は 2 点 5%・3 点 8%・4 点以上 10%。"
             "100 円未満は切り捨て。300 円より下にはしない。")
MIXED_NOTE = "値段の差が大きい品が混ざっています。高い品は単品で出すほうがよい場合があります。"


def discount_percent(count: int) -> int:
    return _DISCOUNT_PERCENT.get(count, _DISCOUNT_PERCENT_MAX)


def bundle_price(prices: list[int]) -> dict:
    """単品の目安の並びから、セット価格を出す。整数だけで計算する(小数の誤差を出さない)。"""
    if not MIN_ITEMS <= len(prices) <= MAX_ITEMS:
        raise ValueError(f"prices は {MIN_ITEMS}〜{MAX_ITEMS} 件(受け取ったのは {len(prices)} 件)")
    count, total = len(prices), sum(prices)
    pct = discount_percent(count)
    if total < FLOOR_PRICE:  # 下限の 300 円にすると、セットが単品の合計より高くなってしまう
        price = discount = None
    else:
        price = max(FLOOR_PRICE, (total * (100 - pct) // 100) // 100 * 100)
        discount = total - price
    mixed = max(prices) >= MIXED_RATIO * min(prices)
    return {"count": count, "sum": total, "discount_rate": pct / 100, "price": price, "discount": discount,
            "rule_text": RULE_TEXT, "mixed_warning": mixed, "mixed_note": MIXED_NOTE if mixed else None}
