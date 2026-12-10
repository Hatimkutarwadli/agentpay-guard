"""Load backend/corpus/**.md and cut it into chunks with metadata (decision B, DESIGN D7.2).

Each file starts with a small front-matter block (title, issuer, date, url, source_type, ...),
then Markdown. Chunking follows the document's own structure:

  1. Split into sections: a "## heading" starts a section. Circulars have no headings, so
     their numbered paragraphs ("2. It has been observed...") and the annex start sections.
  2. A section longer than MAX_CHARS is cut at paragraph (line) boundaries, and each piece
     repeats the previous line as overlap, so a sentence that depends on the one before it
     still makes sense on its own.
  3. Short neighbouring paragraphs are packed together up to TARGET_CHARS, so a chunk is
     roughly one idea: big enough to answer from, small enough to cite precisely.

The chunk id is "<file slug>#<n>". The content hash decides whether a chunk is re-embedded.
"""

import hashlib
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

CORPUS_DIR = Path(__file__).resolve().parents[2] / "corpus"
TARGET_CHARS = 1200  # ~300 tokens
MAX_CHARS = 2000  # ~500 tokens
MIN_CHARS = 250  # in a circular, a smaller section (a heading, a reference line) joins the next
SOURCE_TYPES = {"regulation", "merchant_policy", "product"}

_NUMBERED = re.compile(r"^\d{1,2}\.\s+\S")  # "2. It has been observed..." (circular paragraphs)


@dataclass(frozen=True)
class Doc:
    slug: str
    title: str
    issuer: str
    source_type: str
    url: str | None
    doc_date: date | None
    merchant: str | None
    body: str


@dataclass(frozen=True)
class Chunk:
    id: str
    doc: Doc
    section: str
    body: str

    @property
    def content_hash(self) -> str:
        # Metadata is part of what gets embedded (title + section), so it's in the hash too.
        key = "\x1f".join([self.doc.title, self.section, self.body])
        return hashlib.sha256(key.encode()).hexdigest()

    def embed_text(self) -> str:
        return f"{self.doc.title}\n{self.section}\n\n{self.body}"


def parse_doc(path: Path, text: str) -> Doc:
    if not text.startswith("---\n"):
        raise ValueError(f"{path.name}: missing front matter")
    head, _, body = text[4:].partition("\n---\n")
    meta: dict[str, str] = {}
    for line in head.splitlines():
        key, sep, value = line.partition(":")
        if sep:
            meta[key.strip()] = value.strip()
    for required in ("title", "issuer", "source_type"):
        if not meta.get(required):
            raise ValueError(f"{path.name}: front matter needs '{required}'")
    if meta["source_type"] not in SOURCE_TYPES:
        raise ValueError(f"{path.name}: unknown source_type {meta['source_type']!r}")
    return Doc(
        slug=path.stem,
        title=meta["title"],
        issuer=meta["issuer"],
        source_type=meta["source_type"],
        url=meta.get("url") or None,
        doc_date=date.fromisoformat(meta["date"]) if meta.get("date") else None,
        merchant=meta.get("merchant") or None,
        body=body.strip(),
    )


def _is_heading_line(line: str) -> bool:
    """A circular's own subheading ("Pre-transaction notification", "(a) Zero Liability of a
    Customer"): short, and not ending like a sentence or a table row."""
    return len(line) <= 80 and not re.search(r"[.:;,|]$", line) and not _NUMBERED.match(line)


