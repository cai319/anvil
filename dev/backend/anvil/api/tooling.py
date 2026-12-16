"""工具治理端点（M3 / design §10）：skills、MCP servers、工具预设。"""
from __future__ import annotations

import json

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from starlette.concurrency import run_in_threadpool

from .. import config, services
from ..deps import Auth, get_auth, get_db, require_human
from ..util import ConflictError

from ..api_models import BackgroundJobOut, ContractRouter
from ..services import background_jobs
from . import jobs as jobs_api

router = ContractRouter()


def _public_mcp(server: dict | None) -> dict | None:
    """MCP env 可能含 API key/token：API 响应永不返回其值（即使 human UI）。"""
    if server is None:
        return None
    return {**server, "env": {}}


# ---- skills ---------------------------------------------------------------


@router.get("/skills")
def list_skills(runtime: str | None = None, conn=Depends(get_db)):
    return services.tooling.list_skills(conn, runtime)


@router.post("/skills", status_code=201)
def create_skill(body: dict, conn=Depends(get_db),
                 auth: Auth = Depends(require_human)):
    name = str(body.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=422, detail="name is required")
    try:
        return services.tooling.create_skill(
            conn, name=name, description=str(body.get("description") or ""),
            content=str(body.get("content") or ""), runtime=body.get("runtime"),
        )
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@router.get("/skills/{sid}")
def get_skill(sid: str, conn=Depends(get_db)):
    skill = services.tooling.get_skill(conn, sid)
    if skill is None:
        raise HTTPException(status_code=404, detail="skill not found")
    return skill


@router.put("/skills/{sid}")
def update_skill(sid: str, body: dict, conn=Depends(get_db),
                 auth: Auth = Depends(require_human)):
    try:
        skill = services.tooling.update_skill(conn, sid, **body)
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    if skill is None:
        raise HTTPException(status_code=404, detail="skill not found")
    return skill


@router.delete("/skills/{sid}", status_code=204)
def delete_skill(sid: str, conn=Depends(get_db),
                 auth: Auth = Depends(require_human)):
    if not services.tooling.delete_skill(conn, sid):
        raise HTTPException(status_code=404, detail="skill not found")
    return None


@router.get("/skills/{sid}/versions")
def skill_versions(sid: str, conn=Depends(get_db)):
    if services.tooling.get_skill(conn, sid) is None:
        raise HTTPException(status_code=404, detail="skill not found")
    return services.tooling.skill_versions(conn, sid)


@router.get("/skills/{sid}/compat")
def skill_compat(sid: str, conn=Depends(get_db)):
    compat = services.tooling.skill_compat(conn, sid)
    if not compat:
        raise HTTPException(status_code=404, detail="skill not found")
    return compat


# ---- MCP servers ----------------------------------------------------------


@router.get("/mcp/servers")
def list_mcp_servers(conn=Depends(get_db),
                     auth: Auth = Depends(require_human)):
    return [_public_mcp(s) for s in services.tooling.list_mcp_servers(conn)]


@router.post("/mcp/servers", status_code=201)
def create_mcp_server(body: dict, conn=Depends(get_db),
                      auth: Auth = Depends(require_human)):
    name = str(body.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=422, detail="name is required")
    transport = str(body.get("transport") or "stdio")
    if transport not in ("stdio", "http", "sse"):
        raise HTTPException(status_code=422, detail="transport ∈ stdio|http|sse")
    try:
        return _public_mcp(services.tooling.create_mcp_server(
            conn, name=name, transport=transport, command=body.get("command"),
            args=body.get("args") or [], env=body.get("env") or {}, url=body.get("url"),
            description=str(body.get("description") or ""),
            runtime=body.get("runtime"),
        ))
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@router.get("/mcp/servers/{mid}")
def get_mcp_server(mid: str, conn=Depends(get_db),
                   auth: Auth = Depends(require_human)):
    server = services.tooling.get_mcp_server(conn, mid)
    if server is None:
        raise HTTPException(status_code=404, detail="mcp server not found")
    return _public_mcp(server)


@router.put("/mcp/servers/{mid}")
def update_mcp_server(mid: str, body: dict, conn=Depends(get_db),
                      auth: Auth = Depends(require_human)):
    server = services.tooling.update_mcp_server(conn, mid, **body)
    if server is None:
        raise HTTPException(status_code=404, detail="mcp server not found")
    return _public_mcp(server)


@router.delete("/mcp/servers/{mid}", status_code=204)
def delete_mcp_server(mid: str, conn=Depends(get_db),
                      auth: Auth = Depends(require_human)):
    if not services.tooling.delete_mcp_server(conn, mid):
        raise HTTPException(status_code=404, detail="mcp server not found")
    return None


