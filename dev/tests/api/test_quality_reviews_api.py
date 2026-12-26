"""New routes use live auth and reject spoofed version/role data."""
from tests.conftest import API, human_headers
from tests.api.test_issue_board_api import _seed


async def test_quality_review_agent_proposal_and_human_assignment(client, app):
    auditor = await _seed(client, app)
    path = f"{API}/tasks/T-IB/quality-reviews"
    payload = {"mode":"specialist", "title":"核对统计范围", "scope":"源表 v2",
               "owner_role":"auditor"}
    invalid = await client.post(path, headers=auditor, json={**payload, "created_by":"human"})
    assert invalid.status_code == 422
    proposal = await client.post(path, headers=auditor, json=payload)
    assert proposal.status_code == 200, proposal.text
    item = proposal.json()
    assert item["status"] == "proposed" and not item["actions"]
    actions = f"{path}/{item['id']}/actions"
    auth = {"version":1, "action":"authorize", "note":"确认范围"}
    assert (await client.post(actions, headers=auditor, json=auth)).status_code == 403
    assert (await client.post(actions, headers=human_headers(), json=auth)).status_code == 200
    assert (await client.post(actions, headers=human_headers(), json=auth)).status_code == 409
    current = (await client.get(path, headers=auditor)).json()["items"][0]
    assert current["actions"] == ["respond"]
    response = await client.post(actions, headers=auditor, json={
        "version":2, "action":"respond", "note":"表格两列来自不同日期"})
    assert response.status_code == 200
    assert response.json()["history"][-1]["actor"] == "auditor"
