"""问题板 findings → 外部问题跟踪服务器（draft/bulkCreate）。

原则：
- 仅人工触发；外部提交不改变 finding/board 状态，不参与 review 闸门；
- 每次触发都重新提交，本地不做跳过/去重；source 带任务号和时间戳；
- 提交历史与最新 external_id 落库；网络调用不持有 SQLite 写事务；
- 测试连接只发空 list，不创建草稿。
"""
from __future__ import annotations

import json
import logging
import os
import socket
import sqlite3
import threading
import time
from datetime import datetime, timezone
from urllib.parse import urlsplit, urlunsplit

import httpx

from .. import config
from ..logging_setup import proxy_snapshot, sanitize_proxy, system_proxy_snapshot
from ..util import ConflictError, jdumps, jloads, new_id, now_iso
from . import findings, governance, ledger, utility

SETTING_URL = "issue_tracker.url"
SETTING_FIELD_MAX = "issue_tracker.field_max_chars"
SOURCE_PREFIX = "anvil"
ELIGIBLE_STATUSES = ("submitted", "confirmed", "changes_requested")
MAX_BATCH = 200
DEFAULT_TIMEOUT = config.ISSUE_TRACKER_TIMEOUT_SECONDS
TEST_TIMEOUT = config.ISSUE_TRACKER_TEST_TIMEOUT_SECONDS
CONNECT_TIMEOUT = config.ISSUE_TRACKER_CONNECT_TIMEOUT_SECONDS
FIELD_MAX_CHARS = config.ISSUE_TRACKER_FIELD_MAX_CHARS
FIELD_MAX_MIN = 64
FIELD_MAX_MAX = 4096
COMPACT_TIMEOUT = config.ISSUE_TRACKER_COMPACT_TIMEOUT_SECONDS
COMPACT_CHUNK_SIZE = 8
# 枚举/优先级字段不做 LLM 重写；最终仍统一做长度兜底。
COMPACT_EXCLUDED_FIELDS = {"description_md", "risk_type", "severity", "fix_priority"}

logger = logging.getLogger("anvil.issue_tracker")


class IssueTrackerError(RuntimeError):
    """外部问题跟踪服务器不可用或返回错误。"""


class IssueTrackerTimeout(IssueTrackerError):
    """连接/读取超时。"""


def _audit(conn: sqlite3.Connection, actor: str, task_id: str | None,
           action: str, payload: dict) -> None:
    ledger.emit_audit(
        conn, role_slug=actor,
        task_id=task_id,
        action=action,
        payload=jdumps(payload),
        now=now_iso())


def _field_max_chars(conn: sqlite3.Connection) -> int:
    raw = governance.get_setting(conn, SETTING_FIELD_MAX)
    try:
        value = int(raw) if raw not in (None, "") else FIELD_MAX_CHARS
    except (TypeError, ValueError):
        value = FIELD_MAX_CHARS
    if value < FIELD_MAX_MIN or value > FIELD_MAX_MAX:
        return FIELD_MAX_CHARS
    return value


def get_settings(conn: sqlite3.Connection) -> dict:
    url = str(governance.get_setting(conn, SETTING_URL) or "").strip()
    return {
        "server_url": url,
        "configured": bool(url),
        "source_prefix": SOURCE_PREFIX,
        "field_max_chars": _field_max_chars(conn),
    }


def normalize_base_url(url: str) -> str:
    text = str(url or "").strip()
    if not text:
        raise ValueError("问题跟踪服务器地址不能为空")
    parsed = urlsplit(text)
    scheme = parsed.scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError("问题跟踪服务器地址必须使用 http 或 https")
    if not parsed.hostname:
        raise ValueError("问题跟踪服务器地址缺少主机名")
    if parsed.username or parsed.password:
        raise ValueError("问题跟踪服务器地址不能包含用户名/密码")
    if parsed.query or parsed.fragment:
        raise ValueError("问题跟踪服务器地址不能包含查询参数或 fragment")
    path = (parsed.path or "").rstrip("/")
    suffix = "/draft/bulkCreate"
    if path.endswith(suffix):
        path = path[:-len(suffix)].rstrip("/")
    base = urlunsplit((scheme, parsed.netloc, path, "", "")).rstrip("/")
    if not base:
        raise ValueError("问题跟踪服务器地址无效")
    return base


