"""Bounded, read-only search over a local official LAMMPS documentation snapshot."""

from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from html.parser import HTMLParser
import os
from pathlib import Path
import re
import shutil

import json_repair


SUPPORTED_TEXT_SUFFIXES = frozenset({".html", ".htm", ".md", ".rst", ".txt"})
MAX_DOCUMENT_FILES = 5_000
MAX_TEXT_FILE_BYTES = 2_000_000
DEFAULT_MAX_CHARS = 12_000


@dataclass(frozen=True)
class DocumentationRecord:
    doc_id: str
    title: str
    content: str
    source_name: str


class _HTMLTextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []
        self.title_parts: list[str] = []
        self._in_title = False
        self._ignored_depth = 0

    def handle_starttag(self, tag: str, attrs) -> None:
        if tag in {"script", "style", "nav"}:
            self._ignored_depth += 1
        if tag == "title":
            self._in_title = True
        if tag in {"p", "div", "br", "li", "h1", "h2", "h3", "h4", "pre", "dt", "dd"}:
            self.parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style", "nav"} and self._ignored_depth:
            self._ignored_depth -= 1
        if tag == "title":
            self._in_title = False
        if tag in {"p", "div", "li", "h1", "h2", "h3", "h4", "pre", "dt", "dd"}:
            self.parts.append("\n")

    def handle_data(self, data: str) -> None:
        if self._ignored_depth:
            return
        self.parts.append(data)
        if self._in_title:
            self.title_parts.append(data)


def discover_lammps_docs_dir(configured_dir: str | Path | None = None) -> Path | None:
    """Find an installed documentation tree without downloading anything."""
    candidates: list[Path] = []
    configured = configured_dir or os.getenv("LAMMPS_DOCS_DIR")
    if configured:
        try:
            resolved = Path(configured).expanduser().resolve()
        except OSError:
            return None
        return resolved if resolved.is_dir() and _looks_like_lammps_docs(resolved) else None
    # A completed repository snapshot is the reproducible training default.
    # Explicit LAMMPS_HOME/executable installations remain available when no
    # bundled snapshot exists, and LAMMPS_DOCS_DIR always overrides everything.
    candidates.extend(_repository_snapshot_candidates())
    lammps_home = os.getenv("LAMMPS_HOME") or os.getenv("LAMMPS_DIR")
    if lammps_home:
        base = Path(lammps_home).expanduser()
        candidates.extend((base / "Doc", base / "doc" / "html", base / "doc" / "src", base / "doc"))
    executable = shutil.which("lmp") or shutil.which("lammps")
    if executable:
        base = Path(executable).resolve().parent.parent
        candidates.extend((base / "Doc", base / "doc" / "html", base / "doc" / "src", base / "doc"))
    for candidate in candidates:
        try:
            resolved = candidate.resolve()
        except OSError:
            continue
        if resolved.is_dir() and _looks_like_lammps_docs(resolved):
            return resolved
    return None


def search_lammps_documentation(
    *, docs_dir: str | Path | None = None, query: str, top_k: int = 5
) -> dict:
    root = discover_lammps_docs_dir(docs_dir)
    if root is None:
        return _error(
            "lammps_docs_not_configured",
            "No official local LAMMPS documentation was found. Set LAMMPS_DOCS_DIR to an "
            "installed HTML/RST documentation tree.",
        )
    query = str(query).strip()
    if not query or len(query) > 256:
        return _error("invalid_query", "query must contain 1 to 256 characters")
    try:
        records = _load_catalog(str(root), _catalog_stamp(root))
    except DocumentationCatalogError as exc:
        return _error(exc.error_type, str(exc))
    terms = _tokens(query)
    phrase = query.casefold()
    command_phrase = _command_phrase(query)
    matches = []
    for record in records:
        searchable = f"{record.title}\n{record.content}".casefold()
        present = sorted(term for term in terms if term in searchable)
        if not present and phrase not in searchable:
            continue
        title_folded = record.title.casefold()
        score = 4.0 * len(present) / max(1, len(terms))
        if phrase in searchable:
            score += 4.0
        if phrase in title_folded:
            score += 5.0
        if command_phrase:
            command_title = f"{command_phrase} command"
            if title_folded.startswith(command_title):
                score += 12.0
            elif title_folded.startswith(command_phrase):
                score += 7.0
            if command_title in searchable:
                score += 4.0
        score += min(sum(title_folded.count(term) for term in present), 4) * 0.25
        matches.append(
            {
                "doc_id": record.doc_id,
                "title": record.title,
                "source": record.source_name,
                "score": round(score, 6),
                "matched_terms": present,
                "snippet": _snippet(record.content, query, present),
            }
        )
    matches.sort(key=lambda item: (-item["score"], item["title"].casefold(), item["doc_id"]))
    top_k = max(1, min(int(top_k), 20))
    return {
        "status": "success",
        "query": query,
        "documentation_version": _documentation_version(records, root),
        "source": "official_local_lammps_documentation",
        "match_count": len(matches),
        "matches": matches[:top_k],
        "warning": "Documentation describes command syntax; it does not choose a scientifically valid protocol.",
    }


