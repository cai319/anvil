import { useCallback, useEffect, useRef, useState } from "react";
import {
  api, type Role, type RoleEvaluation, type TaskEvaluations,
} from "../../../../app/api";
import { Icon } from "../../../../shared/ui/Icon";
import { isAbortError } from "../../../../shared/api/requestControl";
import { createRequestScope } from "../../../../shared/data/requestScope";
import { RoleAvatar } from "../../../../shared/ui/RoleAvatar";
import {
  HUMAN_COMMENT_MAX, HUMAN_SCORE_ANCHORS, annotationSubmission,
  calibrationTaskEligible, confidenceDisplay, dimensionRows, evidenceItems,
  humanDecisionBadge, insufficientReasons, policyKindLabel,
  roleEvaluationCalibrationEnabled, roleEvaluationUiEnabled, scoreDisplay,
  type AnnotationKind, type DimensionRow, type EvidenceItem,
  type HumanDecisionBadge as HumanDecisionBadgeModel,
} from "../../../roles-runtime/model/evaluationView";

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

/** 已完成的人工校准只显示为 passive badge；系统分保持原样（REE-HUMAN-7）。 */
function HumanDecisionLine({ badge }: { badge: HumanDecisionBadgeModel }) {
  return (
    <div className={`eval-human-badge is-${badge.tone}`}>
      <Icon name={badge.tone === "skipped" ? "x" : "check"} size={12} />
      <span className="eval-human-label">{badge.label}</span>
      {badge.scoreText && <span className="eval-human-score">{badge.scoreText}</span>}
      {badge.deltaText && <span className="muted">{badge.deltaText}</span>}
      {badge.comment && (
        <span className="eval-human-comment" title={badge.comment}>
          “{badge.comment}”
        </span>
      )}
    </div>
  );
}

/**
 * 一次性可选校准面板。提交 accepted/adjusted/skipped 后父级重新加载，
 * 下一次访问只显示 badge；不写 HumanTodo、不进入评审、不改任务状态。
 */
function HumanCalibrationPanel({
  evaluation, onChanged,
}: {
  evaluation: RoleEvaluation;
  onChanged: () => Promise<void>;
}) {
  const [open, setOpen] = useState(true);
  const [score, setScore] = useState<number | null>(null);
  const [comment, setComment] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // 证据不足时后端拒绝 accepted；只允许调整或跳过。
  const canAccept = !scoreDisplay(evaluation).insufficient;

  const submit = async (kind: AnnotationKind) => {
    const check = annotationSubmission(
      kind, kind === "adjusted" ? score : null, comment,
      evaluation.system_score);
    if (!check.ok || !check.body) {
      setError(check.error);
      return;
    }
    setBusy(true);
    setError(null);
    try {
      await api.createEvaluationAnnotation(evaluation.evaluation_id, check.body);
      // Keep the panel busy until the read model reflects the decision, so a
      // double click cannot append duplicate annotations.
      await onChanged();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(false);
    }
  };

  if (!open) {
    return (
      <button className="small eval-calibrate-open" onClick={() => setOpen(true)}>
        补充人工校准
      </button>
    );
  }

  return (
    <div className="eval-calibrate">
      <div className="eval-calibrate-head">
        <span className="eval-section-label">人工校准（可选）</span>
        <button className="small" disabled={busy} onClick={() => setOpen(false)}>
          稍后
        </button>
      </div>
      <p className="muted eval-calibrate-hint">
        {canAccept
          ? "采纳系统分、调整为 1–5 分或跳过。人工结果与系统分分离，不改变任务状态，也不进入评审。"
          : "该角色系统分缺失（证据不足），不能采纳；可调整为 1–5 分或跳过，不会写入 0 分。"}
      </p>
      <div className="eval-anchor-row" role="group" aria-label="人工评分 1 到 5">
        {HUMAN_SCORE_ANCHORS.map((anchor) => (
          <button key={anchor.score} type="button"
            className={`eval-anchor${score === anchor.score ? " is-selected" : ""}`}
            aria-pressed={score === anchor.score}
            disabled={busy}
            onClick={() => setScore(anchor.score)}>
            <strong>{anchor.score}</strong>
            <span>{anchor.label}</span>
          </button>
        ))}
      </div>
      <textarea className="eval-comment" rows={2}
        value={comment}
        maxLength={HUMAN_COMMENT_MAX}
        disabled={busy}
        placeholder="可选评论，最多 2000 字"
        onChange={(event) => setComment(event.target.value)} />
      <div className="eval-calibrate-actions">
        {canAccept && (
          <button className="small" disabled={busy}
            onClick={() => void submit("accepted")}>
            <Icon name="check" size={12} /> 采纳系统分
          </button>
        )}
        <button className="small" disabled={busy || score == null}
          onClick={() => void submit("adjusted")}>
          提交调整
        </button>
        <button className="small" disabled={busy}
          onClick={() => void submit("skipped")}>
          跳过
        </button>
        <span className="muted eval-comment-count">
          {comment.length}/{HUMAN_COMMENT_MAX}
        </span>
      </div>
      {error && <p className="error eval-calibrate-error">{error}</p>}
    </div>
  );
}

