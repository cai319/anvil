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
 * 频道页深链：定位到某个频道的指定页签。
 *
 * 无频道时落到内置「#无主题」视图（未绑定频道的任务），保证归档任务等
 * 深链始终有可打开的落点，而不是指向不存在的独立归档页。
 */
export function channelTabHref(
  channelId: string | null | undefined,
  tab: string,
): string {
  const channel = channelId || UNBOUND_CHANNEL_VIEW;
  return `/channels?channel=${encodeURIComponent(channel)}&tab=${encodeURIComponent(tab)}`;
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
