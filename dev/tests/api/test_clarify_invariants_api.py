"""#463: API-level clarification invariant acceptance tests.

These tests assert the external HTTP contract (state projection, gate reasons,
persisted human acceptance, human-only actions, write-side validation and
honest legacy coverage). They never depend on model output or prompt text.
"""
from __future__ import annotations

import pytest

pytest.importorskip("anvil.main")
from tests.conftest import (  # noqa: E402
    API, auth_headers, human_headers, role_payload, runtime_payload, task_payload,
)


@pytest.fixture
async def seeded(client):
    await client.post(f"{API}/runtimes", json=runtime_payload(), headers=auth_headers())
    for slug in ("pm", "developer", "tester"):
        await client.post(
            f"{API}/roles", json=role_payload(slug), headers=auth_headers())


def _brief(**overrides) -> dict:
    brief = {
        "goal": "实现登录",
        "true_intent": "让用户能安全登录",
        "non_goals": ["不做注册"],
        "constraints": ["沿用现有会话表"],
        "acceptance": ["登录成功返回 token"],
        "assumptions": ["已有用户表"],
        "weight": "standard",
        "weight_rationale": "中等风险",
        "plan_shape": "auto",
        "plan_shape_rationale": "按 scope 判断",
        "risks": ["会话固定"],
    }
    brief.update(overrides)
    return brief


async def _create_and_dispatch(client, tid: str) -> str:
    created = await client.post(
        f"{API}/tasks", headers=auth_headers(),
        json=task_payload(id=tid, assignees=["pm", "developer"]))
    assert created.status_code == 201, created.text
    dispatch = await client.post(
        f"{API}/tasks/{tid}/dispatch", headers=human_headers())
    assert dispatch.status_code == 201, dispatch.text
    return tid


async def _post_cindy_questions(client, tid: str, message: str):
    response = await client.post(
        f"{API}/tasks/{tid}/mention", headers=auth_headers("cindy"),
        json={"target": "human", "message": f"请回答\n{message}"})
    assert response.status_code == 200, response.text
    return response


_OPEN_QUESTION_BLOCK = (
    "```anvil-questions\n"
    '{"questions":[{"id":"q-open","text":"是否支持 SSO？",'
    '"dimension":"constraints","blocking":false,'
    '"options":[{"key":"A","text":"支持"},{"key":"B","text":"不支持"}],'
    '"recommend":"B","why":"沿用现有登录"}]}\n```')


async def _clarification(client, tid: str) -> dict:
    response = await client.get(
        f"{API}/tasks/{tid}/clarification", headers=human_headers())
    assert response.status_code == 200, response.text
    return response.json()


