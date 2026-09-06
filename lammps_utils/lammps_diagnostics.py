"""Structured diagnostics for real-LAMMPS syntax probes.

The workflow should not require a small language model to reverse-engineer a
terse C++ error string.  This module turns common LAMMPS errors into a stable,
machine-readable shape and attaches narrowly scoped command knowledge when the
failing command can be identified.
"""

from __future__ import annotations

import hashlib
import re
from typing import Any


_COMMAND_CARDS: dict[tuple[str, str], dict[str, Any]] = {
    ("fix", "temp/rescale"): {
        "signature": "fix ID group-ID temp/rescale N Tstart Tstop window fraction",
        "hints": [
            "N must be a positive integer number of timesteps.",
            "fraction must be between 0.0 and 1.0.",
            "fix temp/rescale changes velocities but does not integrate positions; add a separate fix nve or replace it with fix nvt when appropriate.",
        ],
        "doc_url": "https://docs.lammps.org/fix_temp_rescale.html",
    },
    ("package", "gpu"): {
        "signature": "package gpu Ngpu keyword value ...",
        "hints": [
            "The package gpu command requires a LAMMPS executable built with the GPU package.",
            "If GPU acceleration is optional, remove package/suffix GPU commands; otherwise use a GPU-enabled LAMMPS build.",
        ],
        "doc_url": "https://docs.lammps.org/package.html",
    },
}

_ERROR_LINE_RE = re.compile(
    r"^\s*(?:ERROR(?:\s+on\s+proc\s+\d+)?|FATAL ERROR)\s*:\s*(.+?)\s*$",
    re.IGNORECASE | re.MULTILINE,
)
_LAST_INPUT_RE = re.compile(
    r"^\s*(?:Last input line|Last command)\s*:\s*(.+?)\s*$",
    re.IGNORECASE | re.MULTILINE,
)
_SOURCE_LOCATION_RE = re.compile(r"\s*\([^()]*\.(?:cpp|h):\d+\)\s*$", re.IGNORECASE)


def _strip_inline_comment(line: str) -> str:
    """Strip a LAMMPS comment while respecting simple quoted strings."""
    quote: str | None = None
    for index, char in enumerate(line):
        if char in {'"', "'"}:
            quote = None if quote == char else (char if quote is None else quote)
        elif char == "#" and quote is None:
            return line[:index].rstrip()
    return line.strip()


def _script_commands(code: str) -> list[str]:
    return [
        cleaned
        for raw in code.splitlines()
        if (cleaned := _strip_inline_comment(raw.strip()))
    ]


def _infer_offending_line(code: str, error_message: str) -> str:
    commands = _script_commands(code)

    match = re.search(r"Illegal\s+fix\s+(\S+)\s+command", error_message, re.IGNORECASE)
    if match:
        style = match.group(1).lower()
        for line in reversed(commands):
            tokens = line.split()
            if len(tokens) >= 4 and tokens[0].lower() == "fix" and tokens[3].lower() == style:
                return line

    match = re.search(r"Package\s+(\S+)\s+command", error_message, re.IGNORECASE)
    if match:
        style = match.group(1).lower()
        for line in reversed(commands):
            tokens = line.split()
            if len(tokens) >= 2 and tokens[0].lower() == "package" and tokens[1].lower() == style:
                return line

    match = re.search(r"Unknown command\s*:\s*(.+)", error_message, re.IGNORECASE)
    if match:
        return _strip_inline_comment(match.group(1))

    return ""


def _command_identity(line: str, error_message: str) -> tuple[str, str]:
    tokens = line.split()
    if tokens:
        command = tokens[0].lower()
        if command in {"fix", "compute", "dump"} and len(tokens) >= 4:
            return command, tokens[3].lower()
        if command == "region" and len(tokens) >= 3:
            return command, tokens[2].lower()
        if command in {
            "atom_style",
            "pair_style",
            "bond_style",
            "angle_style",
            "dihedral_style",
            "improper_style",
            "kspace_style",
            "run_style",
            "package",
        } and len(tokens) >= 2:
            return command, tokens[1].lower()
        return command, ""

    match = re.search(r"Illegal\s+fix\s+(\S+)\s+command", error_message, re.IGNORECASE)
    if match:
        return "fix", match.group(1).lower()
    match = re.search(r"Package\s+(\S+)\s+command", error_message, re.IGNORECASE)
    if match:
        return "package", match.group(1).lower()
    return "", ""


def _category(error_message: str, status: str) -> str:
    lowered = error_message.lower()
    if status == "timeout":
        return "timeout"
    if status == "unavailable":
        return "executable_unavailable"
    if "missing argument" in lowered or "expected " in lowered and " argument" in lowered:
        return "missing_arguments"
    if "without " in lowered and " package installed" in lowered:
        return "package_not_installed"
    if "unknown command" in lowered or "unrecognized" in lowered:
        return "unknown_command_or_style"
    if "invalid" in lowered or "illegal" in lowered:
        return "invalid_command_or_arguments"
    if "cannot open" in lowered or "no such file" in lowered or "not found" in lowered:
        return "missing_file"
    if status == "failed":
        return "lammps_error"
    return "none"


def _fingerprint(category: str, command: str, style: str, message: str) -> str:
    if command or style:
        return ":".join(part for part in (category, command, style) if part)
    normalized = _SOURCE_LOCATION_RE.sub("", message).lower()
    normalized = re.sub(r"\s+", " ", normalized).strip()
    digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:12]
    return f"{category}:{digest}"


def build_lammps_diagnostic(
    *,
    output: str,
    code: str,
    status: str,
    return_code: int | None = None,
    mode: str = "skiprun",
    fallback_message: str = "",
) -> dict[str, Any]:
    """Build a stable diagnostic dictionary from LAMMPS output."""
    error_matches = _ERROR_LINE_RE.findall(output or "")
    message = error_matches[-1].strip() if error_matches else fallback_message.strip()
    message = _SOURCE_LOCATION_RE.sub("", message).strip()
    if not message:
        if status == "timeout":
            message = "LAMMPS syntax probe timed out before completing."
        elif status == "unavailable":
            message = "LAMMPS executable is unavailable."
        elif status == "failed":
            message = f"LAMMPS exited with return code {return_code}."

    input_matches = _LAST_INPUT_RE.findall(output or "")
    offending_line = _strip_inline_comment(input_matches[-1]) if input_matches else ""
    if not offending_line:
        offending_line = _infer_offending_line(code, message)

    command, style = _command_identity(offending_line, message)
    category = _category(message, status)
    card = _COMMAND_CARDS.get((command, style), {})
    return {
        "status": status,
        "category": category,
        "message": message,
        "offending_line": offending_line,
        "command": command,
        "style": style,
        "signature": card.get("signature", ""),
        "hints": list(card.get("hints", [])),
        "doc_url": card.get("doc_url", ""),
        "fingerprint": _fingerprint(category, command, style, message),
        "return_code": return_code,
        "timed_out": status == "timeout",
        "probe_mode": mode,
    }


def format_diagnostic_for_llm(diagnostic: dict[str, Any]) -> str:
    """Render the structured result compactly without discarding fields."""
    import json

    return json.dumps(diagnostic, ensure_ascii=False, indent=2)
