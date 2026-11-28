"""Request body size limit (Stage 4.4), pure ASGI.

Bodies larger than MAX_REQUEST_BODY_BYTES are refused with 413 before the application reads or parses them: first
from Content-Length, and for requests without one (chunked uploads) by counting bytes as they arrive. The largest
legitimate body is an edition revision saved from /admin, far below the default limit. Hosting platforms have their
own cap as well (Vercel: 4.5 MB); this keeps the limit the same wherever the API runs.
"""

import json

from starlette.exceptions import HTTPException
from starlette.types import ASGIApp, Message, Receive, Scope, Send

_BODY = json.dumps({"error": {"code": "payload_too_large", "message": "The request body is too large."}}).encode()


class _TooLarge(HTTPException):
    """An HTTPException, so the API's own handlers answer it with the standard 413 error shape."""

    def __init__(self) -> None:
        super().__init__(status_code=413, detail="The request body is too large.")


async def _reject(send: Send) -> None:
    await send(
        {
            "type": "http.response.start",
            "status": 413,
            "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(_BODY)).encode())],
        }
    )
    await send({"type": "http.response.body", "body": _BODY})


class BodySizeLimitMiddleware:
    def __init__(self, app: ASGIApp, max_bytes: int):
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        declared = dict(scope.get("headers") or []).get(b"content-length")
        if declared is not None:
            try:
                too_big = int(declared) > self.max_bytes
            except ValueError:
                too_big = True  # a malformed length is not something a real client sends
            if too_big:
                await _reject(send)
                return

        received = 0
        started = False

        async def limited_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_bytes:
                    raise _TooLarge()
            return message

        async def tracking_send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracking_send)
        except _TooLarge:
            if not started:
                await _reject(send)
