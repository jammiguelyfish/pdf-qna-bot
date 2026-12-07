"""Incremental, restartable PDF ingestion shared by the CLI and the web app.

The vector store itself is the record of what has been indexed. Every chunk
carries three facts in its metadata:

* ``content_hash``: SHA-256 of the PDF's bytes, so identical content is
  recognised under any filename and an edited file is a different document;
* ``chunk_count``: how many chunks the file produced, so a file whose chunks
  were only partly written (crash, Ctrl-C) is noticed and redone;
* ``embedding_model``: so a change of model re-embeds instead of mixing
  incompatible vectors.

Chunk ids are derived from the content hash, so indexing is idempotent, and
nothing is deleted until its replacement is ready to be written.
"""
import hashlib
import logging
from dataclasses import dataclass, field
from pathlib import Path

from langchain_core.documents import Document
from langchain_text_splitters import RecursiveCharacterTextSplitter

from store import EMBEDDING_MODEL

CHUNK_SIZE = 1000
CHUNK_OVERLAP = 200

log = logging.getLogger(__name__)
# pdfminer (under pdfplumber) warns about harmless font quirks on every page.
logging.getLogger("pdfminer").setLevel(logging.ERROR)


class IngestError(Exception):
    """A PDF that cannot be indexed, with a message fit to show a user."""


def hash_file(path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def read_pages(path, source=None) -> list[Document]:
    """One Document per page; ``page`` is 0-based, as PyPDF numbers pages.

    Pages with ruled tables get their tables written out row by row (see
    ``table_pages``); every other page keeps PyPDF's plain text.
    """
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    source = source or Path(path).name
    try:
        reader = PdfReader(str(path))
        if reader.is_encrypted:
            raise IngestError("the PDF is password-protected")
        texts = [page.extract_text() or "" for page in reader.pages]
    except IngestError:
        raise
    except (PdfReadError, ValueError, OSError, KeyError, TypeError) as exc:
        raise IngestError(f"could not read the PDF ({exc})") from exc
    texts = [table or text for text, table in zip(texts, table_pages(path, len(texts)))]
    return [
        Document(page_content=text, metadata={"source": source, "page": i})
        for i, text in enumerate(texts)
    ]


# --- tables -----------------------------------------------------------------
#
# PyPDF reads a table as loose words: a row becomes one line of values and the
# column headings appear once, at the top, so "Wednesday: OFF" is lost and a
# model has to count columns to read the grid. pdfplumber finds ruled tables
# cell by cell; each row is then written as one self-describing line,
#
#   Staff Member: Elena Rostova | Section: COOKS (4) | Monday: 3:00 PM ... | Wednesday: OFF | ...
#
# which survives chunking (rows stay whole) and reads correctly on its own.
# Only tables of short values are rewritten this way (see _is_value_grid).


def _cell(value) -> str:
    return " ".join((value or "").split())


MAX_VALUE_LENGTH = 60  # average characters per cell, per column


def _is_value_grid(grid) -> bool:
    """A table of short values (times, prices, OFF), whose meaning is its column.

    Only these are rewritten. A table whose cells are paragraphs (an itinerary
    with a "Daily Schedule" column) already reads well as plain text, and a
    label repeated on every row would only dilute the search.
    """
    if len(grid) < 2 or len(grid[0]) < 2:
        return False
    for col in range(1, len(grid[0])):
        cells = [row[col] for row in grid[1:] if col < len(row) and row[col]]
        if cells and sum(map(len, cells)) / len(cells) > MAX_VALUE_LENGTH:
            return False
    return True


def _table_lines(rows, header, section):
    """Render one table's data rows; returns ``(lines, section)``.

    A row with only its first cell filled ("COOKS (4)") is a section heading:
    it is attached to the rows below it instead of being printed on its own.
    """
    names = [h or f"Column {i + 1}" for i, h in enumerate(header)]
    lines = []
    for row in rows:
        if row[0] and not any(row[1:]):
            section = row[0]
            continue
        parts = [f"{names[0]}: {row[0]}"] if row[0] else []
        if section:
            parts.append(f"Section: {section}")
        parts += [f"{name}: {value}" for name, value in zip(names[1:], row[1:]) if value]
        if parts:
            lines.append(" | ".join(parts))
    return lines, section


def table_pages(path, page_count) -> list[str]:
    """For each page, its text with tables written out row by row, or "".

    "" means "no table here, keep PyPDF's text". The prose around a table is
    kept (extracted with the table areas left out) and the rows follow it. A
    table that continues on the next page with the same header row keeps its
    current section. Table extraction is an improvement, never a requirement:
    if pdfplumber fails on a file, every page falls back to PyPDF.
    """
    import pdfplumber

    out = [""] * page_count
    try:
        with pdfplumber.open(str(path)) as pdf:
            last_header, section = None, None
            for i, page in enumerate(pdf.pages[:page_count]):
                tables = []
                for table in page.find_tables():
                    grid = [[_cell(c) for c in row] for row in table.extract()]
                    if _is_value_grid(grid):
                        tables.append((table.bbox, grid))
                if not tables:
                    continue
                tables.sort(key=lambda t: t[0][1])  # top to bottom
                boxes = [bbox for bbox, _ in tables]

                def outside(obj, boxes=boxes):
                    x = (obj["x0"] + obj["x1"]) / 2
                    y = (obj["top"] + obj["bottom"]) / 2
                    return not any(x0 <= x <= x1 and top <= y <= bottom for x0, top, x1, bottom in boxes)

                prose = page.filter(outside)
                left, top, right, bottom = page.bbox

                def text_between(y0, y1, prose=prose, left=left, right=right):
                    if y1 <= y0:
                        return ""
                    return prose.within_bbox((left, y0, right, y1)).extract_text() or ""

                # Keep reading order: the text above each table, then its rows.
                parts, y = [], top
                for (_, t_top, _, t_bottom), grid in tables:
                    parts.append(text_between(y, t_top))
                    header, rows = grid[0], grid[1:]
                    if header != last_header:
                        section = None
                    lines, section = _table_lines(rows, header, section)
                    last_header = header
                    parts.append("\n".join(lines))
                    y = max(y, t_bottom)
                parts.append(text_between(y, bottom))
                out[i] = "\n\n".join(p.strip() for p in parts if p.strip())
    except Exception:  # noqa: BLE001 - any parser failure means "use PyPDF"
        log.warning("table extraction failed for %s; using plain text", path, exc_info=True)
        return [""] * page_count
    return out


def chunk_pdf(path, source=None) -> list[Document]:
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=CHUNK_SIZE, chunk_overlap=CHUNK_OVERLAP, length_function=len
    )
    return splitter.split_documents(read_pages(path, source))


