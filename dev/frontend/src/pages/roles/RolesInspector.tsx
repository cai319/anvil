import {
  api,
  type RoleEvaluationAggregate,
  type RoleEvaluationTrendPoint,
  type RoleVersionDiff,
} from "../../api/client";
import { confirmDialog, promptDialog } from "../../components/dialogs";
import { policyKindLabel } from "../../evaluationView";
import { formatDateTime } from "../../time";
import type { RolesWorkspace } from "./useRolesWorkspace";

function VersionDiffSummary({ diff }: { diff: RoleVersionDiff }) {
  const added = diff.files.filter((f) => f.status === "added").length;
  const modified = diff.files.filter((f) => f.status === "modified").length;
  const unchanged = diff.files.filter((f) => f.status === "unchanged").length;
  return (
    <div className="version-diff">
      <p>
        当前 {diff.active_version ? `v${diff.active_version}` : "无 active 版本"}
        {" → "}目标 <strong>v{diff.target_version}</strong>
      </p>
      <div className="version-diff-stats">
        <span>文件：新增 {added} · 修改 {modified} · 未变 {unchanged}</span>
        <span>知识卡：恢复 {diff.knowledge.restore}</span>
        <span>归档 {diff.knowledge.archive.length}</span>
        <span>保留人工卡 {diff.knowledge.preserve_human.length}</span>
      </div>
      {diff.charter_changed && (
        <p className="version-diff-warn">Charter 有差异，应用版本默认不恢复 Charter。</p>
      )}
      <p className="muted">不会重新跑评估；确认后下一次 run 生效。</p>
      {diff.files.length > 0 && (
        <div className="version-diff-list">
          {diff.files.slice(0, 20).map((f) => (
            <div className="version-diff-row" key={f.path}>
              <span className={`version-diff-status ${f.status}`}>{f.status}</span>
              <code title={f.path}>{f.path}</code>
              {f.preserved_human && <span className="muted">保留人工修改</span>}
            </div>
          ))}
          {diff.files.length > 20 && (
            <p className="muted">还有 {diff.files.length - 20} 个文件未展开。</p>
          )}
        </div>
      )}
      {diff.knowledge.archive.length > 0 && (
        <details className="version-diff-details">
          <summary>将归档 {diff.knowledge.archive.length} 张 RSI 知识卡</summary>
          <div className="version-diff-list">
            {diff.knowledge.archive.slice(0, 10).map((path) => (
              <div className="version-diff-row" key={path}><code>{path}</code></div>
            ))}
          </div>
        </details>
      )}
      {diff.knowledge.preserve_human.length > 0 && (
        <details className="version-diff-details">
          <summary>保留 {diff.knowledge.preserve_human.length} 张人工修改/人工卡</summary>
          <div className="version-diff-list">
            {diff.knowledge.preserve_human.slice(0, 10).map((path) => (
              <div className="version-diff-row" key={path}><code>{path}</code></div>
            ))}
          </div>
        </details>
      )}
    </div>
  );
}

function EvaluationDistribution({
  distribution,
}: {
  distribution: Record<string, number>;
}) {
  const buckets = ["1", "2", "3", "4", "5"];
  const max = Math.max(1, ...buckets.map((bucket) => distribution[bucket] ?? 0));
  const total = buckets.reduce((sum, bucket) => sum + (distribution[bucket] ?? 0), 0);
  return (
    <div className="role-eval-distribution" aria-label="评分分布">
      {buckets.map((bucket) => {
        const count = distribution[bucket] ?? 0;
        return (
          <div className="role-eval-bar-row" key={bucket}>
            <span className="role-eval-bar-label">{bucket} 分</span>
            <div className="role-eval-bar-track">
              <div
                className="role-eval-bar-fill"
                style={{ width: `${(count / max) * 100}%` }}
              />
            </div>
            <span className="role-eval-bar-count">{count}</span>
          </div>
        );
      })}
      <span className="muted">共 {total} 条已评分</span>
    </div>
  );
}

function EvaluationTrend({ points }: { points: RoleEvaluationTrendPoint[] }) {
  return (
    <div className="role-eval-trend" aria-label="评分趋势">
      {points.map((point) => (
        <div
          className="role-eval-trend-col"
          key={point.period}
          title={`${point.period} · n=${point.n} · 均值 ${point.mean?.toFixed(2) ?? "—"}`}
        >
          <div className="role-eval-trend-bar-wrap">
            <div
              className="role-eval-trend-bar"
              style={{ height: `${((point.mean ?? 0) / 5) * 100}%` }}
            />
          </div>
          <span>{point.period.slice(5)}</span>
        </div>
      ))}
    </div>
  );
}

