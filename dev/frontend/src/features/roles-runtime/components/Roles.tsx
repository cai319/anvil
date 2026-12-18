import { isOnboardingRole } from "../../../app/api";
import { Icon } from "../../../shared/ui/Icon";
import { RoleAvatar } from "../../../shared/ui/RoleAvatar";
import { EmptyState, InlineNotice, LoadingState, PageHeader } from "../../../shared/ui/ui";
import { loadPhase } from "../../../shared/data/loadState";
import { RoleAvatarDialog, RoleCreateDialog } from "./roles/RolesDialogs";
import { RolesEditor } from "./roles/RolesEditor";
import { RolesInspector } from "./roles/RolesInspector";
import { SLUG_RE, TABS } from "./roles/roleView";
import { useRolesWorkspace } from "./roles/useRolesWorkspace";

export function Roles() {
  const ws = useRolesWorkspace();
  const phase = loadPhase({ loaded: ws.rolesLoaded, error: ws.error, count: ws.roles.length });

  return (
    <div className="roles roles-page">
      <PageHeader
        kicker="CREW WORKSHOP"
        title="角色工坊"
        subtitle={`${ws.roles.length} 个角色`}
        actions={(
          <button type="button" className="primary" onClick={() => ws.setCreateOpen(true)}>
            <Icon name="plus" /> 新建角色
          </button>
        )}
      />
      {ws.error && !ws.createOpen && <p className="error">{ws.error}</p>}
      {ws.notice && (
        <InlineNotice tone="success" onDismiss={() => ws.setNotice(null)}>
          {ws.notice}
        </InlineNotice>
      )}

      <RoleCreateDialog ws={ws} />

      <div className="roles-layout">
        <ul className="roles-list role-cards">
          {phase === "loading" && <li><LoadingState label="正在加载角色…" /></li>}
          {phase === "empty" && (
            <li>
              <EmptyState icon="users" title="还没有角色"
                hint="点击右上角「新建角色」，或用 AI 生成一个角色。" />
            </li>
          )}
          {ws.roles.map((r) => (
            <li key={r.slug} className={ws.selected === r.slug ? "active" : ""}>
              <a
                href="#"
                className="role-list-main"
                onClick={(e) => { e.preventDefault(); ws.setSelected(r.slug); ws.setTab("basic"); }}
              >
                <RoleAvatar
                  slug={r.slug}
                  name={r.display_name}
                  avatar={r.avatar}
                  color={r.avatar_color}
                  size={40}
                />
                <span className="role-list-text">
                  <span className="role-list-name">{r.display_name}</span>
                  <span className="role-list-sub">
                    <span className="role-list-slug">{r.slug}</span>
                    {isOnboardingRole(r) && <span className="badge badge-in_progress" title="默认助理，不可删除">默认助理</span>}
                    {!isOnboardingRole(r) && !SLUG_RE.test(r.slug) && (
                      <span className="badge wf-gate" title="slug 含中文/非法字符，建议删除并重建">slug 不合规</span>
                    )}
                  </span>
                </span>
              </a>
              {!isOnboardingRole(r) && (
                <button
                  type="button"
                  onClick={() => ws.remove(r)}
                  className="danger role-delete-btn"
                  aria-label={`删除角色 ${r.display_name}`}
                  title={`删除 ${r.display_name}`}
                >删</button>
              )}
            </li>
          ))}
        </ul>

        <div className="roles-detail">
          {!ws.current ? (
            phase === "loading" ? (
              <LoadingState label="正在加载角色…" />
            ) : phase === "empty" ? (
              <EmptyState icon="users" title="还没有角色" hint="从右上角新建角色开始。" />
            ) : (
              <p className="muted">选择左侧角色查看详情。</p>
            )
          ) : (
            <>
              <div className="role-detail-head">
                <button
                  type="button"
                  className="role-detail-avatar"
                  onClick={() => ws.setAvatarOpen(true)}
                  aria-label="更换角色头像"
                  title="更换头像"
                >
                  <RoleAvatar
                    slug={ws.current.slug}
                    name={ws.current.display_name}
                    avatar={ws.current.avatar}
                    color={ws.current.avatar_color}
                    size={52}
                  />
                </button>
                <div className="role-detail-title">
                  <h2>{ws.current.display_name}</h2>
                  <span className="mono">{ws.current.slug}</span>
                </div>
              </div>
              <div className="tabs" role="tablist" aria-label="角色页签">
                {TABS.map((t) => (
                  <button key={t.key} role="tab" aria-selected={ws.tab === t.key}
                    className={ws.tab === t.key ? "active" : ""} onClick={() => ws.setTab(t.key)}>
                    {t.label}
                  </button>
                ))}
              </div>

              <div className="role-detail-body">
                <RolesInspector ws={ws} />
                <RolesEditor ws={ws} />
              </div>
            </>
          )}
        </div>
      </div>

      <RoleAvatarDialog ws={ws} />
    </div>
  );
}