async def test_accept_all_refresh_non_human_and_confirm_persist(client, seeded):
    tid = await _create_and_dispatch(client, "T-INV-ACCEPT")
    draft = await client.put(
        f"{API}/tasks/{tid}/clarification/draft", headers=human_headers(),
        json={"brief": _brief()})
    assert draft.status_code == 200, draft.text
    await _post_cindy_questions(client, tid, _OPEN_QUESTION_BLOCK)
    state = await _clarification(client, tid)
    assert [q["id"] for q in state["questions"]["open"]] == ["q-open"]
    assert state["questions"]["accepted"] == []
    # Open-only confirm stays reachable: the client sends accept intent and the
    # backend accepts + confirms atomically; the reason remains visible.
    assert state["gate"]["can_confirm"] is True
    assert [r["code"] for r in state["gate"]["reasons"]] == [
        "unaccepted_questions"]

    # Non-human actors cannot accept, confirm or skip.
    for path, body in (
            ("clarification/questions/accept", {"question_ids": ["q-open"]}),
            ("clarification/confirm", {"accept_open": True}),
            ("clarification/skip", {"reason": "非法跳过"})):
        denied = await client.post(
            f"{API}/tasks/{tid}/{path}", headers=auth_headers("developer"),
            json=body)
        assert denied.status_code in (401, 403), (path, denied.text)
    unchanged = await _clarification(client, tid)
    assert unchanged["status"] == "in_progress"
    assert unchanged["questions"] == state["questions"]
    assert unchanged["gate"] == state["gate"]

    # Human accepts every open question explicitly; confirm becomes available
    # without any unaccepted_questions reason.
    accepted = await client.post(
        f"{API}/tasks/{tid}/clarification/questions/accept",
        headers=human_headers(), json={"question_ids": ["q-open"]})
    assert accepted.status_code == 200, accepted.text
    accepted_body = accepted.json()
    assert accepted_body["gate"]["can_confirm"] is True
    assert accepted_body["gate"]["reasons"] == []
    assert accepted_body["questions"]["open"] == []
    record = accepted_body["questions"]["accepted"][0]
    assert record["id"] == "q-open"
    assert record["decided_by"] == "human"
    assert record["decided_at"]

    # Refresh/GET sees the same persisted decision and no re-armed gate.
    refreshed = await _clarification(client, tid)
    assert refreshed["gate"]["can_confirm"] is True
    assert refreshed["gate"]["reasons"] == []
    assert refreshed["questions"]["accepted"][0]["id"] == "q-open"
    assert refreshed["questions"]["accepted"][0]["decided_by"] == "human"
    assert refreshed["questions"]["accepted"][0]["decided_at"] == record["decided_at"]

    confirmed = await client.post(
        f"{API}/tasks/{tid}/clarification/confirm", headers=human_headers(),
        json={})
    assert confirmed.status_code == 200, confirmed.text
    result = confirmed.json()["clarification"]
    assert result["status"] == "confirmed"
    assert result["questions"]["accepted"][0]["id"] == "q-open"
    assert result["questions"]["accepted"][0]["decided_by"] == "human"
    assert result["questions"]["accepted"][0]["decided_at"] == record["decided_at"]
    again = await _clarification(client, tid)
    assert again["status"] == "confirmed"
    assert [q["id"] for q in again["questions"]["accepted"]] == ["q-open"]


async def test_missing_dimension_rejected_and_legacy_coverage_unmeasurable(
        client, seeded):
    tid = await _create_and_dispatch(client, "T-INV-DIM")
    malformed = (
        "```anvil-questions\n"
        '{"questions":[{"id":"q-bad","text":"缺维度？",'
        '"options":[{"key":"A","text":"甲"},{"key":"B","text":"乙"}],'
        '"recommend":"A"}]}\n```')
    await _post_cindy_questions(client, tid, malformed)
    rejected = await _clarification(client, tid)
    assert rejected["round"] == 0
    assert rejected["ledger"]["rounds"] == 0
    assert rejected["questions"]["blocking"] == []
    assert rejected["questions"]["open"] == []
    timeline = await client.get(
        f"{API}/tasks/{tid}/timeline", headers=human_headers())
    assert timeline.status_code == 200, timeline.text
    assert "问题块" in timeline.text and "未计入澄清轮次" in timeline.text

    legacy_tid = await _create_and_dispatch(client, "T-INV-LEGACY")
    draft = await client.put(
        f"{API}/tasks/{legacy_tid}/clarification/draft",
        headers=human_headers(),
        json={"brief": _brief(
            weight="strict",
            open_questions=["[已接受] 旧浏览器不覆盖"])})
    assert draft.status_code == 200, draft.text
    legacy = await _clarification(client, legacy_tid)
    assert legacy["questions"]["accepted"] == []
    assert [q["text"] for q in legacy["questions"]["open"]] == [
        "旧浏览器不覆盖"]
    assert all(q["decided_by"] is None for q in legacy["questions"]["open"])
    assert legacy["coverage"] == {
        "measurable": False,
        "covered": [],
        "gaps": [],
        "unclassified_questions": 1,
    }
    assert legacy["ledger"]["coverage"] == legacy["coverage"]
    assert legacy["ledger"]["coverage_warnings"] == []
    assert legacy["ledger"]["covered_dimensions"] == []
    assert legacy["gate"]["reasons"][0]["code"] == "strict_answers_required"
    rejected = await client.post(
        f"{API}/tasks/{legacy_tid}/clarification/confirm",
        headers=human_headers(), json={"accept_open": True})
    assert rejected.status_code == 422
    assert not (await _clarification(client, legacy_tid))["questions"]["accepted"]

    # Confirmation atomically records explicit human acceptance; the model's
    # [已接受] prefix never counted as acceptance.
    confirmed = await client.post(
        f"{API}/tasks/{legacy_tid}/clarification/confirm",
        headers=human_headers(), json={"weight": "standard", "accept_open": True})
    assert confirmed.status_code == 200, confirmed.text
    result = confirmed.json()["clarification"]
    assert result["status"] == "confirmed"
    accepted = result["questions"]["accepted"][0]
    assert accepted["text"] == "旧浏览器不覆盖"
    assert accepted["decided_by"] == "human"
    assert accepted["decided_at"]


