import { describe, expect, it, vi } from "vitest";
import { parseRoute } from "./routes";
import { pagedQuery } from "./parity-api";
import { explorerCsv } from "./history-explorer";
import { haSessionToken } from "./client";

describe("Phase 4 frontend hardening & performance regressions", () => {
  it("parseRoute rejects Object.prototype keys like toString, constructor, and __proto__", () => {
    for (const bad of ["toString", "constructor", "valueOf", "hasOwnProperty", "__proto__"]) {
      expect(parseRoute(`#/${bad}`).route.page).toBe("today");
      expect(parseRoute("", `?view=${bad}`).route.page).toBe("today");
    }
  });

  it("pagedQuery breaks on duplicate cursor and honors AbortSignal", async () => {
    let calls = 0;
    const stuckController = {
      operator: vi.fn(async () => {
        calls += 1;
        return {
          api: 2,
          ok: true,
          data: {
            events: [{ id: `e-${calls}`, ts: "2026-10-21T00:00:00Z", kind: "shot.completed", room: "", data: {} }],
            cursor: "same-cursor",
          },
        };
      }),
    };
    const res = await pagedQuery(stuckController as never, { room_id: "room:", since: "2026-10-21T00:00:00Z" });
    expect(res.kind).toBe("ok");
    // Must stop on the second page when the duplicate cursor repeats instead of looping forever.
    expect(calls).toBe(2);

    const ac = new AbortController();
    ac.abort();
    const aborted = await pagedQuery(
      stuckController as never,
      { room_id: "room:", since: "2026-10-21T00:00:00Z" },
      5000,
      ac.signal,
    );
    expect(aborted.kind).toBe("error");
  });

  it("explorerCsv neutralizes spreadsheet formula injection and escapes CR while preserving negative numbers", () => {
    const csv = explorerCsv(
      [Date.parse("2026-10-21T12:00:00Z")],
      [
        { label: "=CMD|' /C calc'!A0", unit: "%", values: [-12.5] },
        { label: "@SUM(A1:A2)\r\nnext", unit: "mS/cm", values: [2.4] },
      ],
      "UTC",
    );
    const lines = csv.trim().split("\n");
    expect(lines[0]).toContain("'=CMD|' /C calc'!A0 (%)");
    expect(lines[0]).toContain("\"'@SUM(A1:A2)\r");
    expect(csv).toContain(",-12.5,2.4");
  });

  it("haSessionToken rejects expired OAuth tokens cleanly", () => {
    const store: Record<string, string> = {};
    vi.stubGlobal("localStorage", {
      getItem: (k: string) => store[k] ?? null,
      setItem: (k: string, v: string) => {
        store[k] = v;
      },
    });
    const warn = vi.spyOn(console, "warn").mockImplementation(() => {});
    try {
      store["hassTokens"] = JSON.stringify({ access_token: "stale-tok", expires: Date.now() - 60_000 });
      expect(haSessionToken()).toBe("");
      expect(warn).toHaveBeenCalled();

      store["hassTokens"] = JSON.stringify({ access_token: "fresh-tok", expires: Date.now() + 60_000 });
      expect(haSessionToken()).toBe("fresh-tok");

      store["hassTokens"] = JSON.stringify({ access_token: "no-exp-tok" });
      expect(haSessionToken()).toBe("no-exp-tok");
    } finally {
      warn.mockRestore();
      vi.unstubAllGlobals();
    }
  });
});