def endpoint_url(base: str) -> str:
    return f"{normalize_base_url(base)}/draft/bulkCreate"


def save_settings(conn: sqlite3.Connection, url: str, *,
                  field_max_chars: int | None = None,
                  actor: str = "human") -> dict:
    text = str(url or "").strip()
    if text:
        text = normalize_base_url(text)
        governance.set_setting(conn, SETTING_URL, text)
    else:
        conn.execute("DELETE FROM settings WHERE key=?", (SETTING_URL,))
    if field_max_chars is not None:
        try:
            value = int(field_max_chars)
        except (TypeError, ValueError) as exc:
            raise ValueError("字段最大字符数必须是整数") from exc
        if value < FIELD_MAX_MIN or value > FIELD_MAX_MAX:
            raise ValueError(
                f"字段最大字符数必须在 {FIELD_MAX_MIN}–{FIELD_MAX_MAX} 之间")
        governance.set_setting(conn, SETTING_FIELD_MAX, str(value))
    current = get_settings(conn)
    _audit(conn, actor, None, "issue_tracker.config", {
        "server_url": text, "cleared": not bool(text),
        "field_max_chars": current["field_max_chars"],
    })
    conn.commit()
    logger.info(
        "tracker config saved server_url=%s configured=%s field_max_chars=%s actor=%s",
        text or "-", bool(text), current["field_max_chars"], actor)
    return current


def _host_port(url: str) -> tuple[str, int]:
    parts = urlsplit(url)
    host = parts.hostname or ""
    port = parts.port or (443 if parts.scheme == "https" else 80)
    return host, port


def _dns_snapshot(host: str, port: int, timeout: float = 1.5) -> dict:
    """带超时的 DNS 诊断：不让日志诊断本身无限阻塞。"""
    result: dict = {"status": "pending"}

    def worker() -> None:
        try:
            started = time.monotonic()
            infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            addresses = []
            for family, _socktype, _proto, _canon, sockaddr in infos:
                address = sockaddr[0]
                if address not in addresses:
                    addresses.append(address)
            result.update(
                status="ok",
                addresses=",".join(addresses) or "-",
                elapsed_ms=int((time.monotonic() - started) * 1000),
            )
        except Exception as exc:  # noqa: BLE001 - 诊断信息必须完整
            result.update(status="error",
                          error=f"{type(exc).__name__}: {exc}")

    thread = threading.Thread(target=worker, name="anvil-dns-diag", daemon=True)
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        return {"status": "timeout", "addresses": "-",
                "elapsed_ms": int(timeout * 1000)}
    return result


def _local_ip_for(host: str, port: int) -> str:
    """用 UDP connect 让系统路由表选出口地址（不发包），用于定位网卡。"""
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_DGRAM)
    except OSError as exc:
        return f"dns-error:{type(exc).__name__}"
    errors = []
    for family, socktype, proto, _canon, sockaddr in infos:
        sock = socket.socket(family, socktype, proto)
        try:
            sock.settimeout(0.5)
            sock.connect(sockaddr)
            return str(sock.getsockname()[0])
        except OSError as exc:
            errors.append(str(exc))
        finally:
            sock.close()
    return f"error:{errors[0] if errors else 'no-address'}"


def _outbound_context(endpoint: str, timeout: float) -> str:
    host, port = _host_port(endpoint)
    dns = _dns_snapshot(host, port)
    target_ip = _local_ip_for(host, port) if dns["status"] == "ok" else "-"
    env_no_proxy = os.environ.get("NO_PROXY") or os.environ.get("no_proxy") or "-"
    return " ".join([
        f"host={host or '-'}",
        f"port={port}",
        f"dns_status={dns['status']}",
        f"dns={dns.get('addresses') or dns.get('error') or '-'}",
        f"dns_ms={dns.get('elapsed_ms', '-')}",
        f"target_local_ip={target_ip}",
        "proxy=none",
        "proxy_source=disabled",
        f"env_proxies={proxy_snapshot()}",
        f"system_proxies={system_proxy_snapshot()}",
        f"no_proxy={sanitize_proxy(env_no_proxy)}",
        "trust_env=False",
        f"timeout={timeout:g}",
        f"connect_timeout={min(timeout, CONNECT_TIMEOUT):g}",
    ])


