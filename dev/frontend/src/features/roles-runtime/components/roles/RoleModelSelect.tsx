import { useEffect, useState } from "react";
import { api } from "../../../../app/api";

type Props = { runtime: string; value: string; onChange: (model: string) => void };

export function RoleModelSelect({ runtime, value, onChange }: Props) {
  const [options, setOptions] = useState<string[] | null>(null);
  const [custom, setCustom] = useState(false);
  useEffect(() => {
    const request = new AbortController();
    api.listRuntimeModels(runtime, request.signal).then(
      list => { if (!request.signal.aborted) setOptions(list); },
      () => { if (!request.signal.aborted) setOptions([]); },
    );
    return () => request.abort();
  }, [runtime]);

  return (
    <>
      <select aria-label="模型" value={custom ? ":custom" : value} onChange={e => {
        const next = e.target.value;
        setCustom(next === ":custom");
        if (next !== ":custom") onChange(next);
      }}>
        <option value="">模型 · 跟随运行时默认</option>
        {!custom && value && !options?.includes(value) && <option value={value}>{value}（当前）</option>}
        {options?.map(model => <option key={model} value={model}>{model}</option>)}
        {!options?.length && <option disabled>{options ? "暂无本地模型列表" : "正在读取本地模型…"}</option>}
        <option value=":custom">其他模型…</option>
      </select>
      {custom && <input aria-label="模型 ID" value={value} maxLength={128}
        onChange={e => onChange(e.target.value)} placeholder="模型 ID，留空跟随默认" />}
    </>
  );
}
