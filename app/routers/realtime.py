"""WebSocket の入口(コントローラー層)。お知らせができた合図を、つながっている本人の画面へすぐ届ける。

流れ:つなぐ → 画面が最初のメッセージでトークンを送る → 検証できたら {"type": "ready"} → 以後、合図を送る。
- トークンを URL に入れない理由:URL はサーバーやプロキシのログに残る。ブラウザの WebSocket は Authorization ヘッダーを付けられないので、
  最初のメッセージで受け取る。
- だれに何を送るか・commit の後に送る仕組みは app/services/realtime.py。ここは受け渡しだけ。
"""
import json
import logging
import re

import anyio
from fastapi import APIRouter, WebSocket
from starlette.concurrency import run_in_threadpool

from app import auth
from app.config import settings
from app.errors import AppError
from app.services import realtime

log = logging.getLogger(__name__)
router = APIRouter(tags=["realtime"])

AUTH_TIMEOUT_SECONDS = 10  # つないでからトークンが届くまで待つ時間。認証しない接続を置きっぱなしにさせない
MAX_MESSAGE_CHARS = 8192  # 画面から届くメッセージの長さの上限(Firebase のトークンは 1,000〜2,000 字ほど)

# 切るときの番号(4000 番台はアプリが自由に決めてよい範囲)。画面はこの番号で、つなぎ直すまでの待ち方を変える
CLOSE_UNAUTHORIZED = 4401  # トークンが無い・正しくない・時間切れ・利用者登録がまだ
CLOSE_TOO_MANY = 4429  # サーバー全体の同時接続の上限に達している


def _origin_allowed(origin: str | None) -> bool:
    """CORS の設定と同じ決まりで、つないできたページの出どころを確かめる(CORS のミドルウェアは WebSocket には効かない)。
    Origin が無い接続(ブラウザ以外。テストやコマンド)は通す。どちらにしても、トークンが無ければ何も届かない。"""
    if not origin:
        return True
    allowed = settings.cors_origin_list
    if "*" in allowed or origin in allowed:
        return True
    return bool(settings.cors_origin_regex and re.fullmatch(settings.cors_origin_regex, origin))


async def _receive_json(websocket: WebSocket) -> dict | None:
    """画面からのメッセージを 1 つ読む。切れたら None。JSON の object でなければ空の dict。"""
    message = await websocket.receive()
    if message["type"] == "websocket.disconnect":
        return None
    text = message.get("text")
    if not text or len(text) > MAX_MESSAGE_CHARS:
        return {}
    try:
        data = json.loads(text)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


async def _authenticate(websocket: WebSocket) -> str | None:
    """最初のメッセージ {"type": "auth", "token": "…"} から利用者の id を決める。だめなら None。"""
    first = None
    with anyio.move_on_after(AUTH_TIMEOUT_SECONDS):  # 時間内に届かなければ first は None のまま
        first = await _receive_json(websocket)
    token = (first or {}).get("token")
    if (first or {}).get("type") != "auth" or not isinstance(token, str) or not token:
        return None
    try:
        return await run_in_threadpool(auth.user_id_from_token, token)
    except AppError:
        return None


async def _send_messages(websocket: WebSocket, connection: realtime.Connection) -> None:
    while True:
        await websocket.send_json(await connection.queue.get())


async def _read_messages(websocket: WebSocket, connection: realtime.Connection) -> None:
    """画面からは ping だけを受け付ける(生きているかの確認)。返事も queue に入れて、送る係を 1 つにする。"""
    while True:
        message = await _receive_json(websocket)
        if message is None:
            return
        if message.get("type") == "ping":
            connection.put({"type": "pong"})


@router.websocket("/ws")
async def websocket_endpoint(websocket: WebSocket):
    if not _origin_allowed(websocket.headers.get("origin")):
        await websocket.close()  # 受け入れる前に閉じる → HTTP 403
        return
    await websocket.accept()
    user_id = await _authenticate(websocket)
    if user_id is None:
        await websocket.close(code=CLOSE_UNAUTHORIZED, reason="unauthorized")
        return
    connection = realtime.hub.connect(user_id)
    if connection is None:
        await websocket.close(code=CLOSE_TOO_MANY, reason="too many connections")
        return
    try:
        await websocket.send_json({"type": "ready"})
        # 「送る係」と「読む係」を同時に動かす。どちらかが終わったら(画面が切れた・送れなかった)、もう片方も止めて終える
        async with anyio.create_task_group() as tasks:
            async def run(work) -> None:
                try:
                    await work(websocket, connection)
                except Exception as e:  # 切れた接続に書こうとした、など。1 本の接続の失敗でサーバーを止めない
                    log.info("websocket closed: %r", e)
                tasks.cancel_scope.cancel()
            tasks.start_soon(run, _send_messages)
            tasks.start_soon(run, _read_messages)
    except Exception as e:
        log.info("websocket closed: %r", e)
    finally:
        realtime.hub.disconnect(connection)
