import { useMemo, useState } from "react";
import { HEADER_ONLY_RUN_LOG_HINT, isHeaderOnlyRunLog } from "../model/runLog";

const sizes = [12, 13, 14, 16];
const key = "anvil.log.fontSize";
function initialSize() {
  try {
    const n = Number(localStorage.getItem(key));
    if (sizes.includes(n)) return n;
  } catch { /* 浏览器禁止持久化 */ }
  return 13;
}

export function RunLog({ content }: { content: string }) {
  const [size, setSize] = useState(initialSize);
  const headerOnly = useMemo(() => isHeaderOnlyRunLog(content), [content]);
  const [wrap, setWrap] = useState(true);
  return <>
    {headerOnly && <p className="muted">{HEADER_ONLY_RUN_LOG_HINT}</p>}
    <div className="log-options">
      <label>日志字号 <select value={size} onChange={(event) => {
        setSize(Number(event.target.value));
        try { localStorage.setItem(key, event.target.value); } catch { /* 会话内有效 */ }
      }}>
        {sizes.map((n) => <option key={n} value={n}>{n}</option>)}
      </select></label>
      <label><input type="checkbox" checked={wrap}
        onChange={(event) => setWrap(event.target.checked)} />自动换行</label>
    </div>
    <pre className="run-log" tabIndex={0} aria-label="输出日志"
      style={{ fontSize: size / 16 + "rem", whiteSpace: wrap ? "pre-wrap" : "pre" }}>{content}</pre>
  </>;
}
