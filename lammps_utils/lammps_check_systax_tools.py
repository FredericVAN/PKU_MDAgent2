import subprocess
import tempfile
import os
import platform
import re
from dataclasses import asdict, dataclass
from functools import lru_cache
from typing import Literal

from lammps_utils.lammps_diagnostics import (
    build_lammps_diagnostic,
    format_diagnostic_for_llm,
)

def _extract_error_info(output: str) -> str:
    """
    从 LAMMPS 输出中提取关键错误信息，格式化为对 LLM 友好的格式。
    
    参数:
        output: LAMMPS 的完整输出
    
    返回:
        格式化后的错误信息字符串
    """
    lines = output.split('\n')
    error_lines = []
    last_command_line = None
    error_context = []
    
    # 提取关键信息
    for i, line in enumerate(lines):
        line_upper = line.upper()
        
        # 提取 ERROR 行
        if 'ERROR' in line_upper and ('ERROR:' in line_upper or 'ERROR ON PROC' in line_upper):
            error_lines.append(line.strip())
            # 提取错误行前后的上下文（最多前后各2行）
            start = max(0, i - 2)
            end = min(len(lines), i + 3)
            error_context = [l.strip() for l in lines[start:end] if l.strip()]
        
        # 提取 LAST COMMAND 行
        if 'LAST COMMAND:' in line_upper:
            last_command_line = line.strip()
    
    # 构建格式化的错误信息
    error_info_parts = []
    
    if error_lines:
        error_info_parts.append("错误信息:")
        for err_line in error_lines:
            error_info_parts.append(f"  - {err_line}")
    
    if last_command_line:
        error_info_parts.append(f"\n最后执行的命令: {last_command_line}")
    
    # 如果有错误上下文，添加关键上下文（只包含命令相关的行）
    if error_context:
        # 过滤出可能是命令的行（匹配常见的 LAMMPS 命令）
        command_pattern = re.compile(r'^\s*(units|atom_style|lattice|region|create_box|create_atoms|mass|pair_style|pair_coeff|velocity|thermo|fix|run|minimize|dump|log|dump_modify)', re.IGNORECASE)
        relevant_context = [line for line in error_context if command_pattern.search(line) or 'ERROR' in line.upper() or 'LAST COMMAND' in line.upper()]
        
        if relevant_context:
            error_info_parts.append("\n相关命令上下文:")
            for ctx_line in relevant_context[-5:]:  # 最多显示5行上下文
                if ctx_line.strip():
                    error_info_parts.append(f"  {ctx_line}")
    
    if error_info_parts:
        return "\n".join(error_info_parts)
    else:
        # 如果没有提取到关键信息，返回简化的输出（只包含包含 ERROR 的行）
        error_only = [line.strip() for line in lines if 'ERROR' in line.upper() and line.strip()]
        if error_only:
            return "错误信息:\n  - " + "\n  - ".join(error_only)
        return "发现错误，但无法提取详细信息"

SyntaxStatus = Literal["passed", "failed", "timeout", "unavailable"]


@dataclass(frozen=True)
class LammpsSyntaxCheckResult:
    """Result of processing the complete input with a real LAMMPS binary."""

    status: SyntaxStatus
    message: str
    diagnostic: dict
    return_code: int | None
    probe_mode: str

    @property
    def ok(self) -> bool:
        # Compatibility for older LAMMPS builds without -skiprun: the legacy
        # probe deliberately starts the real run and treats "still running,
        # no error observed" as sufficient to continue.  Keep the explicit
        # timeout status so callers can distinguish this partial validation
        # from a complete -skiprun pass.
        return self.status == "passed" or (
            self.status == "timeout" and self.probe_mode == "bounded_run"
        )

    @property
    def validation_complete(self) -> bool:
        return self.status in {"passed", "failed"}

    def as_dict(self) -> dict:
        return {
            **asdict(self),
            "ok": self.ok,
            "validation_complete": self.validation_complete,
        }


@lru_cache(maxsize=8)
def _inspect_lammps_command(command: str) -> tuple[bool, str]:
    """Return whether a command exists and the text from its help output."""
    try:
        result = subprocess.run(
            [command, "-help"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=5.0,
            text=True,
            encoding="utf-8",
            errors="ignore",
        )
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
        return False, ""
    output = result.stdout or ""
    return result.returncode == 0 or "LAMMPS" in output.upper(), output


def _resolve_lammps_command(lammps_cmd: str | None) -> tuple[str | None, str]:
    candidates = [lammps_cmd] if lammps_cmd else ["lmp", "lammps", "lmp_serial", "lmp_mpi"]
    for candidate in candidates:
        if not candidate:
            continue
        available, help_output = _inspect_lammps_command(candidate)
        if available:
            return candidate, help_output
    return None, ""


def _terminate_process_tree(process: subprocess.Popen) -> None:
    try:
        if platform.system() == "Windows":
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(process.pid)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=5.0,
            )
        else:
            process.terminate()
            try:
                process.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                process.kill()
    except Exception:
        try:
            process.kill()
        except Exception:
            pass


