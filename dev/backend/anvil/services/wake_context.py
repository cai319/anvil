"""一次冷唤醒内的上下文去重记忆（WakeMemo）。

冷唤醒会先后走两条路径：

- 投影（``memory.context_for_task`` → 工作区 CLAUDE.md）；
- 投递（``context_blocks.build_context_blocks`` → 上下文包）。

两条路径都要读取同一份耐久准则、能力清单、频道/任务/主题知识与共享经验。
本模块提供按**调用参数** memoize 的 ``WakeMemo``：一次唤醒内相同参数的只读
计算只执行一次；知识/经验命中先累积，最后合并成单条
``UPDATE ... WHERE id IN (...)`` 并延后提交。

memoize 键包含全部影响结果的参数，因此复用不会改变任何被装配的文本。
"""
from __future__ import annotations

import sqlite3
from typing import Any, Callable


class WakeMemo:
    """单次唤醒的只读计算缓存 + 延迟命中写入。"""

    def __init__(self) -> None:
        self._cache: dict[Any, Any] = {}
        self._note_ids: set[str] = set()
        self._lesson_ids: set[str] = set()

    def cached(self, key: Any, loader: Callable[[], Any]) -> Any:
        if key not in self._cache:
            self._cache[key] = loader()
        return self._cache[key]

    def add_note_hits(self, note_ids) -> None:
        for note_id in note_ids or ():
            if note_id:
                self._note_ids.add(str(note_id))

    def add_lesson_hits(self, lesson_ids) -> None:
        for lesson_id in lesson_ids or ():
            if lesson_id:
                self._lesson_ids.add(str(lesson_id))

    def flush(self, conn: sqlite3.Connection, *, commit: bool = True) -> None:
        """把累积的知识/经验命中合并成单条 IN 更新；commit=False 时延后提交。"""
        if not self._note_ids and not self._lesson_ids:
            return
        from . import knowledge as knowledge_service
        from . import memory as memory_service

        if self._note_ids:
            knowledge_service.record_hits(
                conn, sorted(self._note_ids), commit=False)
        if self._lesson_ids:
            memory_service.record_lesson_hits(
                conn, sorted(self._lesson_ids), commit=False)
        if commit:
            conn.commit()
        self._note_ids.clear()
        self._lesson_ids.clear()


# ---- 键构造：投影与投递必须生成一致键才能复用 ---------------------------------

def principles_key(role: str) -> tuple:
    return ("principles", str(role))


def capabilities_key(role: str) -> tuple:
    return ("capabilities", str(role))


def channel_key(task: dict | None, budget_chars: int) -> tuple:
    """频道知识只依赖 (id, workspace_id, repo, 有效 knowledge_mode) + 预算。

    投影持有完整 task、上下文包持有部分列；把 knowledge_mode 归一为默认值，
    两者在语义等价时才复用（非默认模式键不同，绝不复用以免改变内容）。
    """
    task = task or {}
    mode = str(task.get("knowledge_mode") or "auto")
    return ("channel_knowledge", task.get("id"), int(budget_chars),
            task.get("workspace_id"), task.get("repo"), mode)


def task_knowledge_key(task_id: str | None, budget_chars: int) -> tuple:
    return ("task_knowledge", task_id, int(budget_chars))


def topic_knowledge_key(task_id: str | None, repo_ids, budget_chars: int) -> tuple:
    return ("topic_knowledge", task_id, tuple(repo_ids or ()), int(budget_chars))


def lessons_key(mode: str, task_id: str | None, query: str,
                repo: str | None, repos, limit: int,
                run_id: str | None = None) -> tuple:
    """一次唤醒内共享经验检索结果的键。

    模式、任务和查询文本都参与键：切换 legacy/shadow/relevance 或任务上下文
    变化时绝不复用旧候选集。``run_id`` 也参与键：不同 run 的快照索引不同，
    跨 run 复用会把别的快照的知识带进来（#345）。
    """
    return ("lessons", str(mode), task_id or "", str(query or ""),
            repo or "", tuple(repos or ()), int(limit), run_id or "")


def search_key(role: str, query: str, kwargs: dict) -> tuple:
    # kwargs 全量参与键：参数不同（limit/snippet/repo 等）绝不误复用。
    normalized = tuple(sorted((str(k), repr(v)) for k, v in kwargs.items()))
    return ("search", str(role), str(query or ""), normalized)


# ---- 有/无 memo 两用的包装 ---------------------------------------------------

def cached(memo: WakeMemo | None, key: Any, loader: Callable[[], Any]) -> Any:
    return memo.cached(key, loader) if memo is not None else loader()


def search(conn: sqlite3.Connection, memo: WakeMemo | None, role: str,
           query: str, **kwargs) -> list[dict]:
    from . import knowledge as knowledge_service

    def run() -> list[dict]:
        return knowledge_service.search_knowledge(conn, role, query, **kwargs)

    if memo is None:
        return run()
    return memo.cached(search_key(role, query, kwargs), run)


def add_note_hits(memo: WakeMemo | None, conn: sqlite3.Connection, note_ids) -> None:
    if memo is not None:
        memo.add_note_hits(note_ids)
        return
    from . import knowledge as knowledge_service
    knowledge_service.record_hits(conn, note_ids)


def add_lesson_hits(memo: WakeMemo | None, conn: sqlite3.Connection,
                    lesson_ids) -> None:
    if memo is not None:
        memo.add_lesson_hits(lesson_ids)
        return
    from . import memory as memory_service
    memory_service.record_lesson_hits(conn, lesson_ids)


__all__ = [
    "WakeMemo",
    "add_lesson_hits",
    "add_note_hits",
    "cached",
    "capabilities_key",
    "channel_key",
    "lessons_key",
    "principles_key",
    "search",
    "search_key",
    "task_knowledge_key",
    "topic_knowledge_key",
]
