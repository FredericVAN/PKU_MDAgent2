import sys

# Windows 控制台默认使用 GBK 编码，代码里大量 print 语句包含 emoji（✅❌⚠️ 等），
# 会导致 UnicodeEncodeError 把整个请求打断。强制 stdout/stderr 用 UTF-8，避免打印崩溃。
if sys.platform == "win32":
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

import importlib.util
import json
import os
import re
import time
import uuid

import json_repair
from fastapi import FastAPI, Query, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from starlette.concurrency import run_in_threadpool

from lammps_utils.lammps_vis_eval_tools import auto_visualize_eval_lammps_files
from lammps_workflow import workflow
from lammps_workflow.graph import MAX_RECURSION_LIMIT
from lammps_workflow.nodes import (
    DEFAULT_REPAIR_ENABLED,
    PASS_REWARD,
    SYNTAX_DOCS_ENABLED,
    SYNTAX_MAX_DIAGNOSTICS,
)

app = FastAPI()
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # 生产环境请限制
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ---- 历史记录：每次运行结束后落盘一份完整消息记录，便于前端回看 ----
HISTORY_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "run_history")
os.makedirs(HISTORY_DIR, exist_ok=True)
_HISTORY_ID_RE = re.compile(r"^[A-Za-z0-9_\-]+$")


def _history_path(run_id: str):
    # run_id 来自 URL 路径，必须校验字符集，防止路径穿越
    if not _HISTORY_ID_RE.match(run_id):
        return None
    return os.path.join(HISTORY_DIR, f"{run_id}.json")


def _save_history(record: dict):
    path = _history_path(record["id"])
    if path is None:
        return
    with open(path, "w", encoding="utf-8") as f:
        json.dump(record, f, ensure_ascii=False, indent=2)


# Keep the browser-facing state contract explicit.  LangGraph's state also
# contains message objects and an internal documentation cache; neither should
# be copied wholesale into SSE events/history files.
_WORKFLOW_STATE_FIELDS = (
    "final_score",
    "reward",
    "lammps_code",
    "run_result",
    "eval_result",
    "round",
    "generate_time",
    "user_input",
    "generate_dir",
    "llm_name",
    "checkout_filename_list",
    "abs_generate_dir",
    "potential_all_ready",
    "potential_check_message",
    "syntax_check_result",
    "syntax_errors",
    "syntax_probe_status",
    "syntax_diagnostic",
    "syntax_diagnostics",
    "syntax_error_repeat_count",
    "syntax_docs_enabled",
    "syntax_doc_contexts",
    "repair_enabled",
    "repair_applied",
    "repair_error",
    "repair_strategy",
    "is_can_run",
    "workflow_error",
)


def _serialize_workflow_state(state: dict) -> dict:
    """Return the stable subset consumed by the frontend."""
    return {field: state.get(field) for field in _WORKFLOW_STATE_FIELDS}


def _workflow_terminal_reason(last_node: str, state: dict) -> tuple[str, str]:
    """Translate the final graph state into a user-facing terminal event."""
    if state.get("workflow_error"):
        return "workflow_error", "error"
    if last_node == "repair" and not state.get("repair_applied", False):
        return "repair_failed", "error"
    if last_node == "check_syntax" and state.get("syntax_check_result") is False:
        return "syntax_failed", "error"
    if last_node == "check_potentials" and not state.get("potential_all_ready", False):
        return "potentials_failed", "error"

    run_result = state.get("run_result")
    if isinstance(run_result, dict) and run_result.get("status") != "success":
        return "execution_failed", "error"
    if last_node == "eval":
        if state.get("eval_result") == "Evaluation failed":
            return "evaluation_failed", "error"
        reward = state.get("reward")
        if not isinstance(reward, (int, float)) or reward < PASS_REWARD:
            return "quality_failed", "error"
        return "completed", "success"
    return "incomplete", "error"


@app.get("/file")
def get_file(path: str = Query(..., description="文件绝对路径")):
    """
    获取指定绝对路径的文件内容。
    参数：path - 文件绝对路径（query参数）
    返回：文件流或404错误信息
    """
    import os
    if not os.path.isfile(path):
        return JSONResponse({"error": "file not found"}, status_code=404)
    return FileResponse(path)

