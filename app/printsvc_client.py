"""How the card and upload apps reach the print service.

Normally that's HTTP to the separate printsvc process. In lite mode (see
lite/main.py) everything runs in one process, so use_local() swaps the HTTP
round trip for direct calls into printsvc.main — still the only code that
holds a PrinterDriver.
"""
import base64
import io
import os
import threading

import requests

PRINTSVC_URL = os.environ.get("MOMIR_PRINTSVC_URL", "http://127.0.0.1:8002")

_local = None
_local_lock = threading.Lock()  # one print/reconnect at a time


class Unreachable(Exception):
    pass


def use_local(printsvc_module) -> None:
    global _local
    _local = printsvc_module


def is_lite() -> bool:
    return _local is not None


def encode_png_base64(image) -> str:
    buf = io.BytesIO()
    image.save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _request(method: str, path: str, timeout: int, **kwargs):
    try:
        resp = requests.request(method, f"{PRINTSVC_URL}{path}", timeout=timeout, **kwargs)
        resp.raise_for_status()
        return resp.json()
    except requests.RequestException as e:
        raise Unreachable(f"print service unreachable: {e}")


def get_status() -> dict | None:
    if _local:
        return _local.status()
    try:
        return _request("GET", "/api/status", 3)
    except Unreachable:
        return None


def printer_health() -> dict:
    status = get_status()
    return status["printer"] if status else {
        "driver": "unknown",
        "connected": False,
        "detail": "print service unreachable",
    }


def get_settings() -> dict:
    return _local.get_settings() if _local else _request("GET", "/api/settings", 3)


def update_settings(update: dict) -> None:
    if _local:
        with _local_lock:
            _local.update_settings(update)
    else:
        _request("POST", "/api/settings", 10, json=update)


def print_image(image) -> dict:
    if _local:
        with _local_lock:
            return _local.state.driver.print_image(image)
    try:
        return _request("POST", "/api/print", 30, json={"image": encode_png_base64(image)})
    except Unreachable as e:
        return {"ok": False, "detail": str(e)}
