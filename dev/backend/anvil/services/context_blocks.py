"""Canonical CIC / Context Packet raw block builder shared by context paths.

Extracted from the legacy ``ContextEngineMixin`` so the canonical
``context_packet`` no longer imports the legacy CIC module (#482). The legacy
CIC path still delegates here, so both paths keep producing identical blocks.
"""
from __future__ import annotations

from pathlib import Path

from .. import config
from ..util import jdumps, jloads
from . import wake_context


def _activity_scope(task_id: str, slice_key: str | None) -> tuple[str, tuple]:
    """Task-wide comments are visible to every slice; other slices are not."""
    expr = "cycle_key"
    if slice_key:
        return (f"task_id=? AND ({expr}=? OR {expr} IS NULL)",
                (task_id, slice_key))
    return (f"task_id=? AND {expr} IS NULL", (task_id,))


def _visibility_scope(role: str, task_id: str, cycle_key: str | None,
                      slice_id: str) -> tuple[str, list]:
    """#222 unified visibility projection: task/cycle/slice/private."""
    from .visibility import ViewerScope, activity_where
    return activity_where(ViewerScope(
        task_id=task_id, role_slug=role, cycle_key=cycle_key or None,
        slice_id=slice_id))


def build_context_blocks(conn, role: str, task_id: str | None,
                         slice_key: str | None = None, memo=None, *,
                         slice_id: str | None = None,
                         run_id: str | None = None,
                         home=None,
                         skip_names=frozenset()) -> list[dict]:
    """构建 CIC 与上下文包共用的原始块（任务头、知识、时间线、准则）。

    只产出块，不做预算打包：CIC 与上下文装配器各自决定如何分节、
    打包与记录 manifest。三条负规则：不宣布重置、不列未决问题清单、
    超过 2 小时的内容只给指针。task-scoped 内容只允许当前 task_id；
    role-scoped 可复用知识可跨任务；slice 上下文只注入本切片
    （及 task-wide）的原始消息。
    """
    from . import knowledge as knowledge_service  # 惰性导入避免循环
    from . import agent_inbox
    from . import knowledge_binding as knowledge_binding_service
    from . import knowledge_guard
    from . import knowledge_repos as knowledge_repos_service
    from . import memory as memory_service
    from . import repo_knowledge as repo_knowledge_service
    from . import task_knowledge as task_knowledge_service
    from . import workspace_knowledge as workspace_knowledge_service

    task = None
    if task_id:
        task = conn.execute(
            "SELECT id,title,status,tags_json,repo,scope_paths_json,workspace_id "
            "FROM tasks WHERE id=?", (task_id,)).fetchone()
    tags = [str(t) for t in jloads(task["tags_json"], [])] if task else []
    repos = knowledge_service.scope_repos(
        conn, task_id, task["repo"] if task else None)
    blocks: list[dict] = []
    try:
        from . import roles as roles_service
        capabilities = wake_context.cached(
            memo, wake_context.capabilities_key(role),
            lambda: roles_service.capability_summary(conn, role))
        if capabilities:
            blocks.append({
                "priority": 6, "order": 8, "cap": 900, "min": 120,
                "text": "## 可用能力\n" + capabilities,
                "name": "capabilities", "layer": "L0", "kind": "capabilities",
                "scope": "role", "source_ids": [role],
            })
    except Exception:  # noqa: BLE001 —— 能力清单失败不阻断 CIC
        pass

    if task is not None:
        header = (f"## 当前任务\n- {task['title']}（{task_id}）\n"
                  f"- 状态：{task['status']}")
        if tags:
            header += "\n- 标签：" + "、".join(tags)
        if task["repo"]:
            header += f"\n- 仓库：{task['repo']}"
        if repos:
            header += "\n- 知识仓库：" + "、".join(repos)
        if slice_key:
            slice_row = conn.execute(
                "SELECT ws.title FROM workflow_steps ws "
                "JOIN workflows w ON w.id=ws.workflow_id "
                "WHERE w.task_id=? AND ws.cycle_key=? LIMIT 1",
                (task_id, slice_key)).fetchone()
            header += "\n- 当前切片：" + slice_key
            if slice_row and slice_row["title"]:
                header += f"（{slice_row['title']}）"
            header += "\n- 本切片的对话上下文与其他切片隔离；不要引用其他切片的原始对话。"
        blocks.append({
            "priority": 5, "order": 5, "cap": 500, "min": 120, "text": header,
            "name": "current_task", "layer": "L1", "kind": "task_header",
            "scope": "task", "source_ids": [task_id] if task_id else [],
        })

        # 本切片出发的派遣子任务：回切后让角色知道出去做过什么。
        try:
            dclause = "d.source_task_id=?"
            dparams: list = [task_id]
            if slice_key:
                dclause += (" AND (NULLIF(d.source_cycle_key,'')=? "
                            "OR NULLIF(d.source_cycle_key,'') IS NULL)")
                dparams.append(slice_key)
            drows = conn.execute(
                "SELECT d.target_task_id, d.target_role, d.status, d.returned_at, "
                "t.title, t.status AS target_status FROM task_dispatches d "
                "LEFT JOIN tasks t ON t.id=d.target_task_id "
                f"WHERE {dclause} ORDER BY d.created_at DESC LIMIT 5",
                dparams).fetchall()
            if drows:
                lines = []
                for d in drows:
                    line = (f"- {d['target_task_id']}「{d['title'] or '已删除任务'}」"
                            f"→ {d['target_role'] or '—'}；{d['status']}")
                    if d["target_status"]:
                        line += f"（任务 {d['target_status']}）"
                    lines.append(line)
                blocks.append({
                    "priority": 48, "order": 55, "cap": 1200, "min": 150,
                    "text": "## 本切片出发的派遣子任务\n" + "\n".join(lines),
                    "name": "dispatches", "layer": "L1", "kind": "dispatch",
                    "scope": "task", "source_ids": [d["target_task_id"] for d in drows],
                })
        except Exception:  # noqa: BLE001 —— 派遣信息失败不阻断 CIC
            pass

        channel_budget = config.CHANNEL_KNOWLEDGE_CIC_CHARS
        task_view = dict(task)
        channel_knowledge = wake_context.cached(
            memo, wake_context.channel_key(task_view, channel_budget),
            lambda: workspace_knowledge_service.render_for_task(
                conn, task_view, budget_chars=channel_budget))
        if channel_knowledge:
            blocks.append({
                "priority": 45, "order": 35, "cap": config.CHANNEL_KNOWLEDGE_CIC_CHARS,
                "min": 200, "text": channel_knowledge,
                "name": "channel_knowledge", "layer": "L1", "kind": "channel_knowledge",
            })
        if "task_knowledge" not in {str(n) for n in (skip_names or ())}:
            task_shared = wake_context.cached(
                memo, wake_context.task_knowledge_key(task_id, 800),
                lambda: task_knowledge_service.render_for_task(
                    conn, task_id, budget_chars=800))
            if task_shared:
                blocks.append({
                    "priority": 42, "order": 36, "cap": 800, "min": 150, "text": task_shared,
                    "name": "task_knowledge", "layer": "L1", "kind": "task_knowledge",
                    "scope": "task", "source_ids": [task_id] if task_id else [],
                })
        # 主题知识库：任务绑定的共享 repo 已批准卡片（只读，不复制文件）。
        try:
            scope = knowledge_binding_service.retrieval_scope(conn, dict(task))
            repo_ids = []
            for name in scope.get("repos") or []:
                if not name or name == "shared":
                    continue
                repo_row = knowledge_repos_service.get(conn, name)
                if repo_row is not None:
                    repo_ids.append(repo_row["id"])
            topic_text = wake_context.cached(
                memo,
                wake_context.topic_knowledge_key(task_id, repo_ids, 2000),
                lambda: repo_knowledge_service.render_for_task(
                    conn, dict(task), repo_ids, budget_chars=2000))
            if topic_text:
                blocks.append({
                    "priority": 35, "order": 50, "cap": 2500, "min": 200,
                    "text": topic_text,
                    "name": "topic_knowledge", "layer": "L2",
                    "kind": "topic_knowledge", "scope": "topic",
                    "source_ids": repo_ids,
                })
        except Exception:  # noqa: BLE001 —— 主题知识失败不阻断 CIC
            pass

        snap = knowledge_service.latest_task_snapshot(
            conn, role, task_id, slice_key=slice_key)
        if snap and not knowledge_guard.safe_content(
                snap.get("content"), snap.get("snippet"),
                snap.get("title"), snap.get("tldr")):
            snap = None
        if snap:
            blocks.append({
                "priority": 20, "order": 30, "cap": 4000, "min": 600,
                "text": "## 最近知识快照（自动整理）\n" + str(snap["content"])[:3900],
                "name": "task_snapshot", "layer": "L1", "kind": "task_snapshot",
                "scope": "task", "source_ids": [snap.get("id") or task_id],
            })

        query = " ".join([str(task["title"] or ""), *tags,
                          str(task["repo"] or "")]).strip()
        hits = wake_context.search(
            conn, memo, role, query, task_id=task_id, run_id=run_id,
            scope="auto", limit=5, snippet_chars=600,
            repo_scope="bound_or_shared", repos=repos,
            min_score=config.KNOWLEDGE_MIN_SCORE,
            allow_empty=False) if query else []
        if hits:
            wake_context.add_note_hits(
                memo, conn, [hit["id"] for hit in hits])
        hit_text = knowledge_service.format_hits(
            hits, max_item_chars=600, max_total_chars=4000)
        if hit_text:
            blocks.append({
                "priority": 40, "order": 40, "cap": 4000, "min": 400,
                "text": "## 相关记忆（按任务检索）\n" + hit_text,
                "name": "related_knowledge", "layer": "L2", "kind": "knowledge",
                "scope": "role_or_task",
                "source_ids": [hit.get("id") for hit in hits if hit.get("id")],
            })

        wf = conn.execute(
            "SELECT id FROM workflows WHERE task_id=? ORDER BY created_at DESC LIMIT 1",
            (task_id,)).fetchone()
        if wf is not None:
            counts = conn.execute(
                "SELECT status, COUNT(*) AS n FROM workflow_steps "
                "WHERE workflow_id=? GROUP BY status", (wf["id"],)).fetchall()
            step_clause = ""
            step_params: list = [wf["id"]]
            if slice_key:
                # 只展示 task 级步骤与本切片；其他切片的执行细节不得串入。
                expr = "cycle_key"
                step_clause = (f" AND ({expr}=? OR {expr} IS NULL "
                               f"OR {expr}='' OR kind='plan_slices')")
                step_params.append(slice_key)
            steps = conn.execute(
                "SELECT step_id, title, role_slug, status, summary, feedback "
                "FROM workflow_steps WHERE workflow_id=?" + step_clause +
                " ORDER BY updated_at DESC, step_id DESC LIMIT 30",
                step_params).fetchall()
            if steps:
                lines = []
                if counts:
                    lines.append("- 总览：" + "，".join(
                        f"{c['status']} {c['n']}" for c in counts))
                for st in reversed(steps):
                    line = (f"- [{st['status']}] {st['step_id']} {st['title']}"
                            f"（{st['role_slug']}）")
                    if st["summary"]:
                        line += f"：{str(st['summary'])[:160]}"
                    if st["feedback"]:
                        line += f"；反馈：{str(st['feedback'])[:160]}"
                    lines.append(line)
                blocks.append({
                    "priority": 50, "order": 50, "cap": 4000, "min": 500,
                    "text": "## 工作流进度与决策\n" + "\n".join(lines),
                    "name": "workflow", "layer": "L1", "kind": "workflow",
                    "scope": "task", "source_ids": [wf["id"]],
                })
        # #378: opt-in Loop summary handoff. Scoped to the previous Cycle's
        # same Logical Step via canonical loop_item_id/cycle_id; it never
        # reads sibling Slice conversations and never changes the per-Slice
        # Native Session identity.
        if bool(getattr(config, "LOOP_CARRY_SUMMARY", False)):
            try:
                from . import loop_carry
                carry = loop_carry.carry_block(
                    conn, slice_id=slice_id, run_id=run_id)
            except Exception:  # noqa: BLE001 —— 交接失败不阻断 CIC
                carry = None
            if carry:
                blocks.append(carry)
    else:
        # 无任务（reminder/直聊）：只取 role-scoped 的最近知识，不碰 task scope。
        hits = wake_context.search(
            conn, memo, role, "", task_id=None, run_id=run_id,
            scope="role", limit=5, snippet_chars=300,
            repo_scope="bound_or_shared", repos=repos,
            min_score=0.0, allow_empty=True)
        if hits:
            wake_context.add_note_hits(
                memo, conn, [hit["id"] for hit in hits])
        hit_text = knowledge_service.format_hits(
            hits, max_item_chars=400, max_total_chars=1800)
        if hit_text:
            blocks.append({
                "priority": 40, "order": 40, "cap": 1800, "min": 200,
                "text": "## 相关记忆（角色知识库）\n" + hit_text,
                "name": "role_knowledge", "layer": "L3", "kind": "knowledge",
                "scope": "role",
                "source_ids": [hit.get("id") for hit in hits if hit.get("id")],
            })

    from . import lesson_retrieval
    lesson_repo = task["repo"] if task else None
    # ``slice_id`` is the Slice row identity, not the workflow step id.
    # Only pass a real step id when the Slice maps to one; otherwise None
    # lets build_query_text fall back to the slice/cycle keys.
    step_id = None
    if slice_id:
        try:
            slice_row = conn.execute(
                "SELECT logical_step_id FROM workflow_slices WHERE slice_id=? "
                "ORDER BY updated_at DESC LIMIT 1", (slice_id,)).fetchone()
            if slice_row is not None:
                step_id = str(slice_row["logical_step_id"] or "").strip() or None
        except sqlite3.Error:
            step_id = None
    resolved = lesson_retrieval.resolve(
        conn, task_id=task_id, repo=lesson_repo, repos=repos, tags=tags,
        slice_key=slice_key, step_id=step_id, run_id=run_id, memo=memo)
    if resolved["mode"] == "relevance":
        injected = resolved["injected"]
        if injected and resolved.get("block"):
            lesson_ids = [card["lesson"]["id"] for card in injected]
            wake_context.add_lesson_hits(memo, conn, lesson_ids)
            blocks.append({
                "priority": 60, "order": 60, "cap": 1500, "min": 200,
                "text": resolved["block"],
                "name": "shared_lessons", "layer": "L4", "kind": "lesson",
                "scope": "shared", "source_ids": lesson_ids,
            })
    else:
        # legacy / shadow: preserve the old selection and rendering exactly.
        lessons = [card["lesson"] for card in resolved["injected"]]
        if lessons:
            wake_context.add_lesson_hits(
                memo, conn, [x["id"] for x in lessons])
            lesson_lines = [
                f"- {str(x.get('content') or '')[:500]}" for x in lessons]
            blocks.append({
                "priority": 60, "order": 60, "cap": 1500, "min": 200,
                "text": "## 共享经验（已批准）\n" + "\n".join(lesson_lines),
                "name": "shared_lessons", "layer": "L4", "kind": "lesson",
                "scope": "shared", "source_ids": [x["id"] for x in lessons],
            })

    # 耐久准则：小预算、始终注入；完整 MEMORY.md 不再进入上下文。
    # 同一唤醒内投影与投递共享一次读取（memoize）。
    principles = memory_service.read_principles(
        role, memo=memo, home=home).strip()
    if principles:
        blocks.append({
            "priority": 8, "order": 10, "cap": 2048, "min": 400,
            "text": "## 角色准则（长期）\n" + principles,
            "name": "role_principles", "layer": "L3", "kind": "principles",
            "scope": "role", "source_ids": [role],
        })

    if task is not None:
        try:
            unread = agent_inbox.unread_count(
                conn, role, task_id, cycle_key=slice_key,
                slice_id=slice_id)
        except Exception:  # noqa: BLE001 —— 游标异常不阻断 CIC
            unread = 0
        if unread:
            blocks.append({
                "priority": 25, "order": 65, "cap": 800, "min": 200,
                "text": (
                    "## 未读消息（拉模式）\n"
                    f"- 当前上下文有 {unread} 条未读；冷唤醒只给摘要，"
                    "完整内容按需拉取，避免重复阅读。\n"
                    f"- 查看：`anvil inbox check --task {task_id} --limit 30`\n"
                    f"- 确认：`anvil inbox commit --task {task_id} "
                    "--up-to <最大消息 id>`"),
                "name": "unread_inbox", "layer": "L1", "kind": "inbox",
                "scope": "task", "source_ids": [task_id],
            })
        if slice_id:
            clause, params = _visibility_scope(
                role, task_id, slice_key, slice_id)
        else:
            clause, params = _activity_scope(task_id, slice_key)
        rows = conn.execute(
            "SELECT id, role_slug, kind, payload_json FROM activities "
            f"WHERE {clause} AND kind IN ('comment','mention','step') "
            "ORDER BY id DESC LIMIT 25", params).fetchall()
        lines = []
        for r in rows:
            p = jloads(r["payload_json"], {})
            if r["kind"] == "comment":
                txt = str(p.get("body", ""))
            elif r["kind"] == "mention":
                txt = f"@{p.get('target','')}: {p.get('message','')}"
            else:
                txt = f"步骤 {p.get('step','')} → {p.get('status','')}"
            lines.append(f"- [{r['role_slug'] or 'system'}] {txt[:200]}")
        if lines:
            # 从最新往回取，保证预算截断时保留最近消息。
            picked: list[str] = []
            used = 0
            for line in lines:
                if used + len(line) + 1 > 4000:
                    break
                picked.append(line)
                used += len(line) + 1
            blocks.append({
                "priority": 30, "order": 70, "cap": 4000, "min": 500,
                "truncate": "tail",
                "text": "## 最近 25 条消息\n" + "\n".join(reversed(picked)),
                "name": "recent_messages", "layer": "L1", "kind": "messages",
                "scope": "task", "source_ids": [r["id"] for r in rows],
            })
        # audit 没有 slice 维度；切片上下文不注入，避免把其他切片的动作带进来。
        acts = [] if slice_key else conn.execute(
            "SELECT role_slug, action FROM audit WHERE task_id=? ORDER BY id DESC LIMIT 12",
            (task_id,)).fetchall()
        if acts:
            blocks.append({
                "priority": 80, "order": 80, "cap": 1000, "min": 100,
                "text": "## 最近动作\n" + "\n".join(
                    f"- {a['role_slug'] or 'system'}: {a['action']}"
                    for a in reversed(acts)),
                "name": "recent_actions", "layer": "L1", "kind": "actions",
                "scope": "task",
            })

    idx = knowledge_service.knowledge_index(conn, role, task_id)
    if idx["total_role"] or idx["total_task"]:
        labels = {"vulnerability_pattern": "漏洞模式",
                  "failure_scenario": "故障场景", "module_knowledge": "模块知识",
                  "decision": "决策", "note": "笔记",
                  "personal_lesson": "个人经验"}
        role_counts = " / ".join(
            f"{labels.get(k, k)} {v}" for k, v in sorted(idx["role_counts"].items()) if v)
        task_counts = " / ".join(
            f"{labels.get(k, k)} {v}" for k, v in sorted(idx["task_counts"].items()) if v)
        index_lines = ["## 知识库索引（按需检索）"]
        if role_counts:
            index_lines.append(f"- 角色知识库：{idx['total_role']} 条（{role_counts}）")
        if task_counts:
            index_lines.append(f"- 当前任务：{idx['total_task']} 条（{task_counts}）")
        recent = "、".join(
            f"{x['kind']}:{Path(str(x['path'])).name}"
            for x in idx["recent"][:8])
        if recent:
            index_lines.append(f"- 最近：{recent}")
        index_lines.append(
            '- 检索：`anvil knowledge search "<关键词>" --task $ANVIL_TASK_ID --limit 5`；'
            '详情：`anvil knowledge show <id>`')
        blocks.append({
            "priority": 70, "order": 20, "cap": 1200, "min": 300,
            "text": "\n".join(index_lines),
            "name": "knowledge_index", "layer": "L5", "kind": "index",
            "scope": "role_or_task",
        })

    # #374: CIC / Context Packet / v1.8x packet all consume these blocks;
    # tier classification and budgets are applied once here. The flag is
    # read at call time and disabled means the blocks pass through as-is.
    from . import memory_tiers
    return memory_tiers.apply_tiers(blocks)

