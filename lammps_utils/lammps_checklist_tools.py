"""Structured checklist verification for LAMMPS scripts, inspired by (but
independently implemented from - lammps-ast itself does not ship a
checklist feature) the accuracy checklist described in Strachan et al.,
"Evaluating LLM-generated code for domain-specific languages: molecular
dynamics with LAMMPS" (arXiv:2603.20630).

The checklist has a fixed 6-field schema. A field value of None means
"not mentioned / not detected" and is skipped during comparison - this
module never penalizes a script for a requirement the user never stated.

Script-side fact extraction (`extract_facts_from_script`) primarily walks
the `lammps-ast` parse tree rather than regexing raw text, so it can
combine an integrator fix with a separately-specified thermostat/barostat
fix (e.g. `fix ... nve` + `fix ... temp/berendsen ...`). A regex pass
fills in whatever the AST walk leaves None, since lammps-ast==1.0.0's
grammar doesn't cover every command in use (e.g. `nph`, `press/berendsen`).
"""

import re
from typing import Callable

import json_repair

REQUIREMENTS_SCHEMA_KEYS = [
    "units",
    "ensemble",
    "target_temperature_K",
    "target_pressure",
    "lattice_type",
    "boundary",
]

# LAMMPS-defined defaults for the schema fields that have one. A script that
# omits the corresponding command is not "unset" - it's running with this
# value. Only units/boundary have a real default among the 6 fields; there
# is no default ensemble, target temperature/pressure, or lattice type (an
# absent `fix` genuinely means "not integrated", not "using some default").
_LAMMPS_COMMAND_DEFAULTS = {
    "units": "lj",
    "boundary": "p p p",
}

_REQUIREMENTS_PROMPT_TEMPLATE = """请从用户的任务描述中提取LAMMPS模拟的需求参数。仅根据任务描述提取信息，不要参考任何已生成的代码。

用户任务描述：
{user_input}

请输出一个严格的JSON对象，包含以下6个字段。对于任务描述中明确说明的参数，填写对应的值。如果参数值以不同单位或形式明确出现（例如"300K的温度"虽然单位是K但明确指定了温度），也可以提取。对于任务中未明确提及的参数，使用null。不要猜测、推断或编造任何未在任务描述中显式提及的参数值。

JSON格式要求：
- 只输出JSON，不要包含markdown围栏（```）或任何解释文字
- 必须包含这6个字段：units, ensemble, target_temperature_K, target_pressure, lattice_type, boundary
- 数值字段（如温度、压力）应该是数字或null；其他字段应该是字符串或null

输出JSON："""


def build_requirements_prompt(user_input: str) -> str:
    """Format the requirements prompt template with the user input.
    Returns the final prompt string that will be passed to the LLM."""
    return _REQUIREMENTS_PROMPT_TEMPLATE.format(user_input=user_input)


def extract_requirements_from_task(user_input: str, llm_invoke: Callable[[str], str]) -> dict:
    """Extract LAMMPS simulation requirements from a user's natural-language
    task description via a single LLM call (independent from code generation).

    Args:
        user_input: User's task description
        llm_invoke: Callback function (prompt: str) -> str that invokes an LLM.
                   Should return the LLM's text response.

    Returns:
        A dict with keys from REQUIREMENTS_SCHEMA_KEYS, each mapped to the
        extracted value or None if not stated. If JSON parsing fails,
        returns a dict with all keys set to None (fail-safe).
    """
    prompt = build_requirements_prompt(user_input)
    try:
        response = llm_invoke(prompt)
        parsed = json_repair.loads(response)
        return {key: parsed.get(key) for key in REQUIREMENTS_SCHEMA_KEYS}
    except Exception:
        # Fail-safe: return all None if JSON parsing fails
        return {key: None for key in REQUIREMENTS_SCHEMA_KEYS}


