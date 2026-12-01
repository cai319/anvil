import { describe, expect, it } from "vitest";
import {
  UNBOUND_CHANNEL_VIEW,
  channelSelectionSearch,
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
