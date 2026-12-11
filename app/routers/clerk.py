"""AI 専属店員。ログインなしで使える(商品ページを見ているだれでも)。そのかわり、IP ごとに回数を制限する(Gemini の料金を守る)。"""
from collections import deque
import threading
import time

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.db import get_db
from app.errors import TooManyRequests, Unprocessable
from app.schemas.clerk import ClerkIn, ClerkOut
from app.services import ai_clerk
from app.services import items as items_service

router = APIRouter(tags=["ai-clerk"])


class IpRateLimit:
    """IP ごとに「window 秒のあいだに limit 回まで」。サーバーのメモリに持つだけ(Cloud Run のインスタンスごと。デモには十分)。"""

    def __init__(self, limit: int, window: float):
        self.limit, self.window = limit, window
        self._hits: dict[str, deque] = {}
        self._lock = threading.Lock()

    def hit(self, key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            q = self._hits.setdefault(key, deque())
            while q and now - q[0] > self.window:
                q.popleft()
            if len(q) >= self.limit:
                return False
            q.append(now)
            return True

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


limiter = IpRateLimit(limit=12, window=60.0)


def client_ip(request: Request) -> str:
    """Cloud Run の前の Google のロードバランサーは、X-Forwarded-For の最後に接続元の IP を足す。
    先頭は利用者が自由に書けるので、最後の値を使う。ヘッダーが無ければ接続元(ローカル・テスト)。"""
    fwd = request.headers.get("x-forwarded-for")
    if fwd:
        return fwd.split(",")[-1].strip()
    return request.client.host if request.client else "unknown"


@router.post("/items/{item_id}/ai-clerk", response_model=ClerkOut)
def ai_clerk_reply(item_id: str, body: ClerkIn, request: Request, db: Session = Depends(get_db)):
    item = items_service.get(db, item_id)  # 無ければ 404
    if body.mode == ai_clerk.QA and not body.question.strip():
        raise Unprocessable("質問を入力してください", "question_required")
    if not limiter.hit(client_ip(request)):
        raise TooManyRequests("AI 専属店員への質問が多すぎます。1 分ほど待ってからお試しください", "too_many_clerk_requests")
    view, market = ai_clerk.public_view(item), ai_clerk.market(item)
    db.rollback()  # Gemini を待つ数秒のあいだ、読み取りのトランザクションを開けたままにしない
    return ai_clerk.respond(view, market, body.mode, body.question)
