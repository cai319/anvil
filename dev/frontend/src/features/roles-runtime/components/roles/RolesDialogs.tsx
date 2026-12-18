import { api } from "../../../../app/api";
import { AvatarPicker } from "../../../../shared/ui/AvatarPicker";
import { Icon } from "../../../../shared/ui/Icon";
import { SLUG_HINT } from "./roleView";
import type { RolesWorkspace } from "./useRolesWorkspace";

/** 新建角色对话框。 */
export function RoleCreateDialog({ ws }: { ws: RolesWorkspace }) {
  return (
    <>
      {ws.createOpen && (
        <div
          className="modal-overlay"
          onMouseDown={(e) => e.target === e.currentTarget && ws.setCreateOpen(false)}
        >
          <div className="modal create-role-modal modal-flex" role="dialog" aria-modal="true" aria-label="新建角色">
            <div className="modal-head">
              <h2>新建角色</h2>
              <button
                type="button"
                className="modal-close"
                onClick={() => ws.setCreateOpen(false)}
                aria-label="关闭"
              ><Icon name="x" size={12} /></button>
            </div>
            <div className="modal-flex-body">
            {ws.error && <p className="error">{ws.error}</p>}
      <section className="create-role-panel">
        <div className="toolbar">
          <input
            value={ws.slug}
            onChange={(e) => ws.setSlug(e.target.value)}
            placeholder="slug（小写字母/数字/-/_）"
            pattern="[a-z0-9][a-z0-9_-]{1,63}"
            maxLength={64}
            autoCapitalize="off"
            autoCorrect="off"
            spellCheck={false}
            title={SLUG_HINT}
            aria-invalid={ws.slugInvalid}
          />
          <input
            value={ws.displayName}
            onChange={(e) => ws.setDisplayName(e.target.value)}
            placeholder="显示名"
          />
          <select
            value={ws.runtimeId}
            onChange={(e) => ws.setRuntimeId(e.target.value)}
            title="角色绑定的运行时"
          >
            {ws.runtimes.length === 0 && <option value="">（无可用运行时）</option>}
            {ws.runtimeId && !ws.runtimes.some((r) => r.id === ws.runtimeId) && (
              <option value={ws.runtimeId}>{ws.runtimeId}（未注册）</option>
            )}
            {ws.runtimes.map((r) => (
              <option key={r.id} value={r.id}>{r.display_name} · {r.status}</option>
            ))}
          </select>
        </div>
        <p className={ws.slugInvalid ? "error role-slug-hint" : "muted role-slug-hint"}>
          {ws.slugInvalid ? SLUG_HINT : "slug：小写字母、数字、-、_，2–64 位；不支持中文/大写/空格。"}
        </p>
        <div className="toolbar">
          <input
            value={ws.autoBrief}
            onChange={(e) => ws.setAutoBrief(e.target.value)}
            onKeyDown={(e) => {
              if (e.nativeEvent.isComposing || e.keyCode === 229) return;
              if (e.key === "Enter") ws.autoCreate();
            }}
            placeholder="一句话描述角色，AI 生成能力与定位后创建：如「负责后端 API、数据库迁移和性能优化」"
            style={{ flex: 1 }}
          />
          <button
            className="primary"
            onClick={ws.autoCreate}
            disabled={ws.autoBusy || !ws.autoBrief.trim() || !ws.runtimeId}
          >
            {ws.autoBusy ? "生成中…" : "AI 生成并创建"}
          </button>
        </div>
        {ws.runtimes.length === 0 && (
          <p className="muted">
            没有可用运行时：请先到「运行时」页扫描，或在角色创建前新增自定义运行时。
          </p>
        )}
        <AvatarPicker
          mode="inline"
          slug={ws.slug || ws.displayName || "new-role"}
          name={ws.displayName || "新角色"}
          value={ws.newAvatar}
          onChange={ws.setNewAvatar}
        />
      </section>
            </div>
        <div className="role-create-footer modal-actions">
          <button type="button" onClick={() => ws.setCreateOpen(false)}>取消</button>
          <button
            type="button"
            className="primary"
            onClick={ws.create}
            disabled={!ws.slug || !ws.displayName || !ws.runtimeId || ws.slugInvalid}
          >
            创建角色
          </button>
        </div>
          </div>
        </div>
      )}
    </>
  );
}

/** 头像选择对话框。 */
export function RoleAvatarDialog({ ws }: { ws: RolesWorkspace }) {
  return (
    <>
      {ws.avatarOpen && ws.current && (
        <AvatarPicker
          mode="modal"
          slug={ws.current.slug}
          name={ws.current.display_name}
          value={ws.current.avatar ?? null}
          onChange={async (value) => {
            try {
              await api.updateRoleAvatar(ws.current!.slug, value);
              await ws.refresh();
              ws.setError(null);
            } catch (e) {
              ws.setError(String(e));
              throw e; // 让 AvatarPicker 保持弹窗打开并显示本地错误
            }
          }}
          onClose={() => ws.setAvatarOpen(false)}
        />
      )}
    </>
  );
}
