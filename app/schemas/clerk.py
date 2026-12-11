"""AI 専属店員(POST /items/{id}/ai-clerk)の入力と出力の形。"""
from typing import Literal

from pydantic import BaseModel, Field

from app.services.ai_clerk import QUESTION_MAX_CHARS


class ClerkIn(BaseModel):
    # pitch = 実演販売のひとこと(question は空でよい)/ qa = 買い手の質問に即答(question は必須)
    mode: Literal["qa", "pitch"] = "qa"
    question: str = Field(default="", max_length=QUESTION_MAX_CHARS)


class ClerkOut(BaseModel):
    reply: str
    highlights: list[str]
    disclaimer: str
    source: str  # gemini | fallback
