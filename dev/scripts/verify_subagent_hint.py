#!/usr/bin/env python
"""Opt-in runtime check: a hinted step really makes the role use a subagent.

Unlike the pytest suite (which never spawns a real CLI), this script runs the
real Claude Code runtime through Anvil's DaemonManager against a throwaway DB
and workspace:

1. builds a hinted workflow step and a cold wake packet through the production
   ``context_assembler`` path;
2. delivers the packet to a persistent role session;
3. waits for the turn to finish;
4. passes only if Anvil recorded a ``run_subagents`` row for the run.

Environment:
- ``ANVIL_VERIFY_CLAUDE_BIN``: CLI path (default: ``claude`` on PATH)
- ``ANVIL_VERIFY_MODEL``: optional ``--model`` value (e.g. the deployment's
  gateway alias); omitted when unset
- ``ANVIL_VERIFY_TIMEOUT``: seconds to wait for the turn (default 240)
- ``ANVIL_VERIFY_KEEP=1``: keep the temp DB/workspace for inspection

Run from any checkout: ``dev/scripts/verify_subagent_hint.py``. It costs one
real model turn with one subagent, so it is intentionally outside CI.
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time
from pathlib import Path

SCRIPT = Path(__file__).resolve()
REPO = SCRIPT.parents[2]
BACKEND = REPO / "dev" / "backend"


def _prepare_env(root: Path) -> None:
    for key in list(os.environ):
        if key.startswith("CLAUDE"):
            os.environ.pop(key, None)
    data = root / "data"
    os.environ["ANVIL_DATA_DIR"] = str(data)
    os.environ["ANVIL_AGENTS_DIR"] = str(data / "agents")
    os.environ["ANVIL_SQLITE_PATH"] = str(root / "hint.db")
    (data / "agents").mkdir(parents=True, exist_ok=True)


def _args(claude: str, *, resume: bool) -> list[str]:
    args = [
        "--print", "--permission-mode", "dontAsk",
        "--allowedTools", "Task,Read,Grep,Glob",
        "--effort", "low",
    ]
    model = os.environ.get("ANVIL_VERIFY_MODEL", "").strip()
    if model:
        args.extend(["--model", model])
    args.extend([
        "--input-format", "stream-json", "--output-format", "stream-json",
        "--verbose", "--resume" if resume else "--session-id",
        "{{session_id}}",
    ])
    return args


def main() -> int:
    root = Path(tempfile.mkdtemp(prefix="anvil-subagent-hint-"))
    _prepare_env(root)
    sys.path.insert(0, str(BACKEND))

    from anvil.db import connect, open_conn
    from anvil.services import context_assembler
    from anvil.services import runs as runs_service
    from anvil.services import workflow as wf_service
    from anvil.services import workflow_execution
    from anvil.services.daemon import DaemonManager
    from anvil.util import now_iso

    claude = (os.environ.get("ANVIL_VERIFY_CLAUDE_BIN")
              or shutil.which("claude") or "claude.exe")
    workspace = root / "ws"
    workspace.mkdir()
    (workspace / "alpha.py").write_text(
        'def find_me():\n    return "ALPHA_42"\n', encoding="utf-8")
    (workspace / "beta.py").write_text(
        'def something_else():\n    return "BETA_7"\n', encoding="utf-8")
    (workspace / "CLAUDE.md").write_text(
        "# Investigator\nAnswer questions about this workspace only.\n",
        encoding="utf-8")

    db_path = str(root / "hint.db")
    conn = connect(db_path)
    now = now_iso()
    conn.execute(
        "INSERT INTO tasks (id,title,description,status,created_at,updated_at) "
        "VALUES ('T1','subagent hint runtime check','调查工作区','in_progress',?,?)",
        (now, now))
    conn.commit()
    workflow = wf_service.create_workflow(conn, "T1", {"steps": [{
        "id": "S1",
        "title": "子代理调查",
        "role": "dev",
        "acceptance": ["给出 FILE 与 VALUE"],
        "instructions": (
            "必须使用 Task 工具启动一个只读子代理（subagent_type=Explore）"
            "调查工作区里的 alpha.py 与 beta.py，问它：哪个文件定义了"
            " find_me()，返回值是什么？不得自己直接读文件，只依据子代理的"
            "结论。最后只回复两行：FILE=<文件名> 和 VALUE=<返回值>。"
            "不要调用 anvil CLI。"),
        "subagent_hint": True,
    }]})
    workflow = wf_service.get_workflow(conn, workflow["id"])
    step = {s["step_id"]: s for s in workflow["steps"]}["S1"]
    task = dict(conn.execute("SELECT * FROM tasks WHERE id='T1'").fetchone())
    prompt = workflow_execution.step_prompt(workflow, step, task)
    conn.execute(
        "INSERT INTO runs (id,role_slug,task_id,status,workflow_id,step_id,"
        " stage,started_at,prompt) VALUES ('R1','dev','T1','created',?,?,"
        "'work',?,?)", (workflow["id"], "S1", now, prompt))
    conn.execute(
        "UPDATE workflow_steps SET status='running', run_id='R1', started_at=? "
        "WHERE workflow_id=? AND step_id='S1'", (now, workflow["id"]))
    conn.commit()

    packet = context_assembler.build_wake_packet(
        conn, run_id="R1", role="dev", task_id="T1", stage="step",
        warm=False, slice_key="S1", slice_id="S1")
    text = packet.render()
    has_hint = "子代理调查提示（只读）" in text
    print(f"packet hint: {has_hint} ({len(text)} chars)", flush=True)
    if not has_hint:
        print("FAIL: the hinted step did not reach the wake packet", flush=True)
        return 1

    runs_service.set_status(conn, "R1", "running")
    manager = DaemonManager(db_path, enabled=True, idle_release_minutes=1)
    manager.ensure_and_deliver(
        conn, "dev", executable=claude,
        args_new=_args(claude, resume=False),
        args_resume=_args(claude, resume=True),
        ctx={}, cwd=str(workspace), env={"ANVIL_TASK_ID": "T1"},
        prompt=text, run_id="R1", task_id="T1",
        slice_key="S1", slice_id="S1", stage="work")

    timeout = float(os.environ.get("ANVIL_VERIFY_TIMEOUT", "240"))
    deadline = time.time() + timeout
    while time.time() < deadline:
        check = open_conn(db_path)
        try:
            run = check.execute(
                "SELECT status FROM runs WHERE id='R1'").fetchone()
        finally:
            check.close()
        if run and run["status"] in ("suspended", "completed", "failed"):
            break
        time.sleep(3)

    check = open_conn(db_path)
    try:
        rows = [dict(row) for row in check.execute(
            "SELECT tool_use_id,subagent_type,status,description,"
            "result_summary FROM run_subagents WHERE run_id='R1'")]
        status = check.execute(
            "SELECT status FROM runs WHERE id='R1'").fetchone()
    finally:
        check.close()
    manager.shutdown()
    conn.close()

    completed = [row for row in rows if row["status"] == "completed"]
    print(f"run status: {status['status'] if status else None}", flush=True)
    for row in rows:
        print(f"subagent: {row['subagent_type']} {row['status']} "
              f"{row['description']}", flush=True)
        if row.get("result_summary"):
            print(f"  {str(row['result_summary'])[:300]}", flush=True)
    if not completed:
        print(f"FAIL: no completed subagent (workspace kept at {root})",
              flush=True)
        return 1
    print("PASS: hinted step used a runtime subagent", flush=True)
    if os.environ.get("ANVIL_VERIFY_KEEP") != "1":
        shutil.rmtree(root, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
