from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app import schemas as S
from app.auth import current_user
from app.db import get_db
from app.models.entities import User
from app.services import ai, ml_gateway, negotiation_preview, negotiation_report, negotiation_rule
from app.schemas.story import StoryIn, StoryOut
from app.services import ai_story
from app.services import images as images_service
from app.services import items as items_service
from app.schemas.appraisal import AppraisePhotoIn, AppraisePhotoOut, BundlePriceIn, BundlePriceOut
from app.services import ai_appraisal, bundle_rule

router = APIRouter(prefix="/ai", tags=["ai"])


@router.post("/describe")
def describe(body: S.DescribeIn, _: User = Depends(current_user)):
    return ai.describe(body.title, body.category, body.condition, body.brand, body.keywords)


@router.post("/price")
def price(body: S.PriceIn, _: User = Depends(current_user)):
    return ml_gateway.predict_price(body.title, body.category, body.brand, body.condition)


@router.post("/check")
def check(body: S.CheckIn, _: User = Depends(current_user)):
    return ai.check(body.title, body.description, body.category)


@router.post("/negotiate")
def negotiate(body: S.NegotiateIn, _: User = Depends(current_user), db: Session = Depends(get_db)):
    item = items_service.get(db, body.item_id)
    return ai.negotiate(item.title, item.price, item.predicted_price, body.amount)


@router.post("/negotiation-preview", response_model=S.NegotiationPreviewOut)
def preview_negotiation(body: S.NegotiationPreviewIn):
    """規則の試し台。ログインなし。本番と同じ規則の関数で交渉を流すだけで、DB にも Gemini にも触らない。"""
    return negotiation_preview.run(body.list_price, body.min_price, body.max_price, body.pace)


@router.post("/describe-image")
def describe_image(body: S.DescribeImageIn, _: User = Depends(current_user), db: Session = Depends(get_db)):
    image = images_service.get(db, body.image_id)
    return ai.describe_image(image.data, image.content_type, ml_gateway.category_choices(), ml_gateway.condition_choices())


@router.post("/appraise-photo", response_model=AppraisePhotoOut)
def appraise_photo(body: AppraisePhotoIn, _: User = Depends(current_user), db: Session = Depends(get_db)):
    """写真 1 枚から品(最大 6 品)を見つける。Gemini は品と名前だけ、目安は独自の予測モデル、セット価格は公開の規則。"""
    image = images_service.get(db, body.image_id)
    return ai_appraisal.appraise(image.data, image.content_type, ml_gateway.category_choices(),
                                 ml_gateway.condition_choices())


@router.post("/bundle-price", response_model=BundlePriceOut)
def bundle_price(body: BundlePriceIn, _: User = Depends(current_user)):
    """セット価格の規則だけ(AI を使わない)。画面は品のチェックを変えるたびにこれを呼ぶ(規則を画面に二重に書かない)。"""
    return bundle_rule.bundle_price(body.prices)


@router.post("/attention")
def attention(_: S.AttentionIn):
    """いいねされやすさ(2本目の教師あり学習)。モデルは精度が基準に届かず載せていないので、いつも「無い」と返す。
    入口だけ残してあるのは、画面がこの返り値を見て欄を出さない、という動きにできるようにするため。"""
    return {"available": False}


@router.get("/info")
def info():
    """透明化:どの AI が何で動いているか(フロントの「AI のしくみ」ページ用)。"""
    from app.config import settings
    ml = {**ml_gateway.model_info(), "attention": dict(ml_gateway.ATTENTION_UNAVAILABLE)}
    # AI 同士の価格交渉:決め方の文と、規則のシミュレーションの成績(直す前 / 直した後)
    negotiation = {"rule": negotiation_rule.rule_text(), "simulation": negotiation_report.summary(),
                   "paces": negotiation_rule.pace_options()}
    return {"gemini": {"connected": ai._gemini() is not None, "model": settings.gemini_model}, "ml": ml,
            "negotiation": negotiation}


@router.post("/story", response_model=StoryOut)
def story(body: StoryIn, _: User = Depends(current_user)):
    """AI インタビュー:出品者の答えから「出品者に聞きました」の紹介文を作る。DB は変えない(承認したら画面が説明欄に足す)。"""
    answers = [{"id": a.id, "text": a.text} for a in body.answers]
    return ai_story.build(body.title, body.category, body.condition, body.brand, answers, body.extra_question,
                          body.extra_question2)