def _sections(body: str) -> list[tuple[str, list[str]]]:
    """[(section name, lines)] following headings, numbered paragraphs, the annex and the rows
    that start a payment system in an annex table ("4 | Unified Payments Interface (UPI) |")."""
    sections: list[tuple[str, list[str]]] = []
    name, lines = "Introduction", []
    in_annex = False
    for line in body.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        carried: list[str] = []
        if stripped.startswith("## "):
            new, first = stripped[3:].strip(), []
        elif stripped == "Annex":
            in_annex, new, first = True, "Annex", []
        elif m := _TABLE_GROUP.match(stripped):
            new, first = f"Annex table: {m.group(2).strip()}", [stripped]
        elif _NUMBERED.match(stripped):
            number = stripped.split(".", 1)[0]
            new = f"Annex paragraph {number}" if in_annex else f"Paragraph {number}"
            first = [stripped]
            # A subheading just above a paragraph introduces it, so it moves along with it.
            while lines and _is_heading_line(lines[-1]):
                carried.insert(0, lines.pop())
        else:
            lines.append(stripped)
            continue
        if lines:
            sections.append((name, lines))
        name, lines = new, carried + first
    if lines:
        sections.append((name, lines))
    return sections


_TABLE_GROUP = re.compile(r"^(\d{1,2}) \| ([^|]{3,}) \|$")
_MERGEABLE = ("Paragraph", "Annex paragraph")


def _pack(lines: list[str]) -> list[str]:
    """Group lines into pieces of about TARGET_CHARS, never over MAX_CHARS (unless one line
    is longer by itself), with the previous line repeated as overlap when a section is split."""
    pieces: list[list[str]] = [[]]
    size = 0
    for line in lines:
        # MIN_CHARS: a heading alone isn't worth a chunk, so it stays with what follows.
        if size >= MIN_CHARS and size + len(line) > TARGET_CHARS:
            overlap = pieces[-1][-1]
            pieces.append([overlap] if len(overlap) + len(line) <= MAX_CHARS else [])
            size = sum(len(x) for x in pieces[-1])
        pieces[-1].append(line)
        size += len(line)
    return ["\n".join(p) for p in pieces if p]


def chunk_doc(doc: Doc) -> list[Chunk]:
    chunks: list[Chunk] = []
    merged: list[tuple[str, list[str]]] = []
    for name, lines in _sections(doc.body):
        # Pack small consecutive numbered paragraphs of the same kind together
        # ("Paragraph 3" + "Paragraph 4" → "Paragraph 3–4").
        kind = next((k for k in _MERGEABLE[::-1] if name.startswith(k + " ")), None)
        if (
            merged
            and kind is not None
            and merged[-1][0].startswith(kind + " ")
            and not (kind == "Paragraph" and merged[-1][0].startswith("Annex"))
            and sum(len(x) for x in merged[-1][1]) + sum(len(x) for x in lines) <= TARGET_CHARS
        ):
            prev_name, prev_lines = merged[-1]
            first = prev_name.split("–")[0].strip()
            merged[-1] = (f"{first}–{name.removeprefix(kind + ' ')}", prev_lines + lines)
        else:
            merged.append((name, lines))
    if doc.source_type == "regulation":
        # A tiny section (an annex title, a reference line) joins the section after it. Merchant
        # and product docs keep their short sections: there, a short section is a whole rule.
        i = 0
        while i < len(merged) - 1:
            name, lines = merged[i]
            if not name.startswith("Annex table") and sum(len(x) for x in lines) < MIN_CHARS:
                next_name, next_lines = merged[i + 1]
                merged[i : i + 2] = [(next_name, lines + next_lines)]
            else:
                i += 1
    for name, lines in merged:
        for piece in _pack(lines):
            chunks.append(
                Chunk(id=f"{doc.slug}#{len(chunks) + 1}", doc=doc, section=name, body=piece)
            )
    return chunks


def load_corpus(root: Path = CORPUS_DIR) -> list[Chunk]:
    chunks: list[Chunk] = []
    seen: set[str] = set()
    for path in sorted(root.rglob("*.md")):
        doc = parse_doc(path, path.read_text(encoding="utf-8"))
        if doc.slug in seen:
            raise ValueError(f"duplicate document slug {doc.slug!r}")
        seen.add(doc.slug)
        chunks.extend(chunk_doc(doc))
    return chunks
