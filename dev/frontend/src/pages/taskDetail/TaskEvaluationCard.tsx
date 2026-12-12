import { useCallback, useEffect, useState } from "react";
import {
  api, type Role, type RoleEvaluation, type TaskEvaluations,
} from "../../api/client";
import { Icon } from "../../components/Icon";
import { RoleAvatar } from "../../components/RoleAvatar";
import {
  confidenceDisplay, dimensionRows, evidenceItems, insufficientReasons,
  policyKindLabel, roleEvaluationUiEnabled, scoreDisplay,
  type DimensionRow, type EvidenceItem,
} from "../../evaluationView";

const DIMENSION_COLUMNS = [
  "维度", "原始值", "归一化", "权重", "贡献",
] as const;

function percent(value: number): string {
  return `${Math.round(value * 100)}%`;
}

function number(value: number): string {
  return value.toFixed(2);
}

function DimensionTable({ rows }: { rows: DimensionRow[] }) {
  return (
    <table className="eval-dim-table">
      <thead>
        <tr>{DIMENSION_COLUMNS.map((column) => <th key={column}>{column}</th>)}</tr>
      </thead>
      <tbody>
        {rows.map((row) => (
          <tr key={row.name}>
            <td>{row.label}</td>
            <td className="mono">{number(row.raw)}</td>
            <td className="mono">{number(row.normalized)}</td>
            <td className="mono">{percent(row.weight)}</td>
            <td className="mono">{number(row.contribution)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function EvidenceList({ items }: { items: EvidenceItem[] }) {
  if (items.length === 0) return null;
  return (
    <div className="eval-evidence">
      <span className="eval-section-label">证据</span>
      <div className="eval-evidence-items">
        {items.map((item) => item.href ? (
          <a key={item.key} className={`eval-evidence-chip is-${item.kind}`}
            href={item.href}>
            <Icon name="external-link" size={11} /> {item.label}
          </a>
        ) : (
          <span key={item.key} className={`eval-evidence-chip is-${item.kind}`}>
            {item.label}
          </span>
        ))}
      </div>
    </div>
  );
}

/** The row lives in its own component so the card body stays readable. */
function EvaluationRow({
  taskId, evaluation, role,
}: {
  taskId: string;
  evaluation: RoleEvaluation;
  role: Role | undefined;
}) {
  const score = scoreDisplay(evaluation);
  const confidence = confidenceDisplay(evaluation);
  const dimensions = dimensionRows(evaluation.breakdown);
  const reasons = insufficientReasons(evaluation);
  const evidence = evidenceItems(evaluation, taskId);
  const hasDetails = dimensions.length > 0
    || evidence.length > 0 || reasons.length > 0;

  return (
    <li className={`eval-row${score.insufficient ? " is-insufficient" : ""}`}>
      <div className="eval-role">
        <RoleAvatar
          slug={evaluation.role_slug}
          name={role?.display_name ?? evaluation.role_slug}
          avatar={role?.avatar}
          color={role?.avatar_color}
          size={30}
        />
        <span className="eval-role-text">
          <span className="eval-role-name">
            {role?.display_name ?? evaluation.role_slug}
          </span>
          <span className="muted eval-role-slug">{evaluation.role_slug}</span>
        </span>
      </div>

      <div className="eval-metrics">
        <span className={`eval-score${score.insufficient ? " is-insufficient" : ""}`}>
          {score.text}
          {score.suffix && <span className="eval-score-suffix">{score.suffix}</span>}
        </span>
        {!score.insufficient && (
          <span className={`eval-confidence${confidence.low ? " is-low" : ""}`}>
            {confidence.label} {confidence.percent}%
          </span>
        )}
        <span className="chip eval-policy">{policyKindLabel(evaluation.policy_kind)}</span>
      </div>

      {score.insufficient && (
        <p className="eval-insufficient-reason">
          {reasons.length > 0
            ? reasons.join("；")
            : "没有可归因的执行证据，不参与评分。"}
        </p>
      )}

      {hasDetails && (
        <details className="eval-breakdown">
          <summary>
            <Icon name="chevron-right" size={12} />
            {score.insufficient ? "证据说明" : "评分明细与证据"}
          </summary>
          <div className="eval-breakdown-body">
            {dimensions.length > 0 && <DimensionTable rows={dimensions} />}
            <EvidenceList items={evidence} />
          </div>
        </details>
      )}
    </li>
  );
}

/**
 * 只读「执行评分」卡片（REE-READ-5 / REE-SHADOW-2）。
 *
 * 仅在运行时开关 ROLE_EVALUATION_UI 开启时渲染；关闭时不请求评分、不改变
 * 页面。卡片只展示系统分与证据，没有人工校准入口，也不做角色排名。
 */
export function TaskEvaluationCard({
  taskId, roles,
}: {
  taskId: string;
  roles: Role[];
}) {
  const [uiEnabled, setUiEnabled] = useState<boolean | null>(null);
  const [data, setData] = useState<TaskEvaluations | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    api.listFeatureFlags()
      .then((result) => {
        if (!cancelled) setUiEnabled(roleEvaluationUiEnabled(result.flags));
      })
      .catch(() => {
        // Flag lookup failed: stay off rather than exposing an unrequested UI.
        if (!cancelled) setUiEnabled(false);
      });
    return () => { cancelled = true; };
  }, []);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      setData(await api.getTaskEvaluations(taskId));
    } catch (e) {
      setError(String(e));
    } finally {
      setLoading(false);
    }
  }, [taskId]);

  useEffect(() => {
    if (uiEnabled !== true) return;
    void load();
  }, [uiEnabled, load]);

  // Loading the flag or the flag being off renders nothing (page unchanged).
  if (uiEnabled !== true) return null;

  const evaluations = data?.evaluations ?? [];
  const roleBySlug = new Map(roles.map((role) => [role.slug, role]));
  const insufficient = evaluations.filter(
    (evaluation) => scoreDisplay(evaluation).insufficient).length;

  return (
    <section className="eval-card" aria-label="执行评分">
      <header className="eval-card-head">
        <div className="eval-card-title">
          <span className="eval-kicker">ROLE EVALUATION</span>
          <h2><Icon name="anvil" size={17} /> 执行评分</h2>
          <p className="muted">
            系统按确定性策略为各角色自己的执行环节评分；只读展示，不提供人工校准，也不影响任务状态与评审。
          </p>
        </div>
        {data && evaluations.length > 0 && (
          <span className="eval-count">
            {evaluations.length} 个角色
            {insufficient > 0 ? ` · ${insufficient} 个证据不足` : ""}
          </span>
        )}
      </header>

      {error && <p className="error eval-error">{error} <button className="small" onClick={() => void load()}>重试</button></p>}
      {loading && !data && <p className="muted eval-loading">评分加载中…</p>}
      {!loading && !error && data && evaluations.length === 0 && (
        <div className="eval-empty">
          <p>暂无系统评分。</p>
          <span className="muted">
            {data.enabled
              ? "本任务终态事件还没有产生可评分的角色证据。"
              : "评分计算未开启；已有历史评分仍可读取。"}
          </span>
        </div>
      )}

      {evaluations.length > 0 && (
        <ul className="eval-list">
          {evaluations.map((evaluation) => (
            <EvaluationRow
              key={evaluation.evaluation_id}
              taskId={taskId}
              evaluation={evaluation}
              role={roleBySlug.get(evaluation.role_slug)}
            />
          ))}
        </ul>
      )}
    </section>
  );
}
