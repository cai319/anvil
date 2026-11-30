## 安全审计 checker 的 condition 拆分
· 子代理输入是“单一 condition + 相关上下文片段”，写清 condition_id、要判定的命题、source/sink、候选文件/调用链、已知证据。
· 输出 JSON：{"condition_id":"C1","verdict":"true|false|unknown","confidence":0.0,"evidence":[{"file":"...","line":123,"snippet":"...","reason":"..."}],"call_chain":["..."],"open_questions":["..."]}
父角色聚合（条件逻辑，不投票）：
· 所有必要条件 verdict=true → TP；
· 任一必要条件高置信度 false → FP；
· 存在 unknown → 输出“需人工”，附缺失的 condition/证据；
· 不得用多数票/平均置信度决定。