def _post_request(endpoint: str, payload: dict,
                  timeout: float = DEFAULT_TIMEOUT) -> httpx.Response:
    # connect 单独限时，避免 DNS/TCP 建连慢时占用全部读超时；其余阶段共享 timeout。
    limits = httpx.Timeout(timeout, connect=min(timeout, CONNECT_TIMEOUT))
    source = str(payload.get("source") or "")
    kind = "test" if source.startswith(f"{SOURCE_PREFIX}-test:") else "submit"
    items = payload.get("list") if isinstance(payload.get("list"), list) else []
    payload_bytes = len(jdumps(payload).encode("utf-8"))
    context = _outbound_context(endpoint, timeout)
    started = time.monotonic()
    logger.info(
        "tracker send kind=%s endpoint=%s source=%s items=%s payload_bytes=%s %s",
        kind, endpoint, source, len(items), payload_bytes, context,
    )
    try:
        # Tracker 请求一律直连：不读取环境代理、不读取 Windows/macOS 系统代理。
        # 由本机路由表选择出口网卡，避免 localhost 系统代理导致“抓不到包”。
        with httpx.Client(
            timeout=limits,
            follow_redirects=False,
            trust_env=False,
            proxy=None,
        ) as client:
            response = client.post(endpoint, json=payload)
    except httpx.TimeoutException as exc:
        logger.warning(
            "tracker timeout kind=%s endpoint=%s type=%s elapsed_ms=%s %s",
            kind, endpoint, type(exc).__name__, int((time.monotonic() - started) * 1000),
            context,
        )
        raise
    except httpx.HTTPError as exc:
        logger.warning(
            "tracker error kind=%s endpoint=%s type=%s elapsed_ms=%s error=%s %s",
            kind, endpoint, type(exc).__name__, int((time.monotonic() - started) * 1000),
            exc, context,
        )
        raise
    except Exception as exc:  # 代理配置/客户端构造错误
        logger.warning(
            "tracker setup error kind=%s endpoint=%s type=%s error=%s %s",
            kind, endpoint, type(exc).__name__, exc, context,
        )
        raise
    elapsed_ms = int((time.monotonic() - started) * 1000)
    try:
        body_preview = response.text[:300].replace("\n", " ")
    except Exception:  # noqa: BLE001
        body_preview = "<unreadable>"
    logger.info(
        "tracker response kind=%s endpoint=%s status=%s elapsed_ms=%s "
        "response_bytes=%s content_type=%s server=%s body=%s",
        kind, endpoint, response.status_code, elapsed_ms,
        len(response.content), response.headers.get("content-type", "-"),
        response.headers.get("server", "-"), body_preview,
    )
    return response


def _timeout_message(exc: httpx.TimeoutException, timeout: float,
                     endpoint: str) -> str:
    """把 httpx 超时拆成可操作的阶段，方便区分网络与外部服务问题。"""
    if isinstance(exc, httpx.ConnectTimeout):
        return (f"连接超时：{CONNECT_TIMEOUT:g}s 内无法连接 {endpoint}"
                "（检查 Anvil 后端的 DNS、防火墙、出站代理或地址/端口）")
    if isinstance(exc, httpx.ReadTimeout):
        return (f"读取超时：已连接 {endpoint}，但 {timeout:g}s 内未收到响应"
                "（外部服务处理过慢，或反向代理未及时返回）")
    if isinstance(exc, httpx.WriteTimeout):
        return f"发送超时：{timeout:g}s 内未把请求体发送到 {endpoint}"
    if isinstance(exc, httpx.PoolTimeout):
        return f"连接池超时：{timeout:g}s 内没有可用连接"
    return f"请求超时（{timeout:g}s）：{endpoint}"


