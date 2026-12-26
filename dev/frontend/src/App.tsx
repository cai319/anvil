import { lazy, Suspense, useEffect, useRef, useState } from "react";
import {
  api, getSessionToken, getSseStatus, hasRejectedSession, setSessionToken,
  subscribeSseStatus, subscribeUnauthorized,
} from "./app/api";
import { queries } from "./app/queries";
import { bucketCounts } from "./features/inbox/model/inboxLayout";
import { describeSseStatus, type SseStatus } from "./shared/live/sseState";
import { useLiveRefresh } from "./shared/live/useLiveRefresh";
import { installLinkInterceptor, setRouteListener } from "./router";
import { APP_VERSION } from "./version";
import { Icon, type IconName } from "./shared/ui/Icon";
import { ErrorBoundary } from "./shared/ui/ErrorBoundary";
import { DialogHost } from "./shared/ui/dialogs";
import { AppearanceSettings, useAppearance } from "./shared/ui/AppearanceSettings";
import { TokenResetDialog } from "./shared/ui/TokenResetDialog";

// 路由级懒加载：首屏只加载外壳；页面与 React Flow 等重依赖按需下载。
const ActivityHistory = lazy(() => import("./pages/ActivityHistory")
  .then((m) => ({ default: m.ActivityHistory })));
const AgentSessions = lazy(() => import("./features/roles-runtime/components/AgentSessions")
  .then((m) => ({ default: m.AgentSessions })));
const Channels = lazy(() => import("./pages/Channels")
  .then((m) => ({ default: m.Channels })));
const WorkflowTemplates = lazy(() => import("./features/templates/components/WorkflowTemplates")
  .then((m) => ({ default: m.WorkflowTemplates })));
const Governance = lazy(() => import("./pages/Governance")
  .then((m) => ({ default: m.Governance })));
const Inbox = lazy(() => import("./features/inbox/components/Inbox")
  .then((m) => ({ default: m.Inbox })));
const Knowledge = lazy(() => import("./features/knowledge/components/Knowledge")
  .then((m) => ({ default: m.Knowledge })));
const Lobby = lazy(() => import("./features/tasks/components/Lobby")
  .then((m) => ({ default: m.Lobby })));
const Reminders = lazy(() => import("./pages/Reminders")
  .then((m) => ({ default: m.Reminders })));
const Roles = lazy(() => import("./features/roles-runtime/components/Roles")
  .then((m) => ({ default: m.Roles })));
const Runtimes = lazy(() => import("./features/roles-runtime/components/Runtimes")
  .then((m) => ({ default: m.Runtimes })));
const RunSession = lazy(() => import("./features/roles-runtime/components/RunSession")
  .then((m) => ({ default: m.RunSession })));
const TaskDetail = lazy(() => import("./features/tasks/components/TaskDetail")
  .then((m) => ({ default: m.TaskDetail })));
const Tooling = lazy(() => import("./pages/Tooling")
  .then((m) => ({ default: m.Tooling })));
const ExecutionDossier = lazy(() => import("./features/tasks/components/ExecutionDossier")
  .then((m) => ({ default: m.ExecutionDossier })));
const TaskReplay = lazy(() => import("./features/tasks/components/TaskReplay")
  .then((m) => ({ default: m.TaskReplay })));

type Route =
  | { page: "lobby" }
  | { page: "inbox" }
  | { page: "activity" }
  | { page: "templates" }
  | { page: "channels" }
  | { page: "roles" }
  | { page: "runtimes" }
  | { page: "governance" }
  | { page: "reminders" }
  | { page: "knowledge" }
  | { page: "tooling" }
  | { page: "task"; id: string }
  | { page: "replay"; id: string }
  | { page: "dossier"; id: string }
  | { page: "agent"; slug: string }
  | { page: "run"; id: string };

const NAV_GROUPS = [
  {
    label: "工作台",
    items: [
      { href: "/inbox", label: "收件箱", icon: "inbox" },
      { href: "/", label: "任务大厅", icon: "dashboard" },
      { href: "/templates", label: "工作流模板", icon: "git-branch" },
      { href: "/channels", label: "频道", icon: "hash" },
      { href: "/activity", label: "运行日志", icon: "clock" },
    ],
  },
  {
    label: "角色与知识",
    items: [
      { href: "/roles", label: "角色工坊", icon: "users" },
      { href: "/runtimes", label: "运行时", icon: "cpu" },
      { href: "/knowledge", label: "知识库", icon: "book" },
      { href: "/reminders", label: "提醒", icon: "bell" },
    ],
  },
  {
    label: "系统",
    items: [
      { href: "/tooling", label: "工具", icon: "wrench" },
      { href: "/governance", label: "治理", icon: "shield" },
    ],
  },
] as const satisfies ReadonlyArray<{
  label: string;
  items: ReadonlyArray<{ href: string; label: string; icon: IconName }>;
}>;