def _result(
    *,
    status: SyntaxStatus,
    output: str,
    code: str,
    return_code: int | None,
    probe_mode: str,
    fallback_message: str = "",
) -> LammpsSyntaxCheckResult:
    diagnostic = build_lammps_diagnostic(
        output=output,
        code=code,
        status=status,
        return_code=return_code,
        mode=probe_mode,
        fallback_message=fallback_message,
    )
    message = "" if status == "passed" else format_diagnostic_for_llm(diagnostic)
    return LammpsSyntaxCheckResult(status, message, diagnostic, return_code, probe_mode)


def check_lammps_syntax(
    code: str,
    timeout: float = 10.0,
    lammps_cmd: str | None = None,
) -> LammpsSyntaxCheckResult:
    """Process the entire script with LAMMPS, preferably using ``-skiprun``.

    ``-skiprun`` makes LAMMPS read all commands while skipping expensive run
    and minimize loops.  On older binaries the function falls back to the
    legacy bounded normal launch.  Its timeout remains explicitly reported as
    ``timeout`` but is accepted by ``result.ok`` for backward compatibility;
    ``result.validation_complete`` is false in that case.
    """
    resolved_cmd, help_output = _resolve_lammps_command(lammps_cmd)
    if resolved_cmd is None:
        return _result(
            status="unavailable",
            output="",
            code=code,
            return_code=None,
            probe_mode="unavailable",
            fallback_message="未找到 LAMMPS 可执行文件。请确保 LAMMPS 已安装并在 PATH 中。",
        )

    supports_skiprun = "-skiprun" in help_output.lower() or "-sr " in help_output.lower()
    probe_mode = "skiprun" if supports_skiprun else "bounded_run"
    with tempfile.NamedTemporaryFile(mode="w", delete=False, suffix=".in", encoding="utf-8") as tmp_file:
        tmp_path = tmp_file.name
        tmp_file.write(code)
        tmp_file.flush()

    process: subprocess.Popen | None = None
    try:
        command = [resolved_cmd]
        if supports_skiprun:
            command.append("-skiprun")
        command.extend(["-in", tmp_path, "-log", "none", "-echo", "screen", "-nonbuf"])
        process = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="ignore",
        )
        try:
            output, _ = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            partial_output = exc.output or ""
            if isinstance(partial_output, bytes):
                partial_output = partial_output.decode("utf-8", errors="ignore")
            _terminate_process_tree(process)
            partial_has_error = bool(
                re.search(
                    r"^\s*(?:ERROR(?:\s+on\s+proc\s+\d+)?|FATAL ERROR)\s*:",
                    partial_output,
                    re.MULTILINE | re.IGNORECASE,
                )
            )
            return _result(
                status="failed" if partial_has_error else "timeout",
                output=partial_output,
                code=code,
                return_code=None,
                probe_mode=probe_mode,
                fallback_message=f"LAMMPS syntax probe timed out after {timeout:g} seconds.",
            )

        # The process return code is authoritative.  A non-zero result must
        # never become a pass merely because a particular word is absent.
        # Also reject an explicit LAMMPS ERROR defensively, even if a wrapper
        # or unusual build happens to return zero.
        has_lammps_error = bool(
            re.search(r"^\s*(?:ERROR(?:\s+on\s+proc\s+\d+)?|FATAL ERROR)\s*:", output or "", re.MULTILINE | re.IGNORECASE)
        )
        status: SyntaxStatus = (
            "passed" if process.returncode == 0 and not has_lammps_error else "failed"
        )
        return _result(
            status=status,
            output=output or "",
            code=code,
            return_code=process.returncode,
            probe_mode=probe_mode,
        )
    except (FileNotFoundError, OSError) as exc:
        return _result(
            status="unavailable",
            output="",
            code=code,
            return_code=None,
            probe_mode=probe_mode,
            fallback_message=f"无法启动 LAMMPS 可执行文件 {resolved_cmd}: {exc}",
        )
    except Exception as exc:
        return _result(
            status="failed",
            output="",
            code=code,
            return_code=None,
            probe_mode=probe_mode,
            fallback_message=f"运行 LAMMPS 语法探针时发生异常: {exc}",
        )
    finally:
        if process is not None and process.poll() is None:
            _terminate_process_tree(process)
        try:
            os.remove(tmp_path)
        except OSError:
            pass


