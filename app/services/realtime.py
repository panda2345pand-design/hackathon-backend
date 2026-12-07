"""WebSocket でつながっている画面へ、出来事をすぐ届ける(つながっている人の一覧と、commit の後に送る仕組み)。

決まり:
- 送るのは「新しいお知らせがある」という合図だけ。中身は画面が今までどおり GET /me/notifications で読む。
  合図が届かなくても(切れていた・台が分かれた)、画面は 30 秒ごとの取りに行きで追いつく。
- DB に commit できた後にだけ送る。rollback した出来事は送らない(まだ確定していない出来事を知らせない)。
- つながっている人の一覧は、このプロセスのメモリの中だけにある。Cloud Run のインスタンスが 2 台以上になると、
  別の台につながっている人には届かない(いまの本番は最大 1 台。README「正直な限界」)。
"""
import asyncio
import logging
import threading
from dataclasses import dataclass, field

from sqlalchemy import event
from sqlalchemy.orm import Session

log = logging.getLogger(__name__)

# 同時につなげる数の上限。Cloud Run は WebSocket 1 本を「処理中のリクエスト 1 つ」と数える(本番は 1 台・同時 80 まで)。
# WebSocket だけで枠を使い切ると、ふつうの API が通らなくなるので、残りを API のために空けておく。
# 上限を超えた画面は 30 秒ごとの取りに行きで動く(機能は止まらない)
MAX_CONNECTIONS = 50
QUEUE_SIZE = 100  # 1 本の接続にためておける合図の数。あふれた分は捨てる(画面は取りに行きで追いつく)

_PENDING = "realtime_pending"  # Session.info のキー。commit を待っている合図をここにためる


@dataclass(eq=False)
class Connection:
    """WebSocket 1 本ぶん。合図は queue に入れ、ルーターがそこから取り出して送る(送る係を 1 つにするため)。"""
    user_id: str
    loop: asyncio.AbstractEventLoop
    queue: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=QUEUE_SIZE))

    def put(self, message: dict) -> None:
        """イベントループの上で呼ぶ。"""
        try:
            self.queue.put_nowait(message)
        except asyncio.QueueFull:
            pass


class Hub:
    """つながっている人の一覧。publish は、どのスレッドから呼んでもよい。

    なぜスレッドを気にするか:API の処理(def の関数)は別スレッドで動き、WebSocket はイベントループの上で動く。
    commit したスレッドから WebSocket に直接は書けないので、イベントループに「この合図を queue に入れて」と頼む。
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._by_user: dict[str, set[Connection]] = {}
        self._count = 0

    def connect(self, user_id: str) -> Connection | None:
        """イベントループの上で呼ぶ。上限に達していたら None。"""
        connection = Connection(user_id, asyncio.get_running_loop())
        with self._lock:
            if self._count >= MAX_CONNECTIONS:
                return None
            self._by_user.setdefault(user_id, set()).add(connection)
            self._count += 1
        return connection

    def disconnect(self, connection: Connection) -> None:
        with self._lock:
            connections = self._by_user.get(connection.user_id)
            if not connections or connection not in connections:
                return
            connections.discard(connection)
            self._count -= 1
            if not connections:
                del self._by_user[connection.user_id]

    def publish(self, user_id: str, message: dict) -> int:
        """この人のすべての接続に合図を渡す。渡した接続の数を返す(つながっていなければ 0)。"""
        with self._lock:
            connections = list(self._by_user.get(user_id, ()))
        sent = 0
        for connection in connections:
            try:
                connection.loop.call_soon_threadsafe(connection.put, message)
                sent += 1
            except RuntimeError:  # イベントループがもう閉じている
                self.disconnect(connection)
        return sent

    def count(self) -> int:
        with self._lock:
            return self._count


hub = Hub()


def publish_after_commit(db: Session, user_id: str, message: dict) -> None:
    """このセッションが commit できたら、user_id の画面に message を送る。rollback したら送らない。"""
    db.info.setdefault(_PENDING, []).append((user_id, message))


@event.listens_for(Session, "after_commit")
def _send_pending(session: Session) -> None:
    for user_id, message in session.info.pop(_PENDING, []):
        try:
            hub.publish(user_id, message)
        except Exception:  # 保存はもう済んでいる。送れなくても、API の応答は失敗にしない
            log.exception("realtime publish failed")


@event.listens_for(Session, "after_rollback")
def _drop_pending(session: Session) -> None:
    session.info.pop(_PENDING, None)
