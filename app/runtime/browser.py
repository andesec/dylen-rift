"""Persistent in-container browser actor; target traffic uses the controlled proxy."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import sys
import traceback
import uuid
from typing import Any

from app.runtime.control_stdio import decode_message, encode_message


class BrowserWorker:
    """Keep browser state in one identity-specific, network-none worker."""

    def __init__(self) -> None:
        """Initialize the framed control channel and per-request decisions."""
        self.reader: asyncio.StreamReader | None = None
        self.writer_lock = asyncio.Lock()
        self.decisions: dict[str, asyncio.Future[bool]] = {}
        self.active: str | None = None
        self.network: list[dict[str, Any]] = []
        self.pending: set[str] = set()
        self.operation: asyncio.Task[None] | None = None
        self.context: Any = None
        self.page: Any = None

    async def emit(self, message: dict[str, Any]) -> None:
        """Write one bounded control frame without interleaving route replies."""
        async with self.writer_lock:
            sys.stdout.buffer.write(encode_message(message))
            sys.stdout.buffer.flush()

    async def route(self, route: Any) -> None:
        """Hold every browser request until the controller authorizes its exact shape."""
        request = route.request
        if self.active is None:
            await route.abort()
            return
        request_id = uuid.uuid4().hex
        operation_id = self.active
        body = request.post_data_buffer or b""
        decision = asyncio.get_running_loop().create_future()
        self.decisions[request_id] = decision
        self.pending.add(request_id)
        try:
            await self.emit({"event": "authorize", "operation_id": operation_id, "request_id": request_id, "url": request.url, "method": request.method, "body_bytes": len(body), "body_sha256": hashlib.sha256(body).hexdigest()})
            allowed = await asyncio.wait_for(decision, timeout=120)
            if not allowed or self.active != operation_id:
                self.network.append({"url": request.url, "method": request.method, "status": "blocked"})
                await route.abort()
            else:
                await route.continue_()
        finally:
            self.decisions.pop(request_id, None)
            self.pending.discard(request_id)

    async def response(self, response: Any) -> None:
        """Retain bounded correlation metadata rather than response payloads."""
        if self.active is None or len(self.network) >= 256:
            return
        headers = await response.all_headers()
        self.network.append({"url": response.url, "method": response.request.method, "status": response.status, "request_id": headers.get("x-dylen-request-id"), "gateway_error": headers.get("x-dylen-gateway-error")})

    async def operate(self, message: dict[str, Any]) -> None:
        """Apply one approved UI action; no browser activity is leased between actions."""
        self.active = str(message["operation_id"])
        self.network = []
        result: dict[str, Any]
        try:
            operation = message.get("operation")
            locator = self.page.locator(str(message.get("selector") or "")) if message.get("selector") else None
            if operation == "navigate":
                await self.page.goto(str(message["url"]), wait_until="domcontentloaded", timeout=0)
            elif operation == "click" and locator is not None:
                await locator.click(timeout=0)
            elif operation == "fill" and locator is not None:
                await locator.fill(str(message.get("value") or ""), timeout=0)
            elif operation == "select" and locator is not None:
                await locator.select_option(str(message.get("value") or ""), timeout=0)
            elif operation == "press" and locator is not None:
                await locator.press(str(message.get("value") or ""), timeout=0)
            elif operation not in {"inspect", "network", "screenshot"}:
                raise ValueError("unsupported browser action")
            if operation in {"navigate", "click", "select", "press"}:
                # Requests are still subject to the host active-time/wall watchdog.
                await self.page.wait_for_load_state("networkidle", timeout=0)
            details = await self.page.evaluate("""() => ({title:document.title,text:(document.body?.innerText||'').slice(0,20000),links:Array.from(document.querySelectorAll('a[href]')).slice(0,64).map(a=>({text:a.innerText.slice(0,100),url:a.href})),forms:Array.from(document.forms).slice(0,32).map(f=>({action:f.action,method:f.method,fields:Array.from(f.elements).slice(0,32).map(e=>({name:e.name,type:e.type}))}))})""")
            result = {"url": self.page.url, **details, "network": self.network, "complete": not self.pending and all(item.get("request_id") and not item.get("gateway_error") and item.get("status") != "blocked" for item in self.network)}
            if operation == "screenshot":
                picture = await self.page.screenshot(type="png", full_page=False, timeout=0)
                if len(picture) > 10_485_760:
                    raise ValueError("browser screenshot exceeds the evidence limit")
                result["screenshot_base64"] = base64.b64encode(picture).decode()
        except Exception:
            traceback.print_exc()
            result = {"error": "The controlled browser action did not complete.", "complete": False, "network": self.network}
        finally:
            operation_id = self.active
            self.active = None
            for decision in tuple(self.decisions.values()):
                if not decision.done():
                    decision.set_result(False)
        payload = base64.b64encode(json.dumps(result, separators=(",", ":")).encode()).decode()
        for start in range(0, len(payload), 32768):
            await self.emit({"event": "result_chunk", "operation_id": operation_id, "data": payload[start:start + 32768]})
        await self.emit({"event": "result", "operation_id": operation_id})

    async def run(self) -> None:
        """Launch Chromium over its private pipe and handle framed actions."""
        from playwright.async_api import async_playwright

        reader = asyncio.StreamReader(limit=65536)
        self.reader = reader
        await asyncio.get_running_loop().connect_read_pipe(lambda: asyncio.StreamReaderProtocol(reader), sys.stdin.buffer)
        async with async_playwright() as manager:
            browser = await manager.chromium.launch(headless=True, executable_path="/usr/bin/chromium", chromium_sandbox=True, proxy={"server": os.environ["HTTP_PROXY"], "bypass": "<-loopback>"}, args=["--disable-quic", "--dns-prefetch-disable", "--disable-features=DnsOverHttps,UseDnsHttpsSvcbAlpn"])
            try:
                self.context = await browser.new_context(service_workers="block", viewport={"width": 1280, "height": 720})
                self.context.set_default_timeout(0)
                await self.context.route("**/*", self.route)
                await self.context.route_web_socket("**/*", lambda connection: connection.close(code=1008, reason="Managed WebSocket accounting is unavailable"))
                self.context.on("response", self.response)
                self.page = await self.context.new_page()
                await self.emit({"event": "ready"})
                while line := await reader.readline():
                    message = decode_message(line)
                    if message.get("type") == "decision":
                        future = self.decisions.get(str(message.get("request_id")))
                        if future is not None and not future.done():
                            future.set_result(message.get("allowed") is True)
                    elif message.get("type") == "action":
                        if self.operation is not None and not self.operation.done():
                            raise ValueError("a browser action is already running")
                        self.operation = asyncio.create_task(self.operate(message))
                    elif message.get("type") == "stop":
                        break
            finally:
                if self.operation is not None:
                    self.operation.cancel()
                    await asyncio.gather(self.operation, return_exceptions=True)
                await browser.close()


def main() -> None:
    """Enter the browser actor after trusted setup drops the tool UID."""
    asyncio.run(BrowserWorker().run())


if __name__ == "__main__":
    main()
