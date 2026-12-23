import { RoleModelSelect } from "./RoleModelSelect";
import { api } from "../../../../app/api";
import { confirmDialog } from "../../../../shared/ui/dialogs";
import { EFFORT_LABELS } from "./roleView";
import type { RolesWorkspace } from "./useRolesWorkspace";

/** 编辑器：指令/工具/主页/技能 MCP/运行时等可写面板。 */
export function RolesEditor({ ws }: { ws: RolesWorkspace }) {
  const current = ws.current!;
  return (
    <>
      {ws.tab === "instruction" && (
        <div>
          <h3>生成画像（调大模型）</h3>
          <div className="toolbar">
            <input value={ws.brief} onChange={(e) => ws.setBrief(e.target.value)} placeholder="一句话描述角色，如：负责后端 API 和数据库" style={{ flex: 1 }} />
            <button onClick={ws.generate} disabled={ws.genBusy || !ws.brief.trim()}>{ws.genBusy ? "生成中…" : "生成"}</button>
          </div>
          <p className="muted">生成会调用角色绑定的运行时；默认超时 120 秒（ANVIL_UTILITY_TIMEOUT）。</p>
          {ws.genResult && (
            <dl>
              <dt>工作模式</dt><dd>{ws.genResult.working_mode || "—"}</dd>
              <dt>技能描述</dt><dd>{ws.genResult.skill_description || "—"}</dd>
            </dl>
          )}

          <h3>系统提示（system prompt）</h3>
          <textarea value={ws.profile.system_prompt} onChange={(e) => ws.setProfile({ ...ws.profile, system_prompt: e.target.value })} rows={4} style={{ width: "100%" }} placeholder="该角色的系统级行为准则" />

          <h3>职责（responsibilities）</h3>
          <textarea value={ws.profile.responsibilities.join("\n")} onChange={(e) => ws.setProfile({ ...ws.profile, responsibilities: e.target.value.split("\n").filter(Boolean) })} rows={4} style={{ width: "100%" }} placeholder="每行一条职责" />

          <div className="toolbar" style={{ marginTop: "0.6rem" }}>
            <button className="primary" onClick={ws.saveProfile}>保存</button>
          </div>
        </div>
      )}
      {ws.tab === "tools" && (
        <div>
          <dl>
            <dt>裁剪精度</dt>
            <dd>
              {ws.projection.runtime_capabilities?.tool_level_grant === "exact" && "精确裁剪"
                || ws.projection.runtime_capabilities?.tool_level_grant === "server" && "服务器级"
                || ws.projection.runtime_capabilities?.tool_level_grant === "inherit" && "继承全局（Anvil 无法约束）"
                || "未知"}
            </dd>
          </dl>
          <div className="toolbar">
            <input
              value={ws.toolsForm.preset}
              onChange={(e) => ws.setToolsForm({ ...ws.toolsForm, preset: e.target.value })}
              placeholder="preset（如 backend-default）"
            />
            <input
              value={ws.toolsForm.max_tool_tokens}
              onChange={(e) => ws.setToolsForm({ ...ws.toolsForm, max_tool_tokens: e.target.value })}
              placeholder="max_tool_tokens"
            />
            <button
              className="primary"
              onClick={async () => {
                try {
                  let allowlist: unknown = [];
                  try {
                    allowlist = JSON.parse(ws.toolsForm.allowlist || "[]");
                  } catch {
                    throw new Error("allowlist 不是合法 JSON");
                  }
                  await api.updateRoleTools(current.slug, {
                    preset: ws.toolsForm.preset || null,
                    max_tool_tokens: ws.toolsForm.max_tool_tokens === "" ? null : Number(ws.toolsForm.max_tool_tokens),
                    allowlist,
                  });
                  ws.setError(null);
                } catch (e) {
                  ws.setError(String(e));
                }
              }}
            >保存工具配置</button>
          </div>
          <p className="muted">allowlist 结构：<code>[{`{"server":"name","tools":["tool1"]}`}]</code></p>
          <textarea
            value={ws.toolsForm.allowlist}
            onChange={(e) => ws.setToolsForm({ ...ws.toolsForm, allowlist: e.target.value })}
            rows={6}
            style={{ width: "100%" }}
          />
        </div>
      )}
      {ws.tab === "home" && (
        <div>
          <p className="muted">私有工作区默认只读。直接改文件会破坏它的组织方式，请用下方输入框让它自己改。</p>
          <ul className="roles-list">
            {ws.homeFiles.length === 0 && <li className="muted">暂无文件。</li>}
            {ws.homeFiles.map((f) => (
              <li key={f}>
                <a href="#" onClick={(e) => {
                  e.preventDefault();
                  api.getRoleHomeFile(current.slug, f).then(ws.setHomeFile).catch((err) => ws.setError(String(err)));
                }}>{f}</a>
              </li>
            ))}
          </ul>
          {ws.homeFile && (
            <>
              <h3 className="mono">{ws.homeFile.path}</h3>
              <pre className="run-log">{ws.homeFile.content}</pre>
            </>
          )}
          <h3>给该角色发指令</h3>
          <div className="toolbar">
            <input
              value={ws.message}
              onChange={(e) => ws.setMessage(e.target.value)}
              placeholder="例如：把本周经验整理进 MEMORY.md"
              style={{ flex: 1 }}
            />
            <button
              className="primary"
              disabled={!ws.message.trim()}
              onClick={async () => {
                try {
                  await api.sendRoleMessage(current.slug, ws.message.trim());
                  ws.setMessage("");
                } catch (e) {
                  ws.setError(String(e));
                }
              }}
            >发送并唤醒</button>
          </div>
        </div>
      )}
      {ws.tab === "catalog" && (
        <div>
          <div className="catalog-summary">
            <span>技能 <strong>{ws.selSkills.length}</strong> / {ws.catalog?.skills.length ?? 0}</span>
            <span>MCP <strong>{ws.selMcp.length}</strong> / {ws.catalog?.mcp_servers.length ?? 0}</span>
            {ws.roleRuntimeId && <span className="muted">来源：{ws.roleRuntimeId}</span>}
          </div>
          <p className="muted">
            默认全部不勾选；选择按角色独立保存，互不影响。
            {!ws.roleRuntimeId && " 请先在「运行时」tab 绑定运行时。"}
          </p>
          {ws.catalogLoading ? (
            <p className="muted">加载中…</p>
          ) : !ws.catalog ? (
            <p className="muted">请先在「运行时」tab 绑定运行时，或该运行时没有可用的 skill/MCP 目录。</p>
          ) : (
            <>
              <section className="catalog-section">
                <div className="catalog-section-head">
                  <div>
                    <h3>技能</h3>
                    <span className="muted">Skill · {ws.catalog.skills.length} 项</span>
                  </div>
                  <span className="catalog-selected">{ws.selSkills.length} 已选</span>
                </div>
                {ws.catalog.skills.length === 0 ? (
                  <p className="muted">该运行时无可用技能。</p>
                ) : (
                  <div className="catalog-grid">
                    {ws.catalog.skills.map((s) => {
                      const desc = (s.description || "")
                        .replace(/^[\s|>·—–_-]+|[\s|>·—–_-]+$/g, "");
                      return (
                        <label
                          key={s.name}
                          className={`catalog-card ${ws.selSkills.includes(s.name) ? "selected" : ""}`}
                        >
                          <input
                            type="checkbox"
                            checked={ws.selSkills.includes(s.name)}
                            onChange={() => ws.toggleSel(ws.selSkills, s.name, ws.setSelSkills)}
                          />
                          <span className="catalog-card-body">
                            <span className="catalog-card-name">{s.name}</span>
                            {desc && (
                              <span className="catalog-card-desc" title={s.description ?? undefined}>
                                {desc}
                              </span>
                            )}
                          </span>
                        </label>
                      );
                    })}
                  </div>
                )}
              </section>

              <section className="catalog-section">
                <div className="catalog-section-head">
                  <div>
                    <h3>MCP 服务器</h3>
                    <span className="muted">Model Context Protocol · {ws.catalog.mcp_servers.length} 项</span>
                  </div>
                  <span className="catalog-selected">{ws.selMcp.length} 已选</span>
                </div>
                {ws.catalog.mcp_servers.length === 0 ? (
                  <p className="muted">该运行时无 MCP 服务器。</p>
                ) : (
                  <div className="catalog-grid catalog-grid-mcp">
                    {ws.catalog.mcp_servers.map((m) => (
                      <label
                        key={m.name}
                        className={`catalog-card catalog-card-mcp ${ws.selMcp.includes(m.name) ? "selected" : ""}`}
                      >
                        <input
                          type="checkbox"
                          checked={ws.selMcp.includes(m.name)}
                          onChange={() => ws.toggleSel(ws.selMcp, m.name, ws.setSelMcp)}
                        />
                        <span className="catalog-card-body">
                          <span className="catalog-card-head">
                            <span className="catalog-card-name">{m.name}</span>
                            <span className="catalog-card-tag">MCP</span>
                          </span>
                          <span className="catalog-card-desc" title={m.description || undefined}>
                            {m.description || m.hint || ""}
                          </span>
                        </span>
                      </label>
                    ))}
                  </div>
                )}
              </section>

              <div className="toolbar catalog-actions">
                <span className="muted">
                  已选 {ws.selSkills.length} 个技能 · {ws.selMcp.length} 个 MCP
                </span>
                <button onClick={ws.selectAllCatalog}>全选</button>
                <button onClick={ws.clearCatalog}>全部不选</button>
                <button className="primary" onClick={ws.saveCatalog}>保存选择</button>
              </div>
            </>
          )}
        </div>
      )}
      {ws.tab === "runtime" && (
        <div>
          <h3>绑定运行时</h3>
          <p className="muted">角色执行与生成画像共用运行时。模型选择仅影响新启动的角色进程。已固定角色版本的工作流继续使用原配置。</p>
          <div className="toolbar runtime-binding">
            <select aria-label="绑定运行时" value={ws.roleRuntimeId} onChange={(e) => { ws.setRoleRuntimeId(e.target.value); ws.setRoleModel(""); }}>
              {ws.runtimes.length === 0 && <option value="">（无可用运行时）</option>}
              {ws.roleRuntimeId && !ws.runtimes.some((r) => r.id === ws.roleRuntimeId) && (
                <option value={ws.roleRuntimeId}>{ws.roleRuntimeId}（未注册）</option>
              )}
              {ws.runtimes.map((r) => (
                <option key={r.id} value={r.id}>{r.display_name} · {r.status}</option>
              ))}
            </select>
            {["claude-code", "codex-cli", "gemini-cli"].includes(ws.roleRuntimeId) &&
              <RoleModelSelect key={JSON.stringify([ws.selected, ws.roleRuntimeId])}
                runtime={ws.roleRuntimeId} value={ws.roleModel} onChange={ws.setRoleModel} />}
            <select aria-label="思考强度" value={ws.roleEffort} onChange={(e) => ws.setRoleEffort(e.target.value)}>
              <option value="low">思考强度：低</option>
              <option value="medium">思考强度：中</option>
              <option value="high">思考强度：高</option>
              <option value="max">思考强度：最高</option>
            </select>
            <button className="primary" onClick={ws.saveRuntime} disabled={!ws.roleRuntimeId}>保存运行时设置</button>
          </div>
          <p className="muted">
            使用版本快照时，请在 <button className="small" onClick={() => ws.setTab("basic")}>基本 · 角色空间</button> 发布当前内容。
          </p>
          <p className="muted">
            思考强度对应 Claude Code 的 <code>--effort</code> 参数，控制角色每次运行时的
            reasoning effort。Cindy 默认“最高”，其他角色默认“高”；不支持 effort 的运行时忽略该值。
          </p>
          <section className="role-info-card">
            <div className="role-info-grid">
              <div className="role-info-item">
                <span>当前运行时</span>
                <code>{ws.currentRuntime}</code>
              </div>
              <div className="role-info-item">
                <span>角色模型</span><code>{ws.projection.runtime?.model || "跟随运行时"}</code>
              </div>
              <div className="role-info-item">
                <span>当前思考强度</span>
                <code>{EFFORT_LABELS[String(ws.projection.runtime?.effort || "high")] || "高"}</code>
              </div>
            </div>
          </section>

          <h3 style={{ marginTop: 16 }}>会话上下文</h3>
          <p className="muted">
            执行失败/挂起后，如果怀疑上下文已污染，先重置会话再重新启动；MEMORY.md 与 notes 会保留。
          </p>
          <div className="toolbar">
            <button
              className="danger"
              onClick={async () => {
                const ok = await confirmDialog({
                  title: "重置 Agent 会话？",
                  message: "会终止该角色的常驻进程并丢弃当前对话上下文，"
                    + "保留 MEMORY.md 与 notes。",
                  confirmLabel: "重置会话",
                  danger: true,
                });
                if (!ok) return;
                try {
                  await api.resetRoleSession(current.slug);
                  ws.setError(null);
                  await ws.refresh();
                } catch (e) {
                  ws.setError(String(e));
                }
              }}
            >重置 Agent 会话</button>
          </div>
        </div>
      )}
    </>
  );
}
