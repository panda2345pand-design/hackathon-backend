"""AI インタビュー(POST /ai/story)の入力と出力の形。
入力に価格の項目は無い。min_price・max_price・price などを送ると 422(extra="forbid")。出品者の最低価格をこの機能に持ち込ませない。"""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.services.ai_story import ANSWER_MAX_CHARS, EXTRA_QUESTION_MAX_CHARS

QuestionId = Literal["why", "use", "weak", "pass", "extra"]


class StoryAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: QuestionId
    text: str = Field(default="", max_length=ANSWER_MAX_CHARS)  # 空でよい(どの質問も飛ばしてよい)


class StoryIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=1, max_length=100)
    category: str | None = Field(default=None, max_length=80)
    condition: str | None = Field(default=None, max_length=40)
    brand: str | None = Field(default=None, max_length=80)
    answers: list[StoryAnswer] = Field(min_length=1, max_length=5)
    # answers に extra があるときだけ必須(前の返事の follow_up.text)。extra が無いときは使わない
    extra_question: str | None = Field(default=None, max_length=EXTRA_QUESTION_MAX_CHARS)

    @model_validator(mode="after")
    def _check_answers(self):
        ids = [a.id for a in self.answers]
        if len(ids) != len(set(ids)):
            raise ValueError("answers の id が重複しています")
        if not any(a.text.strip() for a in self.answers):
            raise ValueError("答えが 1 つもありません")
        if "extra" in ids and not (self.extra_question or "").strip():
            raise ValueError("extra に答えるときは extra_question が必要です")
        return self


class StorySentence(BaseModel):
    model_config = ConfigDict(populate_by_name=True)
    text: str
    from_: list[str] = Field(alias="from")  # 根拠にした答えの id


class StoryFollowUp(BaseModel):
    text: str


class StoryOut(BaseModel):
    sentences: list[StorySentence]
    story: str
    follow_up: StoryFollowUp | None
    dropped: int
    excluded_money: bool
    excluded_contact: bool
    source: str  # gemini | fallback
