"""写真でまとめて査定(POST /ai/appraise-photo)と、セット価格の規則(POST /ai/bundle-price)の入力と出力の形。
出品者の最低価格(min_price)は、どちらの入力にも出力にも項目が無い。"""
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from app.services.bundle_rule import MAX_ITEMS, MIN_ITEMS

Price = Annotated[int, Field(ge=1, le=9_999_999, strict=True)]


class AppraisePhotoIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    image_id: str = Field(min_length=1, max_length=36)


class BundlePriceIn(BaseModel):
    """単品の目安の並び。2〜10 件、どれも 1〜9,999,999 の整数(strict:"5000" や 5000.0 は受け付けない)。"""
    model_config = ConfigDict(extra="forbid")
    prices: list[Price] = Field(min_length=MIN_ITEMS, max_length=MAX_ITEMS)


class BundlePriceOut(BaseModel):
    count: int
    sum: int
    discount_rate: float
    price: int | None
    discount: int | None
    rule_text: str
    mixed_warning: bool
    mixed_note: str | None


class Estimate(BaseModel):
    """POST /ai/price と同じ形(ml_gateway.predict_price の返り値をそのまま返すので、知らない項目も落とさない)。"""
    model_config = ConfigDict(extra="allow")
    available: bool
    predicted_price: int | None = None
    low: int | None = None
    high: int | None = None
    currency: str = "JPY"
    basis: list[dict] = []
    model: dict | None = None


class AppraisedItem(BaseModel):
    index: int
    title: str
    title_en: str | None
    category: str | None
    condition: str | None
    brand: str | None
    box: list[int] | None  # [ymin, xmin, ymax, xmax]。写真の高さ・幅を 1000 としたときの整数
    estimate: Estimate


class AppraisePhotoOut(BaseModel):
    available: bool
    source: str  # gemini | fallback
    reason: str | None  # no_gemini | no_answer | no_items
    items: list[AppraisedItem]
    excluded_count: int
    bundle: BundlePriceOut | None
    bundle_note: str | None
    data_note: str