def _stream_workflow_events(
    user_input: str,
    enable_repair: bool | None = None,
    enable_syntax_docs: bool | None = None,
):
    """Drive the original LangGraph StateGraph workflow, yielding one dict
    per node transition."""
    config = {
        "recursion_limit": MAX_RECURSION_LIMIT,
        "configurable": {"thread_id": str(uuid.uuid4())},
    }
    input_dict = {"messages": [{"role": "human", "content": user_input}]}
    if enable_repair is not None:
        input_dict["repair_enabled"] = enable_repair
    if enable_syntax_docs is not None:
        input_dict["syntax_docs_enabled"] = enable_syntax_docs

    last_node = ""
    last_state = {}
    for output in workflow.stream(input_dict, config):
        for key, value in output.items():
            last_node = key
            last_state = value
            yield {
                "engine": "workflow",
                "node": key,
                "message": value["messages"][-1].content,
                "timestamp": time.strftime('%Y-%m-%d %H:%M:%S'),
                "state": _serialize_workflow_state(value),
            }

    reason, status = _workflow_terminal_reason(last_node, last_state)
    yield {
        "engine": "workflow",
        "node": "workflow_end",
        "message": reason,
        "status": status,
        "timestamp": time.strftime('%Y-%m-%d %H:%M:%S'),
        "state": _serialize_workflow_state(last_state),
    }


def _stream_harness_events(user_input: str):
    """Drive the dev tool-calling harness (lammps_agent_harness), yielding
    one dict per model turn / tool call - same envelope shape as
    _stream_workflow_events (engine/node/message/timestamp/state) so the
    frontend and /history can handle both engines uniformly. `node` reuses
    the harness's own event type (assistant/tool_call/context_compacted/done)
    since there's no equivalent fixed "node" concept to map onto."""
    from lammps_agent_harness import run_lammps_agent_stream

    for event in run_lammps_agent_stream(user_input):
        msg = {
            "engine": "harness",
            "node": event["type"],
            "message": event.get("message") or event.get("reason") or "",
            "timestamp": time.strftime('%Y-%m-%d %H:%M:%S'),
            "step": event.get("step"),
        }
        if event["type"] == "tool_call":
            msg["tool"] = event["tool"]
            msg["args"] = event["args"]
            msg["result"] = event["result"]
            msg["state"] = event["state"]
        yield msg


@app.get("/capabilities")
async def capabilities():
    """Advertise engines and workflow features understood by this backend."""
    return {
        "engines": {
            "workflow": True,
            "harness": importlib.util.find_spec("lammps_agent_harness") is not None,
        },
        "workflow": {
            "repair": True,
            "multi_diagnostic_syntax_check": True,
            "syntax_documentation": True,
            "defaults": {
                "enable_repair": DEFAULT_REPAIR_ENABLED,
                "enable_syntax_docs": SYNTAX_DOCS_ENABLED,
                "max_syntax_diagnostics": SYNTAX_MAX_DIAGNOSTICS,
            },
        },
    }


@app.post("/run_lammps_agents_stream")
async def run_lammps_agents_stream(request: Request):
    """
    运行 LAMMPS Agents 并以流式方式返回推理和执行过程。
    参数：
      - user_input - 用户输入内容
      - engine - "workflow"（原版 LangGraph StateGraph，默认）或 "harness"
        （新版 tool-calling harness，见 lammps_agent_harness/）
      - enable_repair - 可选，仅 workflow；是否启用受约束语法修复
      - enable_syntax_docs - 可选，仅 workflow；是否检索官方语法文档
    返回：event-stream流，包含各节点/步骤消息和状态
    """
    data = await request.json()
    user_input = data["user_input"]
    engine = data.get("engine", "workflow")
    enable_repair = data.get("enable_repair")
    enable_syntax_docs = data.get("enable_syntax_docs")

    def event_stream():
        collected = []
        run_id = None
        status = "success"
        try:
            source = (
                _stream_harness_events(user_input)
                if engine == "harness"
                else _stream_workflow_events(
                    user_input,
                    enable_repair=enable_repair,
                    enable_syntax_docs=enable_syntax_docs,
                )
            )
            for msg in source:
                if not run_id:
                    generate_dir = msg.get("state", {}).get("generate_dir")
                    if generate_dir:
                        run_id = generate_dir
                if msg.get("node") == "workflow_end" and msg.get("status") == "error":
                    status = "error"
                collected.append(msg)
                yield f"data: {json.dumps(msg, ensure_ascii=False)}\n\n"
        except Exception as e:
            # Surface backend failures (LLM errors, LAMMPS run errors, etc.) to the
            # frontend as a normal SSE event instead of letting the ASGI app crash
            # with no message reaching the client.
            status = "error"
            error_msg = {
                "engine": engine,
                "node": "error",
                "message": str(e),
                "timestamp": time.strftime('%Y-%m-%d %H:%M:%S'),
            }
            collected.append(error_msg)
            yield f"data: {json.dumps(error_msg, ensure_ascii=False)}\n\n"
        finally:
            final_score = 0
            for m in reversed(collected):
                score = m.get("state", {}).get("final_score")
                if score:
                    final_score = score
                    break
            _save_history({
                "id": run_id or f"run-{uuid.uuid4().hex[:12]}",
                "user_input": user_input,
                "created_at": time.time(),
                "status": status,
                "final_score": final_score,
                "engine": engine,
                "messages": collected,
            })

    return StreamingResponse(event_stream(), media_type="text/event-stream")


