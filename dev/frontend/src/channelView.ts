/** 频道页内置的“#无主题”视图：不是真实频道对象，只展示未绑定频道的任务。 */
export const UNBOUND_CHANNEL_VIEW = "__unbound__";

export interface ChannelSelection {
  channel: string | null;
  tab: string | null;
}

export interface ChannelSelectionPatch {
  channel?: string | null;
  tab?: string | null;
}

/** 从 URL query 解析频道选择；未知页签回退为 null（由页面决定默认页签）。 */
export function parseChannelSelection(
  search: string,
  validTabs: readonly string[],
): ChannelSelection {
  const params = new URLSearchParams(search);
  const tab = params.get("tab");
  return {
    channel: params.get("channel"),
    tab: tab && validTabs.includes(tab) ? tab : null,
  };
}

/**
 * 把频道/页签选择合并进现有 query，保留其他参数（如来源深链）。
 * 值为 null/空时删除该参数，避免 URL 表达过期选择。
 */
export function channelSelectionSearch(
  search: string,
  patch: ChannelSelectionPatch,
): string {
  const params = new URLSearchParams(search);
  if ("channel" in patch) {
    if (patch.channel) params.set("channel", patch.channel);
    else params.delete("channel");
  }
  if ("tab" in patch) {
    if (patch.tab) params.set("tab", patch.tab);
    else params.delete("tab");
  }
  const qs = params.toString();
  return qs ? `?${qs}` : "";
}
