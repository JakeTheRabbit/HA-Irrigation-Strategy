import type { Reading, Span } from "./day-timeline";

/** The maths of a zone's 24-hour trend chart: its scales, its day's high and low, and a reading in
 * words against its target. Pure, so it is tested without drawing. */

export interface TrendScale {
  min: number;
  max: number;
  /** Round gridline values inside the scale. */
  ticks: number[];
}
interface ScaleOptions {
  /** Room left beyond the readings, in the unit of the readings. */
  pad: number;
  /** The scale is never narrower than this: a flat line stays flat instead of showing noise. */
  minSpan: number;
  /** A target edge this near the readings is taken onto the scale. */
  reach: number;
  steps: readonly number[];
  ceiling?: number;
  /** Share of the scale kept clear above the highest and below the lowest reading, where they are named. */
  labels?: number;
}
export const VWC_SCALE: ScaleOptions = { pad: 2, minSpan: 12, reach: 6, labels: 0.15, steps: [5, 10, 20, 25], ceiling: 100 };
export const EC_SCALE: ScaleOptions = { pad: 0.3, minSpan: 1.6, reach: 1, steps: [0.5, 1, 2, 5] };

/** A scale fitted to the readings, so their shape is readable. Of a target band it always takes in
 * the edge nearest the readings (how far off target they are), and the far edge only where that is
 * close: a wide band must not flatten the line. */
export function trendScale(
  values: readonly (number | null | undefined)[],
  bands: readonly (readonly [number, number] | null)[],
  options: ScaleOptions,
  maxTicks = 4,
): TrendScale {
  const known = values.filter((v): v is number => typeof v === "number" && Number.isFinite(v));
  const edges = bands.filter((band): band is readonly [number, number] => band !== null);
  const base = known.length ? known : edges.flat();
  if (!base.length) return { min: 0, max: options.minSpan, ticks: [0] };
  const low = Math.min(...base),
    high = Math.max(...base);
  let min = low - options.pad,
    max = high + options.pad;
  for (const [from, to] of edges) {
    // Past the nearest edge by a little more, so the band shows as a band and not as a line.
    if (from > high) max = Math.max(max, from + options.pad * 1.5);
    if (to < low) min = Math.min(min, to - options.pad * 1.5);
    if (from >= low - options.reach && from <= high) min = Math.min(min, from - options.pad / 2);
    if (to <= high + options.reach && to >= low) max = Math.max(max, to + options.pad / 2);
  }
  const clear = options.labels ?? 0;
  const span = Math.max(max - min, (high - low) / (1 - 2 * clear));
  max = Math.max(max, high + clear * span);
  min = Math.min(min, low - clear * span);
  if (max - min < options.minSpan) {
    const middle = (min + max) / 2;
    min = middle - options.minSpan / 2;
    max = middle + options.minSpan / 2;
  }
  if (min < 0) {
    max -= min;
    min = 0;
  }
  if (options.ceiling !== undefined && max > options.ceiling) max = options.ceiling;
  const count = (step: number) => Math.floor(max / step) - Math.ceil(min / step) + 1;
  const step = options.steps.find((each) => count(each) <= maxTicks) ?? options.steps.at(-1)!;
  const ticks: number[] = [];
  for (let i = Math.ceil(min / step - 1e-9); i * step <= max + 1e-9; i++) ticks.push(Math.round(i * step * 1000) / 1000);
  return { min, max, ticks };
}

/** Round gridline values between two ends: at most `most` of them, on a 1, 2, 2.5 or 5 step. */
export function roundTicks(min: number, max: number, most = 5): number[] {
  if (!(max > min)) return [min];
  const size = 10 ** Math.floor(Math.log10(max - min));
  const steps = [0.1, 0.2, 0.25, 0.5, 1, 2, 2.5, 5].map((each) => each * size);
  const first = (step: number) => Math.ceil(min / step - 1e-9);
  const last = (step: number) => Math.floor(max / step + 1e-9);
  const step = steps.find((each) => last(each) - first(each) + 1 <= most) ?? steps.at(-1)!;
  const ticks: number[] = [];
  for (let i = first(step); i <= last(step); i++) ticks.push(Number((i * step).toPrecision(10)));
  return ticks;
}

