"""An error nothing else caught: logged, and answered as a 500 on a connection that stays open.

Left to the server, the connection is closed after such an error. The Go gateway had already put it back in
its pool, so its next request (anyone's) failed with "Server Python belum menjawab" (502).
"""

from __future__ import annotations

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from brain.utils.logger import get_logger

logger = get_logger(__name__)


class UnhandledErrors:
    """Wraps the app: place it inside the security headers, so the 500 carries them too."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = False

        async def sending(message: Message) -> None:
            nonlocal started
            started = started or message["type"] == "http.response.start"
            await send(message)

        try:
            await self.app(scope, receive, sending)
        except Exception:
            logger.exception(f"[web] {scope.get('method')} {scope.get('path')} gagal")
            if started:
                raise   # half an answer went out: closing the connection is the only honest end
            answer = JSONResponse({"detail": "Terjadi kesalahan di server. Detailnya ada di log."}, status_code=500)
            await answer(scope, receive, send)
