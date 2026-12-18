import { describe, expect, it } from "vitest";
import {
  UNBOUND_CHANNEL_VIEW,
  channelSelectionSearch,
  channelTabHref,
  parseChannelSelection,
} from "./channelView";

const TABS = ["overview", "tasks", "knowledge", "assets", "participants", "settings"];

describe("parseChannelSelection", () => {
  it("reads channel and tab from the query string", () => {
    expect(parseChannelSelection("?channel=ch_1&tab=knowledge", TABS))
      .toEqual({ channel: "ch_1", tab: "knowledge" });
  });

  it("drops unknown tabs but keeps the channel", () => {
    expect(parseChannelSelection("?channel=ch_1&tab=bogus", TABS))
      .toEqual({ channel: "ch_1", tab: null });
  });

  it("returns nulls without query parameters", () => {
    expect(parseChannelSelection("", TABS)).toEqual({ channel: null, tab: null });
  });
});

describe("channelTabHref", () => {
  it("builds a deep link to a channel tab", () => {
    expect(channelTabHref("ch_1", "tasks")).toBe("/channels?channel=ch_1&tab=tasks");
  });

  it("falls back to the built-in unbound view when no channel is given", () => {
    expect(channelTabHref(null, "tasks"))
      .toBe(`/channels?channel=${UNBOUND_CHANNEL_VIEW}&tab=tasks`);
    expect(channelTabHref(undefined, "tasks"))
      .toBe(`/channels?channel=${UNBOUND_CHANNEL_VIEW}&tab=tasks`);
  });

  it("encodes reserved characters in the channel id", () => {
    expect(channelTabHref("c 1/子", "tasks"))
      .toBe("/channels?channel=c%201%2F%E5%AD%90&tab=tasks");
  });

  it("round-trips through parseChannelSelection", () => {
    const search = new URL(channelTabHref("ch_2", "tasks"), "http://localhost").search;
    expect(parseChannelSelection(search, TABS))
      .toEqual({ channel: "ch_2", tab: "tasks" });
  });
});

describe("channelSelectionSearch", () => {
  it("sets the selected channel and preserves unrelated parameters", () => {
    expect(channelSelectionSearch("?tab=tasks&from=inbox", { channel: "ch_2" }))
      .toBe("?tab=tasks&from=inbox&channel=ch_2");
  });

  it("updates the tab without dropping the channel", () => {
    expect(channelSelectionSearch("?channel=ch_2", { tab: "assets" }))
      .toBe("?channel=ch_2&tab=assets");
  });

  it("removes parameters when the patch value is null", () => {
    expect(channelSelectionSearch("?channel=ch_2&tab=assets", { channel: null, tab: null }))
      .toBe("");
  });

  it("keeps the built-in unbound view in the URL", () => {
    expect(channelSelectionSearch("", { channel: UNBOUND_CHANNEL_VIEW }))
      .toBe(`?channel=${UNBOUND_CHANNEL_VIEW}`);
    expect(parseChannelSelection(
      channelSelectionSearch("", { channel: UNBOUND_CHANNEL_VIEW }), TABS).channel,
    ).toBe(UNBOUND_CHANNEL_VIEW);
  });
});
