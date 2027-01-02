"""Shared PDF → text extraction (pdfplumber), and reading a scanned PDF.

Every adapter that reads an agenda or minutes PDF comes through here. A PDF
with a text layer is read as it always was. A PDF with none is a scan, a
picture of a page: its pages are read by Tesseract when it is installed
(`apt-get install tesseract-ocr` in CI; the Windows installer on the
operator's machine), and the text comes back led by SCAN_NOTE.

Tesseract misreads some letters and digits ("3." as "2.", a dollar figure, a
name), so text read this way is never passed off as the document's own:
SCAN_NOTE stays on the first line, where the summarizing prompt sees it, and
`was_scanned` is what marks the summary (`_scanned` in the sidecar, `scanned`
on the published record and on an agenda preview) so the reader is told to
check figures and names against the original. Without Tesseract a scan reads
as nothing, as before.
"""

from __future__ import annotations

import io
import shutil
import subprocess
import tempfile
from pathlib import Path

import requests

MIN_TEXT_CHARS = 100
SCAN_NOTE = ("[This text was read by software from a scanned image of the document. "
             "Some letters and digits may be misread: do not rely on an item number, a figure or the "
             "spelling of a name that looks wrong.]")
SCAN_MAX_PAGES = 12      # an agenda or minutes; a scanned packet of hundreds of pages is not read
SCAN_DPI = 300
_WINDOWS_TESSERACT = Path(r"C:\Program Files\Tesseract-OCR\tesseract.exe")


def was_scanned(text: str | None) -> bool:
    """True for text that `pdf_text` read from a scan."""
    return bool(text) and SCAN_NOTE in text


def tesseract() -> str | None:
    """The Tesseract program, or None when it is not installed."""
    found = shutil.which("tesseract")
    if found:
        return found
    return str(_WINDOWS_TESSERACT) if _WINDOWS_TESSERACT.exists() else None


def _read_scan(pdf) -> str:
    """The text Tesseract reads off the first SCAN_MAX_PAGES pages; "" without
    Tesseract."""
    program = tesseract()
    if not program:
        print("       scanned PDF, and Tesseract is not installed: nothing read")
        return ""
    pages = []
    with tempfile.TemporaryDirectory() as tmp:
        for n, page in enumerate(pdf.pages[:SCAN_MAX_PAGES]):
            read = _read_page(program, page, Path(tmp) / f"page{n}.png")
            if read is None:
                return ""
            pages.append(read)
    return "\n".join(pages).strip()


def _read_page(program: str, page, image: Path) -> str | None:
    """What Tesseract reads off one page; None when it fails."""
    page.to_image(resolution=SCAN_DPI).original.save(image)
    done = subprocess.run([program, str(image), "stdout", "--psm", "6"], capture_output=True,
                          text=True, encoding="utf-8", errors="replace", timeout=120)
    if done.returncode != 0:
        print(f"       Tesseract failed on page {getattr(page, 'page_number', '?')}: {done.stderr.strip()[:200]}")
        return None
    return done.stdout


def pdf_pages(data: bytes, max_pages: int) -> tuple[list[str], list[bool]]:
    """The text of a PDF's first `max_pages` pages, one string a page, and
    for each page whether it was read off a scan. A page with no text layer is read
    by Tesseract; without Tesseract, or when it fails, that page is "". For
    a meeting packet, where one part of a long file is wanted and `pdf_text`'s
    all-or-nothing reading does not fit."""
    if b"%PDF" not in data[:10]:
        return [], []
    import pdfplumber
    program = tesseract()
    pages, scanned = [], []
    with pdfplumber.open(io.BytesIO(data)) as pdf, tempfile.TemporaryDirectory() as tmp:
        for n, page in enumerate(pdf.pages[:max_pages]):
            text, scan = (page.extract_text() or "").strip(), False
            if len(text) < MIN_TEXT_CHARS and program:
                read = _read_page(program, page, Path(tmp) / f"page{n}.png")
                if read and read.strip():
                    text, scan = read.strip(), True
            pages.append(text)
            scanned.append(scan)
    return pages, scanned


def pdf_text(data: bytes) -> str | None:
    """The text of a PDF: its own text layer, or, for a scan, what Tesseract
    reads, led by SCAN_NOTE. None for anything that is not a PDF or yields
    under 100 characters either way."""
    if b"%PDF" not in data[:10]:
        return None
    import pdfplumber
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        text = "\n".join(page.extract_text() or "" for page in pdf.pages).strip()
        if len(text) > MIN_TEXT_CHARS:
            return text
        read = _read_scan(pdf)
    return f"{SCAN_NOTE}\n{read}" if len(read) > MIN_TEXT_CHARS else None


def fetch_pdf_text(url: str, timeout: int = 30) -> str | None:
    """Download a PDF and extract its text. Returns None if the URL isn't a
    PDF or yields under 100 chars of text."""
    try:
        r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"},
                         timeout=timeout)
        if r.status_code != 200:
            return None
        return pdf_text(r.content)
    except Exception as e:
        print(f"       PDF text extraction failed: {e}")
        return None
