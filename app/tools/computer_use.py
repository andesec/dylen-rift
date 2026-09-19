"""Cross-platform Computer Use tool: screen capture and input simulation.

Supports desktop screenshots and coordinate-based mouse and keyboard automation.
Used by the agent for GUI/desktop-based verification, UI inspection, and interactions.
"""

from __future__ import annotations

import base64
import io
import logging
import platform
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)


@dataclass
class ScreenSize:
    width: int
    height: int


@dataclass
class ScreenshotResult:
    image_bytes: bytes
    base64_jpeg: str
    width: int
    height: int
    format: str = "jpeg"


def get_screen_size() -> ScreenSize:
    """Detect current screen dimensions across macOS, Windows, and Linux."""
    try:
        import pyautogui  # type: ignore[import-untyped]
        w, h = pyautogui.size()
        return ScreenSize(width=int(w), height=int(h))
    except Exception:
        pass

    system = platform.system().lower()
    if system == "darwin":
        try:
            out = subprocess.check_output(
                ["system_profiler", "SPDisplaysDataType"],
                text=True,
                stderr=subprocess.DEVNULL,
            )
            for line in out.splitlines():
                if "Resolution:" in line:
                    parts = line.split("Resolution:")[1].strip().split("x")
                    if len(parts) >= 2:
                        return ScreenSize(width=int(parts[0].strip()), height=int(parts[1].split()[0].strip()))
        except Exception:
            pass
    return ScreenSize(width=1920, height=1080)


def capture_screen(quality: int = 80) -> ScreenshotResult:
    """Take a full desktop screenshot and return as compressed JPEG bytes."""
    screen = get_screen_size()
    image_bytes: bytes | None = None

    # Try PIL ImageGrab
    try:
        from PIL import ImageGrab, Image  # type: ignore[import-untyped]
        img = ImageGrab.grab()
        img = img.convert("RGB")
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality)
        image_bytes = buf.getvalue()
        return ScreenshotResult(
            image_bytes=image_bytes,
            base64_jpeg=base64.b64encode(image_bytes).decode("ascii"),
            width=img.width,
            height=img.height,
        )
    except Exception as exc:
        logger.debug("ImageGrab unavailable: %s", exc)

    # macOS screencapture CLI fallback
    system = platform.system().lower()
    if system == "darwin":
        with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as f:
            temp_path = f.name
        try:
            subprocess.run(["screencapture", "-x", "-t", "jpg", temp_path], check=True, capture_output=True)
            image_bytes = Path(temp_path).read_bytes()
            return ScreenshotResult(
                image_bytes=image_bytes,
                base64_jpeg=base64.b64encode(image_bytes).decode("ascii"),
                width=screen.width,
                height=screen.height,
            )
        finally:
            Path(temp_path).unlink(missing_ok=True)

    # Empty placeholder if capture fails
    empty_bytes = b""
    return ScreenshotResult(
        image_bytes=empty_bytes,
        base64_jpeg="",
        width=screen.width,
        height=screen.height,
    )


def mouse_click(x: int, y: int, button: str = "left", clicks: int = 1) -> dict[str, Any]:
    """Click at screen coordinates (x, y)."""
    try:
        import pyautogui  # type: ignore[import-untyped]
        pyautogui.click(x=x, y=y, clicks=clicks, button=button)
        return {"status": "success", "action": "click", "x": x, "y": y, "button": button, "clicks": clicks}
    except Exception as exc:
        logger.warning("Mouse click failed: %s", exc)
        return {"status": "error", "message": f"Mouse click failed: {exc}", "x": x, "y": y}


def mouse_move(x: int, y: int) -> dict[str, Any]:
    """Move cursor to (x, y)."""
    try:
        import pyautogui  # type: ignore[import-untyped]
        pyautogui.moveTo(x, y)
        return {"status": "success", "action": "move", "x": x, "y": y}
    except Exception as exc:
        return {"status": "error", "message": str(exc)}


def type_text(text: str, press_enter: bool = False) -> dict[str, Any]:
    """Type keyboard text into the currently focused window."""
    try:
        import pyautogui  # type: ignore[import-untyped]
        pyautogui.write(text, interval=0.01)
        if press_enter:
            pyautogui.press("enter")
        return {"status": "success", "action": "type", "text_len": len(text)}
    except Exception as exc:
        return {"status": "error", "message": str(exc)}


def key_press(key: str) -> dict[str, Any]:
    """Press a single special key or shortcut combination (e.g. 'enter', 'tab', 'ctrl+c')."""
    try:
        import pyautogui  # type: ignore[import-untyped]
        keys = key.split("+")
        if len(keys) > 1:
            pyautogui.hotkey(*[k.strip() for k in keys])
        else:
            pyautogui.press(key)
        return {"status": "success", "action": "key", "key": key}
    except Exception as exc:
        return {"status": "error", "message": str(exc)}