def _extract_facts_via_regex(normalized_code: str) -> dict:
    """Fallback fact extraction that regexes the raw script text. Used to
    fill in whatever `_extract_facts_via_ast` couldn't, because the
    `lammps-ast` grammar (lammps-ast==1.0.0) doesn't cover every command
    this project's scripts use - e.g. `nph` and `press/berendsen` aren't in
    its fix-style grammar, and a parse error on one statement can make the
    library's error recovery drop or flatten neighboring statements in the
    returned tree (observed when the erroring statement is the last one in
    the script). Regex has no such blind spot, at the cost of only ever
    looking at the *first* matching line."""
    facts = {key: None for key in REQUIREMENTS_SCHEMA_KEYS}

    units_match = re.search(r"^\s*units\s+(\S+)", normalized_code, re.MULTILINE)
    if units_match:
        facts["units"] = units_match.group(1)

    lattice_match = re.search(r"^\s*lattice\s+(\S+)", normalized_code, re.MULTILINE)
    if lattice_match:
        facts["lattice_type"] = lattice_match.group(1)

    boundary_match = re.search(r"^\s*boundary\s+(.+)$", normalized_code, re.MULTILINE)
    if boundary_match:
        facts["boundary"] = boundary_match.group(1).strip()

    ensemble_match = re.search(
        r"^\s*fix\s+\S+\s+\S+\s+(nve|nvt|npt|nph)\b(.*)$",
        normalized_code,
        re.MULTILINE | re.IGNORECASE,
    )
    if ensemble_match:
        facts["ensemble"] = ensemble_match.group(1).lower()
        rest = ensemble_match.group(2)

        # group(2) is the ramp's stop/target value (group(1) is the start
        # value) - "target" temperature/pressure means what the run is
        # driven toward, which is the stop value of a `start stop` pair.
        temp_match = re.search(r"\btemp\s+([-\d.eE+]+)\s+([-\d.eE+]+)", rest)
        if temp_match:
            facts["target_temperature_K"] = float(temp_match.group(2))

        pressure_match = re.search(
            r"\b(?:iso|aniso|tri|x|y|z)\s+([-\d.eE+]+)\s+([-\d.eE+]+)", rest
        )
        if pressure_match:
            facts["target_pressure"] = float(pressure_match.group(2))

    return facts


def _fix_thermostat_target(args_tree, index: int) -> float:
    """Pull the target (stop) temperature out of a berendsen/rescale/
    langevin fix's args subtree at the given child index - see the
    `fix_*_args` productions in lammps-ast's grammar for why the index
    differs per style."""
    return float(args_tree.children[index])


def _extract_facts_via_ast(normalized_code: str) -> dict:
    """Walk the lammps-ast parse tree instead of regexing raw text. Unlike
    the regex fallback, this visits *every* `fix` statement in the script,
    so it correctly combines an integrator fix (`fix ... nve`) with a
    separately-specified thermostat/barostat fix (`fix ... temp/berendsen
    ...`) - a common LAMMPS pattern the old single-regex-match
    implementation could not see at all. Falls back to an all-None dict if
    the script doesn't parse (e.g. non-LAMMPS input)."""
    facts = {key: None for key in REQUIREMENTS_SCHEMA_KEYS}
    try:
        from lammps_ast import parse_to_AST

        tree, _errors = parse_to_AST(normalized_code, lint=True)
    except Exception:
        return facts

    for node in tree.children:
        data = getattr(node, "data", None)

        if data == "units_statement" and facts["units"] is None:
            facts["units"] = str(node.children[1])
        elif data == "lattice_statement" and facts["lattice_type"] is None:
            facts["lattice_type"] = str(node.children[1])
        elif data == "boundary_statement" and facts["boundary"] is None:
            facts["boundary"] = " ".join(str(tok) for tok in node.children[1:])
        elif data == "fix_statement":
            style = node.children[3]
            style_name = getattr(style, "data", None)

            if style_name == "fix_style_nve" and facts["ensemble"] is None:
                facts["ensemble"] = "nve"
            elif style_name == "fix_style_nvt":
                facts["ensemble"] = "nvt"
                if facts["target_temperature_K"] is None:
                    facts["target_temperature_K"] = float(style.children[1].children[2])
            elif style_name == "fix_style_npt":
                facts["ensemble"] = "npt"
                for args in style.children[1:]:
                    kind = str(args.children[0])
                    if kind == "temp":
                        if facts["target_temperature_K"] is None:
                            facts["target_temperature_K"] = float(args.children[2])
                    elif facts["target_pressure"] is None:
                        facts["target_pressure"] = float(args.children[2])
            elif style_name == "fix_style_temp_berendsen" and facts["target_temperature_K"] is None:
                facts["target_temperature_K"] = _fix_thermostat_target(style.children[1], 1)
            elif style_name == "fix_style_temp_rescale" and facts["target_temperature_K"] is None:
                facts["target_temperature_K"] = _fix_thermostat_target(style.children[1], 2)
            elif style_name == "fix_style_langevin" and facts["target_temperature_K"] is None:
                facts["target_temperature_K"] = _fix_thermostat_target(style.children[1], 1)

    return facts


