"""Legacy LAMMPS runner used by the fixed LangGraph workflow.

LAMMPS runs in a dedicated child process so a native-library crash or a
long-running simulation cannot take down the API process. The Python API is
preferred when it can be initialized; an installed LAMMPS executable is used
as a portability fallback.
"""

from __future__ import annotations

import multiprocessing
import os
import queue
import shutil
import signal
import subprocess
import tempfile
import time
import uuid
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Optional

from lammps_utils.lammps_launch import (
    acceleration_diagnostics,
    acceleration_fallback_reason,
    resolve_lammps_executable,
)

_IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif"}


def _evaluate_log_quality(log_path: str) -> dict[str, Any]:
    # NumPy/pandas are sizeable optional imports. Keep them off the module
    # import path when callers disable log evaluation or only need the CLI.
    from lammps_utils.lammps_vis_eval_utils.lammps_evaluator_api import (
        evaluate_log_quality,
    )

    return evaluate_log_quality(log_path)


def _lammps_cmdargs(use_gpu: bool, gpu_count: int) -> list[str]:
    if use_gpu and gpu_count < 1:
        raise ValueError("gpu_count must be at least 1 when GPU execution is enabled")
    args = ["-log", "none", "-screen", "none", "-nocite"]
    if use_gpu:
        args.extend(["-sf", "gpu", "-pk", "gpu", str(gpu_count)])
    return args


def _find_lammps_executable() -> str | None:
    return resolve_lammps_executable()


