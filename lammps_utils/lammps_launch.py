"""Cross-platform LAMMPS executable and accelerator launch helpers."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from functools import lru_cache
from pathlib import Path
from typing import Iterable


LAMMPS_EXECUTABLE_NAMES = ("lmp", "lammps", "lmp_mpi", "lmp_serial")

_GPU_UNAVAILABLE_PATTERNS = (
    re.compile(r"package\s+gpu\s+command\s+without\s+gpu\s+package\s+installed", re.I),
    re.compile(r"gpu\s+package.*(?:not\s+(?:installed|enabled|available)|without)", re.I),
    re.compile(r"could\s+not\s+find/initialize.*accelerator\s+device", re.I),
    re.compile(r"no\s+(?:compatible\s+)?(?:gpu|cuda|accelerator)\s+device", re.I),
    re.compile(r"cuda.*driver\s+version\s+is\s+insufficient", re.I),
    re.compile(r"cuda.*initialization\s+error", re.I),
    re.compile(r"libcu(?:da|dart).*?(?:not\s+found|cannot\s+open)", re.I),
)
_CUDA_DRIVER_ERROR = re.compile(r"cuda\s+(?:driver|runtime)\s+error", re.I)


def resolve_lammps_executable(configured: str | None = None) -> str | None:
    """Resolve LAMMPS consistently on Linux and Windows.

    ``LAMMPS_EXECUTABLE`` has priority and may be either an absolute path or a
    command name. PATH fallbacks preserve the historical behavior. The final
    candidate covers the default per-user directory of the Windows GUI build.
    """
    requested = (
        configured
        if configured is not None
        else os.getenv("LAMMPS_EXECUTABLE", "")
    ).strip()
    if requested:
        found = shutil.which(requested)
        if found:
            return found

    for name in LAMMPS_EXECUTABLE_NAMES:
        found = shutil.which(name)
        if found:
            return found

    local_app_data = os.getenv("LOCALAPPDATA", "").strip()
    if local_app_data:
        gui_executable = (
            Path(local_app_data) / "LAMMPS-stable-GUI" / "bin" / "lmp.exe"
        )
        if gui_executable.is_file():
            return str(gui_executable.resolve())
    return None


@lru_cache(maxsize=8)
def lammps_supports_skiprun(executable: str) -> bool:
    """Feature-detect ``-skiprun`` for the selected LAMMPS executable.

    Older LAMMPS builds do not expose this option.  Treat an unreadable or
    timed-out help command as unsupported so callers can use their legacy
    bounded-startup probe instead of failing solely on an unknown CLI flag.
    """
    try:
        completed = subprocess.run(
            [executable, "-help"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5.0,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    output = "\n".join(
        part for part in (completed.stdout, completed.stderr) if part
    ).lower()
    return "-skiprun" in output or bool(
        re.search(r"(?m)^\s*-sr\b.*\bskiprun\b", output)
    )


def acceleration_fallback_enabled() -> bool:
    """Whether an unavailable requested accelerator may fall back to CPU."""
    value = os.getenv("LAMMPS_ACCEL_FALLBACK", "1").strip().lower()
    return value not in {"0", "false", "no", "off"}


def acceleration_fallback_reason(
    accel_args: Iterable[str],
    *,
    returncode: int | None,
    timed_out: bool,
    output: str,
) -> str | None:
    """Return a reason only for an unavailable command-line GPU backend.

    Ordinary input errors must remain authoritative. In particular, noisy CUDA
    timer messages sometimes accompany a later script error; those are not
    enough to trigger a second execution.
    """
    args = [str(item).lower() for item in accel_args]
    if (
        not acceleration_fallback_enabled()
        or "gpu" not in args
        or timed_out
        or returncode in {None, 0}
    ):
        return None

    for pattern in _GPU_UNAVAILABLE_PATTERNS:
        match = pattern.search(output)
        if match:
            return match.group(0).strip()

    if _CUDA_DRIVER_ERROR.search(output):
        lammps_errors = [
            line
            for line in output.splitlines()
            if re.search(r"(?i)\bERROR(?::|\s+on\s+proc)", line)
        ]
        if not lammps_errors:
            return "CUDA driver/runtime initialization failed"
    return None


def acceleration_diagnostics(
    accel_args: Iterable[str],
    *,
    fallback_reason: str | None = None,
) -> dict[str, object]:
    requested = [str(item) for item in accel_args]
    return {
        "requested_args": requested,
        "backend": (
            "cpu_fallback"
            if fallback_reason
            else ("accelerated" if requested else "cpu")
        ),
        "fallback_to_cpu": fallback_reason is not None,
        **({"fallback_reason": fallback_reason} if fallback_reason else {}),
    }


__all__ = [
    "LAMMPS_EXECUTABLE_NAMES",
    "acceleration_diagnostics",
    "acceleration_fallback_enabled",
    "acceleration_fallback_reason",
    "lammps_supports_skiprun",
    "resolve_lammps_executable",
]
