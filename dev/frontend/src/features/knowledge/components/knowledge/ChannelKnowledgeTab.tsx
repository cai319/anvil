import { api, type Channel } from "../../../../app/api";
import { EmptyState } from "../../../../shared/ui/ui";
import { KNOWLEDGE_STATUS_LABEL } from "../../model/knowledgeCard";
import { ChannelKnowledgeRow } from "./KnowledgeCardRow";
import { KnowledgeListTab } from "./KnowledgeListTab";

export function ChannelKnowledgeTab({ channels }: { channels: Channel[] }) {
  return (
    <KnowledgeListTab
      channels={channels}
      list={api.listAllWorkspaceKnowledge}
      searchLabel="搜索频道知识"
      placeholder="搜索标题、摘要、频道或标签"
      initialStatus=""
      statuses={{ "": "全部状态", ...KNOWLEDGE_STATUS_LABEL }}
      empty={<EmptyState icon="book" title="暂无频道知识"
        hint="可在频道页新增知识卡，或从已完成任务收割。" />}
      renderCard={(card, busy, act) => (
        <ChannelKnowledgeRow
          key={card.id}
          card={card}
          busy={busy}
          onApprove={(item) => act(() =>
            api.approveWorkspaceKnowledge(item.workspace_id, item.id, item.version))}
          onReject={(item) => act(() =>
            api.rejectWorkspaceKnowledge(item.workspace_id, item.id, item.version))}
        />
      )}
    />
  );
}