const PAGE_TITLE: Record<Route["page"], string> = {
  lobby: "任务大厅",
  inbox: "收件箱",
  activity: "运行日志",
  templates: "工作流模板",
  channels: "频道",
  roles: "角色工坊",
  runtimes: "运行时",
  governance: "治理",
  reminders: "提醒",
  knowledge: "知识库",
  tooling: "工具",
  task: "任务详情",
  replay: "任务回放",
  dossier: "执行档案",
  agent: "角色会话",
  run: "运行详情",
};

const SIDEBAR_KEY = "anvil.sidebar.collapsed";

function initialSidebarCollapsed(): boolean {
  try {
    return localStorage.getItem(SIDEBAR_KEY) === "1";
  } catch {
    return false;
  }
}

function parseRoute(rawPath: string): Route {
  // 深链可能带 query/hash（如 /tasks/T1?tab=findings&finding=F1）；路由只看 pathname。
  const path = rawPath.split("?")[0].split("#")[0];
  if (path.startsWith("/inbox")) return { page: "inbox" };
  if (path.startsWith("/activity")) return { page: "activity" };
  if (path.startsWith("/templates")) return { page: "templates" };
  if (path.startsWith("/channels")) return { page: "channels" };
  if (path.startsWith("/roles")) return { page: "roles" };
  if (path.startsWith("/runtimes")) return { page: "runtimes" };
  if (path.startsWith("/governance")) return { page: "governance" };
  if (path.startsWith("/reminders")) return { page: "reminders" };
  if (path.startsWith("/knowledge")) return { page: "knowledge" };
  if (path.startsWith("/tooling")) return { page: "tooling" };
  const rp = path.match(/^\/tasks\/([^/]+)\/replay$/);
  if (rp) return { page: "replay", id: decodeURIComponent(rp[1]) };
  const d = path.match(/^\/tasks\/([^/]+)\/dossier$/);
  if (d) return { page: "dossier", id: decodeURIComponent(d[1]) };
  const m = path.match(/^\/tasks\/([^/]+)$/);
  if (m) return { page: "task", id: decodeURIComponent(m[1]) };
  const a = path.match(/^\/agents\/([^/]+)$/);
  if (a) return { page: "agent", slug: decodeURIComponent(a[1]) };
  const r = path.match(/^\/runs\/([^/]+)$/);
  if (r) return { page: "run", id: decodeURIComponent(r[1]) };
  return { page: "lobby" };
}

function activeHref(route: Route): string {
  if (route.page === "task" || route.page === "run"
    || route.page === "dossier" || route.page === "replay") return "/";
  if (route.page === "agent") return "/roles";
  return route.page === "lobby" ? "/" : `/${route.page}`;
}

function useRoute(): { route: Route; navKey: number } {
  const [loc, setLoc] = useState({ path: window.location.pathname, key: 0 });

  useEffect(() => {
    setRouteListener((path: string) => setLoc((l) => ({ path, key: l.key + 1 })));
    const onPop = () => setLoc((l) => ({ path: window.location.pathname, key: l.key + 1 }));
    window.addEventListener("popstate", onPop);
    const uninstall = installLinkInterceptor();
    return () => {
      setRouteListener(null);
      window.removeEventListener("popstate", onPop);
      uninstall();
    };
  }, []);

  return { route: parseRoute(loc.path), navKey: loc.key };
}