@router.post("/mcp/servers/{mid}/test")
def test_mcp_server(mid: str, conn=Depends(get_db),
                    auth: Auth = Depends(require_human)):
    """MCP 握手探测（stdio：initialize + tools/list），刷新工具缓存。"""
    result = services.tooling.probe_mcp_server(conn, mid)
    if result is None:
        raise HTTPException(status_code=404, detail="mcp server not found")
    return result


@router.get("/mcp/servers/{mid}/tools")
def mcp_server_tools(mid: str, conn=Depends(get_db),
                     auth: Auth = Depends(require_human)):
    server = services.tooling.get_mcp_server(conn, mid)
    if server is None:
        raise HTTPException(status_code=404, detail="mcp server not found")
    tools = server["tools"]
    return {
        "server": server["name"],
        "tools": [
            {**t, "estimated_tokens": max(80, int(len(str(t)) / 3.5))} for t in tools
        ],
    }


# ---- 目录 / 压缩包导入 ----------------------------------------------------


async def _read_uploads(files: list[UploadFile], paths_raw: str) -> tuple[list[tuple[str, bytes]], list[str]]:
    try:
        paths = json.loads(paths_raw or "[]")
    except json.JSONDecodeError as exc:
        raise HTTPException(status_code=422, detail="paths must be a JSON array") from exc
    if not isinstance(paths, list):
        raise HTTPException(status_code=422, detail="paths must be a JSON array")
    uploads: list[tuple[str, bytes]] = []
    total = 0
    for idx, upload in enumerate(files):
        data = await upload.read()
        total += len(data)
        if total > 200 * 1024 * 1024:
            raise HTTPException(status_code=413, detail="upload is too large")
        name = upload.filename or f"file-{idx}"
        uploads.append((name, data))
    return uploads, [str(p) for p in paths]


@router.post("/tooling/import/skills", status_code=201)
async def import_skills(
    runtime: str = Form(config.DEFAULT_RUNTIME),
    overwrite: bool = Form(False),
    paths: str = Form("[]"),
    files: list[UploadFile] = File(...),
    conn=Depends(get_db),
    auth: Auth = Depends(require_human),
):
    uploads, rel_paths = await _read_uploads(files, paths)
    # 同步 DB/文件导入放到线程池，避免阻塞事件循环（SSE/读接口保持响应）。
    try:
        return await run_in_threadpool(
            services.tool_import.import_skills,
            conn, runtime, uploads, rel_paths, overwrite=overwrite)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@router.post("/tooling/import/mcp", status_code=201)
async def import_mcp(
    runtime: str = Form(config.DEFAULT_RUNTIME),
    overwrite: bool = Form(False),
    paths: str = Form("[]"),
    files: list[UploadFile] = File(...),
    conn=Depends(get_db),
    auth: Auth = Depends(require_human),
):
    uploads, rel_paths = await _read_uploads(files, paths)
    # 同步 DB/文件导入放到线程池，避免阻塞事件循环（SSE/读接口保持响应）。
    try:
        return await run_in_threadpool(
            services.tool_import.import_mcp,
            conn, runtime, uploads, rel_paths, overwrite=overwrite)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


# ---- tool presets ---------------------------------------------------------


@router.get("/tools/presets")
def list_tool_presets():
    return services.tooling.load_presets()


@router.get("/tooling/issue-tracker")
def get_issue_tracker(conn=Depends(get_db), auth: Auth = Depends(get_auth)):
    return services.issue_tracker.get_settings(conn)


@router.put("/tooling/issue-tracker")
def save_issue_tracker(body: dict, conn=Depends(get_db),
                       auth: Auth = Depends(require_human)):
    try:
        return services.issue_tracker.save_settings(
            conn, str(body.get("server_url") or ""),
            field_max_chars=body.get("field_max_chars"),
            actor=auth.role or "human")
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post(
    "/tooling/issue-tracker/test",
    responses={202: {"model": BackgroundJobOut}},
)
def test_issue_tracker(request: Request, body: dict | None = None,
                       conn=Depends(get_db),
                       auth: Auth = Depends(require_human)):
    """连通性测试；``?async=true`` / ``Prefer: respond-async`` 返回 job handle。"""
    payload = body or {}
    url = payload.get("server_url")
    actor = auth.role or "human"
    if jobs_api.wants_async(request, payload):
        timeout = jobs_api.request_timeout_seconds(
            request, payload,
            default=config.ISSUE_TRACKER_TEST_TIMEOUT_SECONDS)
        job = jobs_api.submit_job(
            request,
            kind=background_jobs.KIND_ISSUE_TRACKER_TEST,
            payload={
                "server_url": str(url).strip() if url is not None else None,
                "actor": actor,
                "timeout": timeout,
            },
            auth=auth,
            timeout_seconds=timeout,
            idempotency_key=jobs_api.request_idempotency_key(request, payload),
        )
        return jobs_api.accepted_response(job)
    return services.issue_tracker.test_connection(
        conn, str(url).strip() if url is not None else None,
        actor=actor)
