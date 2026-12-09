"""Anvil CLI: memory and role-note commands."""
from __future__ import annotations



import typer

from .common import (
    app,
    _call_via_entry as _call,
    _emit,
    _read_text_file,
    DEFAULT_TASK,
)
from .epilogs import (
    NOTE_EPILOG,
)

@app.command("memory")
def memory_cmd(
    action: str = typer.Argument("append"),
    text: str = typer.Argument(None),
    practice_task: str = typer.Option(None, "--practice-task",
                                      help="成功实践的任务 id（个人知识门控）"),
    practice_run: str = typer.Option(None, "--practice-run"),
    outcome: str = typer.Option(None, "--outcome", help="实践结果/提炼结论"),
    source_knowledge: str = typer.Option(None, "--source-knowledge",
                                         help="只读参考过的知识 id（逗号分隔）"),
    force: bool = typer.Option(False, "--force", help="human 强制写入（Agent 不允许）"),
    durable: bool = typer.Option(False, "--durable",
                                 help="写入 PRINCIPLES.md 耐久准则（默认写经验卡）"),
    tags: str = typer.Option(None, "--tags", help="逗号分隔的经验卡标签"),
    kind: str = typer.Option("personal_lesson", "--kind"),
    repo: str = typer.Option(None, "--repo", help="知识主题 repo"),
    role: str = typer.Option(None, "--role", help="compact 目标角色（human 用）"),
    dry_run: bool = typer.Option(False, "--dry-run", help="compact 只预览不写入"),
    json_out: bool = typer.Option(False, "--json"),
):
    """anvil memory <append|search|compact> <text>"""
    if action == "append":
        body = {"content": text, "durable": durable, "kind": kind}
        for key, value in (("practice_task_id", practice_task),
                           ("practice_run_id", practice_run), ("outcome", outcome)):
            if value:
                body[key] = value
        if source_knowledge:
            body["source_knowledge"] = [
                x.strip() for x in source_knowledge.split(",") if x.strip()]
        if tags:
            body["tags"] = [x.strip() for x in tags.split(",") if x.strip()]
        if repo:
            body["repo"] = repo
        if force:
            body["force"] = True
        _emit(_call("POST", "/api/v1/me/memory", body), json_out)
    elif action == "search":
        _emit(_call("GET", "/api/v1/me/memory/search", params={"q": text}), json_out)
    elif action == "compact":
        body = {"dry_run": dry_run}
        if role:
            body["role"] = role
        _emit(_call("POST", "/api/v1/me/memory/compact", body), json_out)
    else:
        raise typer.Exit(2)

@app.command("note", help="写入角色笔记（文件为真相，实践门控）。", epilog=NOTE_EPILOG,
              short_help="角色笔记：写入（实践门控）")
def note_cmd(
    action: str = typer.Argument("write"),
    path: str = typer.Argument(None),
    content_file: str = typer.Option(None, "--content-file", help="从文件读取笔记内容"),
    kind: str = typer.Option(None, "--kind", help="task_snapshot|vulnerability_pattern|failure_scenario|module_knowledge|decision|note"),
    scope: str = typer.Option(None, "--scope", help="role|task"),
    task: str = typer.Option(None, "--task", help="任务 id（scope=task 时必填，默认 $ANVIL_TASK_ID）"),
    source_task: str = typer.Option(None, "--source-task", help="可复用知识来自哪个任务"),
    tags: str = typer.Option(None, "--tags", help="逗号分隔标签"),
    repo: str = typer.Option(None, "--repo"),
    module: str = typer.Option(None, "--module"),
    confidence: float = typer.Option(0.5, "--confidence", min=0.0, max=1.0),
    replace: bool = typer.Option(False, "--replace", help="用完整内容替换同 path 旧笔记"),
    practice_task: str = typer.Option(None, "--practice-task",
                                      help="成功实践的任务 id（个人知识门控）"),
    practice_run: str = typer.Option(None, "--practice-run"),
    outcome: str = typer.Option(None, "--outcome", help="实践结果/提炼结论"),
    source_knowledge: str = typer.Option(None, "--source-knowledge",
                                         help="只读参考过的知识 id（逗号分隔）"),
    force: bool = typer.Option(False, "--force", help="human 强制写入（Agent 不允许）"),
    json_out: bool = typer.Option(False, "--json"),
):
    """anvil note write <path> [--content-file f] [--kind/--scope/--tags/...]"""
    if action == "write":
        content = ""
        if content_file:
            try:
                content = _read_text_file(content_file)
            except OSError as exc:
                typer.echo(f"error: {exc}", err=True)
                raise typer.Exit(2)
        payload: dict = {"path": path, "content": content, "confidence": confidence,
                         "mode": "replace" if replace else "append"}
        effective_scope = scope
        if kind == "task_snapshot" and not effective_scope:
            effective_scope = "task"
        effective_task = task or (DEFAULT_TASK if effective_scope == "task" else None)
        if effective_scope == "task" and not effective_task:
            typer.echo("note: scope=task 需要 --task 或 ANVIL_TASK_ID", err=True)
            raise typer.Exit(2)
        for key, value in (
            ("kind", kind), ("scope", effective_scope), ("task_id", effective_task),
            ("source_task", source_task), ("repo", repo), ("module", module),
            ("practice_task_id", practice_task), ("practice_run_id", practice_run),
            ("outcome", outcome),
        ):
            if value:
                payload[key] = value
        if tags:
            payload["tags"] = [x.strip() for x in tags.split(",") if x.strip()]
        if source_knowledge:
            payload["source_knowledge"] = [
                x.strip() for x in source_knowledge.split(",") if x.strip()]
        if force:
            payload["force"] = True
        _emit(_call("POST", "/api/v1/me/notes", payload), json_out)
    else:
        raise typer.Exit(2)