function fmtTokens(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(2)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}k`;
  return String(n);
}

function TopStatus() {
  const [frozen, setFrozen] = useState(false);
  const [showReset, setShowReset] = useState(false);
  const [tokens, setTokens] = useState<{ total: number; input: number; output: number } | null>(null);

  const refresh = () => {
    queries.freeze().then((f) => setFrozen(f.frozen)).catch(() => {});
    queries.tokens().then((t) => setTokens({
      total: t.total_tokens, input: t.input_tokens, output: t.output_tokens,
    })).catch(() => {});
  };

  useLiveRefresh(refresh, {
    topics: ["task", "tick"],
    tickMinGapMs: 15_000,
    pollMs: 60_000,
  });

  const toggle = async () => {
    try {
      const r = frozen ? await api.resumeAll() : await api.freezeAll();
      setFrozen(r.frozen);
    } catch {
      // ignore
    }
  };

  return (
    <>
      <button
        onClick={toggle}
        className={frozen ? "danger small" : "small"}
        title={frozen ? "解除全场冻结" : "全场冻结"}
      >
        {frozen ? "已冻结 · 点击解除" : "全场冻结"}
      </button>
      <button
        type="button"
        className="chip token-chip"
        title="累计 Token 消耗（输入含 cache；点击清零计数，需要二次确认）"
        aria-label="Token 累计计数，点击清零"
        onClick={() => setShowReset(true)}
      >
        Token {tokens == null ? "—" : fmtTokens(tokens.total)}
        {tokens && (
          <span className="muted">
            （入 {fmtTokens(tokens.input)} / 出 {fmtTokens(tokens.output)}）
          </span>
        )}
      </button>
      {showReset && (
        <TokenResetDialog
          currentTotal={tokens?.total ?? null}
          onClose={() => setShowReset(false)}
          onConfirmed={refresh}
        />
      )}
    </>
  );
}

function InboxBadge() {
  const [count, setCount] = useState(0);
  // 收件箱计数由 task/proposal 事件即时驱动；30s 轮询兜底漏事件/断线。
  // 主待办徽章只统计主决策桶；问题板确认由前端按 items bucket 单独派生。
  useLiveRefresh(
    () => queries.inbox().then((b) => setCount(bucketCounts(b.items).all))
      .catch(() => {}),
    { topics: ["task", "proposal"], pollMs: 30_000 },
  );
  if (!count) return null;
  return <span className="nav-badge">{count}</span>;
}

function TokenGate({ onSaved, expired = false }: {
  onSaved: () => void;
  expired?: boolean;
}) {
  const [value, setValue] = useState("");
  const [error, setError] = useState<string | null>(null);
  const save = () => {
    const token = value.trim();
    if (!token) {
      setError("请粘贴后端生成的 human token");
      return;
    }
    setSessionToken(token);
    onSaved();
    window.location.reload();
  };
  return (
    <div className="session" style={{ maxWidth: 640, margin: "12vh auto" }}>
      <div className="card">
        <h1>连接 Anvil</h1>
        {expired && (
          <p className="error" role="alert" data-testid="token-expired">
            后端 token 已更新或当前 token 已失效，请重新输入 Human token。
          </p>
        )}
        <p className="muted">
          首次使用需要人类 token。它由后端启动时生成，默认在数据目录的
          <code> auth-token</code> 文件中（或由 <code>ANVIL_AUTH_TOKEN</code>  显式指定）。Agent 运行 token 不能用于此页面。
        </p>
        <label className="field">
          <span>Human token</span>
          <input
            autoFocus
            type="password"
            value={value}
            onChange={(e) => { setValue(e.target.value); setError(null); }}
            onKeyDown={(e) => {
              if (e.nativeEvent.isComposing || e.keyCode === 229) return;
              if (e.key === "Enter") save();
            }}
            placeholder="粘贴 auth-token 内容"
          />
        </label>
        {error && <p className="error">{error}</p>}
        <div className="card-actions">
          <button className="primary" onClick={save} disabled={!value.trim()}>保存并连接</button>
        </div>
      </div>
    </div>
  );
}

export default function App() {
  const { route, navKey } = useRoute();
  const [authenticated, setAuthenticated] = useState(
    () => Boolean(getSessionToken()) && !hasRejectedSession());
  const [authExpired, setAuthExpired] = useState(() => hasRejectedSession());
  const appearance = useAppearance();
  const [sidebarCollapsed, setSidebarCollapsed] = useState(initialSidebarCollapsed);
  const [drawerOpen, setDrawerOpen] = useState(false);
  const menuRef = useRef<HTMLButtonElement>(null);
  const sidebarRef = useRef<HTMLElement>(null);
  const mainRef = useRef<HTMLElement>(null);
  const appMainRef = useRef<HTMLDivElement>(null);
  const firstRoute = useRef(true);
  const [sse, setSse] = useState<SseStatus>(() => getSseStatus());
  const [sseRecovered, setSseRecovered] = useState(false);
  const sseWasDegraded = useRef(false);

  // 401：后端判定 token 失效（常见于后端升级换了 auth-token），清 token
  // 并立即回到 TokenGate 让用户重新输入；subscribe 会补发注册前的首个 401。
  useEffect(() => subscribeUnauthorized(() => {
    setAuthExpired(true);
    setAuthenticated(false);
  }), []);

  useEffect(() => subscribeSseStatus(setSse), []);

  const sseNotice = describeSseStatus(sse);
  useEffect(() => {
    const degraded = sseNotice !== null;
    const wasDegraded = sseWasDegraded.current;
    sseWasDegraded.current = degraded;
    if (wasDegraded && !degraded) {
      // 重连成功后短暂提示，随后淡出。
      setSseRecovered(true);
      const timer = window.setTimeout(() => setSseRecovered(false), 3_000);
      return () => window.clearTimeout(timer);
    }
  }, [sseNotice]);

  useEffect(() => {
    try {
      localStorage.setItem(SIDEBAR_KEY, sidebarCollapsed ? "1" : "0");
    } catch {
      // ignore
    }
  }, [sidebarCollapsed]);

  useEffect(() => {
    setDrawerOpen(false);
  }, [navKey]);

  // 路由切换：内容区回到顶部并把焦点交给主内容，避免新页面停在旧滚动位置。
  useEffect(() => {
    if (firstRoute.current) { firstRoute.current = false; return; }
    const main = mainRef.current;
    if (!main) return;
    main.scrollTop = 0;
    main.focus({ preventScroll: true });
  }, [navKey]);

  // 移动抽屉：关闭时侧栏不可聚焦；打开时背景不可聚焦。
  useEffect(() => {
    const mq = window.matchMedia("(max-width: 899px)");
    const apply = () => {
      const mobile = mq.matches;
      sidebarRef.current?.toggleAttribute("inert", mobile && !drawerOpen);
      appMainRef.current?.toggleAttribute("inert", mobile && drawerOpen);
    };
    apply();
    mq.addEventListener("change", apply);
    return () => mq.removeEventListener("change", apply);
  }, [drawerOpen]);

  useEffect(() => {
    // 浏览器标签页标题始终带版本号（静态 index.html 只是首屏兜底）。
    document.title = `Anvil ${APP_VERSION} — ${PAGE_TITLE[route.page]}`;
  }, [route.page]);

  useEffect(() => {
    if (!drawerOpen) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      setDrawerOpen(false);
      menuRef.current?.focus();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [drawerOpen]);

  if (!authenticated) {
    return (
      <TokenGate
        expired={authExpired}
        onSaved={() => {
          setAuthExpired(false);
          setAuthenticated(true);
        }}
      />
    );
  }

  const active = activeHref(route);
  const pageKey = `${navKey}`;

  return (
    <div
      data-appearance={appearance.mode}
      className={`app-shell ${sidebarCollapsed ? "sidebar-collapsed" : ""} ${drawerOpen ? "drawer-open" : ""}`}
    >
      <a className="skip-link" href="#main-content">跳到主要内容</a>
      <aside id="app-sidebar" className="sidebar" aria-label="主导航" ref={sidebarRef}
        role={drawerOpen ? "dialog" : undefined}
        aria-modal={drawerOpen ? true : undefined}>
        <a href="/" className="brand"
          title="开发者：ikaruga 00818083 供平台安全测试内部使用"
          onClick={() => setDrawerOpen(false)}>
          <span className="dot" />
          <span className="brand-name">Anvil</span>
          <span className="brand-version"
            title="开发者：ikaruga 00818083 供平台安全测试内部使用">
            {APP_VERSION}
          </span>
        </a>

        <nav className="sidebar-nav">
          {NAV_GROUPS.map((group) => (
            <div className="nav-group" key={group.label}>
              <div className="nav-label">{group.label}</div>
              {group.items.map((item) => (
                <a
                  key={item.href}
                  href={item.href}
                  className={`nav-item ${active === item.href ? "active" : ""}`}
                  title={item.label}
                  aria-label={item.label}
                  data-label={item.label}
                  aria-current={active === item.href ? "page" : undefined}
                  onClick={() => setDrawerOpen(false)}
                >
                  <span className="nav-icon" aria-hidden="true"><Icon name={item.icon} /></span>
                  <span className="nav-text">{item.label}</span>
                  {item.href === "/inbox" && <InboxBadge />}
                </a>
              ))}
            </div>
          ))}
          <AppearanceSettings {...appearance} />
        </nav>

        <div className="sidebar-foot">
          <div className="sidebar-credit" title="Developed by 基站平台安全测试团队">
            <span className="sidebar-credit-icon" aria-hidden="true">
              <Icon name="anvil" size={16} />
            </span>
            <span className="sidebar-credit-text">
              <span className="sidebar-credit-kicker">Developed by</span>
              <span className="sidebar-credit-org">基站平台安全测试团队</span>
            </span>
          </div>
          <button
            type="button"
            className="rail-btn"
            onClick={() => setSidebarCollapsed((v) => !v)}
            aria-expanded={!sidebarCollapsed}
            aria-label={sidebarCollapsed ? "展开侧栏" : "收起侧栏"}
          >
            <Icon name={sidebarCollapsed ? "chevron-right" : "chevron-left"} />
            <span className="nav-text">{sidebarCollapsed ? "展开侧栏" : "收起侧栏"}</span>
          </button>
        </div>
      </aside>

      <div className="app-main" ref={appMainRef}>
        <header className="app-header">
          <button
            ref={menuRef}
            type="button"
            className="hamburger"
            onClick={() => setDrawerOpen(true)}
            aria-label="打开导航"
            aria-expanded={drawerOpen}
            aria-controls="app-sidebar"
          >
            <Icon name="menu" size={18} />
          </button>
          <div className="page-crumb">
            <span>{PAGE_TITLE[route.page]}</span>
            <span className="muted">/ Anvil</span>
          </div>
          <span className="header-spacer" />
          <TopStatus />
        </header>

        {sse.stalledPhase && (
          <div className="conn-banner warn" role="alert">
            调度器长时间未推进（{sse.stalledPhase}），任务派发和自动恢复可能延迟。
            <a href="/activity">查看运行日志</a>
          </div>
        )}

        {(sseNotice || sseRecovered) && (
          <div className={`conn-banner ${sseNotice ? "warn" : "ok"}`} role="status">
            {sseNotice ?? "实时连接已恢复"}
          </div>
        )}

        <main id="main-content" tabIndex={-1} ref={mainRef}
          className={`content ${route.page === "task" ? "content-task" : route.page === "replay" ? "content-replay" : (route.page === "roles" || route.page === "channels") ? "content-roles" : route.page === "lobby" ? "content-lobby" : route.page === "tooling" ? "content-tooling" : route.page === "governance" ? "content-governance" : route.page === "reminders" ? "content-reminders" : route.page === "knowledge" ? "content-knowledge" : route.page === "templates" ? "content-templates" : ""}`}>
          <ErrorBoundary level="page" resetKey={`${route.page}:${pageKey}`}>
          <Suspense fallback={<p className="muted page-loading" role="status">加载中…</p>}>
          {route.page === "inbox" ? (
            <Inbox key={`inbox-${pageKey}`} />
          ) : route.page === "activity" ? (
            <ActivityHistory key={`activity-${pageKey}`} />
          ) : route.page === "task" ? (
            <TaskDetail key={`task-${route.id}-${pageKey}`} id={route.id} />
          ) : route.page === "replay" ? (
            <TaskReplay key={`replay-${route.id}-${pageKey}`} id={route.id} />
          ) : route.page === "dossier" ? (
            <ExecutionDossier key={`dossier-${route.id}-${pageKey}`} id={route.id} />
          ) : route.page === "agent" ? (
            <AgentSessions key={`agent-${route.slug}-${pageKey}`} slug={route.slug} />
          ) : route.page === "run" ? (
            <RunSession key={`run-${route.id}-${pageKey}`} id={route.id} />
          ) : route.page === "templates" ? (
            <WorkflowTemplates key={`templates-${pageKey}`} />
          ) : route.page === "channels" ? (
            <Channels key={`channels-${pageKey}`} />
          ) : route.page === "roles" ? (
            <Roles key={`roles-${pageKey}`} />
          ) : route.page === "runtimes" ? (
            <Runtimes key={`runtimes-${pageKey}`} />
          ) : route.page === "knowledge" ? (
            <Knowledge key={`knowledge-${pageKey}`} />
          ) : route.page === "reminders" ? (
            <Reminders key={`reminders-${pageKey}`} />
          ) : route.page === "tooling" ? (
            <Tooling key={`tooling-${pageKey}`} />
          ) : route.page === "governance" ? (
            <Governance key={`governance-${pageKey}`} />
          ) : (
            <Lobby appearance={appearance.mode} key={`lobby-${pageKey}`} />
          )}
          </Suspense>
          </ErrorBoundary>
        </main>
      </div>

      <button
        type="button"
        className="drawer-mask"
        aria-label="关闭导航"
        onClick={() => setDrawerOpen(false)}
      />
      <DialogHost />
    </div>
  );
}