def _stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")


def _source(task_id: str, stamp: str | None = None) -> str:
    return f"{SOURCE_PREFIX}:{task_id}:{stamp or _stamp()}"


def _line_no(finding: dict) -> str:
    path = str(finding.get("file_path") or "").strip()
    lines = str(finding.get("line_numbers") or "").strip()
    if path and lines:
        return f"{path}:{lines}"
    return path or lines


def _severity(value: str) -> str:
    return {
        "critical": "严重", "high": "高", "medium": "中",
        "low": "低", "info": "低",
    }.get(str(value or "").strip(), str(value or "").strip())


def _risk_type(value: str) -> str:
    raw = str(value or "").strip()
    return findings.RISK_TYPES.get(raw, raw)


def build_description_md(task: dict, board: dict | None, finding: dict,
                         *, source: str, submitted_at: str) -> str:
    def text(key: str, default: str = "—") -> str:
        value = finding.get(key)
        return str(value).strip() if value not in (None, "") else default

    risk = text("risk_description")
    provenance = []
    review = finding.get("quality_review")
    if review:
        provenance.append(
            f"- 分析负责人 {review['owner_role']} · 指定提交人 {review['publisher_role']}"
            f" · 处理状态 {review['status']} · v{review['version']}")
        if review["action"] == "endorse":
            provenance.append(f"- 独立复核 {review['actor']}")
        if review["status"] != "resolved":
            provenance.append("- 此项仍有未结意见，不代表最终确认。")
    lines = [
        f"# {text('title', '（未命名 finding）')}",
        "",
        f"> {risk}",
        "",
        "## 来源",
        f"- 任务：{task.get('id')} · {task.get('title') or '—'}",
        f"- 问题板：{(board or {}).get('status') or '—'}",
        f"- Finding：{finding.get('id')} · 状态 {finding.get('status')} · 版本 {finding.get('version')}",
        f"- 创建者：{text('author_role')}",
        *provenance,
        f"- 提交：{submitted_at} · source={source}",
        "",
        "## 风险分类",
        f"- 风险类型：{_risk_type(str(finding.get('risk_type') or ''))}"
        f"（{text('risk_type')}）",
        f"- 严重等级：{findings.SEVERITIES.get(str(finding.get('severity') or ''), text('severity'))}",
        f"- 模块 / 函数：{text('module')} / {text('function_name')}",
        f"- 文件行号：{_line_no(finding) or '—'}",
        f"- 置信度：{finding.get('confidence', 0)}%",
        f"- 修复优先级：{findings.FIX_PRIORITIES.get(str(finding.get('fix_priority') or ''), text('fix_priority'))}",
        "",
        "## 前置条件",
        text("preconditions"),
        "",
        "## 推理链",
        text("reasoning_chain"),
        "",
        "## 攻击路径",
        text("attack_path"),
        "",
        "## 触发点",
        text("trigger_point"),
        "",
        "## PoC",
        f"- 状态：{findings.POC_STATUSES.get(str(finding.get('poc_status') or ''), text('poc_status'))}",
        text("poc"),
        "",
        "## 修复建议",
        text("fix_suggestion"),
        "",
        "## 人工决策记录",
        f"- {finding.get('decided_by') or '—'} · {finding.get('decided_at') or '—'}"
        f" · {finding.get('decision_note') or '—'}",
        "",
    ]
    return "\n".join(lines)


def build_item(task: dict, board: dict | None, finding: dict,
               *, source: str, submitted_at: str) -> dict:
    risk = str(finding.get("risk_description") or finding.get("title") or "").strip()
    item: dict = {
        "risk_description": risk,
        "description_md": build_description_md(
            task, board, finding, source=source, submitted_at=submitted_at),
    }
    for key, external in (
        ("risk_type", "risk_type"),
        ("severity", "severity"),
        ("module", "module"),
        ("function_name", "handler_name"),
        ("preconditions", "pre_condition"),
        ("attack_path", "attack_path"),
        ("trigger_point", "trigger_point"),
        ("fix_priority", "fix_priority"),
        ("fix_suggestion", "fix_suggestion"),
    ):
        value = finding.get(key)
        if key == "risk_type":
            value = _risk_type(str(value or ""))
        elif key == "severity":
            value = _severity(str(value or ""))
        text = str(value or "").strip()
        if text:
            item[external] = text
    line_no = _line_no(finding)
    if line_no:
        item["file_line_no"] = line_no
    return item


