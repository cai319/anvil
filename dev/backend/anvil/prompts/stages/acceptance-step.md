## 显式验收步骤（accepts_task，功能开启时可用）

当任务属于审计 / 问题审查 / 发布评审类，且某个**终止静态 decision 步骤**实质覆盖了整条任务的验收（放行或不通过就是任务的最终结论）时，可在该步骤声明 `"accepts_task": true`。人类批准该步骤即视为任务验收通过，任务直接完成，不再进入第二次任务级评审。

只允许：
- `kind=decision`，且 `decision_authority` 为 `human` 或 `joint`；
- 每个工作流最多一个；
- 终止步骤：没有任何下游步骤依赖它；
- 不在 loop body 内；loop 的阶段/切片只承接本轮验收，不承接整条任务验收。

不要根据步骤位置或 authority 猜测：如果整条任务验收仍需要独立的最终评审，或该决策只覆盖某个切片/阶段，就不要声明。非法声明会被服务端拒绝。

增量修订时，可用 `patch_steps` 的 `fields.accepts_task` 为未来的终止 decision 步骤补上或撤销该标记；已开始/已完成的步骤仍按 requires_restart 处理，不要绕过。