@app.get("/history")
async def list_history(limit: int = 50):
    """
    列出历史运行记录（不含完整消息内容，仅摘要）。
    """
    items = []
    for fname in os.listdir(HISTORY_DIR):
        if not fname.endswith(".json"):
            continue
        try:
            with open(os.path.join(HISTORY_DIR, fname), "r", encoding="utf-8") as f:
                data = json_repair.loads(f.read())
            items.append({
                "id": data.get("id"),
                "user_input": data.get("user_input", ""),
                "created_at": data.get("created_at", 0),
                "status": data.get("status", "success"),
                "final_score": data.get("final_score", 0),
                "engine": data.get("engine", "workflow"),
            })
        except Exception:
            continue
    items.sort(key=lambda r: r.get("created_at", 0), reverse=True)
    return {"items": items[:limit]}


@app.get("/history/{run_id}")
async def get_history_item(run_id: str):
    """
    获取指定历史运行的完整消息记录，供前端回放展示。
    """
    path = _history_path(run_id)
    if path is None:
        return JSONResponse({"error": "invalid run_id"}, status_code=400)
    if not os.path.isfile(path):
        return JSONResponse({"error": "not found"}, status_code=404)
    with open(path, "r", encoding="utf-8") as f:
        return json_repair.loads(f.read())


@app.delete("/history/{run_id}")
async def delete_history_item(run_id: str):
    """
    删除指定历史运行记录。
    """
    path = _history_path(run_id)
    if path is None:
        return JSONResponse({"error": "invalid run_id"}, status_code=400)
    if not os.path.isfile(path):
        return JSONResponse({"error": "not found"}, status_code=404)
    os.remove(path)
    return {"status": "success"}

@app.post("/visualize_lammps")
async def visualize_lammps(request: Request):
    """
    输入一个Lammps文本结果的文件夹，进行可视化渲染，保存可视化图片和GIF文件到相同文件夹。
    参数：dir_path - 目录绝对路径（json body）
    返回：处理成功或失败信息
    """
    data = await request.json()
    dir_path = data.get("dir_path", "")
    if not os.path.isabs(dir_path):
        return JSONResponse({"error": "dir_path must be absolute path"}, status_code=400)
    if not os.path.isdir(dir_path):
        return JSONResponse({"error": "dir_path is not a valid directory"}, status_code=400)
    try:
        await run_in_threadpool(auto_visualize_eval_lammps_files, dir_path)
        return {"status": "success", "message": "可视化处理完成"}
    except Exception as e:
        return JSONResponse({"error": str(e)}, status_code=500)
    
@app.post("/list_files_in_dir")
async def list_files_in_dir(request: Request):
    """
    列出指定目录下的所有文件（递归）。
    参数：dir_path - 目录绝对路径（json body）
    返回：所有文件的绝对路径列表，或错误信息
    """
    data = await request.json()
    dir_path = data.get("dir_path", "")
    print('收到dir_path:', dir_path)
    print('路径是否存在:', os.path.exists(dir_path))
    print('是否为目录:', os.path.isdir(dir_path))
    if not os.path.isabs(dir_path):
        return JSONResponse({"error": "dir_path must be absolute path"}, status_code=400)
    if not os.path.isdir(dir_path):
        return JSONResponse({"error": "dir_path is not a valid directory"}, status_code=400)
    # Rendering trajectories/GIFs is CPU and disk intensive. Running it directly
    # in this async route blocks the event loop and makes /capabilities look dead.
    await run_in_threadpool(auto_visualize_eval_lammps_files, dir_path)
    file_list = []
    for root, dirs, files in os.walk(dir_path):
        for file in files:
            file_list.append(os.path.abspath(os.path.join(root, file)))
    return {"files": file_list}

@app.get("/test")
async def test_api():
    """
    测试接口，验证服务可访问。
    返回：简单的中文提示信息
    """
    return {"message": "测试成功，服务可访问"}

@app.post("/auto_visualize_lammps_files")
async def auto_visualize_lammps_files_api(request: Request):
    """
    自动可视化指定文件夹下的LAMMPS相关文件。
    参数：dir_path - 目录绝对路径（json body）
    返回：处理成功或失败信息
    """
    data = await request.json()
    dir_path = data.get("dir_path", "")
    if not os.path.isabs(dir_path):
        return JSONResponse({"error": "dir_path must be absolute path"}, status_code=400)
    if not os.path.isdir(dir_path):
        return JSONResponse({"error": "dir_path is not a valid directory"}, status_code=400)
    try:
        await run_in_threadpool(auto_visualize_eval_lammps_files, dir_path)
        return {"status": "success", "message": "可视化处理完成"}
    except Exception as e:
        return JSONResponse({"error": str(e)}, status_code=500)

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("app:app", host="0.0.0.0", port=8000, reload=True)