async def test_accept_empty_ids_is_noop_and_expected_version_is_enforced(
        client, seeded):
    tid = await _create_and_dispatch(client, "T-INV-EMPTY")
    await client.put(
        f"{API}/tasks/{tid}/clarification/draft", headers=human_headers(),
        json={"brief": _brief()})
    await _post_cindy_questions(client, tid, _OPEN_QUESTION_BLOCK)
    state = await _clarification(client, tid)
    qid = state["questions"]["open"][0]["id"]

    # Explicit empty selection accepts none (never accept-all).
    empty = await client.post(
        f"{API}/tasks/{tid}/clarification/questions/accept",
        headers=human_headers(), json={"question_ids": []})
    assert empty.status_code == 200, empty.text
    empty_body = empty.json()
    assert empty_body["questions"]["accepted"] == []
    assert [q["id"] for q in empty_body["questions"]["open"]] == [qid]

    # Stale expected_version is rejected with 409 and no writes.
    stale = await client.post(
        f"{API}/tasks/{tid}/clarification/questions/accept",
        headers=human_headers(),
        json={"question_ids": [qid], "expected_version": state["version"] - 1})
    assert stale.status_code == 409, stale.text
    unchanged = await _clarification(client, tid)
    assert unchanged["questions"]["accepted"] == []
    assert [q["id"] for q in unchanged["questions"]["open"]] == [qid]

    # Current version succeeds; confirm with accept intent + expected_version
    # atomically accepts and confirms (the UI confirm path for open-only state).
    accepted = await client.post(
        f"{API}/tasks/{tid}/clarification/questions/accept",
        headers=human_headers(),
        json={"question_ids": [qid], "expected_version": state["version"]})
    assert accepted.status_code == 200, accepted.text
    assert [q["id"] for q in accepted.json()["questions"]["accepted"]] == [qid]

    tid2 = await _create_and_dispatch(client, "T-INV-UI-CONFIRM")
    await client.put(
        f"{API}/tasks/{tid2}/clarification/draft", headers=human_headers(),
        json={"brief": _brief()})
    await _post_cindy_questions(client, tid2, _OPEN_QUESTION_BLOCK)
    ui_state = await _clarification(client, tid2)
    assert ui_state["gate"]["can_confirm"] is True
    assert [r["code"] for r in ui_state["gate"]["reasons"]] == [
        "unaccepted_questions"]
    confirmed = await client.post(
        f"{API}/tasks/{tid2}/clarification/confirm", headers=human_headers(),
        json={"accept_open": True, "expected_version": ui_state["version"]})
    assert confirmed.status_code == 200, confirmed.text
    result = confirmed.json()["clarification"]
    assert result["status"] == "confirmed"
    assert result["questions"]["accepted"][0]["id"] == "q-open"
    assert result["questions"]["accepted"][0]["decided_by"] == "human"
    # Confirming again without current version is rejected (409), and editing
    # with a stale expected_version is rejected without writes.
    edited = await client.put(
        f"{API}/tasks/{tid2}/clarification/brief", headers=human_headers(),
        json={"brief": _brief(goal="另一个目标"),
              "expected_version": ui_state["version"]})
    assert edited.status_code == 409, edited.text
    assert (await _clarification(client, tid2))["content"]["goal"] == "实现登录"