function RoleEvaluationPanel({ data }: { data: RoleEvaluationAggregate | null }) {
  // ROLE_EVALUATION_UI 关闭时页面行为与未上线一致：不渲染任何评分区块。
  if (!data || !data.ui_enabled) return null;
  const mean = data.mean == null ? "—" : data.mean.toFixed(2);
  const median = data.median == null ? "—" : data.median.toFixed(2);
  return (
    <section className="role-detail-section role-eval-section">
      <div className="role-section-head">
        <h3>执行评分（只读）</h3>
        <span className="muted">系统执行评价聚合 · 不做跨角色排名</span>
      </div>
      {data.n === 0 ? (
        <p className="muted">暂无评分记录。</p>
      ) : (
        <>
          {data.insufficient_sample && (
            <p className="role-eval-warning">
              样本不足（n&lt;5）：仅展示分布，不展示趋势或对比。
            </p>
          )}
          <div className="role-metrics">
            <div className="role-metric">
              <span>样本</span>
              <strong>{data.n}<small> / {data.scored} 已评分</small></strong>
            </div>
            <div className="role-metric">
              <span>均值</span>
              <strong>{mean}</strong>
            </div>
            <div className="role-metric">
              <span>中位数</span>
              <strong>{median}</strong>
            </div>
            <div className="role-metric">
              <span>样本不足</span>
              <strong>{data.insufficient}</strong>
            </div>
            <div className="role-metric">
              <span>低置信</span>
              <strong>{data.low_confidence}</strong>
            </div>
          </div>

          <div className="role-eval-grid">
            <div>
              <h4>分布</h4>
              <EvaluationDistribution distribution={data.distribution} />
            </div>
            {!data.insufficient_sample && data.trend.length > 0 && (
              <div>
                <h4>趋势（日均）</h4>
                <EvaluationTrend points={data.trend} />
              </div>
            )}
          </div>

          {Object.keys(data.by_policy_kind).length > 0 && (
            <div className="role-eval-kinds">
              <h4>按评价类型</h4>
              {Object.entries(data.by_policy_kind).map(([kind, stats]) => (
                <div className="role-eval-kind-row" key={kind}>
                  <span>{policyKindLabel(kind)}</span>
                  <span>n={stats.n}</span>
                  <span>均值 {stats.mean == null ? "—" : stats.mean.toFixed(2)}</span>
                  <span>样本不足 {stats.insufficient}</span>
                </div>
              ))}
            </div>
          )}

          {data.human_override && (
            <div className="role-eval-override">
              <h4>人工校准汇总</h4>
              <p className="muted">
                已评价 {data.human_override.annotated} · 采纳{" "}
                {data.human_override.accepted} · 调整{" "}
                {data.human_override.adjusted} · 跳过{" "}
                {data.human_override.skipped} · 调整率{" "}
                {(data.human_override.override_rate * 100).toFixed(0)}%
                {data.human_override.mean_delta != null
                  ? ` · 平均调整 ${data.human_override.mean_delta.toFixed(2)}`
                  : ""}
              </p>
            </div>
          )}
        </>
      )}
    </section>
  );
}

