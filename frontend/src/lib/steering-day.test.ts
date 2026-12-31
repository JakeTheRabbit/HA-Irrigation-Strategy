import { describe, expect, it } from "vitest";
import { growDay } from "./day-timeline";
import { daysInto } from "./steering-day";

const HOUR = 3_600_000;
const days = (now: string, timeZone: string) => {
  const at = Date.parse(now);
  const hours = () => ({ on: 6, off: 18 });
  return daysInto(at - 24 * HOUR, growDay(6, 18, at, timeZone)!, hours, timeZone);
};

describe("the grow-days a 24-hour window reaches into", () => {
  it("is the day before", () => {
    const [before, ...more] = days("2026-06-10T14:00:00Z", "America/New_York");
    expect(new Date(before.start).toISOString()).toBe("2026-06-09T10:00:00.000Z");
    expect(more).toEqual([]);
  });
  it("is two just after the clocks go forward, so no part of the window is left unread", () => {
    // 06:30 on 8 March 2026: the grow-day before began at 06:00, 23 and a half hours ago.
    const now = "2026-03-08T10:30:00Z";
    const before = days(now, "America/New_York");
    expect(before).toHaveLength(2);
    expect(before.at(-1)!.start).toBeLessThanOrEqual(Date.parse(now) - 24 * HOUR);
  });
});