def extract_facts_from_script(normalized_code: str) -> dict:
    """Extract the 6-field schema from an already-normalized (comments
    stripped, variables resolved - see lammps_utils.lammps_ast_tools.normalize_script)
    LAMMPS script. Primarily walks the lammps-ast parse tree
    (`_extract_facts_via_ast`); any field it leaves as None is filled in by
    a regex pass over the raw text (`_extract_facts_via_regex`), which
    covers commands the lammps-ast grammar doesn't parse (e.g. `nph`,
    `press/berendsen`) at the cost of only matching the first occurrence.
    Any field still None after both passes is filled in from
    `_LAMMPS_COMMAND_DEFAULTS` if it has a real LAMMPS default - a script
    that omits `boundary` is not "unset", it's periodic (`p p p`), and
    treating the omission as a mismatch against a stated requirement would
    penalize a correct script. Only `units` (default `lj`) and `boundary`
    (default `p p p`) have such a default among the 6 schema fields;
    ensemble/temperature/pressure/lattice have no LAMMPS-defined default,
    so an absent fix/lattice command there still means None, not "not
    stated by the user"."""
    facts = _extract_facts_via_ast(normalized_code)
    fallback = _extract_facts_via_regex(normalized_code)
    for key in REQUIREMENTS_SCHEMA_KEYS:
        if facts[key] is None:
            facts[key] = fallback[key]
    for key, default in _LAMMPS_COMMAND_DEFAULTS.items():
        if facts[key] is None:
            facts[key] = default
    return facts


def diff_checklist(requirements: dict, facts: dict, tolerance: float = 0.05) -> tuple[str, bool]:
    """Compare a requirements dict (from extract_requirements_from_task)
    against a facts dict (from extract_facts_from_script). Fields where
    requirements[key] is None are skipped (not a mismatch). Numeric fields
    match within `tolerance` relative difference; other fields match on
    case-insensitive string equality. Returns (human_readable_summary,
    has_mismatch)."""
    lines = []
    has_mismatch = False

    for key in REQUIREMENTS_SCHEMA_KEYS:
        expected = requirements.get(key)
        if expected is None:
            continue

        actual = facts.get(key)
        if actual is None:
            lines.append(f"- {key}: user requires {expected!r}, but no matching setting was found in the script")
            has_mismatch = True
            continue

        if isinstance(expected, (int, float)) and isinstance(actual, (int, float)):
            is_match = actual == expected == 0 or (
                expected != 0 and abs(actual - expected) / abs(expected) <= tolerance
            )
        else:
            is_match = str(actual).strip().lower() == str(expected).strip().lower()

        if is_match:
            lines.append(f"- {key}: match (required {expected!r}, script has {actual!r})")
        else:
            lines.append(f"- {key}: MISMATCH - required {expected!r}, script has {actual!r}")
            has_mismatch = True

    if not lines:
        return "The user task did not state any requirement that maps to a checklist field - nothing to check programmatically.", False

    header = "程序化结构核对结果(非 LLM 判断,请作为一致性审查的依据):"
    return header + "\n" + "\n".join(lines), has_mismatch


