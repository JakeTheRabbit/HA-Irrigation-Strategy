import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, test } from "vitest";
import { NeedsAttention } from "./needs-attention";

const item = (key: string, level: "critical" | "warning") => ({
  key,
  text: `Zone 1: ${key}`,
  level,
  alert: false,
  page: "zone" as const,
});

describe("the room's needs-attention count", () => {
  test("names the alert inbox, so live faults and an empty inbox do not read as a contradiction", () => {
    const html = renderToStaticMarkup(
      createElement(NeedsAttention, {
        items: [item("a", "critical"), item("b", "warning")],
        open: () => {},
        alerts: 0,
      }),
    );
    expect(html).toContain("1 fault · 1 warning");
    expect(html).toContain("Alert inbox: none open");
    expect(html).not.toContain("No open alerts");
  });
  test("counts open alerts in the inbox", () => {
    const html = renderToStaticMarkup(
      createElement(NeedsAttention, { items: [], open: () => {}, alerts: 3 }),
    );
    expect(html).toContain("Alert inbox: 3 open");
    expect(html).toContain('data-facility-alerts="3"');
  });
});
