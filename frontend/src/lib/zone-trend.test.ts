import { describe, expect, it } from "vitest";
import {
  drybackState,
  EC_SCALE,
  ecVerdict,
  extremes,
  fitLabels,
  litHours,
  nights,
  offTarget,
  roundTicks,
  trendScale,
  turnCause,
  turns,
  VWC_SCALE,
  vwcVerdict,
  withoutPlace,
} from "./zone-trend";

const one = (value: number) => value.toFixed(1);

describe("trend scale", () => {
  it("fits a low pore EC and takes in only the near edge of a wide target", () => {
    const scale = trendScale([2.9, 4.4], [[5, 10]], EC_SCALE, 3);
    expect(scale.max).toBeGreaterThan(5);
    expect(scale.max).toBeLessThan(6);
    expect(scale.min).toBeLessThan(2.9);
    expect(scale.min).toBeGreaterThanOrEqual(2);
  });
  it("shows the whole band when the readings are in it", () => {
    const scale = trendScale([39, 42], [[38, 43]], VWC_SCALE);
    expect(scale.min).toBeLessThanOrEqual(38);
    expect(scale.max).toBeGreaterThanOrEqual(43);
    expect(scale.max - scale.min).toBeGreaterThanOrEqual(VWC_SCALE.minSpan);
  });
  it("has round gridlines inside the scale and never leaves 0 to 100", () => {
    const scale = trendScale([34.1, 62.7], [[38, 45]], VWC_SCALE);
    expect(scale.ticks.length).toBeGreaterThanOrEqual(2);
    expect(scale.ticks.length).toBeLessThanOrEqual(4);
    for (const tick of scale.ticks) {
      expect(tick % 5).toBe(0);
      expect(tick).toBeGreaterThanOrEqual(scale.min);
      expect(tick).toBeLessThanOrEqual(scale.max);
    }
    expect(trendScale([99], [], VWC_SCALE).max).toBe(100);
    expect(trendScale([0.2], [], EC_SCALE).min).toBe(0);
  });
  it("leaves room to name the highest and lowest reading clear of the line", () => {
    const scale = trendScale([31, 67.2], [[38, 45]], VWC_SCALE);
    const span = scale.max - scale.min;
    expect((scale.max - 67.2) / span).toBeGreaterThan(0.14);
    expect((31 - scale.min) / span).toBeGreaterThan(0.14);
  });
  it("falls back to the target, then to an empty scale, without readings", () => {
    const scale = trendScale([null, undefined], [[50, 55]], VWC_SCALE);
    expect(scale.min).toBeLessThan(50);
    expect(scale.max).toBeGreaterThan(55);
    expect(trendScale([], [null], EC_SCALE)).toEqual({ min: 0, max: 1.6, ticks: [0] });
  });
});

describe("round gridlines", () => {
  it("lands on round values inside the range", () => {
    expect(roundTicks(40.4, 64)).toEqual([40, 45, 50, 55, 60].filter((v) => v >= 40.4).concat());
    expect(roundTicks(3.24, 10)).toEqual([4, 6, 8, 10]);
    expect(roundTicks(0.61, 7)).toEqual([2, 4, 6]);
    expect(roundTicks(5, 5)).toEqual([5]);
  });
  it("never draws more than asked for", () => {
    for (const [low, high] of [[0, 1], [1.2, 1.9], [10.3, 96], [380, 1520]])
      expect(roundTicks(low, high, 5).length).toBeLessThanOrEqual(5);
  });
});

describe("the day's high and low", () => {
  it("finds both, and neither on a flat or single reading", () => {
    const points = [40, 55, 35, 47].map((value, time) => ({ time, value }));
    expect(extremes(points)).toEqual({ high: points[1], low: points[2] });
    expect(extremes([{ time: 1, value: 4 }])).toBeNull();
    expect(extremes([{ time: 1, value: 4 }, { time: 2, value: 4 }])).toBeNull();
  });
});

describe("lights over a rolling day", () => {
  it("splits the window into nights and lit hours", () => {
    const span = { start: 10, end: 34 };
    const days = [
      { start: 24, lightsOff: 36, end: 48 },
      { start: 0, lightsOff: 12, end: 24 },
    ];
    const dark = nights(span, days);
    expect(dark).toEqual([{ start: 12, end: 24 }]);
    expect(litHours(span, dark)).toEqual([{ start: 10, end: 12 }, { start: 24, end: 34 }]);
  });
});

