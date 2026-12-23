"""
Photos and files of the app chat (POST /chat/files): read the multipart
body, check every file. docs/app-chat-files.md.

Files live only in the memory of the request: never on disk, in the
database or in logs. The multipart body is parsed with the standard
library in memory (Starlette's parser spools big files to a temp file).

Type by content, not by name: JPEG, PNG, WebP, GIF, PDF. A file at most
5 MB (the model's limit, loop.MAX_ATTACHMENT_BYTES), 12 MB together,
1–3 files, a PDF at most 10 pages.

Errors: 400 bad_type (another type), 400 bad_file (broken), 413 too_big,
400 bad_value with field (text, client_id, files).

Python 3.9: no "X | Y" annotations.
"""

import io
import logging
import re
from email.parser import BytesParser
from email.policy import HTTP
from typing import Any, Dict, List, Optional, Tuple

from agent import loop
from api.auth import ApiError

log = logging.getLogger("api.files")

MAX_FILES = 3
MAX_FILE_BYTES = loop.MAX_ATTACHMENT_BYTES          # 5 MB
MAX_TOTAL_BYTES = 12 * 1024 * 1024
# The whole request: the files plus the multipart wrapping and the text.
# Caddy has the same limit for /chat/files (deploy/Caddyfile).
MAX_BODY_BYTES = 13 * 1024 * 1024
MAX_PDF_PAGES = 10
NAME_MAX = 100


def sniff(data: bytes) -> Optional[str]:
    """Media type by the first bytes, or None."""
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    if data.startswith(b"%PDF-"):
        return loop.PDF_TYPE
    return None


def pdf_pages(data: bytes) -> int:
    """Pages of a PDF; ApiError bad_file if it cannot be read."""
    try:
        from pypdf import PdfReader
        return len(PdfReader(io.BytesIO(data)).pages)
    except Exception:
        raise ApiError(400, "bad_file", "files")


def clean_name(name: Optional[str], kind: str) -> str:
    """A file name safe to show and to put in the history: no path, no control chars."""
    name = re.split(r"[\\/]", name or "")[-1]
    name = "".join(ch for ch in name if ch.isprintable()).strip()[:NAME_MAX]
    return name or ("document.pdf" if kind == "pdf" else "photo")


def check(files: List[Tuple[Optional[str], bytes]]) -> List[Dict[str, Any]]:
    """
    [(name, bytes)] -> [{media_type, data, kind, name}], or ApiError.
    kind: "photo" | "pdf" — the app's contract for attachments.
    """
    if not 1 <= len(files) <= MAX_FILES:
        raise ApiError(400, "bad_value", "files")
    if sum(len(d) for _, d in files) > MAX_TOTAL_BYTES:
        raise ApiError(413, "too_big", "files")
    out = []
    for name, data in files:
        if len(data) > MAX_FILE_BYTES:
            raise ApiError(413, "too_big", "files")
        media = sniff(data)
        if media is None:
            raise ApiError(400, "bad_type", "files")
        kind = "pdf" if media == loop.PDF_TYPE else "photo"
        if kind == "pdf" and pdf_pages(data) > MAX_PDF_PAGES:
            raise ApiError(400, "too_many_pages", "files")
        if kind == "photo" and len(data) < 32:
            raise ApiError(400, "bad_file", "files")
        out.append({"media_type": media, "data": data, "kind": kind,
                    "name": clean_name(name, kind)})
    # The same checks as the bot's photos (type and the model's size limit).
    bad = loop.check_attachments([(f["media_type"], f["data"]) for f in out])
    if bad:
        raise ApiError(413 if bad == "too_big" else 400, bad, "files")
    return out


def parse_form(content_type: str, body: bytes) -> Tuple[Dict[str, str],
                                                        List[Tuple[Optional[str], bytes]]]:
    """multipart/form-data -> ({field: text}, [(filename, bytes)] of the "files" fields)."""
    if not content_type.lower().startswith("multipart/form-data"):
        raise ApiError(400, "bad_body")
    try:
        msg = BytesParser(policy=HTTP).parsebytes(
            b"Content-Type: " + content_type.encode("latin-1") + b"\r\n\r\n" + body)
    except Exception:
        raise ApiError(400, "bad_body")
    if not msg.is_multipart():
        raise ApiError(400, "bad_body")
    fields: Dict[str, str] = {}
    files: List[Tuple[Optional[str], bytes]] = []
    for part in msg.iter_parts():
        name = part.get_param("name", header="content-disposition")
        payload = part.get_payload(decode=True) or b""
        if name == "files":
            files.append((part.get_filename(), payload))
        elif name in ("text", "client_id"):
            fields[name] = payload.decode("utf-8", errors="replace")
        else:
            raise ApiError(400, "unknown_field", str(name))
    return fields, files
