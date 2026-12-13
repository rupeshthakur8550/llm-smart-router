from starlette.types import ASGIApp, Message, Receive, Scope, Send


class BodySizeLimitMiddleware:
    """Reject oversized HTTP request bodies with 413 before FastAPI parses JSON."""

    def __init__(self, app: ASGIApp, *, max_body_bytes: int = 2 * 1024 * 1024) -> None:
        self.app = app
        self.max_body_bytes = max_body_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        for header_name, header_val in scope.get("headers", []):
            if header_name.lower() == b"content-length":
                try:
                    if int(header_val) > self.max_body_bytes:
                        await _send_413(send)
                        return
                except ValueError:
                    pass

        received = 0

        async def _limited_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_body_bytes:
                    raise _PayloadTooLargeError()
            return message

        try:
            await self.app(scope, _limited_receive, send)
        except _PayloadTooLargeError:
            await _send_413(send)


class _PayloadTooLargeError(Exception):
    pass


async def _send_413(send: Send) -> None:
    body = b'{"detail":"Request body exceeds maximum allowed size."}'
    await send(
        {
            "type": "http.response.start",
            "status": 413,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode("ascii")),
            ],
        }
    )
    await send({"type": "http.response.body", "body": body})
