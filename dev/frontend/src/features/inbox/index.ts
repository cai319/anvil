/** Public entry for the inbox feature (human decision inbox). */
export { Inbox } from "./components/Inbox";
export { inboxApi } from "./api/inbox";
export type { InboxItem, InboxDraftMeta } from "./api/inbox";
export {
  INBOX_BUCKETS,
  bucketCounts,
  filterInbox,
  groupInbox,
  signalsOf,
} from "./model/inboxLayout";
