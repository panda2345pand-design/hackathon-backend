"""写真 1 枚でまとめて査定(POST /ai/appraise-photo)。

役割の分け方(「口は AI に、値段は規則に」を出品の側にも広げる):
- Gemini は写真に写った品を見つけて、名前・カテゴリ・状態・ブランド・枠を付けるだけ。値段は出させない。
- 品ごとの目安は独自の価格予測モデル(ml_gateway.predict_price。POST /ai/price と同じもの)。
- セット価格は公開の規則(bundle_rule)。最後の出品価格は出品者が決める。
Gemini が使えない・遅い・答えが形になっていないときは、品も値段も作らない。
"""
import json
import re
import unicodedata

from app.services import ai, bundle_rule, ml_gateway

# 写真で品を複数探すのは文字だけの呼び出し(1 回 2.7〜9.6 秒)より重いと見て、15 秒であきらめる
APPRAISE_GIVE_UP_SECONDS = 15.0
MAX_ITEMS = 6
# 枠の面積が写真全体のこの割合より小さければ、枠は使わない(1000×1000 の 0.5%)
MIN_BOX_AREA = 1000 * 1000 * 5 // 1000

DATA_NOTE = ("目安は、米国メルカリの 2023 年 5 月の取引で学習した独自の価格予測モデルの値を、1 ドル = 150 円で換算したものです。"
             "日本の相場ではありません。")
NOTE_SINGLE = "2点以上の品が見つかったときにセット価格を出します"
NOTE_NO_ESTIMATE = "目安が出ない品があるため、セット価格は出していません"
# 目安を出さない品の estimate(POST /ai/price でモデルが使えないときと同じ形)
NO_ESTIMATE = {"available": False, "predicted_price": None, "low": None, "high": None, "currency": "JPY",
               "basis": [], "model": None}

# 商品名・ブランドの中の金額らしい文字(Gemini に値段を言わせないための、答えの側の検査)。
# 「円」は数字(漢数字もふくむ)の直後だけを見る(「円形」「円筒」は通す)
_MONEY = re.compile(
    r"[¥￥$＄€£]"
    r"|[0-9０-９〇一二三四五六七八九十百千万]\s*(円|ドル|万(?![画回台件部枚人歩年時]))"
    r"|相場|値段|価格|定価|時価|売値|買値|査定額"
    r"|\b(worth|price[sd]?|msrp|usd|jpy|yen|dollars?)\b", re.IGNORECASE)
_LINK = re.compile(r"https?://|www\.|@|\.(com|net|jp|org)\b", re.IGNORECASE)
# 英語名の中の、ASCII に直せる記号(曲がった引用符・ダッシュなど)
_ASCII_PUNCT = str.maketrans({"“": '"', "”": '"', "‘": "'", "’": "'", "–": "-", "—": "-", "‐": "-", "…": "..."})


def _prompt(categories: list[str], conditions: list[str]) -> str:
    return (
        "あなたはフリマアプリの出品を手伝うアシスタントです。この写真に写っている、出品できそうな品を見つけてください(最大 6 品)。\n"
        "- 人・家具・壁・床・机・背景は品に入れない。同じ種類の品が複数あれば、1 つずつ別の品として数える。\n"
        "- 写真から分かることだけを書く。分からないことは null。\n"
        "- 値段・相場・価値は書かない。\n"
        "- title = 日本語の商品名(40 字以内。ブランドや型番が読み取れれば入れる)。\n"
        "- title_en = 米国のフリマアプリの出品タイトルのような短い英語(80 字以内。ブランド・型番はそのまま。情報を足さない)。\n"
        f"- category = 次のどれか 1 つ: {json.dumps(categories, ensure_ascii=False)}。自信がなければ null。\n"
        f"- condition = 次のどれか 1 つ(左ほど状態が良い): {json.dumps(conditions, ensure_ascii=False)}。写真から判断できなければ null。\n"
        "- brand = ロゴなどから読み取れたブランド名。分からなければ null。\n"
        "- box_2d = その品を囲む枠 [ymin, xmin, ymax, xmax]。写真の高さと幅を 1000 としたときの整数。\n"
        '出力は JSON: {"items": [{"title": "...", "title_en": "...", "category": "...", "condition": "...", '
        '"brand": null, "box_2d": [0, 0, 0, 0]}]}')


def _unavailable(reason: str) -> dict:
    return {"available": False, "source": "fallback", "reason": reason, "items": [], "excluded_count": 0,
            "bundle": None, "bundle_note": None, "data_note": DATA_NOTE}


def _text(value, limit: int) -> str | None:
    if not isinstance(value, str):
        return None
    value = " ".join(value.split())  # 改行・タブは空白 1 つに
    return value[:limit] or None


