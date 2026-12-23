"""
Print-from-upload app: lets anyone on the network print an arbitrary image or
block of text on the same thermal printer the momir card app uses. Renders
locally (resize/dither for images, word-wrap for text) then hands the
finished image to printsvc, which owns the actual printer connection.

Dev (Mac):  uvicorn upload.main:app --reload --port 8001
Pi:         started by scripts/momir-upload.service on boot
"""
import hashlib
import io
from pathlib import Path

from fastapi import FastAPI, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image
from pydantic import BaseModel

from app import printsvc_client
from app.printer.render import _width_for_paper

from .render import MAX_IMAGE_HEIGHT_RATIO, render_image, render_qr, render_text

STATIC_DIR = Path(__file__).resolve().parent / "static"

MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # 10 MB
ALLOWED_CONTENT_TYPES = {"image/png", "image/jpeg", "image/webp", "image/gif", "image/bmp"}
# Decoded size, ~1-4 bytes a pixel. Checked after JPEGs are scaled down on load,
# so ordinary phone photos of any resolution are fine.
MAX_DECODED_PIXELS = 25_000_000
MAX_TEXT_CHARS = 5000
FONT_SIZE_CHOICES = ("small", "medium", "large")
MAX_QR_CHARS = 800

app = FastAPI(title="Momir Vig Print Upload")
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


class TextPrintRequest(BaseModel):
    text: str
    font_size: str = "medium"
    bold_title: bool = False


class QrRequest(BaseModel):
    data: str


def _asset_version(filename: str) -> str:
    return hashlib.md5((STATIC_DIR / filename).read_bytes()).hexdigest()[:8]


@app.get("/")
def index():
    html = (STATIC_DIR / "index.html").read_text()
    for asset in ("style.css", "app.js"):
        html = html.replace(f"/static/{asset}", f"/static/{asset}?v={_asset_version(asset)}")
    return HTMLResponse(html)


def _paper_width_mm() -> float:
    status = printsvc_client.get_status()
    if status is None:
        raise HTTPException(503, "print service unreachable")
    return status["paper_width_mm"]


@app.get("/api/health")
def health():
    return {"printer": printsvc_client.printer_health()}


@app.post("/api/print/image")
async def print_image(file: UploadFile):
    if file.content_type not in ALLOWED_CONTENT_TYPES:
        raise HTTPException(400, f"unsupported file type: {file.content_type}")
    data = await file.read(MAX_UPLOAD_BYTES + 1)
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(400, f"file too large (max {MAX_UPLOAD_BYTES // (1024 * 1024)} MB)")
    # Off the event loop: decoding is slow on a small Pi.
    return await run_in_threadpool(_print_upload, data)


def _print_upload(data: bytes) -> dict:
    width_mm = _paper_width_mm()
    try:
        source = Image.open(io.BytesIO(data))
        # JPEGs can be decoded at a fraction of full size, which saves most of
        # the memory for a big photo. No effect on other formats.
        width = _width_for_paper(width_mm)
        source.draft("L", (width, min(source.height, width * MAX_IMAGE_HEIGHT_RATIO)))
        if source.width * source.height > MAX_DECODED_PIXELS:
            raise ValueError("too many pixels; resize it first")
        source.load()
    except Exception as e:
        raise HTTPException(400, f"could not read image: {e}")
    image = render_image(source, width_mm)
    return printsvc_client.print_image(image)


@app.post("/api/print/text")
def print_text(req: TextPrintRequest):
    text = req.text.strip()
    if not text:
        raise HTTPException(400, "text is required")
    if len(text) > MAX_TEXT_CHARS:
        raise HTTPException(400, f"text too long (max {MAX_TEXT_CHARS} characters)")
    if req.font_size not in FONT_SIZE_CHOICES:
        raise HTTPException(400, f"font_size must be one of {FONT_SIZE_CHOICES}")
    image = render_text(text, _paper_width_mm(), font_size=req.font_size, bold_title=req.bold_title)
    return printsvc_client.print_image(image)


def _qr_image(data: str) -> Image.Image:
    data = data.strip()
    if not data:
        raise HTTPException(400, "data is required")
    if len(data) > MAX_QR_CHARS:
        raise HTTPException(400, f"data too long (max {MAX_QR_CHARS} characters)")
    return render_qr(data, _paper_width_mm())


@app.post("/api/qr/preview")
def qr_preview(req: QrRequest):
    image = _qr_image(req.data)
    return {"image": printsvc_client.encode_png_base64(image)}


@app.post("/api/print/qr")
def print_qr(req: QrRequest):
    return printsvc_client.print_image(_qr_image(req.data))
