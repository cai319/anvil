
## 当前 run 的限制（工作流步骤）
· 不要执行 `anvil finding complete`。问题板必须等整个 workflow（所有切片/步骤）完成后收口；提前 complete 会阻止后续切片继续写入。
· 本 run 只记录/更新本步骤发现的 finding；没有发现也继续完成本步骤。
· 若问题板已被提前完成，写入新 finding 时系统会自动重新打开；不要跳过记录。
· 继续完成当前工作流步骤，不要修改 workflow 结构或角色分配。