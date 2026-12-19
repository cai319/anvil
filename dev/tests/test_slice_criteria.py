"""T16（issue #73）：slice 首轮结构化准则记录。

slice 在所属 cycle 的迭代要求基础上，首轮用自己的阶段细化 entry/acceptance，
并用 ``anvil-slice-criteria`` 结构化 comment 记录。读模型解析该块并暴露派生的
入口准则/验收标准；缺失或格式错误只给非阻断提醒，绝不影响 ``step submit``。
"""
from __future__ import annotations

import copy

import pytest

from anvil.db import connect
from anvil.services import roles as roles_service
from anvil.services import slice_criteria
from anvil.services import slices as slices_service
from anvil.services import tasks as tasks_service
from anvil.services import workflow as wf_service
from anvil.util import now_iso

ROLES = {
    "implement": "developer",
    "verify": "tester",
    "fix": "developer",
    "decide": "pm",
}


@pytest.fixture
def conn(tmp_path):
    c = connect(str(tmp_path / "slice-criteria.db"))
    now = now_iso()
    c.execute(
        "INSERT INTO tasks (id,title,status,created_at,updated_at) "
        "VALUES ('T1','切片准则','todo',?,?)", (now, now))
    c.commit()
    for slug in ("developer", "tester", "pm"):
        roles_service.create(c, slug=slug, display_name=slug, definition={})
    yield c
    c.close()


def _definition() -> dict:
    return {
        "schema_version": 2,
        "steps": [{
            "id": "deliver",
            "title": "交付循环",
            "loop": {
                "kind": "delivery",
                "roles": copy.deepcopy(ROLES),
                "entry": ["整轮迭代开始前数据可用"],
                "acceptance": ["全部迭代完成后可演示"],
                "body": [
                    {"id": "implement", "role": "developer"},
                    {"id": "verify", "role": "tester",
                     "depends_on": ["implement"]},
                    {"id": "fix", "role": "developer", "depends_on": ["verify"]},
                    {"id": "decide", "role": "pm", "kind": "decision",
                     "depends_on": ["fix"], "on_reject": ["implement"]},
                ],
                "cycles": [
                    {
                        "key": "c1",
                        "title": "单标签筛选",
                        "delivers": ["用户可按单个标签筛选任务"],
                        "acceptance": ["选中后列表即时收窄"],
                        "entry": ["频道页可正常加载"],
                    },
                    {
                        "key": "c2",
                        "title": "多标签筛选",
                        "delivers": ["用户可同时选择多个标签"],
                        "acceptance": ["结果匹配任一已选标签"],
                        "entry": ["单标签筛选已发布"],
                        "blocked_by": ["c1"],
                    },
                ],
            },
        }],
    }


def _block(entry: list[str], acceptance: list[str]) -> str:
    import json
    body = json.dumps({"entry": entry, "acceptance": acceptance}, ensure_ascii=False)
    return f"开始实现。\n\n```anvil-slice-criteria\n{body}\n```\n"


def _comment(conn, step_id: str, cycle_key: str, role: str, body: str) -> None:
    tasks_service.comment(
        conn, "T1", role, body, slice_key=cycle_key, step_id=step_id)


def _by_step(payload: dict) -> dict:
    return {s["step_id"]: s for s in payload["slices"]}


# ---- parser -----------------------------------------------------------------

def test_parse_criteria_block_extracts_entry_and_acceptance():
    parsed = slice_criteria.parse(_block(
        ["频道页可正常加载", "数据可读"],
        ["选中标签后列表即时收窄", "刷新后筛选保持"],
    ))
    assert parsed["present"] is True
    assert parsed["invalid"] is False
    assert parsed["entry"] == ["频道页可正常加载", "数据可读"]
    assert parsed["acceptance"] == ["选中标签后列表即时收窄", "刷新后筛选保持"]


def test_parse_without_block_is_missing_not_invalid():
    parsed = slice_criteria.parse("开始步骤：先看代码。")
    assert parsed["present"] is False
    assert parsed["invalid"] is False
    assert parsed["warning"]


@pytest.mark.parametrize("block", [
    "```anvil-slice-criteria\n{not json}\n```",
    '```anvil-slice-criteria\n{"entry":"单条","acceptance":[]}\n```',
    '```anvil-slice-criteria\n{"entry":[1],"acceptance":["ok"]}\n```',
    '```anvil-slice-criteria\n{"entry":[],"acceptance":[]}\n```',
])
def test_malformed_criteria_block_is_reported_as_invalid(block):
    parsed = slice_criteria.parse(block)
    assert parsed["present"] is False
    assert parsed["invalid"] is True
    assert parsed["warning"]


# ---- read model -------------------------------------------------------------

def test_read_model_exposes_refined_criteria_per_slice(conn):
    wf = wf_service.create_workflow(conn, "T1", _definition())
    _comment(
        conn, "deliver.c1.implement", "c1", "developer",
        _block(["频道页可正常加载"], ["选中标签后列表即时收窄", "刷新后筛选保持"]))

    payload = slices_service.read_model(conn, wf["id"])
    by_step = _by_step(payload)

    impl = by_step["deliver.c1.implement"]["criteria"]
    assert impl["present"] is True
    assert impl["entry"] == ["频道页可正常加载"]
    assert impl["acceptance"] == ["选中标签后列表即时收窄", "刷新后筛选保持"]
    assert impl["warning"] is None

    # 同一 cycle 的其它 slice 没有自己的记录：只给提醒，不继承 implement 的准则。
    verify = by_step["deliver.c1.verify"]["criteria"]
    assert verify["present"] is False
    assert verify["warning"]

    # cycle 级要求仍同时可见（T15 的 cycle 规格）。
    cycles = {c["cycle_key"]: c for c in payload["cycles"]}
    assert cycles["c1"]["entry"] == ["频道页可正常加载"]
    assert cycles["c1"]["acceptance"] == ["选中后列表即时收窄"]


