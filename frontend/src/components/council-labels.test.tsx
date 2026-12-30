import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, test } from "vitest";
import { NeedsAttention } from "./needs-attention";
import { DayRail } from "./steering-lane";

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

describe("the day rail's hour ticks", () => {
  const hour = 3_600_000;
  const start = Date.UTC(2026, 9, 18, 8);
  test("drop a tick that would print over the Now label (15:00 beside now 15:50 on a 16 h day)", () => {
    const html = renderToStaticMarkup(
      createElement(DayRail, {
        span: { start, end: start + 16 * hour },
        lightsOn: start,
        lightsOff: start + 12 * hour,
        phases: [],
        now: start + 7 * hour + 50 * 60_000,
        timeZone: "UTC",
      }),
    );
    expect(html).toContain(">Now<");
    expect(html).not.toContain(">15:00<");
    expect(html).toContain(">12:00<");
  });
});
