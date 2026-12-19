"""Text extraction and word-shingle fingerprints for documents."""
from __future__ import annotations

import hashlib
import logging
import re
import unicodedata
from dataclasses import dataclass
from html.parser import HTMLParser

import numpy as np

DOC_EXTENSIONS = {".txt", ".md", ".markdown", ".rst", ".log", ".html", ".htm", ".csv", ".tsv",
                  ".docx", ".pdf"}
MAX_BYTES = 20 * 1024 * 1024
SHINGLE_WORDS = 4

logging.getLogger("pypdf").setLevel(logging.ERROR)


class _Visible(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts: list[str] = []
        self._hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self._hidden += 1

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self._hidden:
            self._hidden -= 1

    def handle_data(self, data):
        if not self._hidden:
            self.parts.append(data)


def extract_text(path: str) -> str:
    """Plain text of a document. Raises for files that cannot be read as one."""
    suffix = path.lower().rsplit(".", 1)[-1]
    if suffix == "docx":
        import docx

        document = docx.Document(path)
        lines = [p.text for p in document.paragraphs]
        for table in document.tables:
            lines += [" ".join(c.text for c in row.cells) for row in table.rows]
        return "\n".join(lines)
    if suffix == "pdf":
        from pypdf import PdfReader

        return "\n".join(page.extract_text() or "" for page in PdfReader(path).pages)
    with open(path, "rb") as handle:
        raw = handle.read()
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        text = raw.decode("utf-16")
    else:
        text = raw.decode("utf-8-sig", errors="replace")
    if suffix in ("html", "htm"):
        parser = _Visible()
        parser.feed(text)
        return "\n".join(p.strip() for p in parser.parts if p.strip())
    return text


@dataclass
class DocPrint:
    text_hash: str  # hash of the word sequence, ignoring case, punctuation and layout
    shingles: np.ndarray  # sorted unique uint64 hashes of overlapping word runs
    words: int


def words_of(text: str) -> list[str]:
    return re.findall(r"\w+", unicodedata.normalize("NFKC", text).lower())


def fingerprint(path: str, size: int) -> DocPrint | None:
    if size > MAX_BYTES:
        return None
    try:
        words = words_of(extract_text(path))
    except Exception:  # encrypted, damaged or mislabelled
        return None
    if len(words) < 12:
        return None  # too little text to say anything about similarity
    runs = {" ".join(words[i:i + SHINGLE_WORDS]) for i in range(len(words) - SHINGLE_WORDS + 1)}
    hashes = [int.from_bytes(hashlib.blake2b(r.encode(), digest_size=8).digest(), "little")
              for r in runs]
    return DocPrint(
        hashlib.sha256(" ".join(words).encode()).hexdigest(),
        np.sort(np.array(hashes, dtype=np.uint64)),
        len(words),
    )


def jaccard(a: np.ndarray, b: np.ndarray) -> float:
    shared = len(np.intersect1d(a, b, assume_unique=True))
    return shared / max(1, len(a) + len(b) - shared)
