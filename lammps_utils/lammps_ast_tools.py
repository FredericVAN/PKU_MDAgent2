"""Thin wrapper around the `lammps-ast` PyPI package (pip install lammps-ast),
used for two things this project needs and the raw package doesn't expose as
a single call: a fast, binary-free syntax check, and a normalization step
(comment removal + variable resolution) applied before comparing/judging
scripts.

KNOWN BUG 1 - check_syntax_ast() is unreliable, default it OFF at call sites:
lammps-ast's own keyword table has large gaps, so it rejects perfectly valid
scripts whenever they use a pair_style/atom_style outside a small common set.
A batch run over 920 real scripts found only 41 "pass"; spot-checking the
"failures" showed even LAMMPS' own bundled examples/airebo/in.airebo and
examples/amoeba/in.ubiquitin get flagged, purely because the parser doesn't
recognize the airebo/amoeba style names - not because anything is wrong with
the script. In practice only scripts using the most basic styles (e.g. `melt`
with lj/cut) pass; a "fail" here says nothing about whether the script is
actually broken. lammps_agent_harness/tools.py and lammps_agent_skills/
lammps-check's MCP server no longer call check_syntax_ast() at all - their
check_syntax tool now runs a real, short-timeout LAMMPS process instead
(lammps_utils.lammps_check_systax_tools.check_can_run_lammps). lammps_workflow's
node_check_syntax still imports check_syntax_ast but keeps it behind
ENABLE_LAMMPS_AST_CHECK=False (off by default); check_can_run_lammps remains
the sole authority there too. Re-enable check_syntax_ast only as an advisory
hint, never as a gate, and always alongside a real LAMMPS run.

KNOWN BUG 2 (WORKED AROUND, see normalize_script() below) - lammps-ast's
sanitize() silently mangles LAMMPS type/id range tokens: its
evaluate_expressions() step treats any token matching `[\\d+\\-*/().eE]+`
as pure arithmetic and evaluates it, but LAMMPS' compact range syntax
(`1*3` meaning "types 1 through 3", used in pair_coeff/set/group/region/
delete_atoms etc.) matches that same character class. A closed range like
`1*3` silently becomes `3` (evaluated as multiplication) - e.g.
`pair_coeff 1*3 1*3 ...` -> `pair_coeff 3 3 ...`. Only closed ranges
(`N*M`) are affected; open ranges (`2*`, `*3`) and the bare wildcard (`*`)
fail simpleeval and are left untouched, as does anything using `$(...)`
explicit-eval syntax. Verified 2026-08-14 against lammps-ast==1.0.0.

normalize_script() now shields whitespace-bounded `N*M`-shaped tokens from
sanitize() and restores them afterward (see _protect_range_tokens /
_restore_range_tokens), so this specific corruption no longer happens.
Lines starting with `variable` are deliberately exempted from shielding:
`variable a equal 1*3` is genuine arithmetic (LAMMPS evaluates the
right-hand side of an `equal`-style variable directly, no `$()` needed),
and lammps-ast's process_and_evaluate_variables() step - which runs before
evaluate_expressions() - already resolves it correctly; shielding it too
would instead break that resolution. LAMMPS range syntax never appears on
the right-hand side of a `variable ... equal ...` definition, so this
exemption has no downside for the range-corruption case. The fix is a
pre/post text transform around the third-party sanitize() call, not a
patch to the package itself, so it keeps working across lammps-ast
versions as long as its pipeline keeps operating on whitespace-delimited
tokens (true for 1.0.0).

Despite the fix, `check_syntax_ast()`/callers of normalize_script() still
default it OFF where noted below (ENABLE_NORMALIZE_SCRIPT flags) as an
extra precaution - the shielding logic above is new and only exercised by
this project's own tests so far, and normalize_script() has at least one
other, unfixed limitation worth knowing about: lammps-ast's expand_loops()
only tracks a single `label`/loop-variable/count for the entire script (it
scans top-to-bottom and keeps overwriting them), so a script with two or
more independent `label ... jump SELF ...` loop constructs will have its
second loop expanded using the first loop's parameters. This predates the
range-token fix, is unrelated to it, and is not addressed here.

Verified against lammps-ast==1.0.0:
- sanitize(script) -> str: strips comments, resolves `variable ... equal ...`
  definitions and substitutes their usages inline (e.g. "variable T equal
  300\nfix 1 all nvt temp ${T} ${T} 100" -> "fix 1 all nvt temp 300 300 100").
- parse_to_AST(sanitized, lint=True) -> (tree, errors): never raises on
  invalid syntax when lint=True; errors is a list of ParseErrorInfo objects
  with .line/.column/.token/.text attributes (empty list if the script is
  syntactically valid).
"""

import re

from lammps_ast import parse_to_AST, sanitize

# Matches a whitespace-bounded LAMMPS range token: digits, a literal `*`,
# digits, with either side optionally empty (`1*3`, `2*`, `*3`, `*`). The
# lookaround boundaries (rather than \b) are what make this match the exact
# same tokens sanitize()'s own `line.split()`-based tokenization would see,
# so we shield precisely (and only) what it would otherwise corrupt.
_RANGE_TOKEN_RE = re.compile(r"(?<!\S)(\d*)\*(\d*)(?!\S)")
# ASCII-only, no `#`/`$`/`{`/`}` and no "v_" substring, so none of
# sanitize()'s regexes (comment stripping, ${...}/v_... substitution,
# $(...) arithmetic) mistake it for something meaningful.
_RANGE_PLACEHOLDER_RE = re.compile(r"ZZZLMPRANGE_(\d*)_X_(\d*)_ZZZ")


