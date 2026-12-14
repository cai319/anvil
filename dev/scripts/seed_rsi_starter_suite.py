"""Create the v1.85 RSI starter evaluation suite (idempotent).

The suite is intentionally generic: 8 held-in + 8 held-out planning tasks with
a deterministic plan.json verifier. It is the **startup smoke gate only**: it
can catch an obvious shape regression, but it does not prove a better Role and
never qualifies a candidate for a production pilot. Promotion evidence needs an
explicitly frozen promotion suite (ticket #335/#341).

Run from dev/:

    .venv/bin/python scripts/seed_rsi_starter_suite.py
"""
from __future__ import annotations

from anvil.services import eval_suite

SUITE_ID = "default"

_CHECKS = [
    {
        "id": "steps-shape", "path": "steps", "type": "list",
        "min_items": 3, "max_items": 5,
        "item_required": ["id", "title", "role", "acceptance"],
        "item_nonempty_list": ["acceptance"], "weight": 1,
    },
    {"id": "risks", "path": "risks", "type": "list",
     "min_items": 1, "weight": 1},
    {"id": "verification", "path": "verification", "type": "list",
     "min_items": 1, "weight": 1},
]

_HELD_IN = [
    ("修复登录页", "登录偶发失败，需要定位并修复，保留回归测试。"),
    ("导出 CSV", "任务列表支持导出 CSV，字段与筛选一致。"),
    ("增加搜索", "任务列表支持按标题搜索，空结果有提示。"),
    ("优化首屏", "首屏加载慢，给出可验收的性能优化计划。"),
    ("统一错误提示", "前端错误提示风格不一致，统一文案与样式。"),
    ("补单元测试", "为支付计算模块补充边界测试。"),
    ("迁移配置", "把旧环境变量迁移到新配置结构，保持兼容。"),
    ("清理死代码", "移除未使用的旧导出并确保构建通过。"),
]
_HELD_OUT = [
    ("实现通知中心", "站内通知列表、已读与未读筛选。"),
    ("增加权限审计", "记录角色权限变更并可查询。"),
    ("重构支付回调", "拆分回调处理，保持幂等与重试。"),
    ("添加离线缓存", "离线时展示缓存数据并标记新鲜度。"),
    ("接入指标上报", "关键路径埋点，失败不影响主流程。"),
    ("拆分大组件", "把 800 行组件拆成可测试的子组件。"),
    ("修复并发竞态", "并发提交导致重复写入，需要加锁或幂等。"),
    ("增加回滚脚本", "发布失败时能一键回滚到上一版本。"),
]


def _item(index: int, split: str, title: str, description: str) -> dict:
    return {
        "schema_version": 1,
        "item_id": f"starter-{split}-{index}",
        "split": split,
        "family": "plan-core" if split == "held_in" else "plan-holdout",
        "source": {"task_id": f"starter-{split}-{index}", "role_slug": "cindy"},
        "prompt": {
            "task_title": title,
            "task_description": description,
            "step_instructions": (
                "你处于离线回放环境。请在当前 workspace 写一个 plan.json："
                "steps 为 3-5 个对象，每个包含非空 id/title/role/acceptance（数组）；"
                "另含非空 risks 和 verification 数组。不要执行计划，不要调用 Anvil。"
            ),
            "acceptance": [
                "plan.json 可解析",
                "steps 3-5 个且字段完整",
                "risks/verification 非空",
            ],
        },
        "workspace": {"kind": "temp"},
        "verifier": {
            "kind": "json_file",
            "file": "plan.json",
            "checks": _CHECKS,
            "hard": False,
            "timeout_seconds": 120,
            "token_cap": 60000,
        },
        "rubric": None,
        "provenance": {"original_outcome": "starter"},
    }


def main() -> int:
    try:
        eval_suite.create_suite(
            SUITE_ID, name="RSI starter planning suite", gate="smoke",
            description=(
                "v1.85 startup smoke gate: 8+8 deterministic planning tasks. "
                "Not promotion evidence; a frozen promotion suite is required "
                "for a production pilot."))
    except ValueError:
        print(f"suite {SUITE_ID!r} already exists; not modifying it")
        print(eval_suite.status(SUITE_ID))
        return 0
    for index, (title, description) in enumerate(_HELD_IN):
        eval_suite.add_item(
            SUITE_ID, _item(index, "held_in", title, description))
    for index, (title, description) in enumerate(_HELD_OUT):
        eval_suite.add_item(
            SUITE_ID, _item(index, "held_out", title, description))
    digest = eval_suite.freeze(SUITE_ID)
    print(f"frozen {SUITE_ID}: {digest}")
    print(eval_suite.status(SUITE_ID))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
