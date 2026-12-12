"""ジャンル特集と期間限定の特集。

常設のジャンル(約10)は、商品名・説明・カテゴリに出てくる言葉の規則で分ける(Gemini は使わない)。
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
import json
import logging
import re
import threading

from app.config import settings

log = logging.getLogger(__name__)
JST = timezone(timedelta(hours=9))


@dataclass(frozen=True)
class Genre:
    slug: str
    words: tuple[str, ...]  # 商品名・説明に出てきたら入れる言葉(英語は単語の区切りで、日本語は部分一致で探す)
    categories: tuple[str, ...] = ()  # このカテゴリの商品は言葉が無くても入れる(カテゴリとジャンルがほぼ同じものだけ)


GENRES: tuple[Genre, ...] = (
    Genre("kawaii", ("cute", "kawaii", "pink", "plush", "plushie", "bow", "ribbon", "heart", "bunny", "kitty", "pastel",
                     "sanrio", "squishmallow", "lace", "frill", "sweet", "candy", "かわいい", "可愛い", "ピンク", "ぬいぐるみ",
                     "リボン", "パステル", "ハート", "うさぎ", "フリル")),
    Genre("retro", ("retro", "vintage", "antique", "70s", "80s", "90s", "1970s", "1980s", "1990s", "cassette", "vinyl",
                    "record", "polaroid", "film camera", "walkman", "game boy", "gameboy", "nintendo 64", "super nintendo",
                    "famicom", "typewriter", "レトロ", "昭和", "平成", "カセット", "レコード", "ブラウン管", "ファミコン", "アンティーク"),
          ("Vintage & collectibles",)),
    Genre("outdoor", ("outdoor", "camping", "camp", "tent", "hiking", "trail", "fishing", "backpack", "lantern", "climbing",
                      "kayak", "bike", "cycling", "golf", "patagonia", "north face", "columbia", "coleman",
                      "アウトドア", "キャンプ", "登山", "釣り", "テント", "ランタン"),
          ("Sports & outdoors", "Garden & Outdoor")),
    Genre("oshi", ("anime", "manga", "figure", "figurine", "funko", "pokemon", "one piece", "tcg", "trading card", "photocard",
                   "kpop", "k-pop", "bts", "idol", "acrylic stand", "keychain", "promo", "psa", "推し", "グッズ", "アクスタ",
                   "トレカ", "缶バッジ", "フィギュア", "アニメ", "ライブ"),
          ("Toys & Collectibles",)),
    Genre("study", ("textbook", "textbooks", "notebook", "planner", "journal", "calculator", "pen", "pens", "pencil",
                    "study", "exam", "workbook", "dictionary", "stationery", "参考書", "問題集", "教科書", "受験", "文房具",
                    "ノート", "辞書", "英検", "単語帳"),
          ("Books", "Office")),
    Genre("minimal", ("minimal", "minimalist", "simple", "plain", "basic", "neutral", "linen", "muji",
                      "storage", "organizer", "シンプル", "無地", "無印", "ミニマル", "リネン", "収納")),
    Genre("street", ("sneaker", "sneakers", "jordan", "yeezy", "dunk", "air max", "supreme", "stussy", "hoodie", "graphic tee",
                     "skate", "skateboard", "streetwear", "snapback", "cargo", "oversized", "bape", "ストリート", "スニーカー",
                     "パーカー", "スケボー")),
    Genre("wa", ("japanese", "japan", "kimono", "yukata", "obi", "matcha", "tea set", "teapot", "sake", "bonsai", "origami",
                 "furoshiki", "noren", "chopsticks", "和", "着物", "浴衣", "帯", "陶器", "漆", "手ぬぐい", "風呂敷", "抹茶", "茶器",
                 "こけし", "和柄")),
    Genre("gadget", ("iphone", "ipad", "macbook", "airpods", "laptop", "headphones", "earbuds", "speaker", "camera", "lens",
                     "drone", "smartwatch", "apple watch", "kindle", "switch", "playstation", "xbox", "keyboard", "mouse",
                     "charger", "multimeter", "ガジェット", "イヤホン", "カメラ", "レンズ", "スマホ", "タブレット"),
          ("Electronics",)),
    Genre("furugi", ("vintage tee", "vintage shirt", "denim", "levi", "levis", "levi's", "y2k", "thrift", "flannel",
                     "cardigan", "jacket", "corduroy", "band tee", "carhartt", "ralph lauren", "polo", "古着", "デニム",
                     "ヴィンテージ", "ビンテージ", "ジャケット", "カーディガン")),
)
GENRE_SLUGS = tuple(g.slug for g in GENRES)
_BY_SLUG = {g.slug: g for g in GENRES}


def _pattern(word: str) -> re.Pattern:
    """英数字の言葉は単語の区切りで探す(「bow」が「elbow」に当たらないように)。日本語は部分一致。"""
    if re.fullmatch(r"[a-z0-9' .\-]+", word):
        return re.compile(r"(?<![a-z0-9])" + re.escape(word) + r"(?![a-z0-9])")
    return re.compile(re.escape(word))


_PATTERNS = {g.slug: [(w, _pattern(w)) for w in g.words] for g in GENRES}


def classify(title: str, description: str | None, category: str | None) -> dict[str, dict]:
    """商品が入るジャンルと、その根拠。{slug: {"source": "title"|"description"|"category", "word": 言葉}}。
    根拠は「商品名」→「説明」→「カテゴリ」の順に、最初に見つかった1つだけ返す(画面に小さく出す)。"""
    t, d = (title or "").lower(), (description or "").lower()
    out: dict[str, dict] = {}
    for g in GENRES:
        for source, text in (("title", t), ("description", d)):
            hit = next((w for w, p in _PATTERNS[g.slug] if p.search(text)), None)
            if hit:
                out[g.slug] = {"source": source, "word": hit}
                break
        else:
            if category and category in g.categories:
                out[g.slug] = {"source": "category", "word": category}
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
                        "basis": "季節の定義(毎年同じ期間に出します)", "sources": [], "queries": [],
                        "researched_at": None})
    return out


# ---------- 流行の特集(Gemini + Google 検索) ----------
TREND_TTL = timedelta(hours=12)
TREND_RETRY_AFTER = timedelta(minutes=30)  # 調べられなかった(失敗・根拠なし)ときは、早めにもう一度調べる
TREND_DAYS = 7  # 流行の特集を出しておく日数(調べた日から)
_trend_lock = threading.Lock()
_trend: dict = {"features": [], "at": None, "running": False, "error": None}

TREND_PROMPT = """今日は {today} です。Google 検索で、日本で今(この1〜2週間)話題になっていて、フリマ(中古品の売り買い)で
探す人が増えそうな「もの」の流行を調べてください。季節の行事(クリスマス・大掃除など)ではなく、検索で確かめられる流行にしてください。
3つ選び、次の JSON だけを出力してください(前後に文章を書かない):
{{"trends": [{{"title": "特集の名前(12字以内)", "lead": "なぜ今これが流行っているか(検索で確かめた事実だけ、50字以内)",
  "words": ["商品名や説明に出てきそうな言葉を英語と日本語で 4〜8 個(例: \\"film camera\\", \\"フィルムカメラ\\")"]}}]}}
