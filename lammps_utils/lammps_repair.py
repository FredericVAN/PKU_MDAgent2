"""Constrained, auditable patches for syntax-repair iterations."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any


MAX_REPAIR_EDITS = 6
MAX_LINES_PER_EDIT = 4


@dataclass(frozen=True)
class PatchApplication:
    code: str
    applied: bool
    applied_edits: int
    error: str = ""


def build_repair_prompt(
    *,
    user_task: str,
    code: str,
    diagnostic: dict[str, Any],
    repeat_count: int,
    previous_repair_error: str = "",
    documentation: dict[str, Any] | None = None,
    diagnostics: list[dict[str, Any]] | None = None,
    documentation_list: list[dict[str, Any]] | None = None,
) -> str:
    """Ask for exact replacements instead of another whole-script rewrite."""
    import json

    retry_note = (
        f"\nThe previous patch was rejected by the patch validator: {previous_repair_error}\n"
        if previous_repair_error
        else ""
    )
    diagnostic_list = diagnostics or [diagnostic]
    grounded_docs = documentation_list or ([documentation] if documentation else [])
    documentation_note = ""
    if grounded_docs:
        documentation_note = f"""
Bounded official LAMMPS documentation lookups:
```json
{json.dumps(grounded_docs, ensure_ascii=False, indent=2)}
```
Use this documentation only for command syntax and restrictions. The real
LAMMPS re-check remains authoritative, and the documentation does not choose
the scientific protocol.
"""
    return f"""You repair LAMMPS input scripts using a small, exact patch.

User task:
{user_task}

Current script:
```lammps
{code}
```

Structured LAMMPS diagnostics from one bounded parser sweep:
```json
{json.dumps(diagnostic_list, ensure_ascii=False, indent=2)}
```
{documentation_note}

This diagnostic fingerprint has occurred {repeat_count} consecutive time(s).
{retry_note}
Return JSON only, with this exact shape:
{{
  "edits": [
    {{"old": "exact text copied from the current script", "new": "replacement text"}}
  ],
  "reason": "short explanation"
}}

