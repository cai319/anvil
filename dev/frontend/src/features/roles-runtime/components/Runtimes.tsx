import { useEffect, useState } from "react";
import { api, type Runtime } from "../../../app/api";
import { EmptyState, LoadingState, PageHeader } from "../../../shared/ui/ui";
import { Icon } from "../../../shared/ui/Icon";
import { useModalA11y } from "../../../shared/ui/useModalA11y";

const STATUS_LABEL: Record<string, string> = {
  ready: "就绪",
  unverified: "未验证",
  unhealthy: "异常",
  missing: "缺失",
};

const VERSION_REGEX = "regex:(\\d+\\.\\d+\\.\\d+)";

const COMPAT_LABEL: Record<string, string> = {
  ok: "验证通过", stale: "版本待复验", failed: "失败或跳过", missing: "暂无验证记录",
};

const COMPAT_HELP: Record<string, string> = {
  ok: "当前检测到的 CLI 版本有成功且未跳过的 canary。",
  missing: "该运行时没有任何 canary 记录。",
  stale: "有 canary 记录，但没有覆盖当前检测到的 CLI 版本；对比右侧「最近 canary」。",
  failed: "当前检测到的 CLI 版本有 canary 记录，但执行失败或被跳过。",
};

function compatGateTitle(gate: {
  ok: boolean;
  missing?: string[];
  stale?: string[];
  failed?: string[];
}): string {
  if (gate.ok) return "所有启用的运行时都有当前 CLI 版本的成功 canary。";
  return [
    `缺失：${(gate.missing ?? []).join("、") || "—"}`,
    `陈旧：${(gate.stale ?? []).join("、") || "—"}`,
    `失败：${(gate.failed ?? []).join("、") || "—"}`,
  ].join("；");
}

/** Claude 风格的最小运行时模板；用户可按自己的 CLI 调整 executable / args。 */
function runtimeTemplate(id = "codeagent", command = "codeagent"): string {
  return `id: ${id}
display_name: ${id}
version_range: ">=0.1.0"

discovery:
  strategies:
    - type: path_lookup
      command: ${command}
  version_probe:
    args: ["--version"]
    parse: '${VERSION_REGEX}'

invocation:
  args:
    - "--print"
    - "--permission-mode"
    - "{{ permission_mode }}"
    - "{{ prompt }}"
  cwd: "{{ workspace_path }}"
  timeout_seconds: 3600
  exit_code_success: [0]

capabilities:
  managed_mcp: false
  managed_skills: false
  tool_level_grant: inherit
  session_resume: false
  streaming_output: false

projection:
  instruction:
    target: "{{ workspace_path }}/CLAUDE.md"
    format: markdown
    strategy: overwrite_managed_block

health:
  probe_prompt: "Reply with exactly: ANVIL_OK"
  expect_contains: "ANVIL_OK"
  timeout_seconds: 60
  args: ["--print", "{{probe_prompt}}"]
`;
}

interface EditorState {
  id: string;
  yaml: string;
  isNew: boolean;
  builtin?: boolean;
}

