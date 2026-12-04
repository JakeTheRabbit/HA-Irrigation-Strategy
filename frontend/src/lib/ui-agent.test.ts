import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import { describe, expect, it } from "vitest";
import { agentTools } from "@ui-sdk/react/agent";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Switch, SwitchThumb } from "@ui-sdk/react/switch";
import { PageTabs } from "@/components/page-tabs";

describe("ui-sdk integration and agent readiness", () => {
  it("exposes standard ui-sdk agent tools", () => {
    const names = agentTools.map((tool) => tool.name);
    expect(names).toEqual(expect.arrayContaining(["snapshot", "act", "query"]));
  });

  it("renders accessible ui-sdk controls with data-slot and safety confirmation markers", () => {
    const markup = renderToStaticMarkup(
      createElement(
        "div",
        null,
        createElement(Label, { htmlFor: "target-vwc" }, "P1 target VWC"),
        createElement(Input, { id: "target-vwc", defaultValue: "55", "aria-label": "P1 target VWC" }),
        createElement(
          Switch,
          { "aria-label": "pH auto correct", defaultChecked: false },
          createElement(SwitchThumb),
        ),
        createElement(
          Button,
          { "data-agent-confirm": "Stop all pumps and valves in F2" },
          "Stop F2",
        ),
      ),
    );
    expect(markup).toContain('data-slot="label"');
    expect(markup).toContain('data-slot="input"');
    expect(markup).toContain('data-slot="switch"');
    expect(markup).toContain('role="switch"');
    expect(markup).toContain('data-slot="button"');
    expect(markup).toContain('data-agent-confirm="Stop all pumps and valves in F2"');
  });

  it("renders workspace PageTabs with ui-sdk tablist semantics", () => {
    const markup = renderToStaticMarkup(
      createElement(PageTabs, {
        page: "plan/timers",
        navigate: () => {},
      }),
    );
    expect(markup).toContain('data-slot="tabs"');
    expect(markup).toContain('role="tablist"');
    expect(markup).toContain('role="tab"');
    expect(markup).toContain('aria-selected="true"');
  });
});
