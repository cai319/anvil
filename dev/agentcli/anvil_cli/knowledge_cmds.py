"""Anvil CLI: knowledge search/index/cards and shared lessons."""
from __future__ import annotations

import json

import typer

from .common import (
    app,
    _call_via_entry as _call,
    _emit,
    _fields_json,
    _read_text_file,
    _usage_error,
    DEFAULT_TASK,
)
from .epilogs import (
    KNOWLEDGE_ACTIONS,
    KNOWLEDGE_EPILOG,
    LESSON_EPILOG,
)

@app.command("knowledge", help="知识检索、索引、补全、知识卡与质量审批。",
              epilog=KNOWLEDGE_EPILOG,
              short_help="知识：检索/索引/补全/仓库/质量/审批")
def knowledge_cmd(
    action: str = typer.Argument("search"),
    query: str = typer.Argument(None),
    note_id: str = typer.Option(None, "--id", help="show：笔记 id",
                                rich_help_panel="检索"),
    task: str = typer.Option(None, "--task", help="任务 id（默认 $ANVIL_TASK_ID）",
                             rich_help_panel="检索"),
    scope: str = typer.Option("auto", "--scope", help="auto|role|task",
                              rich_help_panel="检索"),
    kind: str = typer.Option(None, "--kind", help="过滤 kind（逗号分隔）",
                             rich_help_panel="检索"),
    tags: str = typer.Option(None, "--tags", help="过滤标签（逗号分隔）",
                             rich_help_panel="检索"),
    repo: str = typer.Option(None, "--repo", help="过滤单个知识仓库",
                             rich_help_panel="检索"),
    repos: str = typer.Option(None, "--repos", help="限定知识仓库（逗号分隔）",
                              rich_help_panel="检索"),
    module: str = typer.Option(None, "--module", help="过滤模块",
                               rich_help_panel="检索"),
    include_snapshots: bool = typer.Option(False, "--include-snapshots",
                                           help="包含任务快照",
                                           rich_help_panel="检索"),
    include_unclassified: bool = typer.Option(False, "--include-unclassified",
                                              help="包含未分类笔记",
                                              rich_help_panel="检索"),
    limit: int = typer.Option(8, "--limit", help="最多返回条数",
                              rich_help_panel="检索"),
    role: str = typer.Option(None, "--role", help="human 浏览角色知识时指定角色",
                             rich_help_panel="索引 / 角色"),
    self_only: bool = typer.Option(False, "--self", help="reindex 当前角色",
                                   rich_help_panel="索引 / 角色"),
    all_roles: bool = typer.Option(False, "--all", help="reindex 所有角色（human）",
                                   rich_help_panel="索引 / 角色"),
    dry_run: bool = typer.Option(False, "--dry-run", help="reindex 只预览不写入",
                                 rich_help_panel="索引 / 角色"),
    prune: bool = typer.Option(False, "--prune", help="reindex 清理磁盘已删除文件的行",
                               rich_help_panel="索引 / 角色"),
    fields: str = typer.Option(None, "--fields", help="card-validate：字段 JSON",
                               rich_help_panel="知识卡"),
    field: list[str] = typer.Option(
        None, "--field", help="fill：结构化字段 key=value，可重复",
        rich_help_panel="索引 / 角色"),
    title: str = typer.Option(None, "--title", help="fill：精炼后的标题",
                              rich_help_panel="索引 / 角色"),
    tldr: str = typer.Option(None, "--tldr", help="fill：精炼后的 TLDR",
                             rich_help_panel="索引 / 角色"),
    content_file: str = typer.Option(
        None, "--content-file", help="fill：精炼后的正文文件",
        rich_help_panel="索引 / 角色"),
    file: str = typer.Option(None, "--file", help="card-validate：知识卡 JSON 文件",
                             rich_help_panel="知识卡"),
    for_approval: bool = typer.Option(False, "--for-approval",
                                      help="card-validate：按 approve 必填项校验",
                                      rich_help_panel="知识卡"),
    apply: bool = typer.Option(False, "--apply",
                               help="clean：应用预览写回 proposed（默认 dry-run）",
                               rich_help_panel="知识质量"),
    runtime: str = typer.Option(None, "--runtime",
                                help="clean：指定 utility 运行时",
                                rich_help_panel="知识质量"),
    signal: str = typer.Option(None, "--signal",
                               help="feedback：applied|helpful|unhelpful|no_effect",
                               rich_help_panel="知识质量"),
    review_action: str = typer.Option("keep", "--review-action",
                                      help="review：keep|deprecate|refresh",
                                      rich_help_panel="知识质量"),
    json_out: bool = typer.Option(False, "--json", help="输出 JSON",
                                  rich_help_panel="输出"),
):
    """anvil knowledge <search|show|index|list|reindex|repo-*|card-*|quality|clean|feedback|review|explain> ..."""
    if action == "search":
        params = {
            "q": query or "", "scope": scope, "limit": limit,
            "include_snapshots": include_snapshots,
            "include_unclassified": include_unclassified,
        }
        task_id = task or DEFAULT_TASK
        if task_id:
            params["task_id"] = task_id
        for key, value in (("kind", kind), ("tags", tags),
                           ("repo", repo), ("repos", repos),
                           ("module", module), ("role", role)):
            if value:
                params[key] = value
        _emit(_call("GET", "/api/v1/me/knowledge/search", params=params), json_out)
    elif action == "fill":
        if not note_id:
            _usage_error(
                "knowledge fill 需要 --id <note-id>",
                "例如 `anvil knowledge fill --id K-1 --title \"...\" --tldr \"...\" "
                "--content-file body.md --field use_when=\"...\"`。")
        payload: dict = {"fields": {}}
        if title is not None:
            payload["title"] = title
        if tldr is not None:
            payload["tldr"] = tldr
        for raw in field or []:
            if "=" not in raw:
                _usage_error(
                    f"无效字段 {raw!r}",
                    "使用 --field key=value，例如 --field use_when=\"同类任务\"。")
            key, value = raw.split("=", 1)
            if key.strip():
                payload["fields"][key.strip()] = value.strip()
        if content_file:
            try:
                payload["content"] = _read_text_file(content_file)
            except OSError as exc:
                typer.echo(f"error: {exc}", err=True)
                raise typer.Exit(2)
        from urllib.parse import quote
        params = {"role": role} if role else None
        _emit(_call(
            "POST", f"/api/v1/me/knowledge/{quote(note_id, safe='')}/fill",
            payload, params=params), json_out)
    elif action == "repo-list":
        _emit(_call("GET", "/api/v1/knowledge/repos"), json_out)
    elif action == "repo-show":
        name = repo or query
        if not name:
            _usage_error(
                "knowledge repo-show 需要仓库名",
                "传 --repo <name>，或 `anvil knowledge repo-list` 先查看可用仓库。")
        from urllib.parse import quote
        _emit(_call("GET", f"/api/v1/knowledge/repos/{quote(name, safe='')}"), json_out)
    elif action == "repo-suggest":
        if not query:
            _usage_error(
                "knowledge repo-suggest 需要任务标题",
                "例如 `anvil knowledge repo-suggest \"修复登录超时\"`。")
        _emit(_call("POST", "/api/v1/knowledge/repos/suggest", {
            "title": query,
            "tags": [x.strip() for x in tags.split(",")] if tags else [],
            "repo": repo,
        }), json_out)
    elif action == "repo-create":
        if not query:
            _usage_error(
                "knowledge repo-create 需要主题名",
                "例如 `anvil knowledge repo-create openssl-x509 --fields '{\"description\":\"...\"}'`。")
        payload = {"repo": query}
        if fields:
            try:
                payload.update(json.loads(fields))
            except json.JSONDecodeError as exc:
                _usage_error(f"--fields 不是合法 JSON: {exc}", "传 JSON 对象。")
        _emit(_call("POST", "/api/v1/knowledge/repos", payload), json_out)
    elif action == "repo-cards":
        from urllib.parse import quote
        name = repo or query
        if not name:
            _usage_error("knowledge repo-cards 需要主题名", "传 --repo <name>。")
        params = {"status": kind} if kind else None
        _emit(_call("GET", f"/api/v1/knowledge/repos/{quote(name, safe='')}/cards",
                    params=params), json_out)
    elif action == "card-create":
        from urllib.parse import quote
        name = repo or query
        if not name or not file:
            _usage_error("knowledge card-create 需要主题名和 --file",
                         "例如 `anvil knowledge card-create openssl --file card.json`。")
        try:
            payload = json.loads(_read_text_file(file))
        except (OSError, json.JSONDecodeError) as exc:
            _usage_error(f"无法读取知识卡文件: {exc}", "检查 --file 路径与 JSON 语法。")
        _emit(_call("POST", f"/api/v1/knowledge/repos/{quote(name, safe='')}/cards",
                    payload), json_out)
    elif action == "quality":
        params = {"repo": repo} if repo else None
        _emit(_call("GET", "/api/v1/knowledge/quality/summary",
                    params=params), json_out)
    elif action == "clean":
        import time
        from urllib.parse import quote
        if note_id:
            preview = _call(
                "POST", f"/api/v1/knowledge/repo-cards/{quote(note_id, safe='')}/clean",
                {"dry_run": True, "runtime_id": runtime})
            if apply:
                result = _call(
                    "POST",
                    f"/api/v1/knowledge/repo-cards/{quote(note_id, safe='')}/clean",
                    {"dry_run": False, "runtime_id": runtime, "cleaned": preview})
                _emit(result, json_out)
            else:
                _emit(preview, json_out)
        else:
            name = repo or query
            if not name:
                _usage_error("knowledge clean 需要 --id <card-id> 或 --repo <repo>",
                             "单卡用 --id；小批量用 --repo。默认 dry-run。")
            card_result = _call(
                "GET", f"/api/v1/knowledge/repos/{quote(name, safe='')}/cards",
                params={"status": kind or "proposed", "limit": limit})
            cards = card_result if isinstance(card_result, list) else (
                card_result.get("cards", []) if isinstance(card_result, dict) else [])
            results = []
            for card in cards[:limit]:
                try:
                    preview = _call(
                        "POST",
                        f"/api/v1/knowledge/repo-cards/{quote(card['id'], safe='')}/clean",
                        {"dry_run": True, "runtime_id": runtime})
                    item = {"card_id": card["id"], "ok": True, "preview": preview}
                    if apply:
                        item["applied"] = _call(
                            "POST",
                            f"/api/v1/knowledge/repo-cards/{quote(card['id'], safe='')}/clean",
                            {"dry_run": False, "runtime_id": runtime,
                             "cleaned": preview})
                    results.append(item)
                except Exception as exc:  # noqa: BLE001
                    results.append({"card_id": card.get("id"), "ok": False,
                                    "error": str(exc)})
                time.sleep(0.05)
            _emit({"dry_run": not apply, "count": len(results),
                   "results": results}, json_out)
    elif action == "feedback":
        if not note_id or not signal:
            _usage_error("knowledge feedback 需要 --id <card-id> 和 --signal",
                         "signal: applied|helpful|unhelpful|no_effect。")
        _emit(_call("POST", f"/api/v1/knowledge/repo-cards/{note_id}/feedback",
                    {"signal": signal, "note": query or ""}), json_out)
    elif action == "review":
        if note_id:
            _emit(_call("POST", f"/api/v1/knowledge/repo-cards/{note_id}/review",
                        {"action": review_action}), json_out)
        else:
            params = {"repo": repo} if repo else None
            _emit(_call("GET", "/api/v1/knowledge/review-candidates",
                        params=params), json_out)
    elif action in ("card-approve", "card-reject"):
        if not note_id:
            _usage_error(f"knowledge {action} 需要 --id <card-id>", "先 repo-cards 查询。")
        verb = "approve" if action == "card-approve" else "reject"
        _emit(_call("POST", f"/api/v1/knowledge/repo-cards/{note_id}/{verb}", {}), json_out)
    elif action == "explain":
        task_id = task or DEFAULT_TASK
        if not task_id:
            _usage_error("knowledge explain 需要 --task <task-id>",
                         "传 --task，或设置 ANVIL_TASK_ID。")
        params = {"role": role} if role else None
        _emit(_call("GET", f"/api/v1/tasks/{task_id}/knowledge/explain",
                    params=params), json_out)
    elif action == "show":
        if not note_id:
            _usage_error(
                "knowledge show 需要 --id <note-id>",
                "先用 `anvil knowledge search \"关键词\"` 或 `anvil knowledge list` 找到 id。")
        params = {}
        if task or DEFAULT_TASK:
            params["task_id"] = task or DEFAULT_TASK
        if role:
            params["role"] = role
        _emit(_call("GET", f"/api/v1/me/knowledge/{note_id}", params=params), json_out)
    elif action in ("index", "list"):
        params = {}
        if task or DEFAULT_TASK:
            params["task_id"] = task or DEFAULT_TASK
        if role:
            params["role"] = role
        _emit(_call("GET", "/api/v1/me/knowledge/index", params=params), json_out)
    elif action == "reindex":
        body = {"dry_run": dry_run, "prune": prune}
        if all_roles or role:
            body["role"] = role
            if all_roles:
                body.pop("role", None)
            _emit(_call("POST", "/api/v1/knowledge/reindex", body), json_out)
        else:
            _emit(_call("POST", "/api/v1/me/knowledge/reindex", body), json_out)
    elif action == "card-template":
        _emit(_call("GET", "/api/v1/knowledge/card/template",
                    params={"kind": kind} if kind else None), json_out)
    elif action == "card-validate":
        payload: dict = {}
        if file:
            try:
                payload = json.loads(_read_text_file(file))
            except (OSError, json.JSONDecodeError) as exc:
                _usage_error(f"无法读取知识卡文件: {exc}",
                             "检查 --file 路径与 JSON 语法；模板用 "
                             "`anvil knowledge card-template --kind <kind>`。")
        if not isinstance(payload, dict):
            _usage_error("知识卡文件必须是 JSON 对象",
                         "顶层必须是对象；模板用 `anvil knowledge card-template`。")
        if kind:
            payload["kind"] = kind
        if fields:
            payload["fields"] = _fields_json(fields)
        payload["for_approval"] = for_approval
        result = _call("POST", "/api/v1/knowledge/card/validate", payload)
        _emit(result, json_out)
        if result.get("errors"):
            raise typer.Exit(3)
    else:
        _usage_error(
            f"unknown knowledge action: {action}",
            "可用动作: " + "/".join(KNOWLEDGE_ACTIONS) +
            "。运行 `anvil knowledge -h` 查看示例。")

