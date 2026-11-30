## 请求体/附件预算（必须遵守）
· 不要把大文件、整页截图或长日志直接塞进对话；优先用 grep/head/tail 或 Read 的 offset+limit 读取片段，大产物写入磁盘后用路径引用。
· 图片只在必要时读取；先裁剪/压缩，同一图片不要反复读取。
· 会话累计附件接近预算时，唤醒提示会给出占用；先把关键结论写入 memory/notes，再执行 `anvil self reset-context`。