def _protect_range_tokens(code: str) -> str:
    """Replace bare LAMMPS range tokens (`1*3`, `2*`, `*3`, `*`) with opaque
    placeholders before handing the script to lammps-ast's sanitize(), so its
    evaluate_expressions() step can't mistake them for arithmetic (KNOWN BUG
    2 above). Skips `variable ...` lines: `variable a equal 1*3` is genuine
    arithmetic that sanitize() must still evaluate normally, and LAMMPS never
    puts range syntax on the right-hand side of a variable definition."""

    def protect_line(line: str) -> str:
        if line.lstrip().startswith("variable"):
            return line
        return _RANGE_TOKEN_RE.sub(
            lambda m: f"ZZZLMPRANGE_{m.group(1)}_X_{m.group(2)}_ZZZ", line
        )

    return "\n".join(protect_line(line) for line in code.split("\n"))


def _restore_range_tokens(code: str) -> str:
    """Undo _protect_range_tokens() after sanitize() has run."""
    return _RANGE_PLACEHOLDER_RE.sub(lambda m: f"{m.group(1)}*{m.group(2)}", code)


def normalize_script(code: str) -> str:
    """Strip comments and resolve simple variable definitions, using
    lammps-ast's own sanitizer rather than re-implementing normalization.
    Shields LAMMPS type/id range tokens (e.g. `1*3`) from sanitize()'s
    known arithmetic-evaluation bug - see KNOWN BUG 2 above."""
    return _restore_range_tokens(sanitize(_protect_range_tokens(code)))


def check_syntax_ast(code: str) -> tuple[bool, str]:
    """Static (no LAMMPS binary, no subprocess) syntax check. Returns
    (True, "") if the script parses cleanly, else (False, formatted error
    text) - formatted similarly to lammps_utils.lammps_check_systax_tools'
    _extract_error_info, for LLM-friendly error reporting."""
    try:
        sanitized = normalize_script(code)
        _tree, errors = parse_to_AST(sanitized, lint=True)
    except Exception as e:
        return False, f"AST parser raised an exception: {e}"

    if not errors:
        return True, ""

    lines = ["Static syntax check found the following errors:"]
    for err in errors:
        lines.append(
            f"  - line {err.line}, column {err.column}: unexpected token {err.token} "
            f'near "{err.text}"'
        )
    return False, "\n".join(lines)


if __name__ == "__main__":
    valid_code = """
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
run 100
"""
    ok, info = check_syntax_ast(valid_code)
    assert ok is True, f"expected valid script to pass, got info={info!r}"
    assert info == ""
    print("PASS: valid script -> check_syntax_ast == (True, '')")

    invalid_code = """
units metal
atom_style atomic
bogus_command_xyz foo bar
run 10
"""
    ok, info = check_syntax_ast(invalid_code)
    assert ok is False, "expected invalid script to fail"
    assert "bogus_command_xyz" in info, f"expected error text to mention the bad token, got: {info!r}"
    print("PASS: invalid script -> check_syntax_ast == (False, <error mentioning bogus_command_xyz>)")

    commented_code = """
# this is a comment
variable T equal 300.0
units metal   # inline comment
fix 1 all nvt temp ${T} ${T} 100.0
"""
    normalized = normalize_script(commented_code)
    assert "#" not in normalized, f"expected comments stripped, got: {normalized!r}"
    assert "${T}" not in normalized, f"expected variable substituted, got: {normalized!r}"
    assert "300" in normalized, f"expected resolved value 300 in output, got: {normalized!r}"
    print("PASS: normalize_script strips comments and resolves variables")

    range_code = """
units metal
atom_style atomic
pair_style eam/alloy
pair_coeff 1*3 1*3 potentials/xx.eam.alloy Cu Ni Al
set type 1*2 charge 0.0
group typeA type 1*3
region r1 block 2*4 EDGE EDGE EDGE EDGE EDGE
pair_coeff * * potentials/Cu_u3.eam
pair_coeff 2* 2* potentials/xx.eam.alloy Cu Ni Al
group g1 id 1*100
"""
    normalized = normalize_script(range_code)
    assert "pair_coeff 1*3 1*3" in normalized, f"expected 1*3 preserved, got: {normalized!r}"
    assert "set type 1*2 charge" in normalized, f"expected 1*2 preserved, got: {normalized!r}"
    assert "group typeA type 1*3" in normalized, f"expected 1*3 preserved, got: {normalized!r}"
    assert "region r1 block 2*4" in normalized, f"expected 2*4 preserved, got: {normalized!r}"
    assert "pair_coeff * * potentials/Cu_u3.eam" in normalized, f"expected bare * untouched, got: {normalized!r}"
    assert "pair_coeff 2* 2*" in normalized, f"expected open range untouched, got: {normalized!r}"
    assert "group g1 id 1*100" in normalized, f"expected 1*100 preserved, got: {normalized!r}"
    print("PASS: normalize_script no longer mangles LAMMPS type/id range tokens")

    range_and_variable_code = """
variable a equal 1*3
variable b equal 2^3
units metal
fix 1 all nvt temp ${a} ${a} 100.0
pair_coeff 1*3 1*3 potentials/xx.eam.alloy Cu Ni Al
"""
    normalized = normalize_script(range_and_variable_code)
    assert "fix 1 all nvt temp 3 3 100" in normalized, (
        f"expected 'variable a equal 1*3' still resolved to 3 (arithmetic, not a range), got: {normalized!r}"
    )
    assert "pair_coeff 1*3 1*3" in normalized, (
        f"expected the actual range token elsewhere in the script preserved, got: {normalized!r}"
    )
    print("PASS: normalize_script still evaluates arithmetic in 'variable ... equal ...' lines")

    print("All checks passed.")