@app.command("lesson", help="提议/补全共享经验（human 审批、例外裁决）。",
              epilog=LESSON_EPILOG,
              short_help="共享经验：propose/fill/review")
def lesson_cmd(
    action: str = typer.Argument("propose"),
    text: str = typer.Argument(None),
    tags: str = typer.Option(None, "--tags", help="逗号分隔标签"),
    repo: str = typer.Option(
        None, "--repo", help="归属知识仓库（默认：来源任务 repo，否则 shared）"),
    task: str = typer.Option(
        DEFAULT_TASK, "--task", help="来源任务 id（默认 $ANVIL_TASK_ID）"),
    title: str = typer.Option(None, "--title", help="一句话结论（≤80 字）"),
    tldr: str = typer.Option(None, "--tldr", help="摘要（≤200 字）"),
    content_file: str = typer.Option(
        None, "--content-file", help="fill 时更新正文（从文件读取）"),
    field: list[str] = typer.Option(
        None, "--field", help="结构化字段 key=value，可重复，如 --field use_when=..."),
    limit: int = typer.Option(
        0, "--limit", help="dry-run/consolidate：最多扫描条数（0=配置默认）"),
    apply: bool = typer.Option(
        False, "--apply",
        help="consolidate：执行存量整合（enforce）；默认只读 dry-run 预览"),
    cluster: str = typer.Option(
        None, "--cluster", help="review：例外 cluster id"),
    verdict: str = typer.Option(
        None, "--verdict", help="review：merge | keep-separate"),
    json_out: bool = typer.Option(False, "--json"),
):
    """anvil lesson propose|fill|dry-run|consolidate|review"""
    fields: dict[str, str] = {}
    for raw in field or []:
        if "=" not in raw:
            _usage_error(
                f"无效字段 {raw!r}",
                "使用 --field key=value，例如 --field use_when=\"任务涉及 X509 时\"。")
        key, value = raw.split("=", 1)
        if key.strip():
            fields[key.strip()] = value.strip()
    if action == "propose":
        if not text:
            _usage_error(
                "lesson propose 需要经验正文",
                "例如 `anvil lesson propose \"评审前先复算证据哈希\" --tags review`。")
        if not title:
            _usage_error(
                "lesson propose 需要 --title（≤80 字，概括知识结论）",
                "标题不能从正文首行代替；例如 --title \"先核对 OpenSSL 版本再判断漏洞\"。")
        _emit(_call("POST", "/api/v1/lessons/pending", {
            "content": text,
            "tags": [t.strip() for t in tags.split(",")] if tags else [],
            "repo": repo, "source_task": task or None,
            "title": title, "tldr": tldr, "fields": fields,
        }), json_out)
    elif action == "fill":
        if not text:
            _usage_error(
                "lesson fill 需要 lesson id",
                "例如 `anvil lesson fill <id> --title \"...\" --field use_when=\"...\"`。")
        payload: dict = {"fields": fields}
        if title is not None:
            payload["title"] = title
        if tldr is not None:
            payload["tldr"] = tldr
        if content_file:
            try:
                payload["content"] = _read_text_file(content_file)
            except OSError as exc:
                typer.echo(f"error: {exc}", err=True)
                raise typer.Exit(2)
        from urllib.parse import quote
        _emit(_call(
            "POST", f"/api/v1/lessons/{quote(text, safe='')}/fill",
            payload), json_out)
    elif action in ("dry-run", "consolidate"):
        params: dict = {}
        if repo:
            params["repo"] = repo
        if limit and limit > 0:
            params["limit"] = limit
        if action == "consolidate" and apply:
            # Explicit one-off backlog migration: enforce mode, human-only.
            _emit(_call("POST", "/api/v1/lessons/consolidation/apply",
                        params=params or None), json_out)
        else:
            _emit(_call("GET", "/api/v1/lessons/consolidation/dry-run",
                        params=params or None), json_out)
    elif action == "review":
        normalized = str(verdict or "merge").strip().lower().replace("-", "_")
        if not cluster:
            _usage_error(
                "lesson review 需要 --cluster",
                "先从收件箱例外卡或 dry-run 报告取得 cluster id，例如 "
                "`anvil lesson review --cluster <repo:L1,L2> --verdict merge`。")
        if normalized not in ("merge", "keep_separate"):
            _usage_error(
                f"unknown review verdict: {verdict}",
                "支持 --verdict merge 或 --verdict keep-separate。")
        _emit(_call("POST", "/api/v1/lessons/consolidation/review", {
            "cluster_id": cluster,
            "verdict": normalized,
        }), json_out)
    else:
        _usage_error(
            f"unknown lesson action: {action}",
            "支持 propose/fill/dry-run/consolidate/review；例如 `anvil lesson "
            "consolidate --apply --repo <name>`，或 `anvil lesson "
            "review --cluster <id> --verdict merge`。")