def _overlong_fields(item: dict, max_chars: int) -> dict[str, str]:
    return {
        key: str(value)
        for key, value in item.items()
        if key not in COMPACT_EXCLUDED_FIELDS
        and isinstance(value, str) and len(value) > max_chars
    }


def _compact_prompt(chunk: list[tuple[int, dict, dict[str, str]]],
                    max_chars: int) -> str:
    material = [
        {
            "index": index,
            "fields": fields,
            # 只给 LLM 足够理解的上下文；真正发送的 description_md 保持完整。
            "description_md": str(item.get("description_md", ""))[:6000],
        }
        for index, item, fields in chunk
    ]
    return f"""你是问题跟踪字段压缩器。下面每条 finding 的 fields 含超长字段，
请在不改变事实的前提下压缩为不超过 {max_chars} 个中文字符的简洁描述。

硬性规则：
1. 只输出一个 JSON 对象，不要 Markdown 代码块或解释。
2. 只输出 fields 中已有的键，不得新增、删除或改名；每个值必须是非空字符串。
3. 保留关键事实：模块/函数/文件行号、风险本质、前置条件、攻击路径、触发点、
   修复动作。不得编造原文没有的数字、文件、命令或结论。
4. description_md 是该 finding 的完整材料，只用于理解，不要修改或返回它。
5. 每条输出字段尽量控制在 {max_chars} 字符内。

输出 schema：
{{"items":[{{"index":0,"fields":{{"字段名":"压缩后的描述"}}}}]}}

待压缩数据：
{json.dumps(material, ensure_ascii=False)}
"""


def _enforce_field_limits(items: list[dict], max_chars: int) -> list[dict]:
    """最终硬兜底：description_md 以外的字段一律不超过 max_chars。"""
    truncated: list[str] = []
    for item in items:
        for key, value in list(item.items()):
            if key == "description_md" or not isinstance(value, str):
                continue
            if len(value) <= max_chars:
                continue
            item[key] = value[:max(0, max_chars - 1)] + "…"
            truncated.append(key)
    if truncated:
        logger.warning("tracker fields truncated after compaction fields=%s",
                       ",".join(sorted(set(truncated))))
    return items


