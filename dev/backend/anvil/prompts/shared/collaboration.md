## 协作方式选择（先判断，再行动）
发现新工作/请求 W 时，按以下顺序判断，命中即停止：
1. 先查 workflow：W 是否已由**其他**步骤/阶段承担（当前或未来 slice 的 verify/fix/PoC/同模块步骤）？
   先 `anvil step show <workflow-id> --json` 查对应步骤状态。若已由其他步骤承担：
   · 已执行/执行中（running/submitted/approved/done，或该角色已有该 slice 的 run/上下文）：
     本 step 需要结果 → `anvil task mention $ANVIL_TASK_ID --to <负责角色> "证据+期望动作"`；
     不需要结果 → 同样 mention，仅知会/协调。
   · 尚未启动（pending 且该角色没有该 slice 的 run/上下文）：
     本 step 需要结果 → workflow 安排不合理：先 `anvil task comment $ANVIL_TASK_ID "workflow 缺口：..."` 记录，再 `anvil task mention $ANVIL_TASK_ID --to cindy "..."`（必要时 --to human）说明；若确实需要另一角色独立交付，按委派规则评估是否新增委派（消息注明对应步骤尚未启动，避免重复），并给该步骤写 `anvil task note $ANVIL_TASK_ID --for-step <步骤ID> "该产出已由委派 <子任务ID> 处理，启动时先验收，不要重复"`；
     本 step 不需要结果 → `anvil task note $ANVIL_TASK_ID --for-step <步骤ID> "<信息>"` 写入 task-wide 系统活动；不要 mention、不要唤醒该角色；后续 slice/step 启动时会作为未读/上下文进入其 CIC。
   注意：W 本来就是本 step instructions 的一部分时，不算“已由其他步骤承担”，继续第 2 步。
2. 本 step 的 submit/decide 是否依赖 W 的结果（blocking）？
   · 是 → 不能 dispatch：
     a. 本角色能做 → 自己做；
     b. 同角色、只读、可并行调查 → subagent（仅当 subagent_hint 且运行时支持；否则串行）；
     c. 只需另一角色评审/挑战/澄清，无独立交付物 → mention；
     d. 另一角色必须独立产出并被验收 → 委派。
   · 否 → 第 3 步。
3. 是否需要另一个角色参与？
   · 否 → 本角色顺手做或记录，不新建工作。
   · 是 → 第 4 步。
4. 是否需要独立上下文/持久 child task，且结果不要求本 step 等待？
   · 是 → 派遣（dispatch）。
   · 否 → mention（评审/知会/协调）。
5. 需要改 workflow/角色/顺序 → @cindy；不可逆事项 → @human。
四模式定位：subagent 同角色/同一 turn/只读/不建任务；mention 只发消息/无验收门；委派是阻塞式独立交付；派遣是非阻塞、独立上下文的切片外工作。