_SAFE_SWEEP_COMMANDS = {
    "compute",
    "dump",
    "dump_modify",
    "fix",
    "package",
    "suffix",
    "thermo_modify",
    "thermo_style",
}
_STRUCTURAL_SWEEP_COMMANDS = {
    "atom_style",
    "bond_style",
    "boundary",
    "change_box",
    "create_atoms",
    "create_box",
    "dimension",
    "lattice",
    "mass",
    "pair_coeff",
    "pair_style",
    "read_data",
    "read_restart",
    "region",
    "units",
}


def _strip_script_inline_comment(line: str) -> str:
    quote: str | None = None
    for index, char in enumerate(line):
        if char in {'"', "'"}:
            quote = None if quote == char else (char if quote is None else quote)
        elif char == "#" and quote is None:
            return line[:index].rstrip()
    return line.strip()


def _mask_offending_command_for_sweep(
    code: str,
    diagnostic: dict,
) -> tuple[str, str]:
    """Mask one independent command in a temporary syntax-sweep copy.

    LAMMPS stops at the first parser error.  For definition-like commands it
    is safe and useful to comment the failing command in a throw-away copy and
    ask LAMMPS to continue parsing.  Structural commands (region/create_box,
    pair setup, atom creation, and so on) are deliberately not masked because
    removing them would mostly manufacture dependency errors.
    """
    offending_line = str(diagnostic.get("offending_line") or "").strip()
    command = str(diagnostic.get("command") or "").strip().lower()
    category = str(diagnostic.get("category") or "").strip().lower()
    if not offending_line:
        return code, ""
    if command in _STRUCTURAL_SWEEP_COMMANDS:
        return code, ""
    if command not in _SAFE_SWEEP_COMMANDS and category != "unknown_command_or_style":
        return code, ""
    if category == "unknown_command_or_style" and (
        not command or not command[0].isalpha()
    ):
        return code, ""

    lines = code.splitlines(keepends=True)
    for index, raw_line in enumerate(lines):
        content = raw_line.rstrip("\r\n")
        if _strip_script_inline_comment(content.strip()) != offending_line:
            continue

        end = index
        # LAMMPS uses a trailing ampersand for continued commands.  Mask the
        # complete logical command so continuation fragments do not become
        # misleading additional diagnostics.
        while _strip_script_inline_comment(lines[end].rstrip("\r\n")).rstrip().endswith(("&", "\\")):
            if end + 1 >= len(lines):
                break
            end += 1
        for line_index in range(index, end + 1):
            original = lines[line_index]
            newline = "\r\n" if original.endswith("\r\n") else ("\n" if original.endswith("\n") else "")
            body = original[: -len(newline)] if newline else original
            lines[line_index] = f"# syntax-sweep masked: {body}{newline}"
        return "".join(lines), offending_line
    return code, ""


def check_lammps_syntax_many(
    code: str,
    timeout: float = 10.0,
    lammps_cmd: str | None = None,
    max_diagnostics: int = 4,
) -> tuple[LammpsSyntaxCheckResult, list[dict]]:
    """Return the authoritative result plus a bounded multi-error sweep.

    The first result always comes from the untouched script.  Extra
    diagnostics are advisory and are obtained only by masking safe,
    independent failing commands in temporary copies.  Old LAMMPS binaries
    keep the single-probe bounded-run behavior because a timeout cannot prove
    that the remainder of the input was parsed.
    """
    limit = max(1, min(int(max_diagnostics), 12))
    primary = check_lammps_syntax(code, timeout=timeout, lammps_cmd=lammps_cmd)
    if primary.status != "failed":
        return primary, []

    first = dict(primary.diagnostic)
    first["probe_variant"] = "authoritative"
    diagnostics = [first]
    if primary.probe_mode != "skiprun" or limit == 1:
        return primary, diagnostics

    swept_code = code
    masked_lines: list[str] = []
    seen = {(first.get("fingerprint", ""), first.get("offending_line", ""))}
    current = first
    while len(diagnostics) < limit:
        swept_code, masked = _mask_offending_command_for_sweep(swept_code, current)
        if not masked or masked in masked_lines:
            break
        masked_lines.append(masked)
        result = check_lammps_syntax(
            swept_code,
            timeout=timeout,
            lammps_cmd=lammps_cmd,
        )
        if result.status != "failed":
            break
        candidate = dict(result.diagnostic)
        # Missing IDs after masking a definition are probe artifacts, not
        # errors in the original script.
        message = str(candidate.get("message") or "").lower()
        command = str(candidate.get("command") or "").lower()
        if command in {"uncompute", "undump", "unfix"} or "could not find fix id" in message:
            break
        key = (candidate.get("fingerprint", ""), candidate.get("offending_line", ""))
        if key in seen:
            break
        seen.add(key)
        candidate["probe_variant"] = "masked_sweep"
        candidate["masked_before_probe"] = list(masked_lines)
        diagnostics.append(candidate)
        current = candidate
    return primary, diagnostics


