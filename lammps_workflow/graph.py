import datetime
import shutil
import uuid

from langgraph.checkpoint.memory import MemorySaver
from langgraph.errors import GraphRecursionError
from langgraph.graph import END, START, StateGraph

from lammps_workflow.nodes import (
    LammpsState,
    decide_next,
    decide_potentials_next,
    decide_repair_next,
    decide_syntax_next,
    log,
    node_check_potentials,
    node_check_syntax,
    node_eval,
    node_finalize,
    node_generate,
    node_init,
    node_repair,
    node_run,
)

MAX_RECURSION_LIMIT = 60

graph = StateGraph(LammpsState)
graph.add_edge(START, "init")
graph.add_node("init", node_init)
graph.add_node("generate", node_generate)
graph.add_node("check_syntax", node_check_syntax)
graph.add_node("check_potentials", node_check_potentials)
graph.add_node("repair", node_repair)
graph.add_node("run", node_run)
graph.add_node("eval", node_eval)
graph.add_node("finalize", node_finalize)

graph.add_edge("init", "generate")
graph.add_edge("generate", "check_potentials")
graph.add_conditional_edges("check_syntax", decide_syntax_next, {"repair": "repair", "generate": "generate", "run": "run", "finalize": "finalize"})
graph.add_conditional_edges("repair", decide_repair_next, {"generate": "generate", "check_potentials": "check_potentials", "finalize": "finalize"})
graph.add_conditional_edges("check_potentials", decide_potentials_next, {"generate": "generate", "check_syntax": "check_syntax", "finalize": "finalize"})
graph.add_edge("run", "eval")
graph.add_conditional_edges("eval", decide_next, {"generate": "generate", "eval": "eval", "finalize": "finalize"})
graph.add_edge("finalize", END)
workflow = graph.compile(checkpointer=MemorySaver())


def run_lammps_agents(
    user_input: str,
    is_delete_dir: bool = False,
    enable_repair: bool | None = None,
    enable_syntax_docs: bool | None = None,
) -> LammpsState:
    """
    Run LAMMPS agents workflow.
    :param user_input: user input
    :param is_delete_dir: whether to delete temporary directory
    :return: LammpsState
    """
    final_state = None
    config = {
        "recursion_limit": MAX_RECURSION_LIMIT,
        "configurable": {
            "thread_id": str(uuid.uuid4())
        }
    }
    input_dict = {
        "messages": [{
            "role": "human",
            "content": user_input
        }]
    }
    if enable_repair is not None:
        input_dict["repair_enabled"] = enable_repair
    if enable_syntax_docs is not None:
        input_dict["syntax_docs_enabled"] = enable_syntax_docs
    try:
        for output in workflow.stream(input_dict, config):
            for key, value in output.items():
                timestamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
                final_state = value
                generate_time = final_state.get("generate_time", 0)
                msg = f"[{timestamp}] ---------generate_time {generate_time} --- NODE '{key}': ---------\n{value['messages'][-1].content}\n--------------------------------"
                log(msg)
        print("Workflow finished")
    except GraphRecursionError as e:
        log(f"Recursion limit exceeded, workflow forcefully terminated: {e}")
        if final_state is not None:
            final_state["workflow_error"] = str(e)
    except Exception as e:
        log(f"Exception during execution: {e}")
        if final_state is not None:
            final_state["workflow_error"] = str(e)
    finally:
        if is_delete_dir and final_state is not None:
            generate_dir = final_state.get("generate_dir", None)
            if generate_dir:
                shutil.rmtree(generate_dir, ignore_errors=True)
    return final_state
