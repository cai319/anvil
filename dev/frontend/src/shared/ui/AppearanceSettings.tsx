import { useEffect, useRef, useState } from "react";
import { Icon } from "./Icon";

export type Appearance = "c" | "d";
const KEY = "anvil.appearance";
const modes = [
  { id: "c", name: "C · 暖纸清单", description: "浅黄纸底、细分隔线和金黄选中行，便于逐行浏览任务。" },
  { id: "d", name: "D · 混合工作台", description: "墨黑底板搭配暖纸卡片，图谱和运行日志使用深色。" },
] as const;

export function useAppearance() {
  const [mode, setMode] = useState<Appearance>(() => {
    try { return localStorage.getItem(KEY) === "d" ? "d" : "c"; }
    catch { return "c"; }
  });
  const [temporary, setTemporary] = useState(false);
  useEffect(() => {
    function sync(event: StorageEvent) {
      if (event.key !== KEY && event.key !== null) return;
      setMode(event.newValue === "d" ? "d" : "c");
      setTemporary(false);
    }
    window.addEventListener("storage", sync);
    return () => window.removeEventListener("storage", sync);
  }, []);
  const choose = (next: Appearance) => {
    setMode(next);
    try {
      localStorage.setItem(KEY, next);
      setTemporary(false);
    } catch { setTemporary(true); }
  };
  return { mode, choose, temporary };
}

export function AppearanceSettings({ mode, choose, temporary }: ReturnType<typeof useAppearance>) {
  const dialog = useRef<HTMLDialogElement>(null);
  return <>
    <button type="button" className="nav-item settings-trigger" aria-label="显示风格" title="显示风格"
      aria-haspopup="dialog" data-label="显示风格" onClick={() => dialog.current?.showModal()}>
      <span className="nav-icon"><Icon name="settings" /></span><span className="nav-text">显示风格</span>
    </button>
    <dialog ref={dialog} className="appearance-settings" aria-labelledby="settings-title"
      onKeyDown={e => { if (e.key === "Escape") e.stopPropagation(); }}>
      <header><h2 id="settings-title">显示风格</h2>
        <button type="button" aria-label="关闭显示风格" className="icon-btn" onClick={() => dialog.current?.close()}>×</button>
      </header>
      <fieldset>
        <legend>工作台外观 · 紧凑</legend>
        <div className="appearance-options">
          {modes.map(m => <label key={m.id}>
            <span className={"theme-preview preview-" + m.id} aria-hidden="true">
              <i /><i /><i /><i /><i /><i />
            </span>
            <strong><input type="radio" name="appearance" value={m.id} checked={mode === m.id}
              aria-label={m.name} onChange={() => choose(m.id)} />{m.name}</strong>
            <span>{m.description}</span>
          </label>)}
        </div>
      </fieldset>
      <div className="avatar-legend" aria-label="角色头像底色">
        <strong>角色状态</strong>
        <span>处理中</span><span>等人工</span><span>需关注</span><span>空闲或成功</span><span>未参与或已结束</span>
      </div>
      <footer><span role="status">{temporary ? "浏览器无法保存显示风格，本次切换仅当前标签页有效。" : "立即生效，保存在此浏览器。两种风格分别记住大厅布局。"}</span>
        <button type="button" className="primary" onClick={() => dialog.current?.close()}>完成</button>
      </footer>
    </dialog>
  </>;
}