/** The row lives in its own component so the card body stays readable. */
function EvaluationRow({
  taskId, evaluation, role, calibrationEnabled, onChanged,
}: {
  taskId: string;
  evaluation: RoleEvaluation;
  role: Role | undefined;
  calibrationEnabled: boolean;
  onChanged: () => Promise<void>;
}) {
  const score = scoreDisplay(evaluation);
  const confidence = confidenceDisplay(evaluation);
  const dimensions = dimensionRows(evaluation.breakdown);
  const reasons = insufficientReasons(evaluation);
  const evidence = evidenceItems(evaluation, taskId);
  const humanDecision = humanDecisionBadge(evaluation);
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

      {calibrationEnabled && humanDecision && (
        <HumanDecisionLine badge={humanDecision} />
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

      {calibrationEnabled && !humanDecision && (
        <HumanCalibrationPanel evaluation={evaluation} onChanged={onChanged} />
      )}
    </li>
  );
}

/**
 * 「执行评分」卡片（REE-READ-5）。
 *
 * 卡片本身只在 ROLE_EVALUATION_UI 开启时渲染；人工校准还需
 * ROLE_EVALUATION_HUMAN 开启且任务为 done（closed 不提供入口）。关闭时
 * 不请求隐藏的 UI、不改变页面。只展示系统分与证据，不做角色排名。
 */
export function TaskEvaluationCard({
  taskId, roles, status,
}: {
  taskId: string;
  roles: Role[];
  status: string;
}) {
  const [flags, setFlags] = useState<
    ReadonlyArray<{ key: string; value: boolean }> | null
  >(null);
  const [data, setData] = useState<TaskEvaluations | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [flagsError, setFlagsError] = useState<string | null>(null);
  const flagsScope = useRef(createRequestScope());
  const loadScope = useRef(createRequestScope());

  useEffect(() => {
    const request = flagsScope.current.begin();
    setFlagsError(null);
    api.listFeatureFlags({ signal: request.signal })
      .then((result) => {
        if (!request.isCurrent()) return;
        setFlags(result.flags);
      })
      .catch((err) => {
        if (!request.isCurrent() || isAbortError(err)) return;
        // Flag lookup failed: stay off rather than exposing an unrequested UI,
        // but keep an explicit error instead of silently pretending "off".
        setFlags([]);
        setFlagsError(String(err));
      });
    return () => { flagsScope.current.cancel(); };
  }, []);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    const request = loadScope.current.begin();
    try {
      const result = await api.getTaskEvaluations(taskId, { signal: request.signal });
      if (!request.isCurrent()) return;
      setData(result);
    } catch (e) {
      if (!request.isCurrent() || isAbortError(e)) return;
      setError(String(e));
    } finally {
      if (request.isCurrent()) setLoading(false);
    }
  }, [taskId]);

  const uiEnabled = roleEvaluationUiEnabled(flags);
  // 人工校准同时要求 UI 与 HUMAN 开关、且任务为 done（closed 无入口）。
  const calibrationEnabled = calibrationTaskEligible(status)
    && roleEvaluationCalibrationEnabled(flags);

  useEffect(() => {
    if (!uiEnabled) return;
    void load();
  }, [uiEnabled, load]);

  useEffect(() => () => {
    flagsScope.current.cancel();
    loadScope.current.cancel();
  }, []);

  // Loading the flags, the read-only UI flag being off, or a terminated task
  // renders nothing. Termination is not a completion, so there is no score to
  // show (the backend reports eligible=false and returns no rows).
  if (flagsError && flags === null) {
    return <p className="error eval-error">功能开关加载失败：{flagsError}</p>;
  }
  if (!uiEnabled) return null;
  if (data && data.eligible === false) return null;
  // Do not reserve vertical space while the first read is in flight.
  if (!data && !error) return null;

  const evaluations = data?.evaluations ?? [];
  const roleBySlug = new Map(roles.map((role) => [role.slug, role]));
  const insufficient = evaluations.filter(
    (evaluation) => scoreDisplay(evaluation).insufficient).length;
  const summaryMeta = evaluations.length > 0
    ? `${evaluations.length} 个角色${insufficient > 0 ? ` · ${insufficient} 个证据不足` : ""}`
    : "暂无评分";

  return (
    <details className="eval-card" aria-label="执行评分">
      <summary className="eval-summary">
        <span className="eval-summary-title">
          <Icon name="anvil" size={16} /> 执行评分
        </span>
        <span className="eval-summary-meta">{summaryMeta}</span>
        <span className="eval-summary-hint">查看</span>
      </summary>
      <div className="eval-body">
        <p className="eval-intro muted">
          {calibrationEnabled
            ? "系统按确定性策略为各角色自己的执行环节评分；可补充一次可选人工校准，人工结果与系统分分离，不改变任务状态与评审。"
            : "系统按确定性策略为各角色自己的执行环节评分；只读展示，不提供人工校准，也不影响任务状态与评审。"}
        </p>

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
                calibrationEnabled={calibrationEnabled}
                onChanged={load}
              />
            ))}
          </ul>
        )}
      </div>
    </details>
  );
}
