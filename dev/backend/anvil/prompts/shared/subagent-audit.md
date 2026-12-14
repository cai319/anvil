## 安全审计 checker 的 condition 拆分
· 子代理输入是“单一 condition + 相关上下文片段”，写清 condition_id、要判定的命题、source/sink、候选文件/调用链、已知证据。
· 输出 JSON：{"condition_id":"C1","verdict":"true|false|unknown","confidence":0.0,"evidence":[{"file":"...","line":123,"snippet":"...","reason":"..."}],"call_chain":["..."],"open_questions":["..."]}
## 回传契约
· 只回传 ≤2K token 的判定摘要 + 文件/证据指针；原始追踪、调用链与日志留在子代理上下文，不回传父角色。
· 超限时截断到 ≤2K token，并提示父角色把完整结果写入文件后以文件/证据指针回传。
父角色聚合（条件逻辑，不投票）：
· 所有必要条件 verdict=true → TP；
· 任一必要条件高置信度 false → FP；
· 存在 unknown → 输出“需人工”，附缺失的 condition/证据；
· 不得用多数票/平均置信度决定。