def read_lammps_documentation(
    *, docs_dir: str | Path | None = None, doc_id: str, section: str = "",
    start_line: int = 1, max_lines: int = 120, max_chars: int = DEFAULT_MAX_CHARS,
) -> dict:
    root = discover_lammps_docs_dir(docs_dir)
    if root is None:
        return _error("lammps_docs_not_configured", "No official local LAMMPS documentation was found.")
    try:
        records = _load_catalog(str(root), _catalog_stamp(root))
    except DocumentationCatalogError as exc:
        return _error(exc.error_type, str(exc))
    record = next((item for item in records if item.doc_id == doc_id), None)
    if record is None:
        return _error("document_not_found", "doc_id must be copied exactly from search_lammps_docs")
    lines = record.content.splitlines()
    section = str(section).strip()
    if section:
        section_index = next(
            (index for index, line in enumerate(lines) if section.casefold() in line.casefold()), None
        )
        if section_index is None:
            return _error("section_not_found", f"Section text was not found in {doc_id}: {section}")
        # ``start_line`` is one-based; begin immediately after the matched
        # heading/text so a short bounded read contains the section body.
        start_line = section_index + 2
    start_line = max(1, int(start_line))
    max_lines = max(1, min(int(max_lines), 240))
    max_chars = max(1_000, min(int(max_chars), 30_000))
    excerpt: list[str] = []
    characters = 0
    for line in lines[start_line - 1 : start_line - 1 + max_lines]:
        addition = line + "\n"
        if characters + len(addition) > max_chars:
            break
        excerpt.append(line)
        characters += len(addition)
    end_line = start_line + len(excerpt) - 1
    return {
        "status": "success",
        "doc_id": record.doc_id,
        "title": record.title,
        "source": record.source_name,
        "documentation_version": _documentation_version(records, root),
        "section_query": section or None,
        "start_line": start_line,
        "end_line": end_line,
        "truncated": end_line < len(lines),
        "content": "\n".join(excerpt),
        "warning": "Validate the selected command and protocol with the actual LAMMPS executable.",
    }


class DocumentationCatalogError(RuntimeError):
    def __init__(self, error_type: str, message: str):
        super().__init__(message)
        self.error_type = error_type


@lru_cache(maxsize=8)
def _load_catalog(root_text: str, stamp: int) -> tuple[DocumentationRecord, ...]:
    del stamp
    root = Path(root_text)
    records: list[DocumentationRecord] = []
    paths = sorted(
        (
            path
            for path in root.rglob("*")
            if path.is_file() and _is_within(path.resolve(), root)
        ),
        key=lambda path: str(path).casefold(),
    )
    for path in paths[:MAX_DOCUMENT_FILES]:
        suffix = path.suffix.casefold()
        if suffix in SUPPORTED_TEXT_SUFFIXES and path.stat().st_size <= MAX_TEXT_FILE_BYTES:
            content, title = _read_text_document(path)
            if content:
                relative = path.relative_to(root).as_posix()
                records.append(DocumentationRecord(f"lammps-doc:{relative}", title, content, relative))
    if not records:
        raise DocumentationCatalogError(
            "lammps_docs_empty",
            "The configured directory contains no readable LAMMPS HTML/RST/text documents.",
        )
    return tuple(records)


def _read_text_document(path: Path) -> tuple[str, str]:
    raw = path.read_text(encoding="utf-8", errors="replace")
    if path.suffix.casefold() in {".html", ".htm"}:
        parser = _HTMLTextExtractor()
        parser.feed(raw)
        content = _normalize_text("".join(parser.parts))
        title = " ".join(parser.title_parts).strip()
    else:
        content = _normalize_text(raw)
        title = ""
    if not title:
        title = next((line.strip("#= -") for line in content.splitlines() if line.strip()), path.stem)
    return content, title[:240]