describe("readings in words", () => {
  const band = [38, 43] as const;
  it("says how far off target, and which way, only while the zone is held (P2)", () => {
    expect(offTarget(47.4, band)).toBeCloseTo(4.4);
    expect(offTarget(40, band)).toBe(0);
    const p2 = { phase: "P2", timer: false };
    expect(vwcVerdict(47.4, band, p2, one)).toEqual({ text: "4.4 pts above target", tone: "off" });
    expect(vwcVerdict(36, band, p2, one)).toEqual({ text: "2.0 pts below target", tone: "off" });
    expect(vwcVerdict(40, band, p2, one)).toEqual({ text: "On target", tone: "ok" });
  });
  it("does not warn while a zone ramps, dries back or runs on a timer", () => {
    expect(vwcVerdict(30, band, { phase: "P1", timer: false }, one)?.tone).toBe("free");
    expect(vwcVerdict(30, band, { phase: "P3", timer: false }, one)).toEqual({ text: "Drying back", tone: "free" });
    expect(vwcVerdict(60, null, { phase: null, timer: true }, one)?.text).toBe("Not held, timer");
    expect(vwcVerdict(null, band, { phase: "P2", timer: false }, one)).toBeNull();
  });
  it("holds pore EC to its target all day", () => {
    expect(ecVerdict(3.8, [5, 10], one)).toEqual({ text: "1.2 below target", tone: "off" });
    expect(ecVerdict(6, [5, 10], one)?.tone).toBe("ok");
    expect(ecVerdict(6, null, one)).toBeNull();
  });
  it("calls a small dryback shallow only once the night is over", () => {
    expect(drybackState(5, [15, 25], "P2")).toBe("so far");
    expect(drybackState(5, [15, 25], "P3")).toBe("so far");
    expect(drybackState(5, [15, 25], "P0")).toBe("Low");
    expect(drybackState(30, [15, 25], "P3")).toBe("High");
    expect(drybackState(20, [15, 25], "P0")).toBeNull();
  });
});

describe("an alert inside its own zone", () => {
  it("drops the room and zone it already sits in, and nothing else", () => {
    expect(withoutPlace("F1 · Zone 1: this zone is outside the stage arc (CS-705)", ["F1", "Zone 1"])).toBe(
      "This zone is outside the stage arc (CS-705)",
    );
    expect(withoutPlace("Back sensor silent 3 h", ["Room B", "Zone 2"])).toBe("Back sensor silent 3 h");
    expect(withoutPlace("F1 pump did not start", ["F1", "Zone 1"])).toBe("F1 pump did not start");
  });
});

describe("peaks and lows", () => {
  const at = (minutes: number, value: number) => ({ time: minutes * 60_000, value });
  // Dries overnight, is lifted by two shots, dries again, then one more shot.
  const line = [at(0, 50), at(300, 40), at(600, 36), at(605, 36), at(612, 40), at(620, 39.7), at(630, 45), at(780, 41), at(785, 46), at(800, 44)];
  const shot = (minutes: number) => ({ start: minutes * 60_000, end: (minutes + 3) * 60_000, open: false, phase: "P1", reason: null });
  const list = turns(line, 1);

  it("names every turn of a point or more, and no smaller wobble", () => {
    expect(list.map((turn) => [turn.kind, turn.value])).toEqual([
      ["peak", 50],
      ["low", 36],
      ["peak", 45],
      ["low", 41],
      ["peak", 46],
    ]);
    // A flat bottom turns where the rise starts.
    expect(list[1].time).toBe(605 * 60_000);
    expect(list.map((turn) => turn.change)).toEqual([null, -14, 9, -4, 5]);
  });
  it("has none on a flat or empty line", () => {
    expect(turns([], 1)).toEqual([]);
    expect(turns([at(0, 40), at(60, 40.4), at(120, 40)], 1)).toEqual([]);
  });
  it("says what moved the line: the shots, or the drying and whether it was overnight", () => {
    const shots = [shot(606), shot(622), shot(781)];
    const dark = [{ start: 60 * 60_000, end: 590 * 60_000 }];
    expect(list.map((_, i) => turnCause(list, i, shots, dark))).toEqual([
      null,
      { dried: 605 * 60_000, overnight: true },
      { shots: 2 },
      { dried: 150 * 60_000, overnight: false },
      { shots: 1 },
    ]);
  });
  it("keeps the biggest swings' labels where they would cover each other", () => {
    const label = (left: number, rank: number) => ({ left, right: left + 30, top: 0, bottom: 12, rank });
    expect(fitLabels([label(0, 1), label(20, 5), label(60, 2)]).map((l) => l.left)).toEqual([20, 60]);
  });
});
