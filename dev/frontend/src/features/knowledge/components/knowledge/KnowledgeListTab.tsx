import { type ReactNode, useCallback, useEffect, useState } from "react";
import { useLiveRefresh } from "../../../../shared/live/useLiveRefresh";
import type { Channel } from "../../../../app/api";
import {
  DEFAULT_LIST_LIMIT,
  DEFAULT_LIST_STEP,
  growWindowLimit,
  headWindow,
} from "../../../../shared/data/listWindow";
import { useDebouncedValue } from "../../hooks/useDebouncedValue";

type CardAction = (fn: () => Promise<unknown>) => Promise<void>;

export function KnowledgeListTab<Card extends { id: string }>({
  channels, list, searchLabel, placeholder, initialStatus, statuses, note, empty, renderCard,
}: {
  channels: Channel[];
  list: (filters: { q: string; status: string; workspace_id: string; limit: number }) =>
    Promise<{ items: Card[]; total: number }>;
  searchLabel: string;
  placeholder: string;
  initialStatus: string;
  statuses: Record<string, string>;
  note?: string;
  empty: ReactNode;
  renderCard: (card: Card, busy: boolean, act: CardAction) => ReactNode;
}) {
  const [cards, setCards] = useState<Card[]>([]);
  const [total, setTotal] = useState(0);
  const [query, setQuery] = useState("");
  const debouncedQuery = useDebouncedValue(query);
  const [status, setStatus] = useState(initialStatus);
  const [workspaceId, setWorkspaceId] = useState("");
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState<string | null>(null);
  const [limit, setLimit] = useState(DEFAULT_LIST_LIMIT);
  const [error, setError] = useState<string | null>(null);
  const page = headWindow(cards, limit);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const page = await list({
        q: debouncedQuery,
        status,
        workspace_id: workspaceId,
        limit: 500,
      });
      setCards(page.items);
      setTotal(page.total);
    } catch (e) {
      setError(String(e));
    } finally {
      setLoading(false);
    }
  }, [list, debouncedQuery, status, workspaceId]);

  useEffect(() => { void load(); }, [load]);

  useLiveRefresh(load, {
    topics: ["task", "proposal"],
    tickMinGapMs: 15_000,
    pollMs: 60_000,
    initial: false,
  });

  const act = async (card: Card, fn: () => Promise<unknown>) => {
    setBusy(card.id);
    setError(null);
    try {
      await fn();
      await load();
    } catch (e) {
      setError(String(e));
    } finally {
      setBusy(null);
    }
  };

  return (
    <div>
      <div className="knowledge-scope-toolbar">
        <input type="search" value={query} onChange={(e) => setQuery(e.target.value)}
          placeholder={placeholder} aria-label={searchLabel} />
        <select value={status} onChange={(e) => setStatus(e.target.value)} aria-label="按状态筛选">
          {Object.entries(statuses).map(([value, label]) => (
            <option key={value} value={value}>{label}</option>
          ))}
        </select>
        <select value={workspaceId} onChange={(e) => setWorkspaceId(e.target.value)} aria-label="按频道筛选">
          <option value="">全部频道</option>
          {channels.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
        </select>
        <span className="muted knowledge-scope-count">
          共 {total} 条{total > 500 ? "，显示前 500 条" : ""}
        </span>
      </div>
      {note && <p className="muted knowledge-scope-note">{note}</p>}
      {error && <p className="error">{error}</p>}
      {loading ? (
        <p className="muted">加载中…</p>
      ) : cards.length === 0 ? (
        empty
      ) : (
        <ul className="knowledge-record-list">
          {page.visible.map((card) => renderCard(card, busy === card.id, (fn) => act(card, fn)))}
          {page.hidden > 0 && (
            <li>
              <button type="button" className="small"
                onClick={() => setLimit(growWindowLimit(limit, cards.length, DEFAULT_LIST_STEP))}>
                显示更多 {page.hidden} 条
              </button>
            </li>
          )}
        </ul>
      )}
    </div>
  );
}