def _ascii_name(value: str | None) -> str | None:
    """英語名を ASCII に落とす(Pokémon → Pokemon、“ ” → ")。英字が 1 つも残らなければ None。

    ASCII でない字が残ると、価格予測の前に翻訳(Gemini。1 本の打ち切りは 28 秒)が品ごとに順番で走るので、
    査定の中では翻訳に回さない。"""
    if not value:
        return None
    value = unicodedata.normalize("NFKD", value.translate(_ASCII_PUNCT))
    value = " ".join(value.encode("ascii", "ignore").decode().split())
    return value if any(c.isalpha() for c in value) else None


def _has_money(*values: str | None) -> bool:
    return any(v and _MONEY.search(v) for v in values)


def _box(value) -> list[int] | None:
    """[ymin, xmin, ymax, xmax](0〜1000)を検査して整数にする。外れたら None(画面は札を出さず一覧だけにする)。"""
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        return None
    if not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in value):
        return None
    if not all(0 <= v <= 1000 for v in value):
        return None
    ymin, xmin, ymax, xmax = (int(round(v)) for v in value)
    if not (ymin < ymax and xmin < xmax):
        return None
    if (ymax - ymin) * (xmax - xmin) < MIN_BOX_AREA:
        return None
    return [ymin, xmin, ymax, xmax]


def _clean(raw, categories: list[str], conditions: list[str]) -> dict | None:
    """Gemini の答えの品 1 つを検査する。商品名が無ければ None(その品は捨てる)。"""
    if not isinstance(raw, dict):
        return None
    title = _text(raw.get("title"), 100)
    if not title:
        return None
    raw_en = _text(raw.get("title_en"), 100)
    if _has_money(title, raw_en):  # 商品名に値段が書かれていたら、その品は使わない(値段は Gemini に出させない)
        return None
    title_en = _ascii_name(raw_en)
    brand = _text(raw.get("brand"), 80)
    if brand and (_has_money(brand) or _LINK.search(brand)):
        brand = None
    category, condition = raw.get("category"), raw.get("condition")
    return {"title": title, "title_en": title_en,
            "category": category if isinstance(category, str) and category in categories else None,
            "condition": condition if isinstance(condition, str) and condition in conditions else None,
            "brand": brand, "box": _box(raw.get("box_2d"))}


def _has_clue(item: dict) -> bool:
    """目安を出せるだけの手がかりがあるか。英語名(モデルが読める名前)に加えて、カテゴリかブランドのどちらかが要る。
    名前だけ・日本語名だけの品にモデルの値を出すと、何の手がかりも無い全体の基準値になってしまうため。"""
    return bool(item["title_en"]) and bool(item["category"] or item["brand"])


def appraise(data: bytes, content_type: str, categories: list[str], conditions: list[str]) -> dict:
    if not ai._gemini():
        return _unavailable("no_gemini")
    from google.genai import types  # Gemini を使うときだけ読み込む(未設定の環境では要らない)
    answer = ai._ask_json([types.Part.from_bytes(data=data, mime_type=content_type), _prompt(categories, conditions)],
                          give_up=APPRAISE_GIVE_UP_SECONDS)
    if not isinstance(answer, dict) or not isinstance(answer.get("items"), list):
        return _unavailable("no_answer")

    items, excluded = [], 0
    for raw in answer["items"]:
        if len(items) >= MAX_ITEMS:
            break
        item = _clean(raw, categories, conditions)
        if item is None:
            continue
        if ai.check_rules(" ".join(filter(None, (item["title"], item["title_en"], item["brand"])))):  # 出品禁止物は候補に出さない
            excluded += 1
            continue
        items.append(item)
    if not items:
        return {**_unavailable("no_items"), "excluded_count": excluded}

    for i, item in enumerate(items, start=1):
        item["index"] = i
        # 英語名(ASCII だけ)を渡すので、ml_gateway の中で翻訳の Gemini は呼ばれない。手がかりが足りない品はモデルを呼ばない
        item["estimate"] = (ml_gateway.predict_price(item["title_en"], item["category"] or "", item["brand"],
                                                     item["condition"] or "")
                            if _has_clue(item) else dict(NO_ESTIMATE))

    bundle, note = None, None
    if len(items) < bundle_rule.MIN_ITEMS:
        note = NOTE_SINGLE
    elif not all(it["estimate"].get("available") and isinstance(it["estimate"].get("predicted_price"), int)
                 and it["estimate"]["predicted_price"] >= 1 for it in items):
        note = NOTE_NO_ESTIMATE
    else:
        bundle = bundle_rule.bundle_price([it["estimate"]["predicted_price"] for it in items])
    return {"available": True, "source": "gemini", "reason": None, "items": items, "excluded_count": excluded,
            "bundle": bundle, "bundle_note": note, "data_note": DATA_NOTE}