/** 检查器：只读摘要（基本/权限）与版本/候选的检视管理（演化）。 */
export function RolesInspector({ ws }: { ws: RolesWorkspace }) {
  const current = ws.current!;
  return (
    <>
      {ws.tab === "basic" && (
        <div className="role-basic">
          <section className="role-info-card">
            <div className="role-info-grid role-info-grid-basic">
              <div className="role-info-item role-info-item-slug">
                <span>Slug</span>
                <div className="role-info-code-row">
                  <code tabIndex={0} title={current.slug}>{current.slug}</code>
                  <button
                    type="button"
                    className="small role-copy-btn"
                    onClick={() => { void ws.copySlug(current.slug); }}
                    aria-label={ws.copiedSlug ? "Slug 已复制" : `复制 Slug ${current.slug}`}
                    title="复制 Slug"
                  >{ws.copiedSlug ? "已复制" : "复制"}</button>
                  <span role="status" aria-live="polite" className="role-copy-status">
                    {ws.copiedSlug ? "Slug 已复制到剪贴板" : ""}
                  </span>
                </div>
              </div>
              <div className="role-info-item">
                <span>显示名</span>
                <strong>{current.display_name}</strong>
              </div>
              <div className="role-info-item">
                <span>状态</span>
                <strong className={current.enabled ? "role-state on" : "role-state off"}>
                  {current.enabled ? "已启用" : "已停用"}
                </strong>
              </div>
              <div className="role-info-item role-info-wide">
                <span>工作目录</span>
                <code title={current.home_path}>{current.home_path}</code>
              </div>
            </div>
          </section>

          <section className="role-detail-section">
            <div className="role-section-head">
              <h3>执行指标</h3>
            </div>
            {ws.metrics ? (
              <div className="role-metrics">
                <div className="role-metric">
                  <span>运行次数</span>
                  <strong>{ws.metrics.runs}</strong>
                </div>
                <div className="role-metric">
                  <span>完成任务</span>
                  <strong>{ws.metrics.tasks_done}<small> / {ws.metrics.tasks_total}</small></strong>
                </div>
                <div className="role-metric">
                  <span>累计 Token</span>
                  <strong>{ws.metrics.total_tokens.toLocaleString()}</strong>
                </div>
              </div>
            ) : <p className="muted">加载中…</p>}
          </section>

          <RoleEvaluationPanel data={ws.evaluations} />

          <section className="role-detail-section">
            <div className="role-section-head">
              <h3>角色空间</h3>
              <div className="toolbar" style={{ gap: "0.4rem" }}>
                <button
                  className="small primary"
                  onClick={async () => {
                    const ok = await confirmDialog({
                      title: "发布当前角色内容？",
                      message: "将把当前生效的角色内容冻结为不可变快照并切换发布指针。"
                        + "已保存的草稿不会自动发布。",
                      confirmLabel: "发布",
                    });
                    if (ok) await ws.publishRole();
                  }}
                >发布当前内容</button>
                <button className="small" onClick={() => ws.setTab("evolution")}>
                  前往演化
                </button>
              </div>
            </div>
            <div className="role-metrics">
              <div className="role-metric">
                <span>已发布生效</span>
                <strong>
                  {ws.published ? `v${ws.published.version}` : "未发布"}
                  {ws.published && (
                    <small title={ws.published.manifest_digest}>
                      {ws.published.manifest_digest.replace("sha256:", "").slice(0, 10)}
                      {" · "}{formatDateTime(ws.published.published_at)}
                    </small>
                  )}
                </strong>
              </div>
              <div className="role-metric">
                <span>已保存草稿（未发布）</span>
                <strong>
                  {ws.draft ? `v${ws.draft.version}` : "无草稿"}
                  {ws.draft && (
                    <small> {ws.draft.source} · {formatDateTime(ws.draft.created_at)}</small>
                  )}
                </strong>
              </div>
              <div className="role-metric">
                <span>当前演进版本</span>
                <strong>
                  {ws.currentEvolution ? `v${ws.currentEvolution.version}` : "未建立"}
                </strong>
              </div>
              <div className="role-metric">
                <span>工作集</span>
                <strong>{ws.workingSet?.count ?? 0}<small> 张未版本化知识卡</small></strong>
              </div>
              <div className="role-metric">
                <span>配置修订</span>
                <strong>{ws.configCount}<small> 个（默认折叠）</small></strong>
              </div>
              <div className="role-metric">
                <span>最近配置修订</span>
                <strong>
                  {ws.latestConfig
                    ? `v${ws.latestConfig.version}`
                    : "—"}
                  {ws.latestConfig && (
                    <small> {ws.latestConfig.source} · {formatDateTime(ws.latestConfig.created_at)}</small>
                  )}
                </strong>
              </div>
            </div>
            <p className="muted">
              “保存”只记录草稿/配置修订，不改变已发布生效版本；显式“发布”才会冻结当前内容并切换发布指针。版本切换、配置恢复、导出/导入和批量清理统一在“演化”页处理；配置修订默认不进入演进主视图。
            </p>
          </section>
        </div>
      )}
      {ws.tab === "evolution" && (
        <div>
          <p className="muted" style={{ margin: "0 0 0.6rem" }}>
            这里管理角色的 RSI 演进：当前基线、每日收割但尚未固化的工作集、反思候选与回放评估、以及可切换/导出的演进版本。任务执行不在这里，打开 RSI 前此页只读。
          </p>
          <label className="muted" style={{
            display: "inline-flex", alignItems: "center", gap: 6,
            marginBottom: "0.6rem",
          }}>
            <input
              type="checkbox"
              checked={ws.rsiRoleEnabled}
              onChange={async (e) => {
                const enabled = e.target.checked;
                try {
                  await api.setRoleRsiEnabled(current.slug, enabled);
                  if (enabled) {
                    try { await api.ensureRoleBaseline(current.slug); }
                    catch { /* baseline may already exist */ }
                  }
                  await ws.refresh();
                  await ws.refreshVersions();
                } catch (err) {
                  ws.setError(String(err));
                }
              }}
            />
            本角色参与 RSI 试点（仍需全局 role_rsi 开关）
          </label>
          <section className="role-detail-section">
            <div className="role-section-head">
              <h3>当前基线</h3>
              <span className="muted">
                {ws.currentEvolution ? `v${ws.currentEvolution.version}` : "尚未建立版本"}
              </span>
            </div>
            <div className="role-metrics">
              <div className="role-metric">
                <span>工作集</span>
                <strong>{ws.workingSet?.count ?? 0}<small> 张未版本化知识卡</small></strong>
              </div>
              <div className="role-metric">
                <span>工作集 hash</span>
                <strong className="mono" style={{ fontSize: "0.8rem" }}>
                  {ws.workingSet?.hash ? ws.workingSet.hash.slice(0, 18) : "—"}
                </strong>
              </div>
              <div className="role-metric">
                <span>演进版本</span>
                <strong>
                  {ws.versions.filter((v) => (v.kind || "evolution") === "evolution").length}
                  <small>
                    {" "}个（配置修订 {ws.configCount} 个
                    {ws.deletedCount > 0 ? `，已清理 ${ws.deletedCount} 条重复` : ""}）
                  </small>
                </strong>
              </div>
            </div>
            {!ws.currentEvolution && (
              <div style={{ marginTop: "0.6rem" }}>
                <p className="muted">
                  当前还没有演进基线。历史手动保存的
                  {ws.configCount > 0 ? ` ${ws.configCount} 个配置修订` : "配置修订"}
                  不会混入演进视图；建立基线后，RSI 才能从这一版开始演进。
                </p>
                <button
                  className="primary small"
                  onClick={async () => {
                    try {
                      await api.ensureRoleBaseline(ws.selected!);
                      await ws.refreshVersions();
                      ws.setNotice("已建立当前角色空间的演进基线。");
                    } catch (e) {
                      ws.setError(String(e));
                    }
                  }}
                >建立当前基线</button>
              </div>
            )}
            {ws.workingSet && ws.workingSet.count > 0 && (
              <p className="muted">
                每日收割的知识卡属于工作集，不会自动改变基线；晋级或切换时按规则固化/归档。
              </p>
            )}
          </section>

          <section className="role-detail-section">
            <div className="role-section-head">
              <h3>RSI 运行状态</h3>
              {ws.rsiStatus && (
                <span className={`badge ${
                  ws.rsiStatus.health === "ok" ? "badge-info"
                    : ws.rsiStatus.health === "degraded" ? "badge-note" : "badge"
                }`}>
                  {ws.rsiStatus.health === "ok" ? "正常"
                    : ws.rsiStatus.health === "degraded" ? "降级"
                    : ws.rsiStatus.health === "idle" ? "未触发"
                    : ws.rsiStatus.health === "disabled" ? "全局关闭"
                    : ws.rsiStatus.health === "role_disabled" ? "角色未启用"
                    : ws.rsiStatus.health}
                </span>
              )}
            </div>
            {!ws.rsiStatus ? (
              <p className="muted">加载中…</p>
            ) : (
              <>
                <div className="role-metrics">
                  <div className="role-metric">
                    <span>反思启动</span>
                    <strong>{ws.rsiStatus.counts.started}</strong>
                  </div>
                  <div className="role-metric">
                    <span>已入库</span>
                    <strong>{ws.rsiStatus.counts.ingested}</strong>
                  </div>
                  <div className="role-metric">
                    <span>run_failed</span>
                    <strong>{ws.rsiStatus.counts.run_failed}</strong>
                  </div>
                  <div className="role-metric">
                    <span>卡片 / 候选</span>
                    <strong>
                      {ws.rsiStatus.counts.knowledge_cards}
                      <small> / {ws.rsiStatus.counts.candidates}</small>
                    </strong>
                  </div>
                </div>
                {ws.rsiStatus.performance && (
                  <p className="muted">
                    版本绩效：成功 {Math.round((ws.rsiStatus.performance.success_rate ?? 0) * 100)}%
                    {" · "}驳回 {Math.round((ws.rsiStatus.performance.review_reject_rate ?? 0) * 100)}%
                    {" · "}返工 {Math.round((ws.rsiStatus.performance.rework_rate ?? 0) * 100)}%
                    {" · "}一次通过 {Math.round((ws.rsiStatus.performance.first_pass_yield ?? 0) * 100)}%
                    （{ws.rsiStatus.performance.tasks ?? 0} 任务 / {ws.rsiStatus.performance.runs ?? 0} runs）
                  </p>
                )}
                {ws.rsiStatus.evaluation && (
                  <p className="muted">
                    评估 suite：{ws.rsiStatus.evaluation.suite_id || "—"}
                    {ws.rsiStatus.evaluation.suite_ready
                      ? "（已就绪）"
                      : "（未就绪，候选不会进入人工评审）"}
                    {ws.rsiStatus.evaluation.suite_counts
                      ? ` · ${ws.rsiStatus.evaluation.suite_counts.held_in ?? 0}+${ws.rsiStatus.evaluation.suite_counts.held_out ?? 0}`
                      : ""}
                    {" · "}队列 {ws.rsiStatus.evaluation.queued_evals ?? 0}
                    {" · "}待评估/未通过候选 {ws.rsiStatus.evaluation.blocked_candidates ?? 0}
                  </p>
                )}
                {(ws.rsiStatus.evaluation?.unverified_applied ?? 0) > 0 && (
                  <p className="muted" style={{ color: "#b45309" }}>
                    存在 {ws.rsiStatus.evaluation?.unverified_applied} 个
                    “已应用但没有 promote 评估”的历史候选（v1.85 前遗留）。
                  </p>
                )}
                {ws.rsiStatus.last_error && (
                  <p className="muted" style={{ color: "#b45309" }}>
                    最近失败：{ws.rsiStatus.last_error.outcome || "unknown"}
                    {ws.rsiStatus.last_error.errors.length > 0
                      ? ` · ${ws.rsiStatus.last_error.errors.join("；")}`
                      : ""}
                  </p>
                )}
                <p className="muted">
                  观测 {ws.rsiStatus.observations.count} 条 · 下次触发：
                  {ws.rsiStatus.next_due.due
                    ? "可触发"
                    : ws.rsiStatus.next_due.reason}
                  {ws.rsiStatus.last_deferred && (
                    <span> · 最近延后：{String(
                      (ws.rsiStatus.last_deferred.payload as Record<string, unknown> | undefined)?.reason || "—")}</span>
                  )}
                </p>
                {ws.rsiStatus.cycles.length > 0 && (
                  <ul className="role-version-list">
                    {ws.rsiStatus.cycles.slice(0, 3).map((c) => (
                      <li key={`${c.cycle_id}-${c.started_at || ""}`}
                          style={{ alignItems: "center", gap: "0.4rem", flexWrap: "wrap" }}>
                        <span className="badge badge-info">
                          {c.outcome || c.run_status || "pending"}
                        </span>
                        <span className="mono" style={{ fontSize: "0.78rem" }}>
                          {c.cycle_id || "—"}
                        </span>
                        <span className="muted">卡片 {c.knowledge_cards}</span>
                        <span className="muted">候选 {c.candidates}</span>
                        {c.preempted_at && <span className="muted">被抢占</span>}
                        <span className="muted mono">
                          {formatDateTime(c.started_at || "")}
                        </span>
                      </li>
                    ))}
                  </ul>
                )}
              </>
            )}
          </section>

          <section className="role-detail-section">
            <div className="role-section-head">
              <h3>演化候选</h3>
              <span className="muted">
                {ws.candidates.filter((c) => ["draft", "queued", "evaluating", "pending"].includes(c.status)).length} 个待处理
              </span>
            </div>
            <div className="toolbar" style={{ flexWrap: "wrap" }}>
              <input
                value={ws.evalSuite}
                onChange={(e) => ws.setEvalSuite(e.target.value)}
                placeholder="隐藏回放集 id（如 default）"
                style={{ minWidth: 220 }}
              />
              <button className="small" onClick={ws.refreshCandidates}>刷新候选</button>
            </div>
            {ws.candidates.length === 0 ? (
              <p className="muted">暂无演化候选。触发反思后，候选会出现在这里与 Inbox。</p>
            ) : (
              <ul className="role-version-list">
                {ws.candidates.map((c) => (
                  <li key={c.id} style={{ alignItems: "center", gap: "0.4rem", flexWrap: "wrap" }}>
                    <span className="badge badge-info">{c.status}</span>
                    <span className="muted">{c.tier}</span>
                    <span className="mono" style={{ fontSize: "0.78rem" }}>{c.id}</span>
                    <span className="muted">编辑 {(c.edits || []).length}</span>
                    {c.base_version != null && <span className="muted">base v{c.base_version}</span>}
                    {c.eval_id && <span className="muted mono">eval {c.eval_id.slice(0, 10)}</span>}
                    {c.eval && (
                      <span className="badge badge-info">
                        评估 {c.eval.verdict}
                        {typeof c.eval.held_in?.delta === "number"
                          ? ` · held-in Δ${c.eval.held_in.delta}`
                          : ""}
                        {typeof c.eval.held_out?.delta === "number"
                          ? ` · held-out Δ${c.eval.held_out.delta}`
                          : ""}
                      </span>
                    )}
                    <span className="muted mono">{formatDateTime(c.created_at)}</span>
                    {["queued", "evaluating"].includes(c.status) && (
                      <span className="muted">自动评估中，未通过前不会进入人工评审</span>
                    )}
                    {c.status === "inconclusive" && (
                      <span className="muted">评估未通过，不会进入人工评审</span>
                    )}
                    {["draft", "inconclusive"].includes(c.status) && (
                      <button
                        className="small"
                        disabled={ws.evalBusy === c.id || !ws.evalSuite.trim()}
                        onClick={async () => {
                          try {
                            ws.setEvalBusy(c.id);
                            const r = await api.evaluateRsiCandidate(ws.selected!, {
                              suite_id: ws.evalSuite.trim(), candidate_id: c.id,
                            });
                            ws.setNotice(`评估已入队：${r.run_id}（候选 v${r.candidate_version}）`);
                            await ws.refreshCandidates();
                          } catch (e) {
                            ws.setError(String(e));
                          } finally {
                            ws.setEvalBusy(null);
                          }
                        }}
                      >{ws.evalBusy === c.id ? "入队中…"
                        : (c.status === "inconclusive" ? "重新评估" : "评估")}</button>
                    )}
                    {c.status === "pending" && c.eval?.verdict === "promote" && (
                      <button
                        className="primary small"
                        onClick={async () => {
                          const ok = await confirmDialog({
                            title: "批准并应用候选？",
                            message: `自动评估已通过（${c.eval_id?.slice(0, 10)}）。`
                              + `将应用 ${c.id} 的编辑并生成新的 active 演进版本。`,
                            confirmLabel: "批准应用",
                          });
                          if (!ok) return;
                          try {
                            await api.approveRsiCandidate(c.id);
                            await ws.refreshCandidates();
                            await ws.refreshVersions();
                          } catch (e) {
                            ws.setError(String(e));
                          }
                        }}
                      >批准应用</button>
                    )}
                    {!["rejected", "applied", "rolled_back"].includes(c.status) && (
                      <button
                        className="small"
                        onClick={async () => {
                          const note = await promptDialog({
                            title: "拒绝候选",
                            message: "填写拒绝理由（写入审计与负结果归档）。",
                            input: { placeholder: "例如：收益在噪声内 / 成本回归" },
                            confirmLabel: "拒绝",
                          });
                          if (note === null) return;
                          try {
                            await api.rejectRsiCandidate(c.id, note);
                            await ws.refreshCandidates();
                          } catch (e) {
                            ws.setError(String(e));
                          }
                        }}
                      >拒绝</button>
                    )}
                  </li>
                ))}
              </ul>
            )}
          </section>

          <section className="role-detail-section">
            <div className="role-section-head">
              <h3>版本管理</h3>
              <span className="muted">{ws.versionTotal} 个 · 第 {ws.versionPage + 1} 页</span>
            </div>
            <div className="toolbar" style={{ flexWrap: "wrap" }}>
              <select value={ws.versionKind} onChange={(e) => { ws.setVersionKind(e.target.value as "evolution" | "config"); ws.setVersionPage(0); }}>
                <option value="evolution">演进版本</option>
                <option value="config">配置修订</option>
              </select>
              <select value={ws.versionStatus} onChange={(e) => { ws.setVersionStatus(e.target.value); ws.setVersionPage(0); }}>
                <option value="">全部状态</option>
                <option value="active">当前</option>
                <option value="candidate">候选</option>
                <option value="archived">已归档</option>
                <option value="rejected">已拒绝</option>
                <option value="deleted">已删除</option>
              </select>
              <button
                className="small"
                disabled={ws.versionSelected.length === 0}
                onClick={ws.purgeSelected}
              >批量删除（{ws.versionSelected.length}）</button>
              <button className="small" onClick={ws.dedupeConfigVersions}>
                清理重复配置修订
              </button>
              <button className="small" onClick={() => ws.setImportOpen((v) => !v)}>
                导入角色版本
              </button>
              <button className="small" disabled={ws.versionPage === 0}
                      onClick={() => ws.setVersionPage((p) => Math.max(0, p - 1))}>上一页</button>
              <button className="small" disabled={(ws.versionPage + 1) * 50 >= ws.versionTotal}
                      onClick={() => ws.setVersionPage((p) => p + 1)}>下一页</button>
            </div>
            <div className="role-version-legend">
              {ws.versionKind === "evolution" ? (
                <>
                  <span id="version-help-apply"><strong>应用</strong>：把该演进快照设为当前版本（Strategy/Experience；Charter 默认不动）。</span>
                  <span id="version-help-reapply"><strong>重新应用</strong>：对当前 active 版本执行同一操作，修复漂移；不会重跑评估。</span>
                  <span id="version-help-export"><strong>导出 zip</strong>：下载 role@version 的完整演进快照。</span>
                </>
              ) : (
                <span id="version-help-restore"><strong>恢复配置</strong>：恢复手动配置修订（画像/策略文件/工具快照），不改变当前演进版本。</span>
              )}
            </div>

            {ws.importOpen && (
              <div style={{
                border: "1px solid var(--border, #ddd)", borderRadius: 8,
                padding: "0.8rem", margin: "0.6rem 0", display: "grid", gap: "0.5rem",
              }}>
                <strong>导入 role@version</strong>
                <input
                  type="file"
                  accept=".zip,.anvil.zip"
                  onChange={async (e) => {
                    const file = e.target.files?.[0] || null;
                    ws.setImportFile(file);
                    ws.setImportPreview(null);
                    if (!file) return;
                    try {
                      ws.setImportPreview(await api.previewRoleImport(file));
                    } catch (err) {
                      ws.setError(String(err));
                    }
                  }}
                />
                {ws.importPreview && (
                  <div style={{ fontSize: "0.85rem" }}>
                    <div>
                      来源：<code>{String(ws.importPreview.export?.slug)}@v{String(ws.importPreview.export?.version)}</code>
                      {" · "}文件 {Object.keys(ws.importPreview.files || {}).length}
                      {" · "}知识卡 {ws.importPreview.manifest?.knowledge_cards?.length ?? 0}
                    </div>
                    {ws.importPreview.warnings?.length > 0 && (
                      <div className="muted">依赖：{ws.importPreview.warnings.join("；")}</div>
                    )}
                  </div>
                )}
                <div className="toolbar" style={{ flexWrap: "wrap" }}>
                  <select value={ws.importMode} onChange={(e) => ws.setImportMode(e.target.value)}>
                    <option value="new_role">导入为新角色</option>
                    <option value="add_version">作为现有角色候选版本</option>
                  </select>
                  <input
                    value={ws.importSlug}
                    onChange={(e) => ws.setImportSlug(e.target.value)}
                    placeholder={ws.importMode === "add_version" ? "目标角色 slug" : "新角色 slug（可空）"}
                    style={{ minWidth: 180 }}
                  />
                  <label className="muted">
                    <input
                      type="checkbox"
                      checked={ws.importAllow}
                      onChange={(e) => ws.setImportAllow(e.target.checked)}
                    /> 允许 Charter 差异
                  </label>
                  <button
                    className="primary"
                    disabled={!ws.importFile || ws.importBusy}
                    onClick={async () => {
                      if (!ws.importFile) return;
                      try {
                        ws.setImportBusy(true);
                        await api.importRole(
                          ws.importFile, ws.importMode,
                          ws.importSlug.trim() || undefined, ws.importAllow);
                        ws.setImportOpen(false);
                        ws.setImportFile(null);
                        ws.setImportPreview(null);
                        await ws.refresh();
                        await ws.refreshVersions();
                      } catch (err) {
                        ws.setError(String(err));
                      } finally {
                        ws.setImportBusy(false);
                      }
                    }}
                  >{ws.importBusy ? "导入中…" : "确认导入"}</button>
                </div>
                <p className="muted" style={{ margin: 0 }}>
                  导入不会自动启用或切换；add_version 只生成候选版本。
                </p>
              </div>
            )}

            {ws.visibleVersions.length === 0 ? (
              <p className="muted">
                {ws.versionKind === "config"
                  ? "暂无配置修订。"
                  : ws.configCount > 0
                    ? `暂无演进版本。检测到 ${ws.configCount} 个历史手动配置修订，`
                      + "可在上方切到「配置修订」查看或批量清理。"
                    : "暂无演进版本。启用 RSI 并建立基线后，候选与晋级版本会出现在这里。"}
              </p>
            ) : (
              <ul className="role-version-list">
                {ws.visibleVersions.map((v) => {
                  const isCurrent = v.status === "active";
                  const isRsi = String(v.source || "").startsWith("rsi");
                  const isBaseline = v.source === "baseline";
                  const deletable = !isCurrent && !isBaseline && v.status !== "deleted";
                  const evalVerdict = v.eval?.verdict;
                  return (
                    <li key={v.version} style={{ alignItems: "center", gap: "0.4rem", flexWrap: "wrap" }}>
                      <input
                        type="checkbox"
                        disabled={!deletable}
                        checked={ws.versionSelected.includes(v.version)}
                        onChange={() => ws.toggleVersion(v.version)}
                      />
                      <span className="role-version-no">v{v.version}</span>
                      {isCurrent && <span className="badge tone-green">当前</span>}
                      {isRsi && <span className="badge badge-info">RSI</span>}
                      {isBaseline && <span className="badge badge-note">基线</span>}
                      {v.kind === "config" && <span className="badge tone-gray">配置修订</span>}
                      {v.status && v.status !== "active" && (
                        <span className="muted">{v.status}</span>
                      )}
                      {evalVerdict && (
                        <span className="mono" style={{ fontSize: "0.78rem" }}>{evalVerdict}</span>
                      )}
                      <span className="role-version-source">{v.source}</span>
                      <span className="muted mono">{formatDateTime(v.created_at)}</span>
                      {v.content_hash && (
                        <span className="muted mono" title={v.content_hash}>
                          {v.content_hash.replace("sha256:", "").slice(0, 10)}
                        </span>
                      )}
                      {v.integrity_status === "corrupt" && (
                        <span className="version-corrupt">损坏</span>
                      )}
                      <button
                        className="small role-version-btn"
                        title={(v.kind || "evolution") === "evolution"
                          ? (isCurrent
                            ? "把当前 active 快照重新写回角色空间；会归档未版本化 RSI 卡，不会重新跑评估"
                            : "把该演进快照设为当前版本；下一次 run 生效")
                          : "恢复该手动配置修订；不改变当前演进版本"}
                        aria-label={(v.kind || "evolution") === "evolution"
                          ? (isCurrent ? `重新应用 v${v.version}` : `应用 v${v.version}`)
                          : `恢复配置 v${v.version}`}
                        aria-describedby={(v.kind || "evolution") === "evolution"
                          ? (isCurrent ? "version-help-reapply" : "version-help-apply")
                          : "version-help-restore"}
                        onClick={async () => {
                          if (!ws.selected) return;
                          try {
                            if ((v.kind || "evolution") === "evolution") {
                              const diff = await api.getRoleVersionDiff(
                                ws.selected, v.version);
                              const ok = await confirmDialog({
                                title: isCurrent
                                  ? "重新应用当前版本？"
                                  : `应用 v${v.version}？`,
                                message: <VersionDiffSummary diff={diff} />,
                                confirmLabel: isCurrent
                                  ? "重新应用"
                                  : `应用 v${v.version}`,
                                danger: true,
                              });
                              if (!ok) return;
                              await api.switchRoleVersion(ws.selected, v.version);
                            } else {
                              const dry = await api.restoreRoleConfig(
                                ws.selected, v.version, true);
                              const warnings = dry.warnings.length
                                ? `\n注意：${dry.warnings.join("；")}`
                                : "";
                              const ok = await confirmDialog({
                                title: "恢复配置修订？",
                                message: `将恢复 v${v.version} 的画像定义`
                                  + ` 与 ${dry.restored_files.length} 个策略文件；`
                                  + `工具配置${dry.tools_restored ? "会" : "不会"}恢复。`
                                  + `\n不会改变当前演进版本。`
                                  + warnings,
                                confirmLabel: "恢复配置",
                                danger: true,
                              });
                              if (!ok) return;
                              await api.restoreRoleConfig(
                                ws.selected, v.version, false);
                            }
                            await ws.refreshVersions();
                            await ws.refresh();
                            await ws.reloadEffectiveConfig();
                          } catch (err) {
                            ws.setError(String(err));
                          }
                        }}
                      >{(v.kind || "evolution") === "evolution"
                        ? (isCurrent ? "重新应用" : "应用")
                        : "恢复配置"}</button>
                      {(v.kind || "evolution") === "evolution" && (
                        <button
                          className="small role-version-btn"
                          title="下载该演进版本的 role@version zip（Strategy/Experience + manifest）"
                          aria-label={`导出 v${v.version} zip`}
                          aria-describedby="version-help-export"
                          onClick={() => ws.downloadVersion(v.version)}
                        >导出 zip</button>
                      )}
                    </li>
                  );
                })}
              </ul>
            )}
          </section>
        </div>
      )}
      {ws.tab === "permissions" && (
        <section className="role-info-card">
          <div className="role-info-grid">
            <div className="role-info-item role-info-wide">
              <span>角色工作目录（home）</span>
              <code>{ws.permissionHome}</code>
            </div>
            <div className="role-info-item role-info-wide">
              <span>角色级可写仓库白名单</span>
              {ws.permissionRepoText ? (
                <code>{ws.permissionRepoText}</code>
              ) : (
                <span className="muted">
                  未设置白名单（不限制仓库；仍受任务 scope 和 .anvilignore 约束）
                </span>
              )}
            </div>
          </div>
          <p className="muted" style={{ margin: "0.7rem 0 0" }}>
            这是只读摘要。实际写入范围 = 任务 repo + 这里列出的白名单
            （空表示不限制）+ 任务 scope_paths + .anvilignore；它不控制 API/HITL、工具、skill/MCP 或运行时绑定。
          </p>
        </section>
      )}
    </>
  );
}
