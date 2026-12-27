import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";

import { VirtualList } from "./VirtualList";

function items(count: number): number[] {
  return Array.from({ length: count }, (_, index) => index);
}

function markup(count: number, viewport = 400, itemHeight = 40): string {
  return renderToStaticMarkup(createElement(VirtualList<number>, {
    items: items(count),
    itemHeight,
    defaultViewportHeight: viewport,
    overscan: 2,
    className: "budget-list",
    getKey: (item) => `row-${item}`,
    renderItem: (item) => createElement("span", null, `row ${item}`),
  }));
}

function countNodes(html: string): number {
  return (html.match(/<[a-z][a-z0-9-]*[\s>]/gi) || []).length;
}

describe("VirtualList render-node budget (#490)", () => {
  it("renders only the viewport rows for a 1000-row list", () => {
    const html = markup(1000);
    const rows = html.match(/data-virtual-row/g) || [];
    // viewport 400 / itemHeight 40 = 10 rows + 2 overscan below (none above at top).
    expect(rows).toHaveLength(12);
    expect(html).toContain("row 0");
    expect(html).toContain("row 11");
    expect(html).not.toContain("row 12<");
    expect(html).not.toContain("row 999");
    // Top-level DOM nodes stay tiny even for a 10k-row list.
    expect(countNodes(html)).toBeLessThanOrEqual(40);
  });

  it("keeps the node budget bounded as the list grows to 10k rows", () => {
    const html = markup(10_000);
    expect(countNodes(html)).toBeLessThanOrEqual(40);
    expect((html.match(/data-virtual-row/g) || []).length).toBeLessThanOrEqual(12);
  });

  it("keeps future replay events outside both the DOM and scroll range", () => {
    const html = renderToStaticMarkup(createElement(VirtualList<number>, {
      items: items(10_000), itemCount: 2, itemHeight: 40,
      getKey: String, renderItem: (item) => createElement("span", null, item),
    }));
    expect(html).toContain('data-virtual-total="2"');
    expect(html).toContain("min-height:80px");
    expect(html.match(/data-virtual-row/g)).toHaveLength(2);
  });

  it("renders the empty slot and no rows for an empty list", () => {
    const html = renderToStaticMarkup(createElement(VirtualList<number>, {
      items: [],
      itemHeight: 40,
      getKey: (item) => String(item),
      renderItem: (item) => createElement("span", null, item),
      empty: createElement("p", null, "nothing here"),
    }));
    expect(html).toContain("nothing here");
    expect(html).not.toContain("data-virtual-row");
  });
});
