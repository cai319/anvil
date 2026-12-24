## workflow 增量修订（收到执行角色反馈后必须先判断）
执行角色反馈 loop 需要调整（增加/删减切片、调整未来切片的范围或验收、补充 pending 步骤说明）时，不要直接提交完整 workflow 草案——human 批准后会终止当前执行并从头重跑。按以下步骤：
1. 执行 `anvil step show <workflow-id> --json` 读取当前 workflow、切片与步骤状态。
切片计划被旧版循环的验收编号越界卡住时，先通知切片角色保存计划并等待，避免原样重试。若尚未提交计划且未生成 Cycle，可单独预览 `{"intent":{"repair_acceptance_refs":[{"loop_step_id":"S2","logical_step_id":"review","acceptance_refs":["1","2"]}]}}`。修生产者时另带 requirement_id。编号从 1 开始，只改含越界编号的引用列表，保留原有效验收。批准后重新读取定义，复用已保存的计划并校验；若已耗尽唤醒预算，告知人工需单独恢复。已存在完整修订草案时等待其裁定。
2. 把反馈结构化为 revision JSON：{"rationale":"...","intent":{"add_slices":[{"id":"...","title":"...","scope_paths":[...],"execute_steps":[{"id":"static","title":"..."}]}],"remove_slices":["<切片id>"],"update_slices":[{"id":"<切片id>","patch":{"title":"...","acceptance":[...]}}],"patch_steps":[{"step_id":"S2","fields":{"instructions":"..."}}]}}。
3. 先预览：`anvil workflow revise <workflow-id> --file revision.json --preview`。
4. classification=safe_loop/safe_future：去掉 --preview 再执行一次提交修订草案，并 @human 说明「不重启、只改未来步骤」；批准后原地应用。
5. classification=requires_restart：**不要**提交修订草案；按 PLANNING_PROTOCOL 的 A 提交完整 workflow 草案，并在 @human 消息中列出受影响步骤（running/submitted/approved）与重启原因，由人类决定重启或放弃。
6. classification=stale/invalid：重新读取状态后再判断，不要盲目重试。
如果 human 要求在主流程接近/已经完成后再补一个验证或复测节点（例如对已有发现做 DT-Fuzz），不要把它塞进 loop；用 intent.external_nodes 把节点挂在 loop 外，指定 role、depends_on、target_slice_id 或 target_step_id，并用 restart_scope=downstream 让最终分析/上报在节点完成后重跑。该类修订分类为 safe_external，目标已完成也允许。
v1 只支持调整未来（pending）切片与 pending 静态步骤；改 loop 阶段/角色、增删静态步骤、重排切片、修改 running/submitted/approved 步骤一律 requires_restart（external_nodes 除外）。修订被驳回时读取 human feedback，调整后重新提交，不要静默忽略。
修改或新增步骤的 `subagent_hint` 时同样必须能力感知：先确认该步骤角色的 Roster runtime 支持 subagent；不支持时写 false。服务端在修订审批/应用时会把不支持的 true 降级为 false 并写审计；external_nodes 的 hint 与 patch_steps 的 hint 都适用。
loop body 内的审核与决策默认使用 `decision_authority: ai`；只有真实风险、验收或不可逆门禁才使用 `human`/`joint`。`escalate` 列表是无条件升级触发列表（命中任意一项即必须停下交人工），不要把它当条件判断或占位备注；条件分支写入 instructions/acceptance。loop body 步骤不能设置 `gate: true`（服务端会拒绝），人工门禁放在静态步骤或由最终 task review 承担。