if __name__ == "__main__":
    # Note: Run this file as: python -m lammps_utils.lammps_checklist_tools
    # from the repo root, not as: python lammps_utils/lammps_checklist_tools.py
    # The absolute import above requires the module to be accessible via PYTHONPATH.
    from lammps_utils.lammps_ast_tools import normalize_script

    script = """
units metal
atom_style atomic
lattice fcc 3.615
region box block 0 5 0 5 0 5
boundary p p p
create_box 1 box
create_atoms 1 box
mass 1 63.546
pair_style eam
pair_coeff * * potentials/Cu_u3.eam
fix 1 all npt temp 300 300 100 iso 1 1 1000
run 1000
"""
    facts = extract_facts_from_script(normalize_script(script))
    assert facts["units"] == "metal", facts
    assert facts["lattice_type"] == "fcc", facts
    assert facts["boundary"] == "p p p", facts
    assert facts["ensemble"] == "npt", facts
    assert facts["target_temperature_K"] == 300.0, facts
    assert facts["target_pressure"] == 1.0, facts
    print("PASS: extract_facts_from_script pulls all 6 fields out of an NPT script")

    # Regression test for the group(1)/group(2) bug: with start != stop, the
    # extracted "target" value must be the stop/target value (group(2)),
    # not the start value (group(1)). The script above used temp 300 300 /
    # iso 1 1 (start == stop), so it could not have caught this bug.
    ramp_script = """
units metal
atom_style atomic
lattice fcc 3.615
region box block 0 5 0 5 0 5
boundary p p p
create_box 1 box
create_atoms 1 box
mass 1 63.546
pair_style eam
pair_coeff * * potentials/Cu_u3.eam
fix 1 all npt temp 300 500 100 iso 1 5 1000
run 1000
"""
    ramp_facts = extract_facts_from_script(normalize_script(ramp_script))
    assert ramp_facts["target_temperature_K"] == 500.0, ramp_facts
    assert ramp_facts["target_pressure"] == 5.0, ramp_facts
    print("PASS: extract_facts_from_script uses the ramp's stop value (group(2)), not the start value (group(1))")

    # AST-walk coverage: a separately-specified thermostat fix, which a
    # single regex match against the ensemble-defining fix line can never
    # see (this is the gap the AST-based extraction closes).
    separate_thermostat_script = """
units metal
lattice fcc 3.615
boundary p p p
fix 1 all nve
fix 2 all temp/berendsen 300 500 100
run 1000
"""
    separate_facts = extract_facts_from_script(normalize_script(separate_thermostat_script))
    assert separate_facts["ensemble"] == "nve", separate_facts
    assert separate_facts["target_temperature_K"] == 500.0, separate_facts
    print("PASS: extract_facts_from_script combines a plain `fix nve` with a separate `fix temp/berendsen` thermostat")

    # `nph` is not in lammps-ast's fix-style grammar, so the AST walk can't
    # see it and this must fall back to the regex pass.
    nph_script = """
units metal
fix 1 all nph iso 1 5 1000
run 1000
"""
    nph_facts = extract_facts_from_script(normalize_script(nph_script))
    assert nph_facts["ensemble"] == "nph", nph_facts
    assert nph_facts["target_pressure"] == 5.0, nph_facts
    print("PASS: extract_facts_from_script falls back to regex for `nph`, which lammps-ast's grammar doesn't parse")

    # Regression for the false-positive bug: a script that correctly omits
    # `boundary` (relying on LAMMPS's default of `p p p`) must not be
    # flagged as a mismatch against a user requirement of "p p p".
    no_boundary_script = """
units metal
lattice fcc 3.615
fix 1 all nve
run 1000
"""
    no_boundary_facts = extract_facts_from_script(normalize_script(no_boundary_script))
    assert no_boundary_facts["boundary"] == "p p p", no_boundary_facts
    summary, has_mismatch = diff_checklist({**{k: None for k in REQUIREMENTS_SCHEMA_KEYS}, "boundary": "p p p"}, no_boundary_facts)
    assert has_mismatch is False, summary
    print("PASS: an omitted `boundary` command defaults to p p p, not a mismatch, per LAMMPS's actual default")

    # The same default-filling must still correctly flag a real mismatch:
    # omitting `units` defaults to `lj`, which is a genuine problem if the
    # user asked for `metal`.
    no_units_script = """
lattice fcc 3.615
fix 1 all nve
run 1000
"""
    no_units_facts = extract_facts_from_script(normalize_script(no_units_script))
    assert no_units_facts["units"] == "lj", no_units_facts
    summary, has_mismatch = diff_checklist({**{k: None for k in REQUIREMENTS_SCHEMA_KEYS}, "units": "metal"}, no_units_facts)
    assert has_mismatch is True and "lj" in summary, summary
    print("PASS: an omitted `units` command still correctly flags a mismatch against a stated requirement (default is lj, not metal)")

    requirements_match = {
        "units": "metal", "ensemble": "npt", "target_temperature_K": 300.0,
        "target_pressure": 1.0, "lattice_type": "fcc", "boundary": None,
    }
    summary, has_mismatch = diff_checklist(requirements_match, facts)
    assert has_mismatch is False, summary
    print("PASS: diff_checklist reports no mismatch when script matches requirements")

    requirements_mismatch = {
        "units": "metal", "ensemble": "nve", "target_temperature_K": 500.0,
        "target_pressure": None, "lattice_type": None, "boundary": None,
    }
    summary, has_mismatch = diff_checklist(requirements_mismatch, facts)
    assert has_mismatch is True, summary
    assert "ensemble" in summary and "MISMATCH" in summary, summary
    print("PASS: diff_checklist flags ensemble/temperature mismatch")

    requirements_empty = {key: None for key in REQUIREMENTS_SCHEMA_KEYS}
    summary, has_mismatch = diff_checklist(requirements_empty, facts)
    assert has_mismatch is False
    assert "did not state" in summary
    print("PASS: diff_checklist with no stated requirements returns a no-op summary")

    # Test extract_requirements_from_task with a fake LLM
    def _fake_llm_valid(prompt: str) -> str:
        assert "user_input" not in prompt  # placeholder must be substituted
        return '{"units": null, "ensemble": "npt", "target_temperature_K": 300, "target_pressure": null, "lattice_type": null, "boundary": null}'

    requirements_from_task = extract_requirements_from_task("Simulate Cu with NPT at 300K", _fake_llm_valid)
    assert requirements_from_task["ensemble"] == "npt", requirements_from_task
    assert requirements_from_task["target_temperature_K"] == 300, requirements_from_task
    assert requirements_from_task["units"] is None, requirements_from_task
    assert requirements_from_task["target_pressure"] is None, requirements_from_task
    assert requirements_from_task["lattice_type"] is None, requirements_from_task
    assert requirements_from_task["boundary"] is None, requirements_from_task
    print("PASS: extract_requirements_from_task parses valid JSON from fake LLM")

    # Test extract_requirements_from_task with malformed JSON (fail-safe)
    def _fake_llm_malformed(prompt: str) -> str:
        return "This is not JSON at all, just some random text"

    requirements_from_malformed = extract_requirements_from_task("Some task", _fake_llm_malformed)
    assert all(requirements_from_malformed[key] is None for key in REQUIREMENTS_SCHEMA_KEYS), requirements_from_malformed
    print("PASS: extract_requirements_from_task returns all-None dict on JSON parsing failure")

    print("All checks passed.")