def _compact_items(conn: sqlite3.Connection, items: list[dict], *,
                   task_id: str, max_chars: int = FIELD_MAX_CHARS) -> list[dict]:
    """对超长非 description_md 字段做一次 LLM 精简，失败则截断兜底。"""
    pending = [
        (index, item, _overlong_fields(item, max_chars))
        for index, item in enumerate(items)
    ]
    pending = [entry for entry in pending if entry[2]]
    if not pending:
        return _enforce_field_limits(items, max_chars)

    field_names = sorted({key for _idx, _item, fields in pending
                          for key in fields})
    logger.info("tracker compact start task=%s items=%s fields=%s max_chars=%s",
                task_id, len(pending), ",".join(field_names), max_chars)
    compacted = 0
    try:
        runtime_id = utility.resolve_runtime_id(conn)
    except utility.UtilityError as exc:
        runtime_id = "-"
        logger.warning("tracker compact runtime unavailable task=%s error=%s",
                       task_id, exc)

    if runtime_id == "-":
        logger.warning(
            "tracker compact skipped task=%s reason=runtime_unavailable; "
            "fallback=truncate", task_id)
    else:
        for start in range(0, len(pending), COMPACT_CHUNK_SIZE):
            chunk = pending[start:start + COMPACT_CHUNK_SIZE]
            try:
                raw = utility.generate(
                    conn, _compact_prompt(chunk, max_chars), runtime_id=runtime_id,
                    timeout=COMPACT_TIMEOUT)
                data = utility.extract_json_object(raw)
                result_items = data.get("items") if isinstance(data, dict) else None
                if not isinstance(result_items, list):
                    raise ValueError("LLM 未返回 items 数组")
                by_index = {
                    int(entry.get("index")): entry.get("fields")
                    for entry in result_items
                    if isinstance(entry, dict) and str(entry.get("index", "")).isdigit()
                }
                for index, item, fields in chunk:
                    cleaned = by_index.get(index)
                    if not isinstance(cleaned, dict):
                        continue
                    for key in fields:
                        value = cleaned.get(key)
                        if isinstance(value, (str, int, float)) and str(value).strip():
                            item[key] = str(value).strip()
                            compacted += 1
                logger.debug("tracker compact chunk ok task=%s chunk=%s items=%s runtime=%s",
                             task_id, start // COMPACT_CHUNK_SIZE + 1, len(chunk), runtime_id)
            except Exception as exc:  # noqa: BLE001 - 失败必须降级，不阻断提交
                logger.warning(
                    "tracker compact chunk failed task=%s chunk=%s type=%s error=%s; "
                    "fallback=truncate", task_id, start // COMPACT_CHUNK_SIZE + 1,
                    type(exc).__name__, exc)
    logger.info("tracker compact done task=%s compacted_fields=%s fallback_truncate=%s",
                task_id, compacted, runtime_id == "-")
    return _enforce_field_limits(items, max_chars)


def _task(conn: sqlite3.Connection, task_id: str) -> dict:
    row = conn.execute(
        "SELECT id, title, status, issue_board_enabled FROM tasks WHERE id=?",
        (task_id,)).fetchone()
    if row is None:
        raise LookupError(task_id)
    if not row["issue_board_enabled"]:
        raise ConflictError("issue board is not enabled for this task")
    return dict(row)


def _board(conn: sqlite3.Connection, task_id: str) -> dict | None:
    row = conn.execute(
        "SELECT task_id, status, summary FROM task_finding_boards WHERE task_id=?",
        (task_id,)).fetchone()
    return dict(row) if row is not None else None


def _candidates(conn: sqlite3.Connection, task_id: str,
                finding_ids: list[str] | None) -> list[dict]:
    if finding_ids:
        ids = list(dict.fromkeys(str(x) for x in finding_ids if str(x).strip()))
        if not ids:
            raise ConflictError("no eligible findings")
        placeholders = ",".join("?" for _ in ids)
        rows = conn.execute(
            f"SELECT * FROM task_findings WHERE task_id=? AND id IN ({placeholders})",
            (task_id, *ids)).fetchall()
        found = {str(row["id"]): dict(row) for row in rows}
        missing = [x for x in ids if x not in found]
        if missing:
            raise LookupError(f"finding not found: {missing[0]}")
        items = [found[x] for x in ids]
    else:
        items = findings.list_findings(conn, task_id, limit=1000)
    eligible = [row for row in items
                if str(row.get("status") or "") in ELIGIBLE_STATUSES]
    if not eligible:
        raise ConflictError("no eligible findings")
    by_finding = {row["finding_id"]: dict(row) for row in conn.execute(
        "SELECT q.finding_id,q.owner_role,q.publisher_role,q.version,q.status,h.actor,h.action "
        "FROM quality_reviews q JOIN quality_review_history h ON h.review_id=q.id AND h.version=q.version "
        "WHERE q.task_id=? AND q.finding_id IS NOT NULL AND q.status NOT IN ('proposed','cancelled')",
        (task_id,))}
    for item in eligible:
        if item["id"] in by_finding:
            item["quality_review"] = by_finding[item["id"]]
    return eligible


def _record_submission(conn: sqlite3.Connection, *, task_id: str,
                       finding_id: str, source: str, external_id: str | None,
                       status: str, error: str | None, request: dict,
                       response: dict, actor: str) -> None:
    conn.execute(
        "INSERT INTO task_finding_submissions "
        "(id, task_id, finding_id, source, external_id, status, error, "
        " request_json, response_json, submitted_by, created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (new_id(), task_id, finding_id, source, external_id, status, error,
         jdumps(request), jdumps(response), actor, now_iso()))
    if status == "submitted" and external_id:
        conn.execute(
            "UPDATE task_findings SET external_id=?, external_source=?, "
            "external_submitted_at=? WHERE id=?",
            (str(external_id), source, now_iso(), finding_id))
    _audit(conn, actor, task_id, "finding.external_submit", {
        "finding_id": finding_id, "source": source,
        "external_id": external_id, "status": status, "error": error,
    })


