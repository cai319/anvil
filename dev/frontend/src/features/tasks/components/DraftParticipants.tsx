import { useEffect } from "react";
import { api } from "../../../app/api";
import { useLoader } from "../../../shared/data/useLoader";

export function DraftParticipants({ draftId }: { draftId: string }) {
  const loader = useLoader<{ add: string[]; missing: string[] } | null>(
    (signal) => api.getDraftParticipants(draftId, { signal }) as Promise<{
      add: string[]; missing: string[];
    }>,
    null,
  );
  const { run, reset } = loader;
  useEffect(() => {
    reset();
    void run();
  }, [draftId, reset, run]);

  if (loader.state.error) {
    return (
      <div className="muted error" role="alert" style={{ fontSize: 12, marginTop: 4 }}>
        参与角色加载失败：{loader.state.error}
      </div>
    );
  }
  const data = loader.state.data;
  if (!data || (!data.add.length && !data.missing.length)) return null;
  return (
    <div className="muted" style={{ fontSize: 12, marginTop: 4 }}>
      {data.add.length > 0 && <>将新增参与者：{data.add.join("、")}</>}
      {data.add.length > 0 && data.missing.length > 0 && " · "}
      {data.missing.length > 0 && (
        <>human 指定角色未安排，需补进 workflow：{data.missing.join("、")}</>
      )}
    </div>
  );
}