def test_flat_step_criteria_are_parsed_too(conn):
    """平铺步骤也是 slice：同样解析并暴露自己的细化准则。"""
    wf = wf_service.create_workflow(conn, "T1", {
        "schema_version": 2,
        "steps": [{"id": "S1", "title": "静态步骤", "role": "developer",
                   "acceptance": ["跑通"]}],
    })
    tasks_service.comment(
        conn, "T1", "developer", _block(["静态入口"], ["静态验收"]),
        slice_key=None, step_id="S1")

    crit = _by_step(slices_service.read_model(conn, wf["id"]))["S1"]["criteria"]
    assert crit["present"] is True
    assert crit["entry"] == ["静态入口"]
    assert crit["acceptance"] == ["静态验收"]


def test_criteria_does_not_leak_between_cycles(conn):
    wf = wf_service.create_workflow(conn, "T1", _definition())
    _comment(conn, "deliver.c1.implement", "c1", "developer",
             _block(["c1 入口"], ["c1 验收"]))

    by_step = _by_step(slices_service.read_model(conn, wf["id"]))
    assert by_step["deliver.c1.implement"]["criteria"]["present"] is True
    assert by_step["deliver.c2.implement"]["criteria"]["present"] is False


def test_invalid_criteria_still_exposed_as_warning(conn):
    wf = wf_service.create_workflow(conn, "T1", _definition())
    _comment(conn, "deliver.c1.implement", "c1", "developer",
             "```anvil-slice-criteria\n{bad json}\n```")

    criteria = _by_step(slices_service.read_model(conn, wf["id"]))[
        "deliver.c1.implement"]["criteria"]
    assert criteria["present"] is False
    assert criteria["invalid"] is True
    assert criteria["warning"]


# ---- non-blocking submit ----------------------------------------------------

def _run_step(conn, wf: dict, step_id: str) -> None:
    conn.execute(
        "UPDATE workflow_steps SET status='running' "
        "WHERE workflow_id=? AND step_id=?", (wf["id"], step_id))
    conn.commit()


@pytest.mark.parametrize(
    "comment",
    [None, "```anvil-slice-criteria\n{broken}\n```"],
    ids=["missing", "invalid"],
)
def test_missing_or_invalid_criteria_does_not_block_step_submit(
        conn, comment, tmp_path):
    from anvil import config
    root = config.TASK_WORKSPACES_DIR / "T1"
    ref = ".anvil/evidence.md"
    target = root / ref
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("evidence", encoding="utf-8")
    wf = wf_service.create_workflow(conn, "T1", _definition())
    if comment is not None:
        _comment(conn, "deliver.c1.implement", "c1", "developer", comment)
    _run_step(conn, wf, "deliver.c1.implement")

    submitted = wf_service.submit_step(
        conn, wf["id"], "deliver.c1.implement", "developer", "实现完成",
        evidence=[{"kind": "file", "ref": ref}])

    step = next(s for s in submitted["steps"]
                if s["step_id"] == "deliver.c1.implement")
    assert step["status"] in ("approved", "submitted")


def test_strip_block_keeps_message_without_marker():
    from anvil.services import slice_criteria
    text = "审查完成。\n```anvil-slice-criteria\n{\"entry\":[\"a\"]}\n```\n结论见文件。"
    out = slice_criteria.strip_block(text)
    assert "anvil-slice-criteria" not in out
    assert out.startswith("审查完成。")
    assert out.endswith("结论见文件。")


def test_strip_block_removes_all_internal_markers():
    from anvil.services import slice_criteria
    text = ("[anvil:clarify]\n正文\n```anvil-questions\n{}\n```\n"
            "<!-- ANVIL:UNREAD_START -->注入<!-- ANVIL:UNREAD_END -->\n结束")
    out = slice_criteria.strip_block(text)
    assert "anvil-" not in out
    assert "ANVIL:" not in out
    assert "注入" not in out
    assert out.startswith("正文")
    assert out.endswith("结束")


def test_hidden_criteria_payload_is_parsed_without_visible_block(conn):
    tasks_service.comment(
        conn, "T1", "developer", "准则已记录",
        slice_key="c1", step_id="deliver.c1.implement",
        criteria={"entry": ["隐藏入口"], "acceptance": ["隐藏验收"]})
    criteria = slice_criteria.for_slices(
        conn, "T1", {"deliver.c1.implement": "developer"})
    item = criteria["deliver.c1.implement"]
    assert item["present"] is True
    assert item["entry"] == ["隐藏入口"]
    assert item["acceptance"] == ["隐藏验收"]
    timeline = tasks_service.timeline(conn, "T1")
    body = next(e for e in timeline if e["kind"] == "comment")["payload"]["body"]
    assert "anvil-slice-criteria" not in body
