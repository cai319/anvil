import type { ReactNode } from "react";
import { Icon, type IconName } from "./Icon";

export function PageHeader({
  kicker,
  title,
  subtitle,
  actions,
}: {
  kicker?: string;
  title: ReactNode;
  subtitle?: ReactNode;
  actions?: ReactNode;
}) {
  return (
    <div className="page-header">
      <div className="page-header-main">
        {kicker && <span className="page-kicker">{kicker}</span>}
        <h1 className="page-title">{title}</h1>
        {subtitle && <div className="page-subtitle">{subtitle}</div>}
      </div>
      {actions && <div className="page-actions">{actions}</div>}
    </div>
  );
}

export function EmptyState({
  icon = "inbox",
  title,
  hint,
  action,
  compact = false,
}: {
  icon?: IconName;
  title: ReactNode;
  hint?: ReactNode;
  action?: ReactNode;
  compact?: boolean;
}) {
  return (
    <div className={`empty ${compact ? "is-compact" : ""}`}>
      <div className="empty-icon"><Icon name={icon} size={18} /></div>
      <strong>{title}</strong>
      {hint && <p className="muted">{hint}</p>}
      {action && <div className="empty-action">{action}</div>}
    </div>
  );
}

/** 统一加载态：页面/区块首次加载时使用，避免「暂无」抢先出现。 */
export function LoadingState({ label = "加载中…" }: { label?: string }) {
  return (
    <p className="loading-state" role="status" aria-live="polite">
      <span className="loading-dot" aria-hidden="true" />
      {label}
    </p>
  );
}

/** 行内提示条：成功/警告/错误/信息共用一种视觉，不新增 toast 容器。 */
export function InlineNotice({
  tone = "info",
  children,
  onDismiss,
}: {
  tone?: "success" | "warn" | "error" | "info";
  children: ReactNode;
  onDismiss?: () => void;
}) {
  return (
    <div className={`inline-notice is-${tone}`} role={tone === "error" ? "alert" : "status"}>
      <span className="inline-notice-text">{children}</span>
      {onDismiss && (
        <button type="button" className="inline-notice-close"
          onClick={onDismiss} aria-label="关闭提示" title="关闭提示">
          <Icon name="x" size={12} />
        </button>
      )}
    </div>
  );
}

