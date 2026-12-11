"""秘密の金額(上限・最低落札価格・最低価格)が返り値に漏れていないかを調べる、テスト用の道具。

返り値の文字列を丸ごと "8700" で探すと、ランダムな値(参加番号 6 桁・UUID・時刻のマイクロ秒)の中の 4 桁に
たまたま当たって落ちる(60 回中 2 回)。そこで、JSON をたどって
  - 数の値は、その金額と等しいか
  - 文字列は、UUID を取り除き、参加番号・合言葉・id の項目を飛ばしたうえで、前後が数字でない金額(8700・8,700・¥8,700)があるか
  - 項目名に秘密の名前(cap・reserve など)が値つきで入っていないか
を見る。
"""
import re
import unicodedata

_UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE)
_ISO_TIME = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:?\d{2})?$")
# ランダムな値の項目(金額は入らない)
_RANDOM_KEYS = {"id", "join_code", "guest_token"}


def _amount_re(amounts) -> re.Pattern:
    alts = "|".join(f"{a}|{a:,}" for a in amounts)
    return re.compile(rf"(?<![0-9,])(?:{alts})(?![0-9])")


def leaks(obj, amounts, keys=()) -> list[str]:
    """obj(JSON にできる値)の中の、漏れの場所の一覧。空なら漏れていない。"""
    amounts, keys, found = set(amounts), set(keys), []
    pattern = _amount_re(amounts)

    def walk(v, path, key):
        if isinstance(v, dict):
            for k, x in v.items():
                if k in keys and x is not None:
                    found.append(f"{path}.{k}(項目名)")
                walk(x, f"{path}.{k}", k)
        elif isinstance(v, (list, tuple)):
            for i, x in enumerate(v):
                walk(x, f"{path}[{i}]", key)
        elif isinstance(v, bool) or v is None:
            return
        elif isinstance(v, (int, float)):
            if v in amounts:
                found.append(f"{path} = {v}")
        elif isinstance(v, str):
            if key in _RANDOM_KEYS or (key or "").endswith("_id") or _ISO_TIME.match(v):
                return
            text = _UUID.sub("", unicodedata.normalize("NFKC", v))
            if pattern.search(text):
                found.append(f"{path} = {v!r}")

    walk(obj, "$", None)
    return found


def assert_no_leak(obj, amounts, keys=()):
    found = leaks(obj, amounts, keys)
    assert not found, f"秘密の金額が漏れている: {found}"
