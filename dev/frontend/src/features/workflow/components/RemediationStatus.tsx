import type { RemediationView } from "../model/workflowViewModel";

/**
 * #508: automatic evidence/context remediation presentation.
 *
 * Rendered as blue (or green when completed / gray when paused) badges with
 * `data-remediation-*` semantics, never with rework classes or wording. The
 * detail text always exposes the target Slice and next retry time.
 */
export function RemediationBadge({ item }: { item: RemediationView }) {
  return (
    <span
      className={`badge wf-remediation is-${item.status}`}
      data-remediation-kind={item.kind}
      data-remediation-status={item.status}
      data-remediation-round={item.round}
      title={item.title}
    >
      {item.label}
    </span>
  );
}

export function RemediationBadges({
  items,
  showDetail = true,
  className = "",
}: {
  items: ReadonlyArray<RemediationView> | null | undefined;
  showDetail?: boolean;
  className?: string;
}) {
  const views = items ?? [];
  if (views.length === 0) return null;
  return (
    <span
      className={`wf-remediation-group ${className}`.trim()}
      data-remediation-count={views.length}
    >
      {views.map((item) => (
        <span key={item.kind} className="wf-remediation-entry">
          <RemediationBadge item={item} />
          {showDetail && item.detail && (
            <span className="wf-remediation-detail">{item.detail}</span>
          )}
        </span>
      ))}
    </span>
  );
}

export function remediationTitleOf(
  items: ReadonlyArray<RemediationView> | null | undefined,
): string {
  return (items ?? []).map((item) => item.title).join(" · ");
}

export function remediationInlineOf(
  items: ReadonlyArray<RemediationView> | null | undefined,
): string {
  return (items ?? []).map((item) => item.label).join(" / ");
}
