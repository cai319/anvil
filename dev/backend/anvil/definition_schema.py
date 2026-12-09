"""Definition schema 版本判定与严格形状校验（T23 / issue #80）。

新定义用 ``schema_version=2`` 声明；写入走严格校验并带字段路径，绝不静默收敛
非法形状。旧定义（缺失或 =1）继续由 ``workflow_payload`` 做宽容规范化。

这些 helper 只依赖 ``ConflictError``，可同时被服务层与响应层引用。
"""
from __future__ import annotations

DELIVERABLE_CATEGORIES = ("source", "design", "tests", "run_instructions",
                          "report", "poc", "evidence", "other")

from .util import ConflictError

DEFINITION_SCHEMA_V2 = 2
_DECISION_AUTHORITIES = ("", "ai", "human", "joint")


def definition_schema_version(definition) -> int:
    """读取定义声明的 schema 版本：缺失按 1，仅 1/2 合法。"""
    if not isinstance(definition, dict):
        return 1
    raw = definition.get("schema_version")
    if raw is None:
        return 1
    if isinstance(raw, bool):
        raise ConflictError(
            f"definition.schema_version {raw!r} is not supported; expected 2")
    try:
        version = int(raw)
    except (TypeError, ValueError):
        raise ConflictError(
            f"definition.schema_version {raw!r} is not supported; expected 2")
    if version == 1:
        return 1
    if version == DEFINITION_SCHEMA_V2:
        return DEFINITION_SCHEMA_V2
    raise ConflictError(
        f"definition.schema_version {raw!r} is not supported; expected 2")


def response_schema_version(workflow) -> int:
    """响应层的版本判定，宽松兜底：只把显式 2 视作 v2，其余按 legacy。"""
    if not isinstance(workflow, dict):
        return 1
    raw = workflow.get("definition_schema_version")
    if raw is None:
        raw = (workflow.get("definition") or {}).get("schema_version") \
            if isinstance(workflow.get("definition"), dict) else None
    if raw is None or isinstance(raw, bool):
        return 1
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 1


def as_text_list(value, *, where: str) -> list[str]:
    """严格 list[str]：裸字符串等非列表形状直接报字段路径。"""
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        out: list[str] = []
        for index, item in enumerate(value):
            if not isinstance(item, str):
                raise ConflictError(
                    f"{where}[{index}] must be a string, got "
                    f"{type(item).__name__}")
            if item.strip():
                out.append(item)
        return out
    raise ConflictError(
        f"{where} must be a list of strings, got {type(value).__name__}")


def as_dict_list(value, *, where: str) -> list[dict]:
    """严格 list[dict]。"""
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        out: list[dict] = []
        for index, item in enumerate(value):
            if not isinstance(item, dict):
                raise ConflictError(
                    f"{where}[{index}] must be an object, got "
                    f"{type(item).__name__}")
            out.append(item)
        return out
    raise ConflictError(
        f"{where} must be a list of objects, got {type(value).__name__}")


def as_optional_str(value, *, where: str) -> str | None:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    raise ConflictError(
        f"{where} must be a string, got {type(value).__name__}")


def validate_entry(value, *, where: str) -> None:
    """入口准则形状的唯一校验实现：字符串、字符串列表，或带 text/criterion 的对象列表。

    v2 严格写入（``validate_definition_shapes``）与展开前的输入校验
    （``workflow_definition._validate_entry_shapes``）共用这一份。
    """
    if value is None:
        return
    if isinstance(value, str):
        return
    if isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            if isinstance(item, str):
                continue
            if isinstance(item, dict) and (
                    isinstance(item.get("text"), str)
                    or isinstance(item.get("criterion"), str)):
                continue
            raise ConflictError(
                f"{where}[{index}] must be a string or an object with "
                "text/criterion")
        return
    raise ConflictError(
        f"{where} must be a string or a list of strings, got "
        f"{type(value).__name__}")


def entry_texts(value, *, where: str) -> list[str]:
    """入口准则归一化为 ``list[str]`` 的唯一实现（展开/渲染使用）。

    接受字符串或字符串/对象列表；对象取 ``text`` 或 ``criterion``。其它形状报错，
    不会静默丢弃。
    """
    if value is None:
        return []
    if isinstance(value, str):
        text = value.strip()
        return [text] if text else []
    if isinstance(value, (list, tuple)):
        out: list[str] = []
        for item in value:
            if isinstance(item, dict):
                text = str(item.get("text") or item.get("criterion") or "").strip()
            else:
                text = str(item or "").strip()
            if text:
                out.append(text)
        return out
    raise ConflictError(f"{where}: entry must be a string or a list of strings")


def _validate_acceptance(value, *, where: str) -> None:
    """v2 定义的 acceptance 必须是 list[str]；响应层不再把 dict 压成字符串。"""
    if isinstance(value, str):
        raise ConflictError(
            f"{where} must be a list of acceptance strings; wrap a single "
            "criterion in a list ([\"...\"])")
    if not isinstance(value, (list, tuple)):
        raise ConflictError(
            f"{where} must be a list of acceptance strings, got "
            f"{type(value).__name__}")
    for index, item in enumerate(value):
        if not isinstance(item, str):
            raise ConflictError(
                f"{where}[{index}] must be a string, got "
                f"{type(item).__name__}")