def _looks_like_lammps_docs(root: Path) -> bool:
    marker_names = {
        "manual.html", "manual.rst", "commands_all.html",
        "commands_all.rst", "index.html", "lammps-docs-manifest.json",
    }
    names = {path.name.casefold() for path in root.iterdir() if path.is_file()}
    if names & marker_names:
        if "index.html" not in names or len(names) > 1:
            return True
        try:
            return "lammps" in (root / "index.html").read_text(encoding="utf-8", errors="ignore")[:20_000].casefold()
        except OSError:
            return False
    return any(
        path.name.casefold().startswith("fix_") and path.suffix.casefold() in SUPPORTED_TEXT_SUFFIXES
        for path in root.iterdir() if path.is_file()
    )


def _repository_snapshot_candidates() -> tuple[Path, ...]:
    """Return completed repository snapshots, preferring the requested version."""
    snapshots_root = Path(__file__).resolve().parents[1] / "lammps_docs"
    if not snapshots_root.is_dir():
        return ()
    requested = os.getenv("LAMMPS_DOCS_VERSION", "").strip().casefold()
    candidates: list[tuple[bool, str, Path]] = []
    for manifest_path in snapshots_root.glob("*/manifest.json"):
        try:
            manifest = json_repair.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        html_dir = manifest_path.parent / "html"
        if not html_dir.is_dir() or not _looks_like_lammps_docs(html_dir):
            continue
        version = str(manifest.get("lammps_version", "")).strip()
        candidates.append((bool(requested and version.casefold() == requested), version, html_dir))
    candidates.sort(key=lambda item: (not item[0], item[1].casefold()), reverse=False)
    return tuple(item[2] for item in candidates)


def _catalog_stamp(root: Path) -> int:
    try:
        return root.stat().st_mtime_ns
    except OSError:
        return 0


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def _documentation_version(records: tuple[DocumentationRecord, ...], root: Path) -> str:
    configured = os.getenv("LAMMPS_DOCS_VERSION", "").strip()
    if configured:
        return configured
    manifest_path = root.parent / "manifest.json" if root.name.casefold() == "html" else root / "manifest.json"
    if manifest_path.is_file():
        try:
            version = str(
                json_repair.loads(manifest_path.read_text(encoding="utf-8")).get(
                    "lammps_version", ""
                )
            ).strip()
        except (OSError, ValueError):
            version = ""
        if version:
            return version
    pattern = re.compile(
        r"LAMMPS[^\n]{0,80}?"
        r"((?:\d{1,2}\s*)?[A-Z][a-z]{2}\s*20\d{2}(?:\s*-?\s*[Uu]pdate\s*\d+)?)"
    )
    for record in records:
        match = pattern.search(record.content[:4_000])
        if match:
            return match.group(1)
    return "local-snapshot-version-not-detected"


def _normalize_text(value: str) -> str:
    lines = [re.sub(r"[ \t]+", " ", line).rstrip() for line in value.replace("\r", "").split("\n")]
    return "\n".join(lines).strip()


def _tokens(value: str) -> set[str]:
    return {token for token in re.findall(r"[a-z0-9][a-z0-9_./+-]*", value.casefold()) if len(token) > 1}


def _command_phrase(query: str) -> str:
    tokens = re.findall(r"[a-z0-9][a-z0-9_./+-]*", query.casefold())
    if len(tokens) >= 2 and tokens[0] in {
        "fix", "compute", "pair_style", "bond_style", "angle_style", "dihedral_style",
        "improper_style", "kspace_style", "dump", "region", "group", "variable",
        "create_atoms", "read_data", "molecule", "run", "minimize",
    }:
        return f"{tokens[0]} {tokens[1]}"
    return ""


def _snippet(content: str, query: str, terms: Iterable[str], radius: int = 280) -> str:
    folded = content.casefold()
    positions = [folded.find(query.casefold())]
    positions.extend(folded.find(term) for term in terms)
    position = min((item for item in positions if item >= 0), default=0)
    start = max(0, position - radius)
    end = min(len(content), position + radius)
    return re.sub(r"\s+", " ", content[start:end]).strip()


def _error(error_type: str, message: str) -> dict:
    return {"status": "error", "error_type": error_type, "error": message, "matches": []}