/** The highest and lowest reading of the window; null without two different readings. */
export function extremes(points: readonly Reading[]): { high: Reading; low: Reading } | null {
  if (points.length < 2) return null;
  let high = points[0],
    low = points[0];
  for (const point of points) {
    if (point.value > high.value) high = point;
    if (point.value < low.value) low = point;
  }
  return high.value > low.value ? { high, low } : null;
}

/** The hours the lights were off inside `span`, from each grow-day's lights-off to its end. */
export function nights(span: Span, days: readonly (Span & { lightsOff: number })[]): Span[] {
  return days
    .map((day) => ({ start: Math.max(span.start, day.lightsOff), end: Math.min(span.end, day.end) }))
    .filter((night) => night.end > night.start)
    .sort((a, b) => a.start - b.start);
}
/** The rest of `span`: the hours the lights were on. */
export function litHours(span: Span, dark: readonly Span[]): Span[] {
  const lit: Span[] = [];
  let from = span.start;
  for (const night of dark) {
    if (night.start > from) lit.push({ start: from, end: night.start });
    from = Math.max(from, night.end);
  }
  if (from < span.end) lit.push({ start: from, end: span.end });
  return lit;
}

/** How far a reading is outside its target, signed; 0 inside it. */
export const offTarget = (value: number, [low, high]: readonly [number, number]) =>
  value < low ? value - low : value > high ? value - high : 0;

export interface Verdict {
  text: string;
  /** "off" is a warning; "ok" is on target; "free" is not held to the target just now. */
  tone: "ok" | "off" | "free";
}
/** A zone's moisture in words. It is held to its target only in P2: before that it ramps up to it,
 * overnight it dries back from it, and a timer zone is not steered at all. */
export function vwcVerdict(
  value: number | null,
  band: readonly [number, number] | null,
  zone: { phase: string | null; timer: boolean },
  points: (value: number) => string,
): Verdict | null {
  if (value === null) return null;
  if (zone.timer) return { text: "Not held, timer", tone: "free" };
  if (!band) return null;
  const off = offTarget(value, band);
  if (zone.phase === "P2" && off)
    return { text: `${points(Math.abs(off))} pts ${off > 0 ? "above" : "below"} target`, tone: "off" };
  if (zone.phase === "P1" && off < 0) return { text: "Ramping up to target", tone: "free" };
  if (zone.phase === "P3" || zone.phase === "P0") return { text: "Drying back", tone: "free" };
  return off ? null : { text: "On target", tone: "ok" };
}
/** Pore EC in words: its target holds all day. */
export function ecVerdict(
  value: number | null,
  band: readonly [number, number] | null,
  amount: (value: number) => string,
): Verdict | null {
  if (value === null || !band) return null;
  const off = offTarget(value, band);
  return off
    ? { text: `${amount(Math.abs(off))} ${off > 0 ? "above" : "below"} target`, tone: "off" }
    : { text: "On target", tone: "ok" };
}
/** The dryback so far today against the stage's range. The range is for the whole night, so a small
 * one is only too shallow once the night is over (P0); too deep is too deep at any hour. */
export function drybackState(
  points: number | null,
  band: readonly [number, number] | null,
  phase: string | null,
): "High" | "Low" | "so far" | null {
  if (points === null || !band) return null;
  if (points > band[1]) return "High";
  if (points >= band[0]) return null;
  return phase === "P0" ? "Low" : "so far";
}

/** An alert's sentence without the room and zone it already sits in: "F1 · Zone 1: this zone is
 * outside the stage arc" reads "This zone is outside the stage arc" on F1's Zone 1. */
export function withoutPlace(text: string, places: readonly string[]): string {
  let rest = text;
  for (const place of places) {
    if (!rest.toLowerCase().startsWith(place.toLowerCase())) continue;
    const after = rest.slice(place.length).match(/^\s*[·:]\s*/);
    if (after) rest = rest.slice(place.length + after[0].length);
  }
  return rest && rest !== text ? rest.charAt(0).toUpperCase() + rest.slice(1) : text;
}
