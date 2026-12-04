"""Reject oversized request bodies before they are read.

Starlette's multipart parser spools the whole upload to disk before the route runs, so the
route-level size check alone would still accept (and store) a huge file first. This middleware
refuses requests whose declared Content-Length is too large. Bodies without a Content-Length
(chunked) still go through the route-level check in `pdf_extractor.read_upload`.
"""

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from app.core.errors import FileTooLargeError, error_body

# Room for multipart boundaries and form-field headers on top of the file itself.
MULTIPART_OVERHEAD_BYTES = 64 * 1024


class MaxBodySizeMiddleware:
    def __init__(self, app: ASGIApp, max_body_bytes: int) -> None:
        self.app = app
        self.max_body_bytes = max_body_bytes

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            declared = dict(scope["headers"]).get(b"content-length")
            if declared is not None and declared.isdigit() and int(declared) > self.max_body_bytes:
                response = JSONResponse(
                    status_code=FileTooLargeError.status_code,
                    content=error_body(
                        FileTooLargeError.code,
                        FileTooLargeError.default_message,
                        {"max_bytes": self.max_body_bytes},
                    ),
                    headers={"Connection": "close"},
                )
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)