def _parse_handoff_intervals(raw) -> list[list[int]]:
    """Parse persisted ``handoff_seen_intervals`` into sorted merged ranges."""
    data = raw
    if isinstance(raw, str):
        try:
            data = jloads(raw, [])
        except Exception:  # noqa: BLE001 —— 坏数据按无区间处理
            data = []
    if not isinstance(data, (list, tuple)):
        return []
    ranges: list[list[int]] = []
    for item in data:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            continue
        try:
            start, end = int(item[0]), int(item[1])
        except (TypeError, ValueError):
            continue
        if end < start:
            start, end = end, start
        ranges.append([start, end])
    return _merge_handoff_intervals(ranges, [])


def _merge_handoff_intervals(intervals, ids) -> list[list[int]]:
    ranges = [list(r) for r in (intervals or [])]
    for raw_id in ids or []:
        try:
            value = int(raw_id)
        except (TypeError, ValueError):
            continue
        ranges.append([value, value])
    if not ranges:
        return []
    ranges.sort()
    merged: list[list[int]] = [ranges[0]]
    for start, end in ranges[1:]:
        last = merged[-1]
        if start <= last[1] + 1:
            last[1] = max(last[1], end)
        else:
            merged.append([start, end])
    return merged


def _dump_handoff_intervals(intervals) -> str:
    return jdumps([[int(a), int(b)] for a, b in (intervals or [])])



__all__ = ["build_context_blocks", "_dump_handoff_intervals",
           "_merge_handoff_intervals", "_parse_handoff_intervals"]
