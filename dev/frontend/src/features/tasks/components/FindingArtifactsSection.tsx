import { useEffect, useRef, useState } from "react";
import { api, type FindingArtifacts } from "../../../app/api";
import { Icon } from "../../../shared/ui/Icon";
import { copyText, openDeliverableFile, openSafeUrl } from "../model/deliverableActions";
import { deliverableCoordinateLabel, deliverableOriginLabel } from "../model/deliverablesView";
import {
  formatArtifactSize, toFindingArtifactsView,
  type FindingArtifactDeliverable,
} from "../model/findingArtifactsView";
import { sandboxJobStatusLabel } from "../../roles-runtime/model/sandboxJobStatus";
import { isAbortError } from "../../../shared/api/requestControl";
import { createRequestScope } from "../../../shared/data/requestScope";

/**
 * finding 详情「关联产物」区。
 *
 * 只显示该 finding 显式关联的交付件与该 finding 名下的 POC artifacts；
 * 数据由 `GET /tasks/{tid}/findings/{fid}/artifacts` 单次提供，避免 N+1。
 */
export function FindingArtifactsSection({ taskId, findingId }: {
  taskId: string;
  findingId: string;
}) {
  const [payload, setPayload] = useState<FindingArtifacts | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [busyId, setBusyId] = useState<string | null>(null);
  const [downloading, setDownloading] = useState<string | null>(null);

  const loadScope = useRef(createRequestScope());
  useEffect(() => {
    setLoading(true);
    setError(null);
    setActionError(null);
    setPayload(null);
    const request = loadScope.current.begin();
    api.getFindingArtifacts(taskId, findingId, { signal: request.signal })
      .then((next) => {
        if (!request.isCurrent()) return;
        setPayload(next);
        setLoading(false);
      })
      .catch((error) => {
        if (!request.isCurrent() || isAbortError(error)) return;
        setError(String(error));
        setLoading(false);
      });
    return () => { loadScope.current.cancel(); };
  }, [taskId, findingId]);

  const view = toFindingArtifactsView(payload, taskId);

  const openFile = async (item: FindingArtifactDeliverable) => {
    setBusyId(item.id);
    setActionError(null);
    try {
      await openDeliverableFile(taskId, item.id);
    } catch (e) {
      setActionError(String(e));
    } finally {
      setBusyId(null);
    }
  };

  const download = async (jobId: string, relPath: string) => {
    const key = `${jobId}:${relPath}`;
    setDownloading(key);
    setActionError(null);
    try {
      const blob = await api.downloadPocArtifact(jobId, relPath);
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = relPath.split("/").pop() || "artifact";
      a.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (e) {
      setActionError(String(e));
    } finally {
      setDownloading(null);
    }
  };

  return (
    <section className="finding-section finding-artifacts-section">
      <div className="finding-section-head">
        <h3>关联产物</h3>
        {!loading && !error && view.count > 0 && (
          <span className="muted finding-artifacts-count">{view.count} 项</span>
        )}
      </div>

      {error ? (
        <p className="error">{error}</p>
      ) : loading ? (
        <p className="muted finding-artifacts-empty">关联产物加载中…</p>
      ) : view.empty ? (
        <p className="muted finding-artifacts-empty">暂无关联产物</p>
      ) : (
        <>
          {actionError && <p className="error">{actionError}</p>}

          {view.deliverables.length > 0 && (
            <div className="finding-artifacts-block">
              <h4 className="finding-artifacts-subtitle">
                显式关联交付件
                <span className="muted">{view.deliverables.length} 项</span>
              </h4>
              <ul className="finding-artifacts-deliverables">
                {view.deliverables.map((item) => (
                  <li key={item.id}
                    className={`finding-artifact-deliverable is-${item.kind}`}>
                    <div className="finding-artifact-deliverable-main">
                      <div className="deliverable-title-row">
                        <span className="deliverable-title">{item.title}</span>
                        <span className={`chip ${item.origin === "explicit" ? "is-explicit" : ""}`}>
                          {deliverableOriginLabel(item.origin)}
                        </span>
                        {item.role && (
                          <span className="muted deliverable-role">{item.role}</span>
                        )}
                        {deliverableCoordinateLabel(item) && (
                          <span className="muted deliverable-coords">
                            {deliverableCoordinateLabel(item)}
                          </span>
                        )}
                      </div>
                      {item.description && (
                        <p className="deliverable-desc">{item.description}</p>
                      )}
                      <div className="deliverable-ref-row">
                        {item.url ? (
                          <a className="small button-like" href={item.url}
                            onClick={(e) => {
                              e.preventDefault();
                              openSafeUrl(item.url);
                            }}
                            target="_blank" rel="noopener noreferrer">
                            <Icon name="external-link" size={12} /> 打开链接
                          </a>
                        ) : item.fileHref ? (
                          <button className="small" disabled={busyId === item.id}
                            onClick={() => void openFile(item)}>
                            <Icon name="file-text" size={12} />
                            {busyId === item.id ? "打开中…" : "打开"}
                          </button>
                        ) : null}
                        <code className="deliverable-ref" title={item.ref}>{item.ref}</code>
                        <button className="small" onClick={() => copyText(item.ref)}>
                          复制路径
                        </button>
                      </div>
                    </div>
                  </li>
                ))}
              </ul>
            </div>
          )}

          {view.pocJobs.length > 0 && (
            <div className="finding-artifacts-block">
              <h4 className="finding-artifacts-subtitle">
                POC 产物
                <span className="muted">
                  {view.pocJobs.reduce((sum, job) => sum + job.artifacts.length, 0)} 项
                </span>
              </h4>
              <div className="finding-artifact-jobs">
                {view.pocJobs.map((job) => (
                  <article key={job.id} className="finding-artifact-job">
                    <header className="finding-artifact-job-head">
                      <span className={`poc-status is-${job.status}`}>
                        {sandboxJobStatusLabel(job.status)}
                      </span>
                      <span className="muted mono">
                        {job.profile || "poc"} · {job.id.slice(0, 12)}
                      </span>
                      {job.finishedAt && (
                        <span className="muted">{job.finishedAt}</span>
                      )}
                    </header>
                    <ul className="finding-artifact-list">
                      {job.artifacts.map((artifact) => {
                        const key = `${artifact.jobId}:${artifact.relPath}`;
                        return (
                          <li key={key}>
                            <button type="button" className="small"
                              disabled={artifact.removed || downloading === key}
                              title={artifact.removed ? "已清理" : artifact.relPath}
                              onClick={() => void download(artifact.jobId, artifact.relPath)}>
                              <Icon name={artifact.removed ? "trash" : "package"} size={12} />
                              {artifact.relPath} · {formatArtifactSize(artifact.sizeBytes)}
                            </button>
                            {artifact.removed && (
                              <span className="muted finding-artifact-removed">已清理</span>
                            )}
                          </li>
                        );
                      })}
                    </ul>
                  </article>
                ))}
              </div>
            </div>
          )}
        </>
      )}
    </section>
  );
}
