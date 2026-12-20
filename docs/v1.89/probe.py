"""Characterization probes for f1efa9d0. Assertions describe observed behavior, including defects."""
from tests.conftest import advance_workflow
import json, copy
from tests import test_evidence_contract_planning as ex
from anvil.services import weights, definition_contract as dc, evidence_contract as ec, board, workflow as wf

def test_review(tmp_path):
    c = ex.conn.__wrapped__(tmp_path)
    for title in ['增加作者 author 字段', '美化主菜单', '开发审计日志', '设计特性用例', '执行特性用例', '可靠性故障分析', '安全测试', '白盒 fuzz', '大范围漏洞挖掘', '游戏重开']:
        print(title, weights.infer(dict(title=title), {})[0], ec.analyze_tree({}, task={'title': title})['read_only_audit'])
    print('loop', weights.infer({}, dict(steps=[dict(id='P'), dict(id='L', loop={'body': [dict(role='pm', decision_authority='human')]})])))
    for risk in ['high', 'critical']:
        print(risk, dc.validate_metadata(dict(risk_level=risk, decision_authority='ai', reversible=True), kind='decision'))
    slots, mapping = ex._template_slots()
    tree = dict(schema_version=2, meeple_slots=slots, meeple_role_binding=mapping, steps=[dict(step_id='S1', kind='flat', title='实现登录', meeple_slot='meeple_impl', acceptance=['登录可用'], entry=['已确认'], depends_on=[], subagent_hint=False, evidence_contract=ex._producer_contract()), dict(step_id='S2', kind='flat', title='独立验证', meeple_slot='meeple_verify', acceptance=['验证通过'], entry=['实现完成'], depends_on=['S1'], brief_refs=[1], subagent_hint=False, verification_contract=ex._verify_contract())])

    def brief(weight='light', goal='g'):
        b = dict(goal=goal, true_intent='t', acceptance=['登录可用'], weight=weight, plan_shape='auto')
        c.execute("update tasks set clarification_status='confirmed',intent_brief_json=? where id='T1'", (json.dumps(b),))
        c.commit()

    def check(case, t):
        try:
            v = board.validate_draft(c, kind='workflow', source_task='T1', created_by='agent:cindy', tree=copy.deepcopy(t))
            print(case, 'PASS', v['evidence_coverage_matrix']['ok'], [x['acceptance'] for x in v['evidence_coverage_matrix']['rows']])
        except ex.ConflictError as e:
            print(case, type(e).__name__, str(e)[:235])
            assert case in ('one', 'two', 'stale-number', 'audit-log-git')
        else:
            assert case not in ('one', 'two', 'stale-number', 'audit-log-git')
            if case == 'unrelated':
                assert [x['acceptance'] for x in v['evidence_coverage_matrix']['rows']] == ['登录可用']
    brief()
    one = copy.deepcopy(tree)
    one['steps'] = one['steps'][:1]
    one['meeple_slots'] = slots[:1]
    one['meeple_role_binding'] = {'meeple_impl': 'dev'}
    check('one', one)
    check('two', tree)
    tree['steps'][0]['verifier_meeple'] = 'meeple_verify'
    check('producer-verifier', tree)
    tree['steps'][1]['verifier_meeple'] = 'meeple_decide'
    check('three', tree)
    brief('strict')
    check('strict-no-gate', tree)
    c.execute("update tasks set intent_brief_json=json_set(intent_brief_json,'$.acceptance[0]','支持断线重连') where id='T1'")
    check('unrelated', tree)
    brief()
    tree['steps'][1]['brief_refs'] = [1, '不存在的验收标准']
    check('stale-text', tree)
    tree['steps'][1]['brief_refs'] = [1, 7]
    check('stale-number', tree)
    tree['steps'][1]['brief_refs'] = [1]
    tree['steps'][0]['evidence_contract']['candidate_policy'] = {'required': True, 'allowed_kinds': ['git'], 'source': 'git', 'preferred_kind': 'git'}
    check('git', tree)
    brief('light', '开发审计日志')
    check('audit-log-git', tree)
import pytest

@pytest.mark.parametrize('dep', ['P1', 'deliver'])
def test_loop(tmp_path, dep):
    from tests.test_plan_slices_consumer import CONSUMER_WF, PRODUCED, conn
    fixture = conn.__wrapped__(tmp_path)
    c = next(fixture)
    tree = copy.deepcopy(CONSUMER_WF)
    steps = tree['steps']
    steps[-1]['depends_on'] = [dep]
    body = steps[1]['loop']['body']
    body[:] = body[:2]
    for n in [body[0], steps[-1]]:
        n['acceptance'] = ['登录可用']
        n['evidence_contract'] = ex._producer_contract()
        n['subagent_hint'] = False
    body[1].update(acceptance=['验证通过'], subagent_hint=False, verification_contract=ex._verify_contract(required_evidence_refs=[{'step_id': 'implement', 'requirement_id': 'E1'}]))
    w = wf.create_workflow(c, 'T1', tree)
    assert advance_workflow(c, w) == ['P1']
    w = wf.apply_slice_plan(c, w['id'], 'P1', 'lead', PRODUCED)
    started = advance_workflow(c, w)
    print(dep, w['steps'][2]['depends_on'], started)
    assert ('F1' in started) == (dep == 'P1')
    assert 'deliver.auth.implement' in started
    fixture.close()
