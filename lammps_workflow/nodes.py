import json
import os
import sys
from typing import Annotated

import json_repair
from typing_extensions import TypedDict

from langchain_core.messages import AIMessage
from langgraph.graph import END
from langgraph.graph.message import add_messages

from lammps_utils.prompt import (
    generate_lammps_script_prompt,
    lammps_evaluator_system_prompt,
    lammps_syntax_check_prompt,
)
from lammps_utils.common_utils import (
    cal_reward,
    extract_codestr_from_outputstr,
    extract_jsonstr_from_outputstr,
    generate_random_dirname,
)
from lammps_utils.lammps_check_systax_tools import check_lammps_syntax_many
from lammps_utils.lammps_potential_tools import check_lammps_potentials_tool
from lammps_utils.lammps_repair import (
    apply_constrained_patch,
    build_repair_prompt,
    retrieve_repair_documentation,
)
from lammps_utils.lammps_run_tools import run_lammps_in_process
from lammps_utils.log_utils import log_to_file

from lammps_workflow.llm import code_llm, get_llm_model_name, judge_llm

CHECK_SYNTAX_METHOD = "TOOL"
LOG_FILE = "lammps.log"
MAX_GENERATE_CODE_TIME = 5
PASS_REWARD = 1  # Range: 0~1


def _env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() not in {"0", "false", "no", "off"}


