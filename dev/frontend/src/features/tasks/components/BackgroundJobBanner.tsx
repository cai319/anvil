import { useState } from "react";
import { queries } from "../../../app/queries";
import type { BackgroundJob } from "../../../shared/api/jobs";
import { isTerminalJobStatus, jobsApi } from "../../../shared/api/jobs";
import { isAbortError } from "../../../shared/api/requestControl";
import { useLiveRefresh } from "../../../shared/live/useLiveRefresh";
import { backgroundJobView } from "../model/backgroundJobView";
import { InlineNotice } from "../../../shared/ui/ui";

/**
 * Visible background-job progress (queued/running/succeeded/failed) with
 * retry for retryable failures. Polls the job endpoint until terminal.
 */
export function BackgroundJobBanner({
  initialJob,
  label,
}: {
  initialJob: BackgroundJob;
  label?: string;
}) {
  const [job, setJob] = useState<BackgroundJob>(initialJob);
  const [pollKey, setPollKey] = useState(0);
  const [retrying, setRetrying] = useState(false);
  const [pollError, setPollError] = useState<string | null>(null);

  const jobId = initialJob?.id ? String(initialJob.id) : "";
  const terminal = isTerminalJobStatus(job.status);
  // 后台作业轮询统一经 RefreshCoordinator：隐藏页签暂停、切回补拉、
  // 再次显示/重试后立即恢复；查询缓存去重并透传中断信号。
  useLiveRefresh(({ signal }) => {
    if (!jobId) return;
    return queries.backgroundJob(jobId, { signal })
      .then((next) => {
        setJob(next);
        setPollError(null);
      })
      .catch((e) => {
        if (!isAbortError(e)) setPollError(String(e));
      });
  }, {
    enabled: Boolean(jobId),
    initial: Boolean(jobId),
    scope: jobId ? `job:${jobId}` : undefined,
    resetKey: `${jobId}:${pollKey}`,
    pollMs: terminal || pollError ? null : 350,
    match: () => false,
  });

  const view = backgroundJobView(job, { label });
  const retry = async () => {
    if (!job?.id) return;
    setRetrying(true);
    setPollError(null);
    try {
      const next = await jobsApi.retryJob(String(job.id));
      setJob(next);
      setPollKey((value) => value + 1);
    } catch (e) {
      setPollError(String(e));
    } finally {
      setRetrying(false);
    }
  };

  return (
    <InlineNotice tone={view.tone}>
      <span>
        {view.detail}
        {job?.attempts && job.attempts > 1 ? `（第 ${job.attempts} 次尝试）` : ""}
        {pollError ? `；状态查询失败：${pollError}` : ""}
      </span>
      {view.retryable && !retrying && (
        <button type="button" className="small" style={{ marginLeft: 8 }}
          onClick={() => { void retry(); }}>
          重试
        </button>
      )}
      {view.retryable && retrying && (
        <span className="muted" style={{ marginLeft: 8 }}>重试中…</span>
      )}
    </InlineNotice>
  );
}
