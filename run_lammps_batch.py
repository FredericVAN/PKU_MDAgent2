import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import re
from pathlib import Path

from tqdm import tqdm

from lammps_workflow.graph import run_lammps_agents
from lammps_workflow.llm import code_llm, get_llm_model_name
from lammps_workflow.nodes import LOG_FILE, MAX_GENERATE_CODE_TIME, log
from lammps_utils.log_utils import log_to_file


QUICK_TEST_CASES = [
    "Generate LAMMPS code to simulate the thermal expansion coefficient change of copper at 300K under NPT conditions, and output its volume change data.",
    "Use LAMMPS to perform an NVE ensemble simulation on a Lennard-Jones atomic system with FCC lattice structure, simulation region 10x10x10, initial temperature 1.44, run for 50 steps, and output log and dump files.",
]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Run the LAMMPS agent workflow in batch mode.")
    parser.add_argument(
        "input_dataset_file",
        nargs="?",
        help="Optional JSON dataset containing objects with a 'task' field.",
    )
    parser.add_argument("--start-index", type=int, default=0)
    parser.add_argument("--limit", type=int, help="Maximum number of tasks to run.")
    parser.add_argument("--output", type=Path, help="JSONL output path.")
    parser.add_argument(
        "--keep-run-dirs",
        action="store_true",
        help="Keep per-task LAMMPS working directories.",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=1,
        help="Number of workflow tasks to run concurrently (default: 1).",
    )
    parser.add_argument(
        "--repair",
        choices=("default", "on", "off"),
        default="default",
        help="Override the workflow repair-node switch for this batch.",
    )
    return parser.parse_args()


def load_test_cases(input_dataset_file: str | None) -> list[str]:
    if input_dataset_file is None:
        return QUICK_TEST_CASES.copy()

    with open(input_dataset_file, "r", encoding="utf-8") as file:
        dataset = json.load(file)
    if not isinstance(dataset, list):
        raise ValueError("The input dataset must be a JSON array.")

    tasks = []
    for index, item in enumerate(dataset):
        if isinstance(item, str):
            task = item
        elif isinstance(item, dict):
            task = item.get("task")
        else:
            task = None
        if not isinstance(task, str) or not task.strip():
            raise ValueError(f"Dataset item {index} does not contain a non-empty 'task'.")
        tasks.append(task)
    return tasks


def default_output_path() -> Path:
    model_name = get_llm_model_name(code_llm)
    safe_model_name = re.sub(r"[^A-Za-z0-9_.-]+", "_", model_name).strip("._") or "unknown"
    return Path(
        f"lammps_results_{safe_model_name}_MAX_GENERATE_TIME_{MAX_GENERATE_CODE_TIME}.jsonl"
    )


def _result_from_state(real_index: int, final_state: dict) -> dict:
    return {
        "index": real_index,
        "user_input": final_state.get("user_input", ""),
        "lammps_code": final_state.get("lammps_code", ""),
        "potential_check_message": final_state.get("potential_check_message", {}),
        "syntax_check_result": final_state.get("syntax_check_result", False),
        "syntax_probe_status": final_state.get("syntax_probe_status", ""),
        "syntax_diagnostic": final_state.get("syntax_diagnostic", {}),
        "syntax_diagnostics": final_state.get("syntax_diagnostics", []),
        "syntax_diagnostic_history": final_state.get("syntax_diagnostic_history", []),
        "syntax_error_repeat_count": final_state.get("syntax_error_repeat_count", 0),
        "syntax_doc_contexts": final_state.get("syntax_doc_contexts", []),
        "repair_enabled": final_state.get("repair_enabled", False),
        "repair_strategy": final_state.get("repair_strategy", ""),
        "repair_doc_context": final_state.get("repair_doc_context", {}),
        "repair_error": final_state.get("repair_error", ""),
        "run_result": final_state.get("run_result", ""),
        "is_can_run": final_state.get("is_can_run", False),
        "eval_result": final_state.get("eval_result", ""),
        "final_score": final_state.get("final_score", 0),
        "reward": final_state.get("reward", 0),
        "generate_time": final_state.get("generate_time", 1),
        "generate_dir": final_state.get("generate_dir", ""),
        "workflow_error": final_state.get("workflow_error", ""),
    }


def main() -> int:
    args = parse_args()
    if args.workers < 1:
        raise ValueError("--workers must be at least 1.")
    test_cases = load_test_cases(args.input_dataset_file)
    selected_cases = test_cases[args.start_index:]
    if args.limit is not None:
        if args.limit < 0:
            raise ValueError("--limit must be zero or greater.")
        selected_cases = selected_cases[:args.limit]

    jsonl_file = args.output or default_output_path()
    jsonl_file.parent.mkdir(parents=True, exist_ok=True)
    saved_count = 0
    failed_count = 0

    repair_override = {"default": None, "on": True, "off": False}[args.repair]

    def run_one(real_index: int, task: str):
        return real_index, run_lammps_agents(
            task,
            is_delete_dir=not args.keep_run_dirs,
            enable_repair=repair_override,
        )

    indexed_cases = [
        (offset + args.start_index, task) for offset, task in enumerate(selected_cases)
    ]
    if args.workers == 1:
        completed = (
            run_one(real_index, task)
            for real_index, task in tqdm(
                indexed_cases, desc=f"Starting from index {args.start_index}"
            )
        )
    else:
        executor = ThreadPoolExecutor(max_workers=min(args.workers, len(indexed_cases) or 1))
        futures = {
            executor.submit(run_one, real_index, task): real_index
            for real_index, task in indexed_cases
        }

        def concurrent_results():
            try:
                for future in tqdm(
                    as_completed(futures),
                    total=len(futures),
                    desc=f"Starting from index {args.start_index} ({args.workers} workers)",
                ):
                    yield future.result()
            finally:
                executor.shutdown(wait=True)

        completed = concurrent_results()

    for real_index, final_state in completed:

        if final_state is None:
            log(f"Warning: final_state is None (index: {real_index}), skipping save")
            continue

        result = _result_from_state(real_index, final_state)
        log_to_file(f"index: {real_index} \n----------result: {result}----------\n", LOG_FILE)
        log_to_file(
            f"index: {real_index} \n----------messages: {final_state.get('messages', [])}----------\n",
            LOG_FILE,
        )
        with open(jsonl_file, "a", encoding="utf-8") as file:
            file.write(json.dumps(result, ensure_ascii=False) + "\n")
        saved_count += 1
        if result["workflow_error"]:
            failed_count += 1
        print(f"Result appended to file: {jsonl_file} (index: {real_index})")

    print(f"Saved {saved_count}/{len(selected_cases)} results to: {jsonl_file}")
    return 0 if saved_count == len(selected_cases) and failed_count == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