def _env_int(name: str, default: int, minimum: int, maximum: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError:
        value = default
    return max(minimum, min(value, maximum))


MAX_REPAIR_CODE_TIME = _env_int(
    "LAMMPS_WORKFLOW_MAX_REPAIR_ATTEMPTS", 5, 0, 50
)
DEFAULT_REPAIR_ENABLED = _env_bool("LAMMPS_WORKFLOW_ENABLE_REPAIR", False)
REPAIR_DOCS_MODE = os.getenv("LAMMPS_WORKFLOW_REPAIR_DOCS", "auto").strip().lower()
if REPAIR_DOCS_MODE not in {"auto", "always", "off"}:
    REPAIR_DOCS_MODE = "auto"
SYNTAX_DOCS_ENABLED = _env_bool(
    "LAMMPS_WORKFLOW_SYNTAX_DOCS",
    REPAIR_DOCS_MODE != "off",
)
SYNTAX_DOC_TOP_K = _env_int(
    "LAMMPS_WORKFLOW_SYNTAX_DOC_TOP_K",
    _env_int("LAMMPS_WORKFLOW_REPAIR_DOC_TOP_K", 3, 1, 20),
    1,
    20,
)
SYNTAX_DOC_MAX_LINES = _env_int(
    "LAMMPS_WORKFLOW_SYNTAX_DOC_MAX_LINES",
    _env_int("LAMMPS_WORKFLOW_REPAIR_DOC_MAX_LINES", 80, 1, 240),
    1,
    240,
)
SYNTAX_DOC_MAX_DIAGNOSTICS = _env_int(
    "LAMMPS_WORKFLOW_SYNTAX_DOC_MAX_DIAGNOSTICS", 4, 1, 12
)
SYNTAX_MAX_DIAGNOSTICS = _env_int(
    "LAMMPS_WORKFLOW_SYNTAX_MAX_DIAGNOSTICS", 4, 1, 12
)

MODULE_SCORE_LIMITS = {
    "A1": 3,
    "A2": 1,
    "A3": 1,
    "A4": 1,
    "A5": 2,
    "A6": 1,
    "A7": 1,
    "A8": 1,
    "A9": 1,
    "A10": 1,
    "A11": 1,
    "A12": 2,
    "A13": 3,
    "A14": 1,
    "A15": 10,
}


def _score_from_details(items, limits=None):
    """Recover a bounded score when a model omits the summary object."""
    if not isinstance(items, list):
        return 0

    total = 0
    for item in items:
        if not isinstance(item, dict):
            continue
        try:
            score = int(item.get("score", 0))
        except (TypeError, ValueError):
            continue
        if limits is not None:
            item_id = str(item.get("id", "")).upper()
            if item_id not in limits:
                continue
            score = max(0, min(score, limits[item_id]))
        total += score
    return total


def _parse_llm_json_response(content: str):
    """Parse every LLM JSON response with tolerant repair enabled."""
    return json_repair.loads(extract_jsonstr_from_outputstr(content))


def log(msg: str) -> None:
    """Print to console and append the same message to LOG_FILE."""
    try:
        print(msg)
    except UnicodeEncodeError:
        console_encoding = sys.stdout.encoding or "utf-8"
        safe_message = msg.encode(console_encoding, errors="replace").decode(console_encoding)
        print(safe_message)
    log_to_file(msg, LOG_FILE)


class LammpsState(TypedDict):
    """
    State dictionary containing:
    - user_input: user requirement
    - lammps_code: generated LAMMPS script
    - run_result: LAMMPS run result
    - eval_result: evaluator score (JSON string)
    - generate_time: current iteration count
    """
    messages: Annotated[list, add_messages]
    user_input: str
    checkout_filename_list: list[str]
    lammps_code: str
    run_result: str
    eval_result: str
    final_score: int
    generate_time: int
    repair_time: int
    repair_attempt_time: int
    repair_rejection_count: int
    repair_rejected_total: int
    generate_dir: str
    llm_name: str
    abs_generate_dir: str
    penalty_detail: str
    reward: float
    potential_check_message: str  # Potential file check result
    potential_all_ready: bool     # Whether all potential files are ready
    syntax_check_result: bool     # Syntax check result
    syntax_errors: str            # Syntax error details
    syntax_diagnostic: dict       # Structured current diagnostic
    syntax_diagnostics: list[dict]
    syntax_diagnostic_history: list[dict]
    syntax_error_repeat_count: int
    syntax_last_primary_fingerprint: str
    syntax_probe_status: str      # passed/failed/timeout/unavailable
    repair_applied: bool
    repair_error: str
    repair_enabled: bool
    repair_docs_mode: str
    repair_doc_context: dict
    syntax_docs_enabled: bool
    syntax_doc_contexts: list[dict]
    syntax_doc_cache: dict
    repair_strategy: str
    best_syntax_code: str
    best_syntax_checkout_filename_list: list[str]
    best_run_code: str
    best_run_result: dict
    best_run_checkout_filename_list: list[str]
    best_run_eval_result: str
    best_run_final_score: int
    best_run_reward: float
    last_node_source: str         # Previous node source
    is_can_run: bool              # Whether the script can run
    workflow_error: str           # Unhandled workflow error, if any


def node_init(state: LammpsState):
    generate_dir = generate_random_dirname()
    # Create temporary directory (will be deleted later)
    os.makedirs(generate_dir)
    # Get absolute path
    abs_generate_dir = os.path.abspath(generate_dir)
    state["abs_generate_dir"] = abs_generate_dir
    state["generate_dir"] = generate_dir
    state["llm_name"] = get_llm_model_name(code_llm)
    state["generate_time"] = 0
    state["repair_time"] = 0
    state["repair_attempt_time"] = 0
    state["repair_rejection_count"] = 0
    state["repair_rejected_total"] = 0
    state["user_input"] = state["messages"][-1].content
    state["workflow_error"] = ""
    state["syntax_diagnostic"] = {}
    state["syntax_diagnostics"] = []
    state["syntax_diagnostic_history"] = []
    state["syntax_error_repeat_count"] = 0
    state["syntax_last_primary_fingerprint"] = ""
    state["syntax_probe_status"] = ""
    state["repair_applied"] = False
    state["repair_error"] = ""
    requested_repair = state.get("repair_enabled")
    state["repair_enabled"] = (
        requested_repair if isinstance(requested_repair, bool) else DEFAULT_REPAIR_ENABLED
    )
    state["repair_docs_mode"] = REPAIR_DOCS_MODE
    state["repair_doc_context"] = {}
    requested_docs = state.get("syntax_docs_enabled")
    state["syntax_docs_enabled"] = (
        requested_docs if isinstance(requested_docs, bool) else SYNTAX_DOCS_ENABLED
    )
    state["syntax_doc_contexts"] = []
    state["syntax_doc_cache"] = {}
    state["repair_strategy"] = ""
    state["best_syntax_code"] = ""
    state["best_syntax_checkout_filename_list"] = []
    state["best_run_code"] = ""
    state["best_run_result"] = {}
    state["best_run_checkout_filename_list"] = []
    state["best_run_eval_result"] = ""
    state["best_run_final_score"] = 0
    state["best_run_reward"] = 0.0

    # Set initial node source
    state["last_node_source"] = "init"

    return state

# Node 1: Generate LAMMPS script
def node_generate(state: LammpsState):
    """
    Generate or fix LAMMPS code.
    Determines generation strategy based on the previous node source.
    """
    # Determine the previous node source
    last_node_source = state.get("last_node_source", "init")
    lammps_code = state.get("lammps_code", "")
    penalty_detail = state.get("penalty_detail", "")
    eval_result = state.get("eval_result", "")
    log(f"Generate node - previous node source: {last_node_source}")

    if last_node_source == "init":
        # First generation: from init node, generate from scratch
        prompt = f"""System prompt:
        {generate_lammps_script_prompt(state["generate_dir"])}

        User task:
        {state["user_input"]}
        """
        print("First-time LAMMPS script generation")

    elif last_node_source in {"check_syntax", "repair"}:
        # From syntax check node: syntax errors found, need to fix
        syntax_errors = state.get("syntax_errors", "")
        syntax_check_result = state.get("syntax_check_result", "")
        syntax_diagnostics = state.get("syntax_diagnostics", [])
        syntax_doc_contexts = state.get("syntax_doc_contexts", [])
        repair_error = state.get("repair_error", "")
        repeat_count = state.get("syntax_error_repeat_count", 1)
        best_baseline = state.get("best_run_code") or state.get("best_syntax_code", "")
        prompt = f"""System prompt:
        {generate_lammps_script_prompt(state["generate_dir"])}

        # User task:
        {state["user_input"]}

        ## Previously generated script:
        {lammps_code}

        ## Previous syntax check result: {syntax_check_result}
        ### Detailed check info
        {syntax_errors}

        ### All diagnostics found by the bounded parser sweep
        {json.dumps(syntax_diagnostics, ensure_ascii=False, indent=2)}

        ### Bounded official LAMMPS documentation context
        {json.dumps(syntax_doc_contexts, ensure_ascii=False, indent=2)}

        ### Previous constrained-patch rejection, if any
        {repair_error}

        ### Last known syntax-valid/runnable baseline, if one exists
        {best_baseline}

        This is full-script regeneration attempt {state.get("generate_time", 0) + 1};
        the primary diagnostic fingerprint has appeared {repeat_count} time(s).
        Return the complete script, but make the smallest coherent correction:
        preserve unrelated commands and do not replace already valid syntax with
        speculative alternatives. Please fix all listed syntax errors. The first
        diagnostic is authoritative; later masked-sweep diagnostics are
        advisory findings from temporary copies of the same script.
        """
        print("Fixing syntax errors")

    elif last_node_source == "check_potentials":
        # From potential check node: potential file errors, need to fix
        potential_check_message = state.get("potential_check_message", "")
        prompt = f"""System prompt:
        {generate_lammps_script_prompt(state["generate_dir"])}
        # Previous potential file check result:
        {potential_check_message}

        ## Previously generated script:
        {lammps_code}

        Please fix the errors in the code based on the potential file check results.
        """
        print("Fixing potential file errors")

    elif last_node_source == "eval":
        # From evaluation node: code has issues, need improvement
        prompt = f"""System prompt:
        {generate_lammps_script_prompt(state["generate_dir"])}

        # User task:
        {state["user_input"]}

        ## The previously generated LAMMPS script has issues. Please identify its shortcomings based on the evaluation results below, and **modify or rewrite** the code accordingly:
        - Fix errors or unreasonable parts in the code in a targeted manner
        - Retain the correct parts from the previous code
        - Ensure the new script meets the task requirements and avoids previous errors

        ## Previously generated script:
        {lammps_code}

        ## Previous evaluation result:
        {eval_result}
        """
        print("Improving code based on evaluation results")

    else:
        # Unknown source, default handling
        prompt = f"""System prompt:
        {generate_lammps_script_prompt(state["generate_dir"])}

        User task:
        {state["user_input"]}
        """
        print(f"Unknown node source: {last_node_source}, using default generation strategy")

    res = code_llm.invoke(prompt)
    response_content = res.content.strip()
    res_json = _parse_llm_json_response(response_content)
    if isinstance(res_json, dict):
        code_value = res_json.get("code", "")
        checkout_filename_list = res_json.get("checkout_filename_list")
    elif isinstance(res_json, str):
        code_value = res_json.strip() or response_content
        checkout_filename_list = None
    else:
        code_value = ""
        checkout_filename_list = None

    code_str = extract_codestr_from_outputstr(code_value).strip()
    if not code_str:
        raise ValueError("The code model response did not contain a LAMMPS script.")
    if not isinstance(checkout_filename_list, list) or not all(
        isinstance(filename, str) for filename in checkout_filename_list
    ):
        checkout_filename_list = state.get(
            "checkout_filename_list", ["log.lammps", "dump.lammpstrj"]
        )
    checkout_filename_list = [
        os.path.basename(filename.replace("\\", "/"))
        for filename in checkout_filename_list
        if filename.strip()
    ]
    if not checkout_filename_list:
        checkout_filename_list = ["log.lammps", "dump.lammpstrj"]
    state["lammps_code"] = code_str
    state["checkout_filename_list"] = checkout_filename_list
    # A newly generated candidate has not inherited validation from its parent.
    state["is_can_run"] = False

    # Add generated message
    state["messages"].append(AIMessage(content=response_content))
    state["generate_time"] = state.get("generate_time", 0) + 1
    state["repair_rejection_count"] = 0

    # Set current node source for the next node
    state["last_node_source"] = "generate"

    log("Code generation complete")
    return state


def node_repair(state: LammpsState):
    """Apply a small exact patch for the current structured diagnostic."""
    diagnostic = state.get("syntax_diagnostic", {})
    diagnostics = state.get("syntax_diagnostics", []) or [diagnostic]
    doc_contexts = state.get("syntax_doc_contexts", [])
    successful_docs = [
        context for context in doc_contexts if context.get("status") == "success"
    ]
    state["repair_strategy"] = (
        "multi_diagnostic+command_card+official_docs"
        if successful_docs
        else "multi_diagnostic+command_card"
    )
    prompt = build_repair_prompt(
        user_task=state.get("user_input", ""),
        code=state.get("lammps_code", ""),
        diagnostic=diagnostic,
        repeat_count=state.get("syntax_error_repeat_count", 1),
        previous_repair_error=state.get("repair_error", ""),
        diagnostics=diagnostics,
        documentation_list=successful_docs,
    )
    state["repair_attempt_time"] = state.get("repair_attempt_time", 0) + 1
    try:
        response = code_llm.invoke(prompt)
        response_content = response.content.strip()
        payload = _parse_llm_json_response(response_content)
        application = apply_constrained_patch(state.get("lammps_code", ""), payload)
        state["repair_applied"] = application.applied
        state["repair_error"] = application.error
        if application.applied:
            state["lammps_code"] = application.code
            state["is_can_run"] = False
            state["repair_time"] = state.get("repair_time", 0) + 1
            state["repair_rejection_count"] = 0
            message = (
                f"Applied {application.applied_edits} constrained syntax-repair "
                f"edit(s) for {diagnostic.get('fingerprint', 'unknown diagnostic')}."
            )
        else:
            state["repair_rejection_count"] = state.get("repair_rejection_count", 0) + 1
            state["repair_rejected_total"] = state.get("repair_rejected_total", 0) + 1
            message = f"Rejected constrained syntax repair: {application.error}"
        state["messages"].append(AIMessage(content=message))
    except Exception as exc:
        state["repair_applied"] = False
        state["repair_error"] = f"Could not parse or apply repair response: {exc}"
        state["repair_rejection_count"] = state.get("repair_rejection_count", 0) + 1
        state["repair_rejected_total"] = state.get("repair_rejected_total", 0) + 1
        state["messages"].append(AIMessage(content=state["repair_error"]))

    state["last_node_source"] = "repair"
    return state

# Node 1.2: Check syntax errors
def node_check_syntax(state: LammpsState):
    """
    Check LAMMPS code for syntax errors. Only identifies issues, does not fix code.
    """
    print("Checking syntax errors...")
    log_to_file("Starting syntax check", LOG_FILE)

    generate_dir = state.get("generate_dir", "")
    lammps_code = state.get("lammps_code", "")
    if not lammps_code:
        log("No LAMMPS code to check")
        state["syntax_check_result"] = False
        state["syntax_probe_status"] = "failed"
        state["syntax_errors"] = "No LAMMPS code to check"
        state["last_node_source"] = "check_syntax"
        return state

    if CHECK_SYNTAX_METHOD == "TOOL":
        check_result, diagnostics = check_lammps_syntax_many(
            lammps_code,
            max_diagnostics=SYNTAX_MAX_DIAGNOSTICS,
        )
        state["syntax_probe_status"] = check_result.status
        state["syntax_diagnostic"] = check_result.diagnostic
        state["syntax_diagnostics"] = diagnostics
        if check_result.ok:
            state["syntax_check_result"] = True
            if check_result.validation_complete:
                check_message = "Syntax check passed, no errors found"
            else:
                check_message = (
                    "Legacy bounded syntax probe timed out without an observed LAMMPS "
                    "error; accepted for compatibility, but the full script was not parsed."
                )
            state["syntax_errors"] = check_message
            state["is_can_run"] = True
            state["syntax_error_repeat_count"] = 0
            state["repair_error"] = ""
            state["best_syntax_code"] = lammps_code
            state["best_syntax_checkout_filename_list"] = list(
                state.get("checkout_filename_list", [])
            )
            state["messages"].append(AIMessage(content=check_message))
        else:
            diagnostic = check_result.diagnostic
            history = list(state.get("syntax_diagnostic_history", []))
            history.extend(diagnostics or [diagnostic])
            state["syntax_diagnostic_history"] = history
            fingerprint = diagnostic.get("fingerprint", "")
            if state.get("syntax_last_primary_fingerprint") == fingerprint:
                repeat_count = state.get("syntax_error_repeat_count", 0) + 1
            else:
                repeat_count = 1
            state["syntax_last_primary_fingerprint"] = fingerprint
            state["syntax_error_repeat_count"] = repeat_count
            doc_contexts = []
            if state.get("syntax_docs_enabled", SYNTAX_DOCS_ENABLED):
                cache = dict(state.get("syntax_doc_cache", {}))
                for item in (diagnostics or [diagnostic])[:SYNTAX_DOC_MAX_DIAGNOSTICS]:
                    item_fingerprint = str(item.get("fingerprint") or "")
                    if item_fingerprint not in cache:
                        try:
                            context = retrieve_repair_documentation(
                                item,
                                docs_dir=os.getenv("LAMMPS_DOCS_DIR"),
                                top_k=SYNTAX_DOC_TOP_K,
                                max_lines=SYNTAX_DOC_MAX_LINES,
                            )
                        except Exception as exc:
                            context = {
                                "status": "error",
                                "error_type": "documentation_lookup_failed",
                                "error": str(exc),
                            }
                        context["diagnostic_fingerprint"] = item_fingerprint
                        cache[item_fingerprint] = context
                    doc_contexts.append(cache[item_fingerprint])
                state["syntax_doc_cache"] = cache
            state["syntax_doc_contexts"] = doc_contexts
            state["repair_doc_context"] = doc_contexts[0] if doc_contexts else {}
            state["syntax_check_result"] = False
            state["syntax_errors"] = json.dumps(
                diagnostics or [diagnostic], ensure_ascii=False, indent=2
            )
            state["is_can_run"] = False
            state["messages"].append(
                AIMessage(
                    content=(
                        f"Syntax probe {check_result.status}; found "
                        f"{len(diagnostics or [diagnostic])} diagnostic(s) in one sweep; "
                        f"primary fingerprint repeated {repeat_count} time(s):\n"
                        f"{state['syntax_errors']}"
                    )
                )
            )
    else:
        try:
            syntax_prompt = lammps_syntax_check_prompt(lammps_code, generate_dir)

            syntax_response = code_llm.invoke(syntax_prompt)
            syntax_content = syntax_response.content.strip()

            # Parse LLM response
            try:
                syntax_json = _parse_llm_json_response(syntax_content)

                has_errors = syntax_json.get("has_errors", False)
                error_description = syntax_json.get("error_description", "")
                error_list = syntax_json.get("error_list", [])
                suggestions = syntax_json.get("suggestions", "")

                if has_errors:
                    log(f"Syntax errors found: {error_description}")

                    # Build detailed error information
                    error_details = f"""
                    Syntax check found the following errors:
                    - Error description: {error_description}
                    - Error list: {', '.join(error_list) if error_list else 'None'}
                    - Suggestions: {suggestions}
                    """

                    state["syntax_check_result"] = False
                    state["syntax_errors"] = f"ERROR summary: {error_description}\n ERROR details: {error_details}"

                    # Add syntax check result to message history
                    state["messages"].append(AIMessage(content=f"Syntax check result: {error_details}"))

                else:
                    log("Syntax check passed, no errors found")
                    state["syntax_check_result"] = True
                    state["syntax_errors"] = ""

                    # Add check result to message history
                    check_message = "Syntax check result: passed, no errors found"
                    state["messages"].append(AIMessage(content=check_message))

            except Exception as parse_error:
                log(f"Syntax check response parse failed: {parse_error}")
                state["syntax_check_result"] = False
                state["syntax_errors"] = f"Syntax check response parse failed: {str(parse_error)}"

                # Add raw response to message history
                state["messages"].append(AIMessage(content=f"Syntax check raw response: {syntax_content}"))

        except Exception as e:
            log(f"Syntax check failed: {e}")
            state["syntax_check_result"] = False
            state["syntax_errors"] = f"Syntax check failed: {str(e)}"
            state["messages"].append(AIMessage(content=f"Syntax check failed: {str(e)}"))

    # Set current node source for the next node
    state["last_node_source"] = "check_syntax"

    log("Syntax check complete")
    return state

# Node 1.5: Check potential file dependencies
def node_check_potentials(state: LammpsState):
    """
    Check potential file dependencies in LAMMPS code.
    """
    print("Checking potential file dependencies...")
    log_to_file("Starting potential file check", LOG_FILE)

    lammps_code = state.get("lammps_code", "")
    if not lammps_code:
        print("No LAMMPS code to check")
        state["potential_check_message"] = "No LAMMPS code to check"
        return state

    # Check potential file dependencies
    print("Checking potential file dependencies...")
    try:
        potential_result = check_lammps_potentials_tool(lammps_code, top_k=10)
        potential_all_ready = potential_result.get("all_ready", False)
        potential_check_message = f"Potential file check result: {potential_result['message']}"
        state["potential_all_ready"] = potential_all_ready
        state["potential_check_message"] = potential_check_message
        log(potential_check_message)
        # Add potential check result to message history
        state["messages"].append(AIMessage(content=potential_check_message))

    except Exception as e:
        potential_check_message = f"Potential file check tool error: {e}"
        state["potential_check_message"] = potential_check_message
        log(potential_check_message)
        state["messages"].append(AIMessage(content=potential_check_message))

    # Set current node source for the next node
    state["last_node_source"] = "check_potentials"

    log("Potential file check complete")
    return state

# Node 2: Run LAMMPS script
def node_run(state: LammpsState):
    code = state.get("lammps_code", "")
    log("--- Running code ---")
    result = run_lammps_in_process(
        code,
        max_return_length=6000,
        tmpdir=state["generate_dir"],
        checkout_filename_list=state["checkout_filename_list"],
    )
    state["run_result"] = result
    state["messages"].append(AIMessage(content=str(result)))
    # Check if run was successful
    state["is_can_run"] = result.get("status", "failed") == "success"
    if state["is_can_run"]:
        state["best_run_code"] = code
        state["best_run_result"] = result
        state["best_run_checkout_filename_list"] = list(
            state.get("checkout_filename_list", [])
        )
        # These are filled with the matching evaluator values in node_eval.
        state["best_run_eval_result"] = ""
        state["best_run_final_score"] = 0
        state["best_run_reward"] = 0.0
    # Set current node source for the next node
    state["last_node_source"] = "run"

    log("Code execution complete")
    return state


# Node 3: Evaluate LAMMPS script
def node_eval(state: LammpsState):
    # Evaluate the lammps_code
    # If this is the first evaluation
    if state.get("eval_result", None) is None:
        prompt = f"""{lammps_evaluator_system_prompt}
                # Input
                ## user_input:
                {state["user_input"]}

                ## lammps_code:
                {state["lammps_code"]}

                ## run_result:
                {state["run_result"]}
                """
    else:
        prompt = f"""{lammps_evaluator_system_prompt}
        # Input
        ## user_input:
        {state["user_input"]}

        ## A previous version of lammps_code was evaluated
        ## Previous evaluation result:
        {state["eval_result"]}

        ## After the previous evaluation, the code has been modified. Please re-evaluate.
        ## Modified lammps_code:
        {state["lammps_code"]}

        ## Modified run_result:
        {state["run_result"]}
        """
    eval_msg = judge_llm.invoke(prompt)
    # Parse score
    try:
        # Remove markdown wrapping
        content = eval_msg.content.strip()
        content = extract_jsonstr_from_outputstr(content)
        state["eval_result"] = content
        state["messages"].append(AIMessage(content=eval_msg.content.strip()))
        score_obj = _parse_llm_json_response(content)
        if not isinstance(score_obj, dict):
            raise ValueError("Evaluator response is not a JSON object")
        # Keep a normalized JSON value so a repaired/truncated response can be
        # supplied safely to the next iteration.
        state["eval_result"] = json.dumps(score_obj, ensure_ascii=False)
        score_summary = score_obj.get("score_summary", {})
        if not isinstance(score_summary, dict):
            score_summary = {}
        state["penalty_detail"] = str(score_obj.get("penalty_detail", ""))
        module_score = score_obj.get("module_score", score_summary.get("module_score"))
        if module_score is None:
            module_score = _score_from_details(
                score_obj.get("module_detail"), MODULE_SCORE_LIMITS
            )
        penalty_score = score_obj.get(
            "penalty_score", score_summary.get("penalty_score")
        )
        if penalty_score is None:
            penalty_score = _score_from_details(score_obj.get("penalty_detail"))
        module_score = int(module_score)
        penalty_score = int(penalty_score)
        final_score = score_obj.get("final_score", score_summary.get("final_score"))
        if final_score is None:
            final_score = module_score - abs(penalty_score)
        state["final_score"] = int(final_score)
        reward = cal_reward(module_score, penalty_score)
        state["reward"] = reward
        if state.get("is_can_run", False):
            state["best_run_eval_result"] = state["eval_result"]
            state["best_run_final_score"] = state["final_score"]
            state["best_run_reward"] = state["reward"]

    except Exception:
        state["eval_result"] = "Evaluation failed"
        state["messages"].append(AIMessage(content=state["eval_result"]))
        state["final_score"] = 0
        state["reward"] = 0
        print(f"Evaluation failed: {eval_msg.content.strip()}")

    # Set current node source for the next node
    state["last_node_source"] = "eval"

    return state


def node_finalize(state: LammpsState):
    """Return the strongest validated script instead of a later regression."""
    current_is_runnable = state.get("is_can_run", False)
    restored = ""
    if not current_is_runnable and state.get("best_run_code"):
        state["lammps_code"] = state["best_run_code"]
        state["run_result"] = state.get("best_run_result", {})
        state["checkout_filename_list"] = list(
            state.get("best_run_checkout_filename_list", [])
        )
        state["is_can_run"] = True
        if state.get("best_run_eval_result"):
            state["eval_result"] = state["best_run_eval_result"]
            state["final_score"] = state.get("best_run_final_score", 0)
            state["reward"] = state.get("best_run_reward", 0.0)
        restored = "last runnable"
    elif not current_is_runnable and state.get("best_syntax_code"):
        state["lammps_code"] = state["best_syntax_code"]
        state["checkout_filename_list"] = list(
            state.get("best_syntax_checkout_filename_list", [])
        )
        state["syntax_check_result"] = True
        restored = "last syntax-valid"

    message = (
        f"Workflow finalized; restored the {restored} script after a later regression."
        if restored
        else "Workflow finalized with the current script."
    )
    state["messages"].append(AIMessage(content=message))
    state["last_node_source"] = "finalize"
    return state


def decide_syntax_next(state: LammpsState):
    """
    Decide the next step after syntax check.
    """
    syntax_errors = state.get("syntax_errors", "")
    syntax_check_result = state.get("syntax_check_result", True)  # True = passed, False = failed

    # Syntax failures are repaired with a bounded patch, not a full rewrite.
    if syntax_check_result == False:
        probe_status = state.get("syntax_probe_status", "failed")
        if probe_status in {"timeout", "unavailable"}:
            state["workflow_error"] = state.get("syntax_errors", probe_status)
            state["messages"].append(
                AIMessage(
                    content=(
                        f"Syntax probe ended with infrastructure status {probe_status}; "
                        "the script will not be rewritten for an unconfirmed code error."
                    )
                )
            )
            return "finalize"
        if state.get("generate_time", 1) >= MAX_GENERATE_CODE_TIME:
            print(f"Iteration {state['generate_time']}: max attempts reached, terminating.")
            state["messages"].append(AIMessage(content=f"Iteration {state['generate_time']}: max attempts reached, terminating."))
            return "finalize"
        if not state.get("repair_enabled", DEFAULT_REPAIR_ENABLED):
            print("Syntax repair is disabled; using the legacy full-generation path")
            state["messages"].append(
                AIMessage(content="Syntax repair is disabled; regenerating the complete script")
            )
            return "generate"
        if state.get("repair_time", 0) >= MAX_REPAIR_CODE_TIME:
            state["messages"].append(
                AIMessage(
                    content=(
                        "Independent repair budget exhausted; falling back to full-script "
                        "regeneration."
                    )
                )
            )
            return "generate"
        print("Syntax check failed, requesting a constrained repair")
        state["messages"].append(AIMessage(content="Syntax check failed, requesting a constrained repair"))
        return "repair"

    # If no syntax errors, proceed to run
    print("Syntax check passed, proceeding to run")
    state["messages"].append(AIMessage(content="Syntax check passed, proceeding to run"))
    return "run"


def decide_repair_next(state: LammpsState):
    """Validate an applied patch or fall back after the first rejection."""
    if state.get("repair_applied", False):
        return "check_potentials"
    if state.get("generate_time", 0) >= MAX_GENERATE_CODE_TIME:
        state["messages"].append(
            AIMessage(content="Patch rejected and full-generation budget is exhausted.")
        )
        return "finalize"
    state["messages"].append(
        AIMessage(content="Patch rejected once; falling back to full-script regeneration.")
    )
    return "generate"


def decide_potentials_next(state: LammpsState):
    """
    Decide the next step after potential file check.
    """
    potential_check_message = state.get("potential_check_message", "")
    all_ready = state.get("potential_all_ready", False)

    # If potential check failed, regenerate code
    if not all_ready:
        if state.get("generate_time", 1) >= MAX_GENERATE_CODE_TIME:
            print(f"Iteration {state['generate_time']}: max attempts reached, terminating.")
            state["messages"].append(AIMessage(content=f"Iteration {state['generate_time']}: max attempts reached, terminating."))
            return "finalize"
        print("Potential file check failed, regenerating code")
        state["messages"].append(AIMessage(content="Potential file check failed, regenerating code"))
        return "generate"

    # If potential check passed, proceed to syntax check
    print("Potential file check passed, proceeding to syntax check")
    state["messages"].append(AIMessage(content="Potential file check passed, proceeding to syntax check"))
    return "check_syntax"


def decide_next(state: LammpsState):
    if state.get("reward", 0) >= PASS_REWARD:
        print(f"Iteration {state['generate_time']}: score passed, workflow complete")
        state["messages"].append(AIMessage(content="Score passed, workflow complete"))
        return "finalize"

    if state.get("generate_time", 1) >= MAX_GENERATE_CODE_TIME:
        print(f"Iteration {state['generate_time']}: max attempts reached, terminating.")
        state["messages"].append(AIMessage(content=f"Iteration {state['generate_time']}: max attempts reached, terminating."))
        return "finalize"

    if state.get("eval_result", None) is None or state.get("eval_result", None) == "Evaluation failed":
        state["messages"].append(AIMessage(content=f"Iteration {state['generate_time']}: evaluation failed, re-evaluating"))
        return "eval"

    # Otherwise continue generating
    state["messages"].append(AIMessage(content=f"Iteration {state['generate_time']}: code did not reach passing score, continuing generation"))
    return "generate"