Rules:
- Return 1 to {MAX_REPAIR_EDITS} edits.
- Each old value must occur exactly once in the current script.
- Fix every listed diagnostic that can be resolved without redesigning the task.
- Change only lines needed to resolve the listed diagnostics and directly coupled requirements.
- Do not rewrite or return the complete script.
- Preserve the material, potential, user-requested conditions, and output commands.
- A replacement may contain a few lines when a command requires a coupled integration fix.
"""


def retrieve_repair_documentation(
    diagnostic: dict[str, Any],
    *,
    docs_dir: str | None = None,
    top_k: int = 3,
    max_lines: int = 80,
) -> dict[str, Any]:
    """Perform one deterministic search/read grounding pass for a repair.

    This deliberately calls the transport-agnostic core functions directly;
    a fixed LangGraph node does not need a nested tool-calling agent merely to
    retrieve one official command page.
    """
    from lammps_utils.document_search import (
        read_lammps_documentation,
        search_lammps_documentation,
    )

    command = str(diagnostic.get("command") or "").strip()
    style = str(diagnostic.get("style") or "").strip()
    category = str(diagnostic.get("category") or "").replace("_", " ").strip()
    message = str(diagnostic.get("message") or "").strip()
    # When a command identity is known, keep the query canonical and short so
    # the command page outranks generic Errors_* pages that repeat the full
    # runtime message.  Fall back to the message only for unlocated errors.
    if command or style:
        query = " ".join(
            part for part in (command, style, "command", "syntax") if part
        )
    else:
        query = " ".join(part for part in (category, message) if part)
    query = query[:256]
    if not query:
        return {"status": "skipped", "reason": "diagnostic contains no searchable terms"}

    search = search_lammps_documentation(
        docs_dir=docs_dir,
        query=query,
        top_k=max(1, min(int(top_k), 20)),
    )
    if search.get("status") != "success" or not search.get("matches"):
        return {
            "status": search.get("status", "error"),
            "error_type": search.get("error_type", "no_document_match"),
            "error": search.get("error", "No matching official documentation was found."),
            "query": query,
        }

    matches = list(search["matches"])

    def normalize(value: str) -> str:
        import re

        value = value.casefold().replace("/", " ").replace("_", " ")
        value = re.sub(r"\bcommand\b", "", value)
        return " ".join(value.split())

    expected = normalize(" ".join(part for part in (command, style) if part))
    expected_stem = "_".join(part for part in (command, style.replace("/", "_")) if part)

    def match_score(match: dict[str, Any]) -> tuple[int, int]:
        title = normalize(str(match.get("title", "")))
        source = str(match.get("source", "")).casefold()
        score = 0
        if expected and title == expected:
            score += 100
        elif expected and title.startswith(expected):
            score += 80
        if expected_stem and source.startswith(expected_stem.casefold()):
            score += 60
        if command and normalize(command) in title:
            score += 10
        if style and normalize(style) in title:
            score += 20
        # Preserve search relevance as a tie breaker.
        return score, -matches.index(match)

    selected = max(matches, key=match_score)
    read = read_lammps_documentation(
        docs_dir=docs_dir,
        doc_id=str(selected["doc_id"]),
        section="Syntax",
        max_lines=max(1, min(int(max_lines), 240)),
    )
    if read.get("status") == "success":
        content = read.get("content", "")
        read_status = "success"
    else:
        # Keep this a single search/read pass.  The search snippet is still a
        # bounded official-doc observation when a page lacks a Syntax heading.
        content = selected.get("snippet", "")
        read_status = "snippet_fallback"

    return {
        "status": "success",
        "read_status": read_status,
        "query": query,
        "documentation_version": search.get("documentation_version", ""),
        "doc_id": selected.get("doc_id", ""),
        "title": selected.get("title", ""),
        "source": selected.get("source", ""),
        "content": content,
        "warning": search.get("warning", ""),
    }


def apply_constrained_patch(code: str, payload: Any) -> PatchApplication:
    """Apply model-proposed exact replacements after strict scope checks."""
    if not isinstance(payload, dict):
        return PatchApplication(code, False, 0, "Repair response is not a JSON object.")
    edits = payload.get("edits")
    if not isinstance(edits, list) or not 1 <= len(edits) <= MAX_REPAIR_EDITS:
        return PatchApplication(
            code,
            False,
            0,
            f"Repair must contain between 1 and {MAX_REPAIR_EDITS} edits.",
        )

    updated = code
    applied = 0
    for index, edit in enumerate(edits, start=1):
        if not isinstance(edit, dict):
            return PatchApplication(code, False, 0, f"Edit {index} is not an object.")
        old = edit.get("old")
        new = edit.get("new")
        if not isinstance(old, str) or not old:
            return PatchApplication(code, False, 0, f"Edit {index} has an empty or invalid old value.")
        if not isinstance(new, str):
            return PatchApplication(code, False, 0, f"Edit {index} has an invalid new value.")
        if len(old.splitlines()) > MAX_LINES_PER_EDIT or len(new.splitlines()) > MAX_LINES_PER_EDIT:
            return PatchApplication(
                code,
                False,
                0,
                f"Edit {index} exceeds the {MAX_LINES_PER_EDIT}-line scope limit.",
            )
        occurrences = updated.count(old)
        if occurrences != 1:
            return PatchApplication(
                code,
                False,
                0,
                f"Edit {index} old value must occur exactly once; found {occurrences} occurrences.",
            )
        updated = updated.replace(old, new, 1)
        applied += 1

    if updated == code:
        return PatchApplication(code, False, 0, "Repair did not change the script.")
    if not updated.strip():
        return PatchApplication(code, False, 0, "Repair would remove the entire script.")
    return PatchApplication(updated, True, applied)
