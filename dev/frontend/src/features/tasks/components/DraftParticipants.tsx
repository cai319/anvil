import { useEffect, type ReactNode } from "react";
import { api } from "../../../app/api";
import { useLoader } from "../../../shared/data/useLoader";

export function DraftParticipants({ draftId, revision, children }: {
  draftId: string;
  revision?: string;
  children: (roles: string[] | undefined) => ReactNode;
}) {
  const { state: { data, error }, run, reset } = useLoader(
    (signal) => api.getDraftParticipants(draftId, { signal }), null,
  );
  useEffect(() => {
    reset();
    void run();
  }, [draftId, revision, reset, run]);

  return <>
    {error && <div className="muted error" role="alert">
      参与角色加载失败 · {error} <button className="small" onClick={() => void run()}>重试</button>
    </div>}
    {data && (!!data.add.length || !!data.missing.length) && (
      <div className="muted" style={{ fontSize: 12, marginTop: 4 }}>
        {data.add.length > 0 && <>将新增参与者：{data.add.join("、")}</>}
        {data.add.length > 0 && data.missing.length > 0 && " · "}
        {data.missing.length > 0 && <>指定角色未安排，请补进工作流：{data.missing.join("、")}</>}
      </div>
    )}
    {!!data?.invalid?.length && <div className="error" role="alert">请在模板工作台更换已停用或不存在的角色 · {data.invalid.join("、")}</div>}
    {children(data?.roles?.filter(role => !data.invalid?.includes(role)))}
  </>;
}
