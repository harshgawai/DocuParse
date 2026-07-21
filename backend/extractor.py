"""
extractor.py – DocuParse core extraction engine
Supports: PDF, DOCX, TXT, Image (JPG/PNG)
Table extraction: PyMuPDF find_tables() – NO pdfplumber/pdfminer dependency
"""
import re
import io
import os
import sys
import logging
import threading
import traceback
from typing import Dict, List, Tuple, Any, Optional

# Configure application-level logging
logger = logging.getLogger("docuparse.extractor")
logger.setLevel(logging.INFO)
if not logger.handlers:
    ch = logging.StreamHandler()
    ch.setFormatter(logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s'))
    logger.addHandler(ch)


# ── SafeStream: installed BEFORE any third-party imports ─────────────────────
# Any library that writes to sys.stdout/stderr goes through this wrapper,
# which replaces unmappable chars instead of raising UnicodeEncodeError.
class _SafeStream:
    def __init__(self, stream):
        self._stream = stream

    def write(self, text):
        if isinstance(text, str):
            try:
                self._stream.write(text)
            except (UnicodeEncodeError, LookupError):
                # Replace any char that the underlying codec can't handle
                safe = text.encode('ascii', errors='replace').decode('ascii')
                try:
                    self._stream.write(safe)
                except Exception:
                    pass
        else:
            try:
                self._stream.write(text)
            except Exception:
                pass

    def flush(self):
        try:
            self._stream.flush()
        except Exception:
            pass

    def __getattr__(self, name):
        return getattr(self._stream, name)


if not isinstance(sys.stdout, _SafeStream):
    sys.stdout = _SafeStream(sys.stdout)
if not isinstance(sys.stderr, _SafeStream):
    sys.stderr = _SafeStream(sys.stderr)


# ── Third-party imports ───────────────────────────────────────────────────────
import cv2
import numpy as np
import fitz        # PyMuPDF ≥ 1.23 – text + table extraction + OCR fallback
import docx        # python-docx for Word files
import easyocr

# Silence all noisy internal loggers
for _name in ('pdfminer', 'pdfplumber', 'easyocr', 'fitz', 'PIL'):
    logging.getLogger(_name).setLevel(logging.CRITICAL)
    logging.getLogger(_name).addHandler(logging.NullHandler())

try:
    fitz.TOOLS.mupdf_display_errors(False)
except Exception:
    pass


# ── EasyOCR singleton ─────────────────────────────────────────────────────────
_reader = None
_reader_lock = threading.Lock()


def get_reader():
    global _reader
    if _reader is None:
        with _reader_lock:
            if _reader is None:
                _reader = easyocr.Reader(['en'], gpu=False)
    return _reader


# ── Unicode sanitisation ──────────────────────────────────────────────────────
# Plain (non-raw) string so \u escapes are real Unicode codepoints.
_BAD_CHARS = re.compile(
    '['
    '\u2500-\u257f'   # Box Drawing
    '\u2580-\u259f'   # Block Elements  ← \u2588 = █ is HERE
    '\u25a0-\u25ff'   # Geometric Shapes
    '\u2600-\u26ff'   # Miscellaneous Symbols
    '\u2700-\u27bf'   # Dingbats
    '\u2800-\u28ff'   # Braille Patterns
    '\ue000-\uf8ff'   # Private Use Area
    '\ufb00-\ufb4f'   # Alphabetic Presentation Forms
    '\ufff0-\uffff'   # Specials
    ']'
)


def _sanitize(text: str) -> str:
    """Remove/replace characters that crash Windows cp1252."""
    if not isinstance(text, str):
        return str(text)
    # Pass 1: strip known-bad Unicode ranges
    text = _BAD_CHARS.sub(' ', text)
    # Pass 2: strip C0/C1 control chars (except normal whitespace)
    text = re.sub(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]', ' ', text)
    # Pass 3: cp1252 round-trip – guaranteed catch-all for anything remaining
    text = text.encode('cp1252', errors='replace').decode('cp1252')
    # Pass 4: collapse whitespace runs (preserve newlines)
    text = re.sub(r'[^\S\n]+', ' ', text)
    return text


# ── Table helpers ─────────────────────────────────────────────────────────────
def _raw_to_dataframes(raw_tables: list) -> list:
    """Convert list-of-list-of-strings tables to sanitised pandas DataFrames."""
    import pandas as pd
    dfs = []
    for tbl in raw_tables:
        if not tbl or len(tbl) < 2:
            continue
        header = [_sanitize(str(h) if h is not None else '') for h in tbl[0]]
        rows   = [[_sanitize(str(c) if c is not None else '') for c in row]
                  for row in tbl[1:]]
        try:
            dfs.append(pd.DataFrame(rows, columns=header))
        except Exception:
            pass
    return dfs


# ── Per-format extractors ─────────────────────────────────────────────────────
def _extract_from_pdf(file_bytes: bytes) -> Tuple[str, List[Any]]:
    """
    Extracts text and tables from a PDF document using PyMuPDF.
    
    If the document lacks a proper text layer (e.g. scanned PDF), it falls back
    to EasyOCR for optical character recognition.

    Args:
        file_bytes (bytes): The raw bytes of the PDF document.

    Returns:
        Tuple[str, List[Any]]: A tuple containing the sanitized text and a list of DataFrames.
    """
    full_text: str = ''
    raw_tables: List[Any] = []

    with fitz.open(stream=file_bytes, filetype='pdf') as doc:
        for page in doc:
            # Text layer
            block_text = page.get_text('text', sort=True)
            full_text += _sanitize(block_text) + '\n'

            # Table detection (PyMuPDF ≥ 1.23 – we have 1.27)
            try:
                finder = page.find_tables()
                for tbl in finder.tables:
                    extracted = tbl.extract()   # list[list[str|None]]
                    if extracted and len(extracted) >= 2:
                        raw_tables.append(extracted)
            except (AttributeError, Exception):
                pass

    # Scanned PDF fallback – use OCR when text layer is essentially empty
    if len(full_text.strip()) < 30:
        full_text = ''
        reader = get_reader()
        with fitz.open(stream=file_bytes, filetype='pdf') as doc:
            for page in doc:
                pix = page.get_pixmap(dpi=150)
                img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(
                    pix.h, pix.w, pix.n)
                if pix.n == 4:
                    img = cv2.cvtColor(img, cv2.COLOR_RGBA2BGR)
                elif pix.n == 1:
                    img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
                else:
                    img = cv2.cvtColor(img, cv2.COLOR_RGB2BGR)
                results = reader.readtext(img)
                full_text += '\n'.join(r[1] for r in results) + '\n'
        
        logger.info("Successfully extracted text from scanned PDF via EasyOCR.")

    return _sanitize(full_text), _raw_to_dataframes(raw_tables)


def _extract_from_docx(file_bytes: bytes):
    """Returns (text: str, tables: list[DataFrame])."""
    doc  = docx.Document(io.BytesIO(file_bytes))
    text = _sanitize('\n'.join(p.text for p in doc.paragraphs))

    raw_tables = []
    for tbl in doc.tables:
        rows = [[_sanitize(cell.text.strip()) for cell in row.cells]
                for row in tbl.rows]
        if rows:
            raw_tables.append(rows)

    return text, _raw_to_dataframes(raw_tables)


def _extract_from_txt(file_bytes: bytes):
    """Returns (text: str, tables: list)."""
    for enc in ('utf-8', 'utf-16', 'latin-1'):
        try:
            return _sanitize(file_bytes.decode(enc)), []
        except (UnicodeDecodeError, LookupError):
            continue
    return _sanitize(file_bytes.decode('ascii', errors='replace')), []


def _extract_from_image(file_bytes: bytes):
    """Returns (text: str, tables: list)."""
    reader = get_reader()
    nparr  = np.frombuffer(file_bytes, np.uint8)
    img    = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
    if img is None:
        return '', []
    results = reader.readtext(img)
    return _sanitize('\n'.join(r[1] for r in results)), []


# ── Public API ────────────────────────────────────────────────────────────────
def extract_invoice_data(file_bytes: bytes, filename: str) -> Dict[str, Any]:
    """
    Processes a document to extract structured financial data.
    
    This function routes the document to the appropriate parser based on the
    file extension, extracts raw text and tables, and applies regular expression
    heuristics to identify the vendor name, date, and total amount.

    Args:
        file_bytes (bytes): The raw file bytes to process.
        filename (str): The name of the file (used for extension checking and logging).

    Returns:
        Dict[str, Any]: A dictionary containing structured data (vendor_name, total_amount, etc.).
    """
    try:
        logger.info(f"Starting extraction for file: {filename}")
        ext = os.path.splitext(filename)[1].lower()

        if ext == '.pdf':
            full_text, tables = _extract_from_pdf(file_bytes)
        elif ext in ('.docx', '.doc'):
            full_text, tables = _extract_from_docx(file_bytes)
        elif ext == '.txt':
            full_text, tables = _extract_from_txt(file_bytes)
        else:
            full_text, tables = _extract_from_image(file_bytes)

        # Clean up blank lines
        lines           = [l.strip() for l in full_text.split('\n') if l.strip()]
        full_text_clean = '\n'.join(lines)

        # ── Field heuristics ─────────────────────────────────────────────────

        # Total amount
        total_amount = None
        for pattern in (
            r'\$\s*(\d{1,3}(?:,\d{3})*(?:\.\d{2})?)',           # $1,234.56
            r'(?i)total[\s:]+(\d{1,3}(?:,\d{3})*(?:\.\d{2})?)', # Total: 1234.56
        ):
            hits = re.findall(pattern, full_text_clean)
            if hits:
                try:
                    total_amount = max(float(v.replace(',', '')) for v in hits)
                    break
                except ValueError:
                    pass

        # Date
        date_issued = None
        for dp in (
            r'\b(\d{1,2}[/-]\d{1,2}[/-]\d{2,4})\b',
            r'\b(\d{4}[/-]\d{1,2}[/-]\d{1,2})\b',
            r'\b(\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)'
            r'[a-z]*\.?\s+\d{4})\b',
        ):
            m = re.findall(dp, full_text_clean, re.IGNORECASE)
            if m:
                date_issued = m[0]
                break

        # Vendor name – first meaningful text line
        vendor_name = 'Unknown'
        for line in lines:
            if (len(line) > 3
                    and not re.match(r'^\d+$', line)
                    and not re.match(r'\d{1,2}[/-]\d{1,2}', line)):
                vendor_name = _sanitize(line[:80])
                break

        return {
            'filename':     filename,
            'vendor_name':  vendor_name,
            'total_amount': total_amount,
            'date_issued':  date_issued,
            'raw_text':     full_text_clean,
            'tables':       tables,
        }

    except Exception as e:
        logger.error(f"Error extracting data from {filename}: {e}", exc_info=True)
        return {
            'filename':     filename,
            'vendor_name':  '⚠ Extraction Error',
            'total_amount': None,
            'date_issued':  None,
            'raw_text':     _sanitize(traceback.format_exc()),
            'tables':       [],
        }