def _validate_declarations(value, *, where: str) -> None:
    items = as_dict_list(value, where=where)
    for index, item in enumerate(items):
        category = str(item.get("category") or "").strip()
        if category not in DELIVERABLE_CATEGORIES:
            raise ConflictError(
                f"{where}[{index}].category must be one of "
                f"{'|'.join(DELIVERABLE_CATEGORIES)}, got {category!r}")
        if not str(item.get("ref") or "").strip():
            raise ConflictError(f"{where}[{index}].ref is required")


def _validate_step_shapes(step, *, where: str) -> None:
    if not isinstance(step, dict):
        raise ConflictError(f"{where} must be an object, got {type(step).__name__}")
    if isinstance(step.get("loop"), dict) and step.get("deliverables"):
        raise ConflictError(
            f"{where}: loop-mode steps cannot declare deliverables; "
            "declare them on loop body steps")
    for key in ("depends_on", "on_reject", "scope_paths", "escalate"):
        if key in step and step[key] is not None:
            as_text_list(step[key], where=f"{where}.{key}")
    if "acceptance" in step and step["acceptance"] is not None:
        _validate_acceptance(step["acceptance"], where=f"{where}.acceptance")
    if "deliverables" in step and step["deliverables"] is not None:
        _validate_declarations(step["deliverables"],
                               where=f"{where}.deliverables")
    if "entry" in step and step["entry"] is not None:
        validate_entry(step["entry"], where=f"{where}.entry")
    for key in ("role", "role_slug", "title", "contract"):
        if key in step and step[key] is not None:
            as_optional_str(step[key], where=f"{where}.{key}")
    authority = step.get("decision_authority")
    if authority is not None and authority not in _DECISION_AUTHORITIES:
        raise ConflictError(
            f"{where}.decision_authority must be one of ai|human|joint, got "
            f"{authority!r}")
    loop = step.get("loop")
    if loop is not None:
        if not isinstance(loop, dict):
            raise ConflictError(f"{where}.loop must be an object")
        body = loop.get("body")
        if body is not None:
            as_dict_list(body, where=f"{where}.loop.body")
            for index, spec in enumerate(body):
                _validate_step_shapes(spec, where=f"{where}.loop.body[{index}]")


def _validate_slice_shapes(raw_slice, *, where: str) -> None:
    if not isinstance(raw_slice, dict):
        raise ConflictError(
            f"{where} must be an object, got {type(raw_slice).__name__}")
    if raw_slice.get("deliverables"):
        raise ConflictError(
            f"{where}.deliverables is not supported; declare deliverables on "
            f"{where}.execute_steps[i]")
    for key in ("scope", "verify", "fix", "verify2", "decide"):
        spec = raw_slice.get(key)
        if isinstance(spec, dict) and spec.get("deliverables"):
            raise ConflictError(
                f"{where}.{key}.deliverables is not supported; declare "
                f"deliverables on {where}.execute_steps[i]")
    specs = raw_slice.get("execute_steps") or raw_slice.get("tasks") or []
    if isinstance(specs, dict):
        specs = [specs]
    if isinstance(specs, list):
        for index, spec in enumerate(specs):
            if isinstance(spec, dict) and spec.get("deliverables") is not None:
                _validate_declarations(
                    spec["deliverables"],
                    where=f"{where}.execute_steps[{index}].deliverables")


def validate_definition_shapes(definition) -> None:
    """v2 定义写入前的严格形状校验；错误带可操作的字段路径。"""
    if not isinstance(definition, dict):
        raise ConflictError(
            f"definition must be an object, got {type(definition).__name__}")
    if definition.get("feedback_rules") is not None:
        as_text_list(definition["feedback_rules"],
                     where="definition.feedback_rules")
    if definition.get("verification") is not None:
        cells = as_dict_list(definition["verification"],
                             where="definition.verification")
        for index, cell in enumerate(cells):
            for key in ("cell", "method", "verifier_role"):
                if cell.get(key) is not None:
                    as_optional_str(
                        cell[key],
                        where=f"definition.verification[{index}].{key}")
    for key in ("steps", "children"):
        value = definition.get(key)
        if value is None:
            continue
        as_dict_list(value, where=f"definition.{key}")
        for index, step in enumerate(value):
            _validate_step_shapes(step, where=f"definition.{key}[{index}]")
    slices = definition.get("slices")
    if slices is not None:
        as_dict_list(slices, where="definition.slices")
        for index, raw_slice in enumerate(slices):
            _validate_slice_shapes(
                raw_slice, where=f"definition.slices[{index}]")
    loop = definition.get("loop")
    if loop is not None:
        if not isinstance(loop, dict):
            raise ConflictError("definition.loop must be an object")
        for phase in ("scope", "execute", "verify", "fix", "verify2", "decide"):
            spec = loop.get(phase)
            if isinstance(spec, dict) and "entry" in spec:
                validate_entry(spec["entry"], where=f"definition.loop.{phase}.entry")
