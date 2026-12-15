import json


class RequestBodyTooLarge(Exception):
    pass


class UploadBodyLimitMiddleware:
    """Count upload request bytes as ASGI streams them; this never buffers the body."""

    def __init__(self, app, *, upload_path: str, max_bytes: int) -> None:
        self.app = app
        self.upload_path = upload_path
        self.max_bytes = max_bytes

    async def __call__(self, scope, receive, send) -> None:
        if scope.get("type") != "http" or scope.get("method") != "POST" or scope.get("path") != self.upload_path:
            await self.app(scope, receive, send)
            return

        content_length = next((value for key, value in scope.get("headers", []) if key.lower() == b"content-length"), None)
        if content_length:
            try:
                if int(content_length) > self.max_bytes:
                    await self._too_large(send)
                    return
            except ValueError:
                pass

        received = 0

        async def limited_receive():
            nonlocal received
            message = await receive()
            if message.get("type") == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_bytes:
                    raise RequestBodyTooLarge
            return message

        try:
            await self.app(scope, limited_receive, send)
        except RequestBodyTooLarge:
            await self._too_large(send)

    async def _too_large(self, send) -> None:
        body = json.dumps({"detail": "total batch upload size limit exceeded"}).encode("utf-8")
        await send({"type": "http.response.start", "status": 413, "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode("ascii"))]})
        await send({"type": "http.response.body", "body": body})
