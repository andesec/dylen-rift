"""One bounded HTTP exchange executed only inside a controlled worker."""

from __future__ import annotations

import base64
import json
from pathlib import Path
import sys
from typing import Any

import httpx

from app.runtime.protocol import DYLEN_TLS_HEADER

RESULT_PREFIX = "DYLEN_HTTP_RESULT="


def _request(path: Path) -> dict[str, Any]:
    """Read a controller-staged request with no secret-bearing command arguments."""
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise ValueError("request payload must be a mapping")
    if value.get("method") not in {"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"}:
        raise ValueError("request method is unsupported")
    if not isinstance(value.get("url"), str) or not isinstance(value.get("headers", {}), dict):
        raise ValueError("request URL or headers are invalid")
    maximum = value.get("max_response_bytes")
    if not isinstance(maximum, int) or maximum < 1 or maximum > 10_485_760:
        raise ValueError("response limit is invalid")
    return value


def run(path: Path) -> dict[str, Any]:
    """Send one non-redirecting request and stream at most the approved body cap."""
    request = _request(path)
    content = base64.b64decode(str(request.get("body_base64") or ""), validate=True) if request.get("body_base64") else None
    cookies = httpx.Cookies(request.get("cookies", {}))
    body = bytearray()
    truncated = False
    with httpx.Client(follow_redirects=False, timeout=None, trust_env=True, cookies=cookies) as client:
        with client.stream(
            str(request["method"]),
            str(request["url"]),
            headers={str(key): str(value) for key, value in request.get("headers", {}).items()},
            content=content,
        ) as response:
            maximum = int(request["max_response_bytes"])
            for chunk in response.iter_bytes():
                available = maximum - len(body)
                if available <= 0:
                    truncated = True
                    break
                body.extend(chunk[:available])
                if len(chunk) > available:
                    truncated = True
                    break
            target_tls = None
            tls_header = response.headers.get(DYLEN_TLS_HEADER)
            if tls_header:
                try:
                    decoded = json.loads(base64.b64decode(tls_header, validate=True))
                    if isinstance(decoded, dict):
                        target_tls = {str(key): value for key, value in decoded.items()}
                except (TypeError, ValueError):
                    target_tls = None
            return {
                "status_code": response.status_code,
                # Gateway metadata is internal control data, not target output.
                "headers": {str(key): str(value) for key, value in response.headers.items() if not str(key).lower().startswith("x-dylen-")},
                "body_base64": base64.b64encode(bytes(body)).decode("ascii"),
                "truncated": truncated,
                "cookies": {key: value for key, value in client.cookies.items()},
                "gateway_error": response.headers.get("x-dylen-gateway-error"),
                "gateway_request_id": response.headers.get("x-dylen-request-id"),
                "target_tls": target_tls,
            }


def main() -> None:
    """Emit one parseable result without writing request secrets to the command line."""
    if len(sys.argv) != 2:
        raise SystemExit(2)
    try:
        result = run(Path(sys.argv[1]))
    except (OSError, ValueError, httpx.HTTPError):
        result = {"error": "The controlled HTTP request failed."}
    print(RESULT_PREFIX + base64.b64encode(json.dumps(result, separators=(",", ":")).encode()).decode("ascii"), flush=True)


if __name__ == "__main__":
    main()
