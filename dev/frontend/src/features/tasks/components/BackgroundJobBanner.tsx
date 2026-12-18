import { useEffect, useState } from "react";
import type { BackgroundJob } from "../../../shared/api/jobs";
import { isTerminalJobStatus, jobsApi } from "../../../shared/api/jobs";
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

  useEffect(() => {
    if (!initialJob?.id) return;
    let active = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const poll = async () => {
      try {
        const next = await jobsApi.getJob(String(initialJob.id));
        if (!active) return;
        setJob(next);
        setPollError(null);
        if (!isTerminalJobStatus(next.status)) {
          timer = setTimeout(() => { void poll(); }, 350);
        }
      } catch (e) {
        if (!active) return;
        setPollError(String(e));
      }
    };
    void poll();
    return () => {
      active = false;
      if (timer !== undefined) clearTimeout(timer);
    };
  }, [initialJob?.id, pollKey]);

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
