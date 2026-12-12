"""ジャンル特集と期間限定の特集の API。分け方は app/services/genres.py(言葉の規則。Gemini は呼ばない)。"""
from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import schemas as S
from app.db import get_db
from app.errors import NotFound
from app.models.entities import ON_SALE, Item
from app.repositories import items as items_repo
from app.services import genres as G

router = APIRouter(tags=["genres"])

# 分ける対象は販売中の新しい順にこの件数まで(一覧を開くたびに全件を読むので、上限を置く)
SCAN_LIMIT = 3000
# 商品の文章は出品のあとで変わらないので、分けた結果を商品の ID ごとに覚えておく(毎回の正規表現を省く)
_cache: dict[str, dict] = {}


def _rows(db: Session):
    return db.execute(select(Item.id, Item.title, Item.description, Item.category).where(Item.status == ON_SALE)
                      .order_by(Item.created_at.desc(), Item.id).limit(SCAN_LIMIT)).all()


def _classified(db: Session) -> list[tuple[str, str, str, dict]]:
    out = []
    for r in _rows(db):
        if r.id not in _cache:
            _cache[r.id] = G.classify(r.title, r.description, r.category)
        out.append((r.id, r.title, r.description, _cache[r.id]))
    return out


def _page(db: Session, hits: list[tuple[str, dict]], limit: int, offset: int) -> dict:
    """(商品 ID, 根拠) の並びから1ページ分の商品を読み、根拠を付けて返す。"""
    page = hits[offset:offset + limit]
    items = {i.id: i for i in db.scalars(select(Item).where(Item.id.in_([h[0] for h in page]))).all()}
    counts = items_repo.like_counts(db, list(items))
    out = []
    for item_id, reason in page:
        if item_id in items:
            out.append({**S.to_summary(items[item_id], counts.get(item_id, 0)).model_dump(mode="json"), "genre_reason": reason})
    return {"items": out, "total": len(hits)}


@router.get("/genres")
def list_genres(db: Session = Depends(get_db)):
    """常設のジャンルの件数と、今出している期間限定の特集。流行の特集は裏で調べるので、初回は status が pending のことがある。"""
    rows = _classified(db)
    counts = {slug: 0 for slug in G.GENRE_SLUGS}
    for *_, cls in rows:
        for slug in cls:
            counts[slug] += 1
    limited, trend_status = G.limited_features()
    # 一覧には「検索の候補」の HTML を入れない(大きいので、特集のページだけで返す)。覚えてある特集は書き換えずに写しを作る
    limited = [{**{k: v for k, v in f.items() if k != "search_entry_html"},
                "count": sum(1 for _, t, d, _c in rows if G.matches_words(t, d, f["words"]))} for f in limited]
    return {"genres": [{"slug": s, "count": counts[s]} for s in G.GENRE_SLUGS], "limited": limited,
            "trend_status": trend_status}


@router.get("/genres/{slug}/items")
def genre_items(slug: str, limit: int = Query(default=24, ge=1, le=100), offset: int = Query(default=0, ge=0),
                db: Session = Depends(get_db)):
    if not G.genre(slug):
        raise NotFound("ジャンルが見つかりません", "genre_not_found")
    hits = [(item_id, cls[slug]) for item_id, _t, _d, cls in _classified(db) if slug in cls]
    return _page(db, hits, limit, offset)


@router.get("/features/{feature_id}/items")
def feature_items(feature_id: str, limit: int = Query(default=24, ge=1, le=100), offset: int = Query(default=0, ge=0),
                  db: Session = Depends(get_db)):
    """期間限定の特集の商品。期間が終わった特集は 404(一覧からも消える)。"""
    f = G.find_limited(feature_id)
    if not f:
        raise NotFound("この特集は終了しました", "feature_not_found")
    hits = []
    for item_id, t, d, _c in _classified(db):
        w = G.matches_words(t, d, f["words"])
        if w:
            hits.append((item_id, {"source": "feature", "word": w}))
    return {**_page(db, hits, limit, offset), "feature": f}