def _fail_all(conn: sqlite3.Connection, *, task_id: str, items: list[dict],
              source: str, error: str, response: dict, actor: str) -> None:
    for item in items:
        _record_submission(
            conn, task_id=task_id, finding_id=str(item["id"]), source=source,
            external_id=None, status="failed", error=error, request=item,
            response=response, actor=actor)
    conn.commit()


def export_findings(conn: sqlite3.Connection, task_id: str,
                    finding_ids: list[str] | None = None,
                    *, actor: str = "human") -> dict:
    task = _task(conn, task_id)
    board = _board(conn, task_id)
    candidates = _candidates(conn, task_id, finding_ids)
    if len(candidates) > MAX_BATCH:
        raise ConflictError(f"too many findings in one submission (max {MAX_BATCH})")
    settings = get_settings(conn)
    if not settings["configured"]:
        raise ConflictError("issue tracker server is not configured")
    submitted_at = now_iso()
    source = _source(task_id)
    items = [build_item(task, board, finding, source=source,
                        submitted_at=submitted_at) for finding in candidates]
    # 完整信息保留在 description_md；其余字段在发送前用 LLM 压缩并硬限制长度。
    items = _compact_items(conn, items, task_id=task_id,
                           max_chars=settings["field_max_chars"])
    payload = {"source": source, "list": items}
    # 网络调用前释放本地事务，避免长时间持有 SQLite 锁。
    conn.commit()
    endpoint = endpoint_url(settings["server_url"])

    try:
        response = _post_request(endpoint, payload)
    except httpx.TimeoutException as exc:
        message = _timeout_message(exc, DEFAULT_TIMEOUT, endpoint)
        logger.warning("issue tracker submit timeout task=%s endpoint=%s type=%s",
                       task_id, endpoint, type(exc).__name__)
        _fail_all(conn, task_id=task_id, items=candidates, source=source,
                  error=message, response={}, actor=actor)
        raise IssueTrackerTimeout(message) from exc
    except httpx.HTTPError as exc:
        message = f"请求失败（{type(exc).__name__}）：{endpoint}"
        logger.warning("issue tracker submit failed task=%s endpoint=%s error=%s",
                       task_id, endpoint, exc)
        _fail_all(conn, task_id=task_id, items=candidates, source=source,
                  error=message, response={}, actor=actor)
        raise IssueTrackerError(message) from exc

    try:
        body = response.json()
    except ValueError:
        body = {}
    response_snapshot = {"status": response.status_code, "body": body}
    message = str(body.get("msg") or "") if isinstance(body, dict) else ""
    if response.status_code >= 400 or (isinstance(body, dict)
                                       and body.get("code") not in (0, "0", None)):
        error = f"HTTP {response.status_code}: {message or response.text[:500]}"
        _fail_all(conn, task_id=task_id, items=candidates, source=source,
                  error=error, response=response_snapshot, actor=actor)
        raise IssueTrackerError(error)

    external_ids = body.get("data") if isinstance(body, dict) else None
    if not isinstance(external_ids, list):
        error = "external server returned no data list"
        _fail_all(conn, task_id=task_id, items=candidates, source=source,
                  error=error, response=response_snapshot, actor=actor)
        raise IssueTrackerError(error)

    submitted: list[dict] = []
    failed: list[dict] = []
    for index, finding in enumerate(candidates):
        fid = str(finding["id"])
        request_item = items[index]
        if index >= len(external_ids):
            error = "external server returned fewer IDs than submitted items"
            failed.append({"finding_id": fid, "error": error})
            _record_submission(
                conn, task_id=task_id, finding_id=fid, source=source,
                external_id=None, status="failed", error=error,
                request=request_item, response=response_snapshot, actor=actor)
            continue
        external_id = str(external_ids[index])
        submitted.append({"finding_id": fid, "external_id": external_id})
        _record_submission(
            conn, task_id=task_id, finding_id=fid, source=source,
            external_id=external_id, status="submitted", error=None,
            request=request_item, response=response_snapshot, actor=actor)
    conn.commit()
    logger.info(
        "issue tracker submit task=%s source=%s submitted=%s failed=%s",
        task_id, source, len(submitted), len(failed))
    return {
        "source": source,
        "submitted_at": submitted_at,
        "submitted": submitted,
        "failed": failed,
    }