キャラクターや作品の名前を言葉に入れてもよいですが、特集の名前は一般的な言い方にしてください。"""


def _parse_trends(text: str) -> list[dict]:
    m = re.search(r"\{.*\}", text or "", re.S)
    if not m:
        return []
    try:
        data = json.loads(m.group(0))
    except ValueError:
        return []
    out = []
    for t in (data.get("trends") or [])[:3]:
        if not isinstance(t, dict):
            continue
        title, lead = str(t.get("title") or "").strip()[:20], str(t.get("lead") or "").strip()[:80]
        words = [str(w).strip()[:30] for w in (t.get("words") or []) if str(w).strip()][:8]
        if title and words:
            out.append({"title": title, "lead": lead, "words": words})
    return out


def _sources(response) -> list[dict]:
    """Google 検索の根拠づけで Gemini が参照したページ(題名と URL)。"""
    out, seen = [], set()
    for c in getattr(response, "candidates", None) or []:
        meta = getattr(c, "grounding_metadata", None)
        for ch in getattr(meta, "grounding_chunks", None) or []:
            web = getattr(ch, "web", None)
            uri, title = getattr(web, "uri", None), getattr(web, "title", None)
            if uri and uri not in seen:
                seen.add(uri)
                out.append({"title": title or uri, "uri": uri})
    return out[:6]


def _queries(response) -> list[str]:
    """Gemini が実際に Google で検索した言葉。出典の URL が返らない回もあるので、検索した事実はこちらで示す。"""
    out: list[str] = []
    for c in getattr(response, "candidates", None) or []:
        meta = getattr(c, "grounding_metadata", None)
        for q in getattr(meta, "web_search_queries", None) or []:
            if q and q not in out:
                out.append(str(q)[:60])
    return out[:6]


def research_trends(now: datetime | None = None) -> list[dict]:
    """Gemini に Google 検索で流行を調べさせ、期間限定の特集にする。失敗・出典なしなら空のリスト。"""
    from app.services import ai
    client = ai._gemini()
    if client is None:
        return []
    from google.genai import types
    now = now or datetime.now(JST)
    r = client.models.generate_content(
        model=settings.gemini_model, contents=TREND_PROMPT.format(today=now.strftime("%Y年%m月%d日")),
        config=types.GenerateContentConfig(tools=[types.Tool(google_search=types.GoogleSearch())], temperature=0.3))
    trends, sources, queries = _parse_trends(getattr(r, "text", "") or ""), _sources(r), _queries(r)
    if not sources and not queries:  # 出典も検索の記録も無い = 検索で確かめていない。根拠の無い特集は出さない
        log.warning("trend research returned no grounding; skip")
        return []
    start = now.date()
    end = start + timedelta(days=TREND_DAYS - 1)  # ends_on はその日をふくむので、7 日間 = 調べた日 + 6 日
    return [{"id": f"trend-{start.strftime('%Y%m%d')}-{i}", "kind": "trend", "title": t["title"], "lead": t["lead"],
             "starts_on": start.isoformat(), "ends_on": end.isoformat(), "words": t["words"],
             "basis": "AI(Gemini)が Google 検索で調べた流行", "sources": sources, "queries": queries,
             "researched_at": now.isoformat(timespec="minutes")} for i, t in enumerate(trends)]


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
