"""Reads the text of an uploaded document, on this server. A document that cannot be read gives None, never an error."""
import io
import logging
import threading

import pypdfium2
import pytesseract
from PIL import Image, ImageOps

log = logging.getLogger("storefront.documents")

MAX_BYTES = 5 * 1024 * 1024
MAX_PAGES = 3
OCR_TIMEOUT_S = 15
Image.MAX_IMAGE_PIXELS = 40_000_000  # Pillow refuses anything over twice this, so a tiny file cannot fill the memory
_pdfium = threading.Lock()  # PDFium is not thread safe

_MAGIC = {b"%PDF-": "application/pdf", b"\xff\xd8\xff": "image/jpeg", b"\x89PNG\r\n\x1a\n": "image/png"}


def media_type(data: bytes) -> str | None:
    """From the content itself: a browser's word for it cannot be trusted. None if it is not a type we take."""
    return next((kind for magic, kind in _MAGIC.items() if data.startswith(magic)), None)


def _ocr(image: Image.Image) -> str:
    image = ImageOps.exif_transpose(image).convert("L")
    if image.width < 1400:  # small print reads better enlarged
        image = image.resize((1400, round(image.height * 1400 / image.width)))
    elif image.width > 3000:
        image.thumbnail((3000, 3000))
    return pytesseract.image_to_string(image, timeout=OCR_TIMEOUT_S)


def _pdf(data: bytes) -> str:
    texts, scans = [], []
    with _pdfium:
        pdf = pypdfium2.PdfDocument(data)
        try:
            for i in range(min(len(pdf), MAX_PAGES)):
                page = pdf[i]
                text = page.get_textpage().get_text_bounded()
                texts.append(text)
                if len(text.strip()) < 20:  # a scan
                    longest = max(page.get_size())
                    scans.append(page.render(scale=min(2.5, 3000 / longest)).to_pil())
        finally:
            pdf.close()
    return "\n".join(texts + [_ocr(scan) for scan in scans])


def read_text(data: bytes) -> str | None:
    try:
        text = _pdf(data) if data.startswith(b"%PDF-") else _ocr(Image.open(io.BytesIO(data)))
    except Exception as e:  # damaged file, password, no text reader, too slow: a person looks at it instead
        log.warning("document not readable: %s", type(e).__name__)
        return None
    return text if len(text.strip()) >= 10 else None
