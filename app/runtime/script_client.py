"""Small Python script client for the engagement's enforced proxy boundary."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from app.exceptions import ManagedRequestError


@dataclass(frozen=True)
class Response:
    """One complete response, without automatic retry or hidden error recovery."""

    status: int
    headers: dict[str, str]
    body: bytes


def request(method: str, url: str, *, headers: dict[str, str] | None = None, body: bytes | None = None, max_bytes: int = 10_485_760) -> Response:
    """Send via the supervisor proxy; queue waits remain subject to the job deadline."""
    if not 1 <= max_bytes <= 10_485_760:
        raise ValueError("script response cap must be between 1 and 10485760 bytes")
    message = Request(url, data=body, headers=headers or {}, method=method)
    try:
        try:
            response = urlopen(message, timeout=None)
        except HTTPError as error:
            response = error
        with response:
            if response.headers.get("X-Dylen-Gateway-Error"):
                raise ManagedRequestError("The request was blocked by the engagement policy.")
            content = response.read(max_bytes + 1)
            if len(content) > max_bytes:
                raise ManagedRequestError("The response exceeded the requested capture limit.")
            return Response(response.status, dict(response.headers.items()), content)
    except (OSError, URLError) as exc:
        raise ManagedRequestError("The managed request could not complete.") from exc
