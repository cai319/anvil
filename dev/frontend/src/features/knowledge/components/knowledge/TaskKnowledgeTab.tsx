import { api, type Channel } from "../../../../app/api";
import { EmptyState } from "../../../../shared/ui/ui";
import { TaskKnowledgeRow } from "./KnowledgeCardRow";
import { KnowledgeListTab } from "./KnowledgeListTab";

export function TaskKnowledgeTab({ channels }: { channels: Channel[] }) {
  return (
    <KnowledgeListTab
      channels={channels}
      list={api.listAllTaskKnowledge}
      searchLabel="搜索任务知识"
      placeholder="搜索知识标题、摘要或任务名"
      initialStatus="active"
      statuses={{ active: "已生效", proposed: "待审批草稿", archived: "已归档任务", all: "全部" }}
      note="任务知识用于任务内共享；进入 CIC / one-shot 上下文时计入命中，列表浏览不计。"
      empty={<EmptyState icon="book" title="暂无任务共享知识"
        hint="任务参与角色可在任务详情页写入任务知识。" />}
      renderCard={(card, busy, act) => (
        <TaskKnowledgeRow key={card.id} card={card} busy={busy}
          onApprove={(item) => act(() => api.approveTaskKnowledge(item.task_id, item.id))} />
      )}
    />
  );
}