def test_connection(conn: sqlite3.Connection | None, url: str | None = None,
                    *, timeout: float = TEST_TIMEOUT,
                    actor: str = "human",
                    db_path: str | None = None) -> dict:
    resolved_url = url
    if resolved_url is None:
        if conn is not None:
            resolved_url = get_settings(conn)["server_url"]
        elif db_path:
            from ..db import open_conn
            probe = open_conn(db_path)
            try:
                resolved_url = get_settings(probe)["server_url"]
            finally:
                try:
                    probe.close()
                except sqlite3.Error:
                    pass
    try:
        base = normalize_base_url(resolved_url or "")
    except ValueError as exc:
        return {"ok": False, "message": str(exc)}
    endpoint = endpoint_url(base)
    payload = {"source": f"{SOURCE_PREFIX}-test:{_stamp()}", "list": []}
    started = time.monotonic()
    try:
        response = _post_request(endpoint, payload, timeout=timeout)
    except httpx.TimeoutException as exc:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        message = _timeout_message(exc, timeout, endpoint)
        logger.warning("issue tracker test timeout endpoint=%s type=%s elapsed_ms=%s",
                       endpoint, type(exc).__name__, elapsed_ms)
        return {"ok": False, "endpoint": endpoint, "elapsed_ms": elapsed_ms,
                "error_type": type(exc).__name__, "message": message}
    except httpx.HTTPError as exc:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        message = f"无法连接（{type(exc).__name__}）：{endpoint}：{exc}"
        logger.warning("issue tracker test failed endpoint=%s error=%s",
                       endpoint, exc)
        return {"ok": False, "endpoint": endpoint, "elapsed_ms": elapsed_ms,
                "error_type": type(exc).__name__, "message": message}
    latency_ms = int((time.monotonic() - started) * 1000)
    try:
        body = response.json()
    except ValueError:
        body = {}
    message = str(body.get("msg") or "") if isinstance(body, dict) else ""
    status = response.status_code
    expected_validation = status in (400, 422) and (
        "list" in message.lower() or "不能为空" in message or "source" in message.lower())
    ok = 200 <= status < 300 or expected_validation
    if not ok:
        logger.warning("issue tracker test rejected endpoint=%s status=%s message=%s",
                       endpoint, status, message[:200])
    else:
        logger.info("issue tracker test ok endpoint=%s status=%s latency_ms=%s",
                    endpoint, status, latency_ms)
    result = {
        "ok": ok,
        "endpoint": endpoint,
        "status": status,
        "latency_ms": latency_ms,
        "message": message or ("接口可达" if ok else f"HTTP {status}"),
        "body": body if isinstance(body, dict) else {},
    }
    if conn is not None:
        _audit(conn, actor, None, "issue_tracker.test", {
            "server_url": base, "ok": ok, "status": status,
        })
        conn.commit()
    elif db_path:
        # Background job path: the network request never holds a connection;
        # the audit write opens a short-lived one afterwards.
        from ..db import open_conn
        audit_conn = open_conn(db_path)
        try:
            _audit(audit_conn, actor, None, "issue_tracker.test", {
                "server_url": base, "ok": ok, "status": status,
            })
            audit_conn.commit()
        finally:
            try:
                audit_conn.close()
            except sqlite3.Error:
                pass
    return result
