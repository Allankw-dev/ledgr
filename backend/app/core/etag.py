"""Conditional GETs for endpoints the frontend polls.

An open chat asks for its thread every few seconds. When nothing changed, the answer is "304 Not Modified" with no
body, so the server skips the serialising (and, for private chats, the decrypting) and the browser skips the download
and the re-render. The frontend sends the ETag it last saw in If-None-Match (see getIfChanged in frontend/src/api).
"""

import hashlib
import json

from fastapi import Request, Response


def make_etag(*parts) -> str:
    """A strong ETag over `parts` (anything json.dumps can handle with default=str)."""
    raw = json.dumps(parts, default=str, separators=(",", ":"), sort_keys=True)
    return '"' + hashlib.sha256(raw.encode()).hexdigest()[:32] + '"'


def matches(request: Request, etag: str) -> bool:
    header = request.headers.get("if-none-match")
    if not header:
        return False
    return header.strip() == "*" or etag in {tag.strip() for tag in header.split(",")}


def not_modified(etag: str) -> Response:
    return Response(status_code=304, headers={"ETag": etag})