def _run_lammps_file(
    input_path: str | os.PathLike[str],
    *,
    use_gpu: bool = False,
    gpu_count: int = 1,
) -> dict[str, Any]:
    """Execute one input file and report which backend was selected.

    Runtime errors raised by ``lmp.file`` are not retried through the CLI: a
    second execution could duplicate partial outputs and cannot repair a bad
    input script. GPU-to-CPU fallback is limited to positively identified
    accelerator initialization failures.
    """
    absolute_input = str(Path(input_path).resolve())
    cmdargs = _lammps_cmdargs(use_gpu, gpu_count)
    accel_args = ["-sf", "gpu", "-pk", "gpu", str(gpu_count)] if use_gpu else []
    fallback_reason: str | None = None
    python_api_error: Exception | None = None
    lmp = None

    try:
        from lammps import lammps as lammps_api
    except Exception as exc:
        python_api_error = exc
    else:
        try:
            lmp = lammps_api(cmdargs=cmdargs)
        except Exception as exc:
            python_api_error = exc
            fallback_reason = acceleration_fallback_reason(
                accel_args,
                returncode=1,
                timed_out=False,
                output=str(exc),
            )
            if fallback_reason:
                try:
                    lmp = lammps_api(cmdargs=_lammps_cmdargs(False, gpu_count))
                except Exception as cpu_exc:
                    python_api_error = cpu_exc
        if lmp is not None:
            try:
                lmp.file(absolute_input)
            finally:
                lmp.close()
            return {
                "backend": "python_api",
                **(
                    {
                        "acceleration": acceleration_diagnostics(
                            accel_args, fallback_reason=fallback_reason
                        )
                    }
                    if fallback_reason
                    else {}
                ),
            }

    executable = _find_lammps_executable()
    if executable is None:
        detail = f" Python API error: {python_api_error}" if python_api_error else ""
        raise RuntimeError(
            "LAMMPS Python API could not be initialized and no LAMMPS executable "
            "was found. Set LAMMPS_EXECUTABLE or add lmp/lammps to PATH." + detail
        )

    effective_cmdargs = (
        _lammps_cmdargs(False, gpu_count) if fallback_reason else cmdargs
    )
    command = [executable, *effective_cmdargs, "-in", absolute_input]
    completed = subprocess.run(
        command,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if not fallback_reason:
        fallback_reason = acceleration_fallback_reason(
            accel_args,
            returncode=completed.returncode,
            timed_out=False,
            output="\n".join((completed.stderr or "", completed.stdout or "")),
        )
        if fallback_reason:
            command = [
                executable,
                *_lammps_cmdargs(False, gpu_count),
                "-in",
                absolute_input,
            ]
            completed = subprocess.run(
                command,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                check=False,
            )
    if completed.returncode != 0:
        details = (completed.stderr or completed.stdout or "").strip()
        raise RuntimeError(
            f"LAMMPS executable failed with exit code {completed.returncode}: {details}"
        )
    return {
        "backend": "executable",
        "command": command,
        "stdout": completed.stdout,
        "stderr": completed.stderr,
        **(
            {
                "acceleration": acceleration_diagnostics(
                    accel_args, fallback_reason=fallback_reason
                )
            }
            if use_gpu
            else {}
        ),
    }


def _base_result() -> dict[str, Any]:
    return {
        "status": "success",
        "summary": "",
        "outputs": {},
        "errors": [],
        "extra_info": {},
    }


def _safe_output_path(root: Path, filename: str) -> Path | None:
    if not isinstance(filename, str) or not filename.strip():
        return None
    relative = Path(filename)
    if relative.is_absolute():
        return None
    candidate = (root / relative).resolve()
    if candidate == root or root not in candidate.parents:
        return None
    return candidate


def _select_output_files(root: Path, max_files: int) -> tuple[list[str], bool]:
    priority = {"log.lammps": 0, "dump.lammpstrj": 1}
    files = [
        path.name
        for path in root.iterdir()
        if path.is_file() and path.name != "in.generated.lmp"
    ]
    files.sort(key=lambda name: (priority.get(name, 99), name))
    return files[:max_files], len(files) > max_files


def _run_lammps_worker(
    lammps_code: str,
    tmpdir: str,
    max_return_length: int,
    result_queue,
    checkout_filename_list: Optional[list[str]] = None,
    max_files: int = 5,
    is_use_evaluator_tool: bool = True,
    is_delete_tmpdir: bool = False,
    use_gpu: bool = False,
    gpu_count: int = 1,
) -> None:
    """Child-process entry point. Always attempts to publish one result."""
    result = _base_result()
    root = Path(tmpdir).resolve()
    try:
        # Put the worker and a possible CLI subprocess in an isolated process
        # group on POSIX, allowing the parent to stop the whole tree.
        if os.name != "nt":
            try:
                os.setsid()
            except OSError:
                pass

        root.mkdir(parents=True, exist_ok=True)
        input_path = root / "in.generated.lmp"
        input_path.write_text(lammps_code, encoding="utf-8")

        try:
            backend = _run_lammps_file(
                input_path,
                use_gpu=use_gpu,
                gpu_count=gpu_count,
            )
        except Exception as exc:
            result["status"] = "error"
            result["summary"] = f"LAMMPS runtime error: {exc}"
            result["errors"].append(str(exc))
            return

        result["extra_info"]["execution"] = backend
        if checkout_filename_list is None:
            target_files, truncated = _select_output_files(root, max(0, max_files))
            if truncated:
                result["summary"] = (
                    f"More than {max_files} output files were produced; "
                    f"only the first {max_files} are shown."
                )
        else:
            target_files = checkout_filename_list

        for filename in target_files:
            output_path = _safe_output_path(root, filename)
            if output_path is None:
                result["errors"].append(f"Unsafe output path ignored: {filename!r}")
                continue
            if not output_path.is_file() or output_path.suffix.lower() in _IMAGE_SUFFIXES:
                continue

            if is_use_evaluator_tool and output_path.name == "log.lammps":
                try:
                    result["extra_info"][filename] = _evaluate_log_quality(str(output_path))
                except Exception as exc:
                    result["errors"].append(f"Could not evaluate {filename}: {exc}")

            try:
                content = output_path.read_text(encoding="utf-8", errors="replace")
            except OSError as exc:
                result["errors"].append(f"Could not read {filename}: {exc}")
                continue

            if len(content) > max_return_length:
                head_length = (max_return_length + 1) // 2
                tail_length = max_return_length // 2
                tail = content[-tail_length:] if tail_length else ""
                content = (
                    f"[first {head_length} characters]\n"
                    f"{content[:head_length].strip()}\n...\n"
                    f"[last {tail_length} characters]\n{tail.strip()}"
                )
            result["outputs"][filename] = f"[{filename}]\n{content.strip()}"

        if not result["outputs"] and not result["summary"]:
            result["summary"] = (
                "LAMMPS completed successfully but produced no selected text outputs. "
                "Check the log, dump, write_data, or print commands."
            )
    except BaseException as exc:
        result["status"] = "error"
        result["summary"] = f"LAMMPS worker failed: {exc}"
        result["errors"].append(str(exc))
    finally:
        if is_delete_tmpdir:
            shutil.rmtree(root, ignore_errors=True)
        try:
            result_queue.put(result)
        except Exception:
            pass


def _stop_process_tree(process: multiprocessing.Process, grace_seconds: float = 3.0) -> None:
    if not process.is_alive():
        process.join(timeout=0.1)
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(process.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=grace_seconds,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            process.terminate()
    else:
        try:
            os.killpg(process.pid, signal.SIGTERM)
        except (OSError, ProcessLookupError):
            process.terminate()
    process.join(timeout=grace_seconds)
    if process.is_alive():
        if os.name != "nt":
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except (OSError, ProcessLookupError):
                pass
        elif hasattr(process, "kill"):
            process.kill()
        else:
            process.terminate()
        process.join(timeout=grace_seconds)


def run_lammps_in_process(
    lammps_code: str,
    max_return_length: int = 20_000,
    tmpdir: str | None = None,
    checkout_filename_list: Optional[list[str]] = None,
    timeout: float = 1_200,
    use_gpu: bool = False,
    gpu_count: int = 1,
) -> dict[str, Any]:
    """Run LAMMPS in an isolated process with a hard wall-clock timeout."""
    if timeout <= 0:
        raise ValueError("timeout must be greater than zero")
    if max_return_length < 0:
        raise ValueError("max_return_length must not be negative")
    _lammps_cmdargs(use_gpu, gpu_count)

    created_tmpdir = tmpdir is None
    workdir = (
        Path(tmpdir).resolve()
        if tmpdir
        else Path(tempfile.mkdtemp(prefix="lammps_run_"))
    )
    workdir.mkdir(parents=True, exist_ok=True)

    result_queue = multiprocessing.Queue(maxsize=1)
    process = multiprocessing.Process(
        target=_run_lammps_worker,
        args=(
            lammps_code,
            str(workdir),
            max_return_length,
            result_queue,
            checkout_filename_list,
        ),
        kwargs={
            "is_delete_tmpdir": created_tmpdir,
            "use_gpu": use_gpu,
            "gpu_count": gpu_count,
        },
    )

    started = time.monotonic()
    try:
        process.start()
        while True:
            remaining = timeout - (time.monotonic() - started)
            if remaining <= 0:
                _stop_process_tree(process)
                return {
                    **_base_result(),
                    "status": "timeout",
                    "summary": (
                        f"LAMMPS did not finish within {timeout} seconds and was stopped."
                    ),
                    "errors": ["LAMMPS execution timed out"],
                }
            try:
                result = result_queue.get(timeout=min(0.1, remaining))
                break
            except queue.Empty:
                if process.is_alive():
                    continue
                try:
                    result = result_queue.get(timeout=0.2)
                except queue.Empty:
                    return {
                        **_base_result(),
                        "status": "error",
                        "summary": (
                            "LAMMPS worker exited without a result "
                            f"(exit code {process.exitcode})."
                        ),
                        "errors": ["LAMMPS worker exited unexpectedly"],
                    }
                break

        process.join(timeout=3.0)
        if process.is_alive():
            _stop_process_tree(process)
        if not isinstance(result, dict):
            return {
                **_base_result(),
                "status": "error",
                "summary": "LAMMPS worker returned an invalid result.",
                "errors": [f"Unexpected result type: {type(result).__name__}"],
            }
        result.setdefault("extra_info", {})["elapsed_seconds"] = round(
            time.monotonic() - started, 3
        )
        return result
    except Exception as exc:
        if process.is_alive():
            _stop_process_tree(process)
        if created_tmpdir:
            shutil.rmtree(workdir, ignore_errors=True)
        return {
            **_base_result(),
            "status": "error",
            "summary": f"Could not start or supervise the LAMMPS worker: {exc}",
            "errors": [str(exc)],
        }
    finally:
        if created_tmpdir:
            shutil.rmtree(workdir, ignore_errors=True)
        result_queue.close()
        result_queue.join_thread()


def create_lammps_script(tmpdir: str) -> str:
    """Create a small Lennard-Jones smoke-test input script."""
    return f"""
units lj
atom_style atomic
lattice fcc 0.8442
region box block 0 10 0 10 0 10
create_box 1 box
create_atoms 1 box
mass 1 1.0
velocity all create 1.44 87287 loop geom
pair_style lj/cut 2.5
pair_coeff 1 1 1.0 1.0 2.5
neighbor 0.3 bin
neigh_modify delay 5
thermo 10
log {tmpdir}/log.lammps
dump 1 all atom 10 {tmpdir}/dump.lammpstrj
fix 1 all nve
run 50
""".strip()


def run_one_lammps_instance(instance_id: int) -> dict[str, Any]:
    """Run one smoke-test instance; retained for manual concurrency checks."""
    tmpdir = tempfile.mkdtemp(prefix=f"lammps_{instance_id}_{str(uuid.uuid4())[:8]}_")
    result = run_lammps_in_process(
        create_lammps_script(tmpdir),
        tmpdir=tmpdir,
        checkout_filename_list=["log.lammps", "dump.lammpstrj"],
        timeout=60,
    )
    result["instance_id"] = instance_id
    return result


def test_run_lammps_in_process(num_instances: int = 4) -> list[dict[str, Any]]:
    """Manual parallel smoke test retained for backwards compatibility."""
    results: list[dict[str, Any]] = []
    with ProcessPoolExecutor(max_workers=num_instances) as executor:
        futures = [
            executor.submit(run_one_lammps_instance, index)
            for index in range(num_instances)
        ]
        for future in as_completed(futures):
            results.append(future.result())
    return results


if __name__ == "__main__":
    for smoke_result in test_run_lammps_in_process():
        print(smoke_result)
