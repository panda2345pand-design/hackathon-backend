"""ジャンル特集と期間限定の特集。

常設のジャンル(約10)は、商品名・説明に出てくる言葉と、カテゴリの組み合わせの規則で分ける(Gemini は使わない)。
なぜ規則か:一覧を開くたびに Gemini を呼ぶと遅く、料金もかかる。言葉の規則なら毎回同じ結果になり、
「なぜこのジャンルに入ったか(どの言葉が出てきたか)」をそのまま画面に出せる。
1つの商品が複数のジャンルに入ってよい(例:ピンクの古着のワンピース=かわいい・古着)。

期間限定の特集は2種類:
- 季節の特集:始まりと終わりの日付を持つ定義。期間外は一覧に出ない。
- 流行の特集:Gemini に Google 検索で今の流行を調べさせ、出典(URL)と調べた日付ごと保存する(半日ごとに作り直す)。
  Gemini が使えないとき・出典が無いときは作らない(根拠の無い特集は出さない)。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
import logging
import re
import threading

from app.config import settings

log = logging.getLogger(__name__)
JST = timezone(timedelta(hours=9))


@dataclass(frozen=True)
class Genre:
    """ジャンルの言葉の規則。

    strong:それだけでそのジャンルと言える言葉(例「ぬいぐるみ」「kimono」)。商品名か説明にあれば入れる。
    weak:色・お菓子・形のように、それだけでは外れやすい言葉(例「pink」「candy」)。
          商品名にあり、かつカテゴリが weak_categories のどれかのときだけ入れる。
          なぜ:「PINK LUGGAGE(その他)」「Pink Princess Philodendron(観葉植物)」「Candy Dish(食器)」が
          かわいいものに並んだ(2026-12-12、ふうたの確認)。色やお菓子の言葉は、服・こども・おもちゃのときだけ効かせる。
    never:商品名にあれば入れない言葉(例:レトロの「jordan」= スニーカーの型名「Retro High」)。
    """
    slug: str
    strong: tuple[str, ...]
    weak: tuple[str, ...] = ()
    weak_categories: tuple[str, ...] = ()
    never: tuple[str, ...] = ()


CLOTHES = ("Women", "Men", "Kids")
GENRES: tuple[Genre, ...] = (
    Genre("kawaii",
          strong=("kawaii", "plush", "plushie", "plushies", "squishmallow", "squishmallows", "jellycat", "sanrio", "hello kitty",
                  "my melody", "kuromi", "かわいい", "可愛い", "ぬいぐるみ", "ゆめかわ"),
          weak=("pink", "cute", "bow", "ribbon", "heart", "bunny", "pastel", "lace", "frill", "ruffle", "sweet",
                "candy", "strawberry", "ピンク", "リボン", "パステル", "ハート", "うさぎ", "フリル"),
          weak_categories=CLOTHES + ("Toys & Collectibles", "Handmade", "Beauty", "Arts & Crafts")),
    Genre("retro",
          strong=("retro", "vintage", "antique", "mid-century", "mid century", "pyrex", "1950s", "1960s", "1970s", "1980s",
                  "1990s", "70s", "80s", "90s", "cassette", "vinyl", "45 rpm", "vhs", "polaroid", "film camera", "walkman",
                  "game boy", "gameboy", "nintendo 64", "super nintendo", "famicom", "typewriter", "レトロ", "昭和", "平成",
                  "カセット", "レコード", "ブラウン管", "ファミコン", "アンティーク"),
          never=("jordan", "retro high", "retro low")),
    Genre("outdoor",
          strong=("outdoor", "outdoors", "camping", "camp", "tent", "hiking", "trail", "fishing", "lantern", "climbing",
                  "kayak", "hammock", "sleeping bag", "cooler", "snowboard", "bike", "bicycle", "bycicle",
                  "cycling", "patagonia", "north face", "columbia", "coleman", "snow peak", "キャンプ", "登山", "釣り",
                  "テント", "ランタン"),
          # 「Kickee ski footie」(赤ちゃんの服の名前)のように、スキーの言葉は服にも出てくるので、スポーツのカテゴリのときだけ
          weak=("ski", "skis", "backpack"), weak_categories=("Sports & outdoors", "Garden & Outdoor")),
    Genre("oshi",
          strong=("anime", "manga", "figure", "figurine", "funko", "pop mart", "smiski", "pokemon", "one piece", "yu-gi-oh",
                  "tcg", "trading card", "photocard", "kpop", "k-pop", "bts", "stray kids", "ateez", "twice", "album",
                  "lightstick", "hot toys", "marvel legends", "mafex", "cosplay", "rookie", "psa", "enamel pin",
                  "acrylic stand", "推し", "アクスタ", "トレカ", "缶バッジ", "フィギュア", "アニメ")),
    Genre("study",
          strong=("textbook", "textbooks", "workbook", "notebook", "planner", "journal", "calculator", "pencil", "pencils",
                  "pen", "pens", "binder", "calligraphy", "stationery", "flashcards", "dictionary", "study",
                  "exam", "novel", "参考書", "問題集", "教科書", "受験", "文房具", "ノート", "辞書", "英検", "単語帳"),
          # 「highlighter yellow」は色の名前としても使われる(キッズのかばん)ので、本・文房具・画材のときだけ
          weak=("book", "books", "highlighter"), weak_categories=("Books", "Office", "Arts & Crafts"),
          never=("manga", "comic", "comics")),
    Genre("minimal",
          strong=("minimal", "minimalist", "simple", "plain", "neutral", "linen", "muji", "rae dunn", "シンプル", "無地",
                  "無印", "ミニマル", "リネン"),
          weak=("white", "slim", "ceramic", "glass", "stainless", "wood", "wooden", "candle", "basic"),
          weak_categories=("Home",), never=("confetti", "sprinkle", "glitter")),
    Genre("street",
          strong=("sneaker", "sneakers", "jordan", "yeezy", "dunk", "air max", "supreme", "stussy", "hoodie", "graphic tee",
                  "skate", "skateboard", "streetwear", "snapback", "bape", "off-white", "ストリート", "スニーカー", "スケボー")),
    Genre("wa",
          strong=("kimono", "yukata", "matcha", "sake", "bonsai", "origami", "furoshiki", "noren", "chopsticks", "samurai",
                  "yojimbo", "geisha", "kokeshi", "daruma", "tenugui", "washi", "fujin", "raijin", "着物", "浴衣", "漆器",
                  "有田焼", "九谷焼", "美濃焼", "益子焼", "信楽焼", "備前焼", "萩焼", "波佐見焼", "南部鉄器",
                  "手ぬぐい", "風呂敷", "抹茶", "茶器", "こけし", "和柄", "和風"),
          weak=("japanese", "japan", "tea set", "teapot"),
          weak_categories=("Home", "Handmade", "Arts & Crafts", "Women", "Men")),
    Genre("gadget",
          strong=("iphone", "ipad", "macbook", "airpods", "laptop", "headphones", "earbuds", "speaker", "camera", "lens",
                  "drone", "smartwatch", "apple watch", "kindle", "nintendo switch", "playstation", "ps4", "ps5", "xbox",
                  "oculus", "controller", "gaming mouse", "keyboard", "charger", "multimeter", "gopro", "ガジェット", "イヤホン",
                  "カメラ", "レンズ", "スマホ", "タブレット"),
          weak=("switch", "mouse", "console"), weak_categories=("Electronics",)),
    Genre("furugi",
          strong=("古着", "levi's", "levis", "flannel", "corduroy", "harris tweed", "carhartt", "band tee", "denim", "デニム"),
          weak=("vintage", "retro", "thrift", "y2k", "90s", "80s", "70s", "used", "ヴィンテージ", "ビンテージ"),
          weak_categories=CLOTHES, never=("jordan",)),
)
GENRE_SLUGS = tuple(g.slug for g in GENRES)
_BY_SLUG = {g.slug: g for g in GENRES}


def _pattern(word: str) -> re.Pattern:
    """英数字の言葉は単語の区切りで探す(「bow」が「elbow」に当たらないように)。日本語は部分一致。"""
    if re.fullmatch(r"[a-z0-9' .\-]+", word):
        return re.compile(r"(?<![a-z0-9])" + re.escape(word) + r"(?![a-z0-9])")
    return re.compile(re.escape(word))


def _compile(words: tuple[str, ...]) -> list[tuple[str, re.Pattern]]:
    return [(w, _pattern(w)) for w in words]


_RULES = {g.slug: (_compile(g.strong), _compile(g.weak), _compile(g.never)) for g in GENRES}
# 見本データの説明は「〇〇の「商品名」。カテゴリ:スポーツ・アウトドア。状態:良い。」の形で、カテゴリ名が入っている。
# そのまま探すと「アウトドア」「ヴィンテージ」がカテゴリ名から当たるので、カテゴリと状態の文は外してから探す
_BOILERPLATE = re.compile(r"(カテゴリ|状態)\s*[::][^。\n]*。?")


def _first(rules: list[tuple[str, re.Pattern]], text: str) -> str | None:
    return next((w for w, p in rules if p.search(text)), None)


def classify(title: str, description: str | None, category: str | None) -> dict[str, dict]:
    """商品が入るジャンルと、その根拠。{slug: {"source": "title"|"description", "word": 言葉}}。
    根拠は「商品名」→「説明」の順に、最初に見つかった1つだけ返す(画面に小さく出す)。"""
    t = (title or "").lower()
    d = _BOILERPLATE.sub("", (description or "").lower())
    out: dict[str, dict] = {}
    for g in GENRES:
        strong, weak, never = _RULES[g.slug]
        if _first(never, t):
            continue
        for source, text in (("title", t), ("description", d)):
            hit = _first(strong, text)
            if hit:
                out[g.slug] = {"source": source, "word": hit}
                break
        else:
            hit = _first(weak, t) if category in g.weak_categories else None
            if hit:
                out[g.slug] = {"source": "title", "word": hit}
    return out


def matches_words(title: str, description: str | None, words: list[str]) -> str | None:
    """期間限定の特集の言葉のうち、商品名か説明に出てくる最初の1つ(無ければ None)。"""
    text = f"{title or ''}\n{description or ''}".lower()
    for w in words:
        if w and _pattern(w.lower()).search(text):
            return w
    return None


# ---------- 季節の特集(期間限定) ----------
@dataclass(frozen=True)
class Season:
    id: str
    title: str
    lead: str
    start: tuple[int, int]  # (月, 日) 毎年この日から
    end: tuple[int, int]  # (月, 日) この日まで(この日をふくむ)
    words: tuple[str, ...] = field(default_factory=tuple)


SEASONS: tuple[Season, ...] = (
    Season("osouji", "年末の大掃除・片づけ", "片づけで出てきたものを、次の人へ。収納グッズもまとめました。", (12, 1), (12, 31),
           ("storage", "organizer", "vacuum", "cleaning", "cleaner", "shelf", "basket", "bin", "収納", "掃除", "片づけ", "ラック")),
    Season("winter-gift", "冬のギフト", "クリスマス・年末年始の贈りものに。", (12, 1), (12, 25),
           ("gift", "christmas", "holiday", "ornament", "candle", "scarf", "gloves", "beanie", "mug", "ギフト", "クリスマス",
            "プレゼント", "マフラー", "手袋")),
    Season("shinseikatsu", "新生活をそろえる", "一人暮らし・入学・就職の準備に。", (2, 15), (4, 15),
           ("desk", "lamp", "kitchen", "microwave", "rice cooker", "suit", "bag", "backpack", "家具", "家電", "スーツ", "新生活")),
    Season("summer-fes", "夏フェス・夏のおでかけ", "フェス・花火・海に持っていくもの。", (6, 15), (8, 31),
           ("festival", "sunglasses", "tank", "sandals", "swim", "bikini", "cooler", "fan", "yukata", "浴衣", "サングラス",
            "サンダル", "水着", "フェス")),
)


def _in_season(s: Season, today: date) -> tuple[date, date] | None:
    """今日が季節の期間内なら (始まり, 終わり) の日付。年をまたぐ期間(12月〜1月など)にも対応する。"""
    for year in (today.year - 1, today.year):
        start = date(year, *s.start)
        end_year = year if s.end >= s.start else year + 1
        end = date(end_year, *s.end)
        if start <= today <= end:
            return start, end
    return None


def active_seasons(today: date) -> list[dict]:
    out = []
    for s in SEASONS:
        span = _in_season(s, today)
        if span:
            out.append({"id": f"season-{s.id}", "kind": "season", "title": s.title, "lead": s.lead,
                        "starts_on": span[0].isoformat(), "ends_on": span[1].isoformat(), "words": list(s.words),
                        "basis": "季節の定義(毎年同じ期間に出します)", "sources": [], "queries": [], "search_entry_html": None,
                        "researched_at": None})
    return out


# ---------- 流行の特集(Gemini + Google 検索) ----------
TREND_TTL = timedelta(hours=12)
TREND_RETRY_AFTER = timedelta(minutes=30)  # 調べられなかった(失敗・根拠なし)ときは、早めにもう一度調べる
TREND_DAYS = 7  # 流行の特集を出しておく日数(調べた日から)
_trend_lock = threading.Lock()
_trend: dict = {"features": [], "at": None, "running": False, "error": None}

# 出力を JSON だけにすると、Gemini は検索はしても出典(grounding_chunks)を1つも返さなかった(2026-12-12、5回中5回)。
# 文章で答えさせると出典と「どの文がどの出典に基づくか」(grounding_supports)が返った(2回中2回)。
# Vertex の説明書にも、出典は回答の文と結び付けて返すもので、結び付かない回は返らないとある。だから決まった形の文章で答えさせて読み取る。
TREND_PROMPT = """今日は {today} です。Google 検索で、日本でこの1〜2週間({month})に話題になっていて、
フリマ(中古品の売り買い)で探す人が増えそうな「もの」の流行を調べてください。
検索の言葉には「{month}」のように今の年月を入れ、{year}年より前の情報は使わないでください。
季節の行事(クリスマス・大掃除など)そのものではなく、検索で確かめられる話題にしてください。
3つ選び、次の形だけで書いてください(前置き・結び・太字は書かない):
【1】名前: 特集の名前(12字以内の一般的な言い方)
説明: なぜ今話題か。検索で確かめた事実だけを1〜2文で(フリマでの需要などの推測は書かない)
言葉: その流行の品そのものが出品されたときに商品名や説明に出てきそうな言葉を英語と日本語で4〜8個、「、」で区切る
(「ディズニー」「アニメ」「グッズ」のように、その流行と関係の無い品にも当たる広い言葉だけのものは入れない)
【2】名前: …(同じ形で【3】まで)
キャラクターや作品の名前を「言葉」に入れてもよいですが、「名前」は一般的な言い方にしてください。"""

_BLOCK = re.compile(r"【\s*\d+\s*】")


def _field(block: str, label: str) -> str:
    m = re.search(rf"{label}\s*[::]\s*(.+)", block)
    return re.sub(r"[*#]", "", m.group(1)).strip() if m else ""


def _parse_trends(text: str) -> list[dict]:
    """決まった形の文章から、流行を最大3つ読む。block は、出典と文を結び付けるために元の文章のまま持つ。"""
    text = text or ""
    starts = [m.start() for m in _BLOCK.finditer(text)][:4]
    out = []
    for n, start in enumerate(starts[:3]):
        end = starts[n + 1] if n + 1 < len(starts) else len(text)
        block = text[start:end]
        title, lead = _field(block, "名前")[:20], _field(block, "説明")[:120]
        words = [w.strip()[:30] for w in re.split(r"[、,,]", _field(block, "言葉")) if w.strip()][:8]
        if title and words:
            out.append({"title": title, "lead": lead, "words": words, "block": block, "span": (start, end)})
    return out


def _chunks(response) -> list[dict]:
    """Google 検索の根拠づけで Gemini が参照したページ(題名=サイト名と URL)。並びは grounding_supports の番号と同じ。"""
    for c in getattr(response, "candidates", None) or []:
        meta = getattr(c, "grounding_metadata", None)
        out = []
        for ch in getattr(meta, "grounding_chunks", None) or []:
            web = getattr(ch, "web", None)
            out.append({"title": getattr(web, "title", None) or getattr(web, "domain", None) or "",
                        "uri": getattr(web, "uri", None) or ""})
        return out
    return []


def _supports(response) -> list[tuple[str, list[int], int | None]]:
    """(根拠のある文, その文の出典の番号の並び, 回答の文章の中の位置(文字の番号。分からなければ None))。
    segment の start_index は回答の文章の中のバイトの位置。位置の文字が segment の文と合うときだけ使う
    (同じ文が2つの流行に出てきたとき、どちらの流行の文かを位置で見分けるため)。"""
    full = (getattr(response, "text", None) or "").encode("utf-8")
    out = []
    for c in getattr(response, "candidates", None) or []:
        meta = getattr(c, "grounding_metadata", None)
        for sp in getattr(meta, "grounding_supports", None) or []:
            seg = getattr(sp, "segment", None)
            text = getattr(seg, "text", None) or ""
            idx = list(getattr(sp, "grounding_chunk_indices", None) or [])
            if not (text.strip() and idx):
                continue
            pos = None
            b = getattr(seg, "start_index", None)
            if isinstance(b, int) and full[b:b + len(text.encode("utf-8"))].decode("utf-8", "ignore") == text:
                pos = len(full[:b].decode("utf-8", "ignore"))
            out.append((text.strip(), idx, pos))
        break
    return out


def _queries(response) -> list[str]:
    """Gemini が実際に Google で検索した言葉。"""
    out: list[str] = []
    for c in getattr(response, "candidates", None) or []:
        meta = getattr(c, "grounding_metadata", None)
        for q in getattr(meta, "web_search_queries", None) or []:
            if q and q not in out:
                out.append(str(q)[:60])
    return out[:6]


def _search_entry_html(response) -> str | None:
    """Google の決まりで、根拠づけした回答には「検索の候補」(Gemini が返す HTML)を一緒に出す。"""
    for c in getattr(response, "candidates", None) or []:
        sep = getattr(getattr(c, "grounding_metadata", None), "search_entry_point", None)
        html = getattr(sep, "rendered_content", None)
        if html:
            return html[:20000]
    return None


def _attach_sources(trends: list[dict], chunks: list[dict], supports: list[tuple[str, list[int], int | None]]) -> None:
    """流行ごとに、その流行の文(block の中の文)を支える出典だけを付ける。
    説明は、出典に結び付いた文だけを残す(「フリマでも需要が高まっています」のような推測の文は落とす)。
    出典が1つも無い流行は、説明の文(事実の言い切り)を出さない。"""
    for t in trends:
        lo, hi = t.get("span", (None, None))
        own = [(text, ids) for text, ids, pos in supports
               if (lo <= pos < hi if pos is not None and lo is not None else _norm(text) and _norm(text) in _norm(t["block"]))]
        kept = [x for x in _sentences(t["lead"]) if _supporting(x, own)]
        idx: list[int] = []
        for x in kept:
            for i in _supporting(x, own):
                if i not in idx:
                    idx.append(i)
        t["sources"] = [chunks[i] for i in idx if 0 <= i < len(chunks) and chunks[i]["uri"]][:4]
        t["lead"] = "".join(kept) if t["sources"] else ""


def _sentences(text: str) -> list[str]:
    return [x for x in re.findall(r"[^。!?!?]+[。!?!?]?", text or "") if x.strip()]


def _norm(text: str) -> str:
    """比べるための形:前の「説明:」と、空白・文の終わりの記号を外す。"""
    text = re.sub(r"^\s*説明\s*[::]\s*", "", text or "")
    return re.sub(r"[\s。!?!?]+", "", text)


def _supporting(sentence: str, supports: list[tuple[str, list[int]]]) -> list[int]:
    """文全体が、出典に結び付いた範囲(segment)の中に入っているときだけ、その出典の番号を返す。
    segment が文の一部しか覆っていないとき(文の残りに根拠が無い)は、その文を出典つきと見なさない。"""
    core = _norm(sentence)
    out: list[int] = []
    if not core:
        return out
    for text, ids in supports:
        if core in _norm(text):
            out += [i for i in ids if i not in out]
    return out


def research_trends(now: datetime | None = None) -> list[dict]:
    """Gemini に Google 検索で流行を調べさせ、期間限定の特集にする。失敗・検索の記録なしなら空のリスト。"""
    from app.services import ai
    client = ai._gemini()
    if client is None:
        return []
    from google.genai import types
    now = now or datetime.now(JST)
    prompt = TREND_PROMPT.format(today=now.strftime("%Y年%m月%d日"), month=now.strftime("%Y年%m月"), year=now.year)
    # temperature 1.0:Google が根拠づけで勧める値(2026-12-12 の試しでは 0.3 でも出典は返った)
    r = client.models.generate_content(
        model=settings.gemini_model, contents=prompt,
        config=types.GenerateContentConfig(tools=[types.Tool(google_search=types.GoogleSearch())], temperature=1.0))
    trends, queries = _parse_trends(getattr(r, "text", "") or ""), _queries(r)
    if not queries:  # 検索の記録が無い = 検索で確かめていない。特集は出さない
        log.warning("trend research returned no grounding; skip")
        return []
    _attach_sources(trends, _chunks(r), _supports(r))
    entry = _search_entry_html(r)
    start = now.date()
    end = start + timedelta(days=TREND_DAYS - 1)  # ends_on はその日をふくむので、7 日間 = 調べた日 + 6 日
    return [{"id": f"trend-{start.strftime('%Y%m%d')}-{i}", "kind": "trend", "title": t["title"], "lead": t["lead"],
             "starts_on": start.isoformat(), "ends_on": end.isoformat(), "words": t["words"],
             "basis": "AI(Gemini)が Google 検索で調べた流行", "sources": t["sources"], "queries": queries,
             "search_entry_html": entry, "researched_at": now.isoformat(timespec="minutes")}
            for i, t in enumerate(trends)]


def _refresh_job() -> None:
    try:
        features = research_trends()
        with _trend_lock:
            _trend.update(features=features, at=datetime.now(JST), error=None if features else "no_trends")
    except Exception as e:  # 流行が取れなくても、ほかの特集は出す
        log.warning("trend research failed: %r", e)
        with _trend_lock:
            _trend.update(at=datetime.now(JST), error="failed")
    finally:
        with _trend_lock:
            _trend["running"] = False


def trend_features(now: datetime | None = None, wait: float = 0.0) -> tuple[list[dict], str]:
    """流行の特集と状態("ready" | "pending" | "unavailable")。
    古ければ裏で作り直しを始め、手元にある分をすぐ返す(画面を待たせない)。wait 秒まではできあがりを待つ。"""
    now = now or datetime.now(JST)
    from app.services import ai
    if not ai._configured():
        return [], "unavailable"
    with _trend_lock:
        ttl = TREND_RETRY_AFTER if _trend["error"] else TREND_TTL
        stale = _trend["at"] is None or now - _trend["at"] > ttl
        start = stale and not _trend["running"]
        if start:
            _trend["running"] = True
    if start:
        th = threading.Thread(target=_refresh_job, daemon=True, name="trend-research")
        th.start()
        if wait > 0:
            th.join(wait)
    with _trend_lock:
        today = now.date().isoformat()
        live = [f for f in _trend["features"] if f["starts_on"] <= today <= f["ends_on"]]
        if live:
            return live, "ready"
        return [], "pending" if _trend["running"] else "unavailable"


def limited_features(now: datetime | None = None, wait: float = 0.0) -> tuple[list[dict], str]:
    """今出している期間限定の特集(流行が先、季節があと)と、流行の特集の状態。"""
    now = now or datetime.now(JST)
    trends, status = trend_features(now, wait)
    return trends + active_seasons(now.date()), status


def find_limited(feature_id: str, now: datetime | None = None) -> dict | None:
    features, _ = limited_features(now)
    return next((f for f in features if f["id"] == feature_id), None)


def genre(slug: str) -> Genre | None:
    return _BY_SLUG.get(slug)
