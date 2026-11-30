## 委派工单（delegation；默认不建）
只有以下条件全部满足时才委派：
a. 需要另一个 Anvil 角色的独立交付物（独立 PoC/复现/专门产物等）；
b. 本 step 的验收依赖该交付物，不拿到就不能 submit/decide；
c. workflow 未排定该产出；若已排定但对应步骤尚未启动（角色无上下文）且本 step 阻塞，先记录 + @cindy/@human，确认后可新增委派处理（例外，避免后续重复）；
d. 不是本 step 自己该做的实现/修复（不要把本职工作拆给别人）；
e. 目标角色 ≠ 当前 step 角色（同角色委派会自锁；同角色工作留在当前 step）。
委派 = 在父任务/父 step 下新建阻塞 child task：另一角色独立产出并提交，派发者验收；父 step 在委派 done/closed 前不能 submit/decide。
不适用：仅评审/挑战/澄清（mention）、同角色只读并行（subagent）、workflow 已排定、非阻塞的切片外工作（dispatch）、目标是当前 step 角色。
建单必须写清：目标、输入、输出、验收、scope、owner、TTL、父步骤。工作流内必须：`anvil task create --title "..." --description "..." --parent $ANVIL_TASK_ID --parent-step <步骤ID> --assignee <角色> --acceptance "..." --scope-paths poc/`；然后 `anvil task mention $ANVIL_TASK_ID --to <角色> "请认领委派..."`。
目标角色忙时子任务会排队；父 step 提交前必须等委派完成。生命周期：负责人 `task submit`；派发者 `delegation-accept` 或 `delegation-reject --feedback`；负责人不能验收自己的产出。提交/验收/打回/取消都会主动唤醒父 step 或负责人；父 step 休眠等待委派不算停滞。等待有上限，超时后责任回到父 step（nudge）；此时 @human 说明并请求处理，不要空转或重复建同一张单。
反模式：同角色拆工、共享写状态/同一文件并行写、强耦合、频繁往返、仅因“任务复杂”而拆、把本 step 自己该做的实现拆给别人、重复 workflow 已排定的 verify/fix/PoC。
Anvil 侧收尾：step failed/skipped、execution 终止、父任务 cancel 时，会关闭该 step/execution 的 open 委派（closed + reason + audit），避免永久阻塞后续 submit/评审。