export function Runtimes() {
  const [runtimes, setRuntimes] = useState<Runtime[]>([]);
  const [loaded, setLoaded] = useState(false);
  const [compat, setCompat] = useState<
    Awaited<ReturnType<typeof api.getRuntimeCompatibility>> | null>(null);
  const [defaultId, setDefaultId] = useState<string | null>(null);
  const [defaultAvailable, setDefaultAvailable] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [health, setHealth] = useState<Record<string, string>>({});
  const [editor, setEditor] = useState<EditorState | null>(null);
  const editorRef = useModalA11y<HTMLDivElement>(Boolean(editor), () => setEditor(null));
  const [editorError, setEditorError] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);

  const refresh = async () => {
    try {
      setRuntimes(await api.listRuntimes());
      setLoaded(true);
    } catch (e) {
      setError(String(e));
      return;
    }
    try {
      setCompat(await api.getRuntimeCompatibility());
    } catch {
      setCompat(null);  // 旧后端没有矩阵接口；不阻断列表
    }
    // 旧后端没有 /runtimes/default；不要让这个 404 阻断运行时列表与扫描。
    try {
      const def = await api.getDefaultRuntime();
      setDefaultId(def.id || null);
      setDefaultAvailable(true);
    } catch {
      setDefaultId(null);
      setDefaultAvailable(false);
    }
  };

  useEffect(() => {
    refresh();
  }, []);

  const discover = async () => {
    setBusy(true);
    setError(null);
    try {
      await api.discoverRuntimes();
      await refresh();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  };

  const setDefault = async (id: string) => {
    setError(null);
    try {
      const def = await api.setDefaultRuntime(id);
      setDefaultId(def.id);
    } catch (e) {
      setError(String(e));
    }
  };

  const openNew = () => {
    setEditorError(null);
    setEditor({ id: "codeagent", yaml: runtimeTemplate("codeagent", "codeagent"), isNew: true });
  };

  const openEdit = async (id: string) => {
    setEditorError(null);
    try {
      const def = await api.getRuntimeDefinition(id);
      setEditor({ id, yaml: def.yaml, isNew: false, builtin: def.builtin });
    } catch (e) {
      setError(String(e));
    }
  };

  const changeEditorId = (next: string) => {
    setEditor((prev) => {
      if (!prev) return prev;
      const yaml = prev.isNew
        ? prev.yaml.replace(/^id:.*$/m, `id: ${next}`)
        : prev.yaml;
      return { ...prev, id: next, yaml };
    });
  };

  const saveEditor = async () => {
    if (!editor) return;
    const id = editor.id.trim();
    if (!id) {
      setEditorError("运行时 ID 不能为空");
      return;
    }
    setSaving(true);
    setEditorError(null);
    try {
      await api.putRuntimeDefinition(id, editor.yaml);
      setEditor(null);
      await refresh();
    } catch (e) {
      setEditorError(String(e));
    } finally {
      setSaving(false);
    }
  };

  const defaultRuntime = runtimes.find((r) => r.id === defaultId);

  return (
    <div className="runtime-page">
      <PageHeader
        kicker="RUNTIMES"
        title="运行时"
        subtitle={
          <>
            AI 生成画像/角色会复用默认运行时的登录态，无需单独配置 API Key。当前默认：
            <strong>{defaultRuntime?.display_name ?? defaultId ?? "未设置"}</strong>
          </>
        }
      />
      <div className="toolbar">
        <label className="field default-runtime-field" style={{ marginBottom: 0 }}>
          <span>默认运行时（无角色参与的 AI 调用使用）</span>
          <select
            value={defaultId ?? ""}
            onChange={(e) => setDefault(e.target.value)}
            disabled={!defaultAvailable || runtimes.length === 0}
          >
            {runtimes.length === 0 && <option value="">（暂无运行时）</option>}
            {defaultId && !runtimes.some((r) => r.id === defaultId) && (
              <option value={defaultId}>{defaultId}（未注册）</option>
            )}
            {runtimes.map((r) => (
              <option key={r.id} value={r.id}>
                {r.display_name} · {STATUS_LABEL[r.status] ?? r.status}
              </option>
            ))}
          </select>
        </label>
      </div>
      {!defaultAvailable && (
        <p className="muted">
          当前后端未提供默认运行时接口（可能是旧版本）。请重启后端；运行时列表与扫描仍可正常使用。
        </p>
      )}
      {error && <p className="error">{error}</p>}
      <div className="toolbar">
        <button onClick={discover} disabled={busy}>{busy ? "扫描中…" : "扫描本地运行时"}</button>
        <button onClick={openNew}>新增自定义运行时</button>
      </div>
      <div className="table-scroll">
      <table className="records board">
        <thead>
          <tr><th>名称</th><th>ID</th><th>状态</th><th>默认</th><th>版本</th><th>路径</th><th>操作</th></tr>
        </thead>
        <tbody>
          {!loaded && (
            <tr><td colSpan={7}><LoadingState label="正在加载运行时…" /></td></tr>
          )}
          {loaded && runtimes.length === 0 && (
            <tr>
              <td colSpan={7}>
                <EmptyState compact icon="cpu" title="还没有运行时"
                  hint="点击上方「扫描本地运行时」，或新增自定义运行时。" />
              </td>
            </tr>
          )}
          {runtimes.map((r) => (
            <tr key={r.id}>
              <td data-label="名称">{r.display_name}</td>
              <td data-label="ID">{r.id}</td>
              <td data-label="状态">
                <span className={`status status-${r.status}`}>{STATUS_LABEL[r.status] ?? r.status}</span>
                {r.last_probe_log && (
                  <details><summary>检测详情</summary><p>{r.last_probe_log}</p></details>
                )}
              </td>
              <td data-label="默认">
                {!defaultAvailable ? (
                  <span className="muted">需重启后端</span>
                ) : defaultId === r.id ? (
                  <span className="status status-ready">默认</span>
                ) : (
                  <button className="small" onClick={() => setDefault(r.id)}>设为默认</button>
                )}
              </td>
              <td data-label="版本">{r.detected_version ?? "—"}</td>
              <td data-label="路径" className="mono">{r.executable_path}</td>
              <td data-label="操作">
                <button className="small" onClick={() => openEdit(r.id)}>编辑</button>
                <button
                  className="small"
                  onClick={async () => {
                    try {
                      const h = await api.checkRuntimeHealth(r.id);
                      setHealth((prev) => ({
                        ...prev,
                        [r.id]: h.ok ? "健康检查通过" : `检查失败：${h.detail ?? h.log ?? "未知"}`,
                      }));
                      await refresh();
                    } catch (e) {
                      setError(String(e));
                    }
                  }}
                >健康检查</button>
                {health[r.id] && <div className="muted">{health[r.id]}</div>}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      </div>

      {compat && (
        <section className="governance-limits" style={{ marginTop: 18 }}>
          <div className="governance-panel-head">
            <h2>兼容性矩阵 / 发布门禁</h2>
            <span
              className={compat.gate.ok ? "muted" : "error"}
              title={compatGateTitle(compat.gate)}
            >
              {compat.gate.ok ? "通过" : "未通过"}
            </span>
          </div>
          <div className="table-scroll">
            <p className="muted">就绪表示可找到 CLI。发布还需要当前版本在沙箱内通过验证。暂无记录时，可在 <a href="/governance?tab=sandbox">治理 · 执行沙箱</a> 查看金丝雀检查。</p>
          <table className="records board">
              <thead>
                <tr>
                  <th>运行时</th><th>检测版本</th>
                  <th title="ok：当前版本 canary 通过；missing：无记录；stale：无当前版本记录；failed：当前版本 canary 失败或跳过">
                    兼容性
                  </th>
                  <th>最近 canary</th>
                </tr>
              </thead>
              <tbody>
                {(compat.runtimes ?? []).map((r) => {
                  const latest = r.canaries?.[0];
                  return (
                    <tr key={r.runtime_id}>
                      <td data-label="运行时">{r.display_name}</td>
                      <td data-label="检测版本">{r.detected_version ?? "—"}</td>
                      <td data-label="兼容性">
                        <span
                          className={`status status-${r.compatibility === "ok" ? "ready" : r.compatibility === "failed" ? "unhealthy" : "missing"}`}
                          title={COMPAT_HELP[r.compatibility] ?? r.compatibility}
                        >
                          {COMPAT_LABEL[r.compatibility] ?? r.compatibility}
                        </span>
                      </td>
                      <td data-label="最近 canary" className="muted">
                        {latest
                          ? `${latest.cli_version} · ${latest.os} / ${latest.sandbox_backend} · `
                            + (latest.ok ? "ok" : "failed")
                          : "无记录"}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </section>
      )}

      {editor && (
        <div className="modal-overlay" onMouseDown={(e) => e.target === e.currentTarget && setEditor(null)}>
          <div ref={editorRef} className="modal modal-flex" role="dialog"
            aria-modal="true" aria-label="运行时 YAML" tabIndex={-1}>
            <div className="modal-head">
              <h2>{editor.isNew ? "新增自定义运行时" : `编辑运行时 · ${editor.id}`}</h2>
              <button className="modal-close" onClick={() => setEditor(null)} aria-label="关闭"><Icon name="x" size={12} /></button>
            </div>

            <div className="modal-flex-body">
            {editor.isNew && (
              <label className="field">
                <span>运行时 ID</span>
                <input value={editor.id} onChange={(e) => changeEditorId(e.target.value)}
                  placeholder="例如 codeagent" />
              </label>
            )}

            <label className="field">
              <span>运行时 YAML</span>
              <textarea
                className="mono"
                rows={20}
                spellCheck={false}
                value={editor.yaml}
                onChange={(e) => setEditor((prev) => prev ? { ...prev, yaml: e.target.value } : prev)}
              />
            </label>

            <small className="muted">
              保存后会写入用户运行时目录（Windows <code>%APPDATA%\Anvil\runtimes</code>，
              macOS <code>~/.config/Anvil/runtimes</code>）。
              {editor.builtin ? " 当前是内置定义；保存将创建用户覆盖。" : ""}
              <br />
              模板按 Claude 风格编写；如果 <code>codeagent</code> 的启动参数不同，请调整
              <code> discovery.strategies</code> 与 <code>invocation.args</code>（必须包含
              <code> {"{{ prompt }}"}</code>）。
            </small>

            {editorError && <p className="error">{editorError}</p>}
            </div>
            <div className="modal-actions">
              {editor.isNew && (
                <button onClick={() => setEditor((prev) => prev ? {
                  ...prev,
                  yaml: runtimeTemplate(prev.id || "codeagent", prev.id || "codeagent"),
                } : prev)}>重置为 Claude 风格模板</button>
              )}
              <button onClick={() => setEditor(null)} disabled={saving}>取消</button>
              <button className="primary" onClick={saveEditor} disabled={saving}>
                {saving ? "保存并探测…" : "保存并探测"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