def chunk_ids(content_hash: str, n: int) -> list[str]:
    return [f"{content_hash[:32]}-{i:05d}" for i in range(n)]


def remove_document(store, content_hash: str) -> int:
    """Delete every chunk of the document with this hash; returns how many."""
    ids = store.get(where={"content_hash": content_hash})["ids"]
    if ids:
        store.delete(ids=ids)
    return len(ids)


def index_pdf(store, path, *, content_hash=None, source=None, extra=None,
              embedding_model=EMBEDDING_MODEL) -> int:
    """Index one PDF and return its chunk count.

    Safe to repeat: any earlier chunks of the same content are replaced. If
    embedding or writing fails, the partly written chunks are removed again
    before the error propagates, so a failure never leaves a half-indexed file
    behind (and if even the cleanup is cut short, ``sync_directory`` notices).
    """
    content_hash = content_hash or hash_file(path)
    chunks = chunk_pdf(path, source)
    if not chunks:
        raise IngestError("no extractable text (is it a scanned PDF?)")
    for chunk in chunks:
        chunk.metadata.update(
            {"content_hash": content_hash, "chunk_count": len(chunks),
             "embedding_model": embedding_model, **(extra or {})}
        )
    remove_document(store, content_hash)
    try:
        store.add_documents(chunks, ids=chunk_ids(content_hash, len(chunks)))
    except BaseException:
        remove_document(store, content_hash)
        raise
    return len(chunks)


@dataclass
class IndexedDoc:
    names: set = field(default_factory=set)
    expected: int = 0
    found: int = 0
    models: set = field(default_factory=set)

    @property
    def complete(self) -> bool:
        return self.found == self.expected


def list_indexed(store):
    """What the store holds: ``({content_hash: IndexedDoc}, legacy_ids)``.

    ``legacy_ids`` are chunks written before hashes were recorded; they cannot
    be matched to a file, so a sync replaces them.
    """
    data = store.get(include=["metadatas"])
    docs, legacy = {}, []
    for cid, meta in zip(data["ids"], data["metadatas"]):
        h = (meta or {}).get("content_hash")
        if not h:
            legacy.append(cid)
            continue
        doc = docs.setdefault(h, IndexedDoc())
        doc.names.add(meta.get("source", ""))
        doc.expected = max(doc.expected, int(meta.get("chunk_count", 0)))
        doc.models.add(meta.get("embedding_model"))
        doc.found += 1
    return docs, legacy


@dataclass
class SyncReport:
    added: list = field(default_factory=list)
    updated: list = field(default_factory=list)      # same name, new content
    reindexed: list = field(default_factory=list)    # unchanged file, redone (incomplete or new model)
    unchanged: list = field(default_factory=list)
    removed: list = field(default_factory=list)      # no longer in the folder
    duplicates: list = field(default_factory=list)   # (name, same content as)
    failed: list = field(default_factory=list)       # (name, reason)

    @property
    def ok(self) -> bool:
        return not self.failed


def sync_directory(store, pdf_dir, *, embedding_model=EMBEDDING_MODEL) -> SyncReport:
    """Make the index match the PDFs in ``pdf_dir``, doing only the needed work.

    Removals run first so outdated chunks disappear even if a later file fails;
    each file is committed on its own, so progress survives a crash and a
    re-run finishes the job. One unreadable PDF is reported, not fatal.
    """
    report = SyncReport()
    on_disk = {}  # content_hash -> path
    for path in sorted(Path(pdf_dir).iterdir()):
        if not path.is_file() or path.suffix.lower() != ".pdf":
            continue
        try:
            h = hash_file(path)
        except OSError as exc:
            report.failed.append((path.name, f"could not read the file ({exc})"))
            continue
        if h in on_disk:
            report.duplicates.append((path.name, on_disk[h].name))
        else:
            on_disk[h] = path

    indexed, legacy_ids = list_indexed(store)
    if legacy_ids:
        store.delete(ids=legacy_ids)

    gone_names, redo = set(), set()
    for h, doc in indexed.items():
        if h not in on_disk:
            remove_document(store, h)
            gone_names |= doc.names
        elif not doc.complete or doc.models != {embedding_model}:
            redo.add(h)
        else:
            report.unchanged.append(on_disk[h].name)

    matched = set()
    for h, path in on_disk.items():
        if h in indexed and h not in redo:
            continue
        try:
            index_pdf(store, path, content_hash=h, embedding_model=embedding_model)
        except Exception as exc:  # one bad file must not stop the rest
            report.failed.append((path.name, str(exc)))
            continue
        if h in redo:
            report.reindexed.append(path.name)
        elif path.name in gone_names:
            report.updated.append(path.name)
            matched.add(path.name)
        else:
            report.added.append(path.name)
    report.removed = sorted(gone_names - matched - {""})
    return report
