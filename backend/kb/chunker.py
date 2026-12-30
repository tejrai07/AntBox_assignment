"""Section-aware Markdown chunker for OpsLedger operational policy documents."""

from __future__ import annotations

import re
from pathlib import Path
from pydantic import BaseModel

from backend.config import KB_DOCS_DIR


class PolicyChunk(BaseModel):
    """Single numbered section chunk from an operational policy document."""

    chunk_id: str
    doc_id: str
    doc_title: str
    section_id: str
    section_title: str
    citation: str
    effective_date: str
    text: str


_TITLE_RE = re.compile(r"^#\s+(.+)$", re.MULTILINE)
_DOC_ID_RE = re.compile(r"\*\*Document ID:\*\*\s*`([^`]+)`")
_EFFECTIVE_DATE_RE = re.compile(r"\*\*Effective Date:\*\*\s*`([^`]+)`")
_SECTION_RE = re.compile(r"^##\s+(§[\d.]+)\s+(.+)$", re.MULTILINE)


def parse_policy_file(path: Path) -> list[PolicyChunk]:
    """Parse a single Markdown policy document into section-level PolicyChunks."""
    raw = path.read_text(encoding="utf-8")

    title_match = _TITLE_RE.search(raw)
    doc_title = title_match.group(1).strip() if title_match else path.stem

    doc_id_match = _DOC_ID_RE.search(raw)
    doc_id = doc_id_match.group(1).strip() if doc_id_match else path.stem

    eff_match = _EFFECTIVE_DATE_RE.search(raw)
    effective_date = eff_match.group(1).strip() if eff_match else "2025-01-01"

    section_matches = list(_SECTION_RE.finditer(raw))
    chunks: list[PolicyChunk] = []

    for idx, match in enumerate(section_matches):
        section_id = match.group(1).strip()
        section_title = match.group(2).strip()
        start = match.end()
        end = section_matches[idx + 1].start() if idx + 1 < len(section_matches) else len(raw)
        body = raw[start:end].strip()

        citation = f"{doc_title} {section_id}"
        full_text = f"[{citation}] {section_title}\n{body}"

        chunks.append(
            PolicyChunk(
                chunk_id=f"{doc_id}:{section_id}",
                doc_id=doc_id,
                doc_title=doc_title,
                section_id=section_id,
                section_title=section_title,
                citation=citation,
                effective_date=effective_date,
                text=full_text,
            )
        )

    return chunks


def load_all_policy_chunks(docs_dir: Path | None = None) -> list[PolicyChunk]:
    """Load and chunk all policy Markdown files in deterministic filename order."""
    directory = docs_dir or KB_DOCS_DIR
    chunks: list[PolicyChunk] = []
    for md_path in sorted(directory.glob("*.md")):
        chunks.extend(parse_policy_file(md_path))
    return chunks
