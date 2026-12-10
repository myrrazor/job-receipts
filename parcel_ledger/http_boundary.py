"""Small local HTTP boundary for the single-workspace service."""

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse

LIMIT = 8192


class LocalHTTP:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        headers = Headers(scope=scope)

        async def send_with_policy(message):
            if message["type"] == "http.response.start":
                out = MutableHeaders(scope=message)
                out["X-Content-Type-Options"] = "nosniff"
                out["Referrer-Policy"] = "no-referrer"
                out["Content-Security-Policy"] = (
                    "default-src 'self'; object-src 'none'; base-uri 'none'; "
                    "frame-ancestors 'none'; form-action 'self'"
                )
            await send(message)

        async def reject(status, code, action):
            response = JSONResponse(
                {"error": {"code": code, "action": action}}, status_code=status
            )
            await response(scope, receive, send_with_policy)

        if scope["method"] != "POST":
            return await self.app(scope, receive, send_with_policy)
        origin = headers.get("origin")
        if origin is not None and origin != f"http://{headers.get('host')}":
            return await reject(
                403,
                "invalid_origin",
                "Submit from the local workspace or a local API client.",
            )
        if (
            headers.get("content-type", "").split(";")[0].strip().lower()
            != "application/json"
        ):
            return await reject(415, "invalid_content_type", "Send application/json.")
        length = headers.get("content-length")
        if length is not None and (
            not length.isascii()
            or not length.isdigit()
            or len(length) > 8
            or int(length) > LIMIT
        ):
            return await reject(
                413, "body_too_large", "Keep the request body under 8 KiB."
            )
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            part = message.get("body", b"")
            if len(body) + len(part) > LIMIT:
                return await reject(
                    413, "body_too_large", "Keep the request body under 8 KiB."
                )
            body.extend(part)
            if not message.get("more_body", False):
                break
        pending = True

        async def limited_receive():
            nonlocal pending
            if pending:
                pending = False
                return {"type": "http.request", "body": bytes(body), "more_body": False}
            return await receive()

        await self.app(scope, limited_receive, send_with_policy)