def check_can_run_lammps(
    code: str,
    timeout: float = 10.0,
    lammps_cmd: str | None = None,
) -> tuple[bool, str]:
    """Backward-compatible wrapper around :func:`check_lammps_syntax`.

    Existing callers keep their ``(ok, errors)`` contract.  A timeout maps to
    ``ok=False`` in skiprun mode, but remains ``ok=True`` for the legacy
    bounded-run fallback used by older LAMMPS binaries.
    """
    result = check_lammps_syntax(code, timeout=timeout, lammps_cmd=lammps_cmd)
    return result.ok, result.message


# 测试代码
if __name__ == "__main__":
    # 测试用例 1: 正确的代码
    code1 = """
units metal
atom_style atomic
lattice fcc 3.615
region box block 0 5 0 5 0 5
create_box 1 box
create_atoms 1 box
mass 1 63.546
pair_style eam
pair_coeff * * potentials/Cu_u3.eam
velocity all create 300.0 12345
thermo 10
fix 1 all nve
run 10
"""
    
    # 测试用例 2: 有语法错误的代码
    code2 = """
units metal
atom_style atomic
invalid_command  # 这是一个不存在的命令
run 10
"""
    
    # 测试用例 3: 需要长时间运行的代码（验证快速检查功能）
    code3 = """
units metal
atom_style atomic
lattice fcc 3.615
region box block 0 5 0 5 0 5
create_box 1 box
create_atoms 1 box
mass 1 63.546
pair_style lj/cut 2.5
pair_coeff 1 1 1.0 1.0 2.5
velocity all create 300.0 12345
thermo 1000
fix 1 all nve
run 1000000
"""
    
    # print("=" * 60)
    # print("测试用例 1: 正确的代码（短时间运行）")
    # print("=" * 60)
    # start_time = time.time()
    # ok1, info1 = check_can_run_lammps(code1, timeout=3.0)
    # elapsed = time.time() - start_time
    # print(f"结果: {'✅ 可以运行' if ok1 else '❌ 不能运行'}, Info: {info1}")
    # print(f"耗时: {elapsed:.2f} 秒\n")
    
    # print("=" * 60)
    # print("测试用例 2: 有语法错误的代码")
    # print("=" * 60)
    # start_time = time.time()
    # ok2, info2 = check_can_run_lammps(code2, timeout=3.0)
    # elapsed = time.time() - start_time
    # print(f"结果: {'✅ 可以运行' if ok2 else '❌ 不能运行'}, Info: {info2}")
    # print(f"耗时: {elapsed:.2f} 秒\n")
    
    # print("=" * 60)
    # print("测试用例 3: 需要长时间运行的代码（run 1000000 步）")
    # print("=" * 60)
    # print("说明: 这个代码需要运行很长时间，但函数应该能在 timeout 时间内快速返回")
    # start_time = time.time()
    # ok3, info3 = check_can_run_lammps(code3, timeout=3.0)
    # elapsed = time.time() - start_time
    # print(f"结果: {'✅ 可以运行' if ok3 else '❌ 不能运行'}, Info: {info3}")
    # print(f"耗时: {elapsed:.2f} 秒")
    # if elapsed < 4.0:
    #     print("✅ 验证通过: 函数在超时时间内快速返回，没有等待模拟完成")
    # else:
    #     print("⚠️ 警告: 函数耗时较长，可能存在问题")
    # print()
    
    # print("=" * 60)
    # print("测试完成")
    # print("=" * 60)
    code_4 = """
\n    # 使用 FCC 铝，EAM 力场\n    units metal\n    atom_style atomic\n    lattice fcc 4.05\n    region box block 0 5 0 5 0 5\n    create_box 1 box\n    create_atoms 1 box\n    mass 1 26.98\n    pair_style eam\n    pair_coeff * * potentials/Al99.eam.alloy\n    velocity all create 300.0 12345\n    log lammps_run_20251119_214222_e23a/log.lammps\n    dump 1 all atom 10 lammps_run_20251119_214222_e23a/dump.lammpstrj\n    dump_modify 1 sort id\n    thermo 10\n    minimize 1.0e-4 1.0e-6 1000 10000\n    run 0\n
    """
    ok4, info4 = check_can_run_lammps(code_4, timeout=3.0)
    print(f"结果: {'✅ 可以运行' if ok4 else '❌ 不能运行'}, Info: {info4}")
    
    print("=" * 60)
    print("测试完成")
    print("=" * 60)

