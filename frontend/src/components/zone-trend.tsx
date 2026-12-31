import { useEffect, useMemo, useRef, useState, type KeyboardEvent, type PointerEvent, type ReactNode } from "react";
import { valueAtTime } from "@/lib/day-chart";
import type { PhaseBand, Reading, Shot, Span } from "@/lib/day-timeline";
import { number } from "@/components/dashboard";
import { clock, hourTicks } from "@/lib/time";
import type { RoomDay, ZoneDay } from "@/lib/steering-day";
import {
  EC_SCALE,
  EC_TURN,
  extremes,
  fitLabels,
  litHours,
  trendScale,
  turnCause,
  turns,
  VWC_SCALE,
  VWC_TURN,
  type TrendScale,
  type Turn,
} from "@/lib/zone-trend";
import type { KeyItem } from "./chart-key";
import "./zone-trend.css";

const MINUTE = 60_000;
const PHASE_NAME: Record<string, string> = { P0: "Dryback", P1: "Ramp", P2: "Maintenance", P3: "Overnight" };
/** A probe silent for longer than this is a gap in its line, never a straight line across it. */
const GAP = 40 * MINUTE;

/** Heights in px, shared with the numbers beside the chart so each sits level with its own graph. */
export const TREND = { ribbon: 18, vwc: 164, shots: 20, ec: 84, gap: 12, hours: 20 };

/** One scale per measure for all of a room's zones, so the zones compare by eye. */
export function roomScales(
  day: RoomDay | undefined,
  zones: { id: number; vwc: number | null; ec: number | null; band: [number, number] | null }[],
  poreEc: [number, number] | null,
): { vwc: TrendScale; ec: TrendScale } {
  const inside = (points: Reading[] | undefined) =>
    (points ?? []).filter((p) => day && p.time >= day.span.start).map((p) => p.value);
  return {
    vwc: trendScale(
      zones.flatMap((z) => [z.vwc, ...inside(day?.zones?.get(z.id)?.vwc)]),
      zones.map((z) => z.band),
      VWC_SCALE,
      6,
    ),
    ec: trendScale(
      zones.flatMap((z) => [z.ec, ...inside(day?.zones?.get(z.id)?.ec)]),
      [poreEc],
      EC_SCALE,
      3,
    ),
  };
}

const duration = (ms: number) => {
  const seconds = Math.round(ms / 1000);
  return seconds < 60 ? `${seconds} s` : `${Math.floor(seconds / 60)} min${seconds % 60 ? ` ${seconds % 60} s` : ""}`;
};

/** One zone's last 24 hours: its phases, its moisture against its target with the day's high and
 * low named, a bar per shot (taller is longer), and its pore EC on its own scale underneath. The
 * pointer, a finger or the arrow keys read every line at a moment; `at` is shared by a room's
 * charts, so the same moment shows on all of them. */
export function ZoneTrend({
  name,
  day,
  zone,
  band,
  poreEc,
  scales,
  timeZone,
  at,
  onAt,
  ecText,
  titled = false,
}: {
  name: string;
  day: RoomDay;
  /** Null while the history loads. */
  zone: ZoneDay | null;
  band: [number, number] | null;
  poreEc: [number, number] | null;
  scales: { vwc: TrendScale; ec: TrendScale };
  timeZone: string;
  at: number | null;
  onAt: (time: number | null) => void;
  /** Pore EC as the display's units write it, without the unit. */
  ecText: (value: number) => string;
  /** Names each graph above it, where no number beside it does. */
  titled?: boolean;
}) {
  const box = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(0);
  const [mine, setMine] = useState(false);
  useEffect(() => {
    const element = box.current;
    if (!element) return;
    const observer = new ResizeObserver(([entry]) => setWidth(Math.floor(entry.contentRect.width)));
    observer.observe(element);
    return () => observer.disconnect();
  }, []);
  const { span, nights } = day;
  const narrow = width < 480;
  const L = 40,
    R = narrow ? 48 : 64;
  const plot = Math.max(40, width - L - R);
  const title = titled ? 16 : 0;
  const vwcTop = TREND.ribbon + 8 + title,
    vwcEnd = vwcTop + TREND.vwc,
    shotsEnd = vwcEnd + 4 + TREND.shots,
    ecTop = shotsEnd + TREND.gap + title,
    ecEnd = ecTop + TREND.ec,
    height = ecEnd + TREND.hours;
  const x = (time: number) => L + ((Math.max(span.start, Math.min(span.end, time)) - span.start) / (span.end - span.start)) * plot;
  const scaleY = (scale: TrendScale, top: number, end: number) => (value: number) =>
    end - ((Math.max(scale.min, Math.min(scale.max, value)) - scale.min) / (scale.max - scale.min)) * (end - top);
  const yVwc = scaleY(scales.vwc, vwcTop, vwcEnd),
    yEc = scaleY(scales.ec, ecTop, ecEnd);
  const inside = (points: Reading[]) => points.filter((p) => p.time >= span.start && p.time <= span.end);
  const vwc = useMemo(() => inside(zone?.vwc ?? []), [zone, span.start]); // eslint-disable-line react-hooks/exhaustive-deps
  const ec = useMemo(() => inside(zone?.ec ?? []), [zone, span.start]); // eslint-disable-line react-hooks/exhaustive-deps
  const shots = (zone?.shots ?? []).filter((s) => s.end >= span.start);
  const phases = (zone?.phases ?? []).filter((p) => p.end > span.start);
  const lit = litHours(span, nights);
  const day24 = extremes(vwc);
  const vwcTurns = useMemo(() => turns(vwc, VWC_TURN), [vwc]);
  const ecTurns = useMemo(() => turns(ec, EC_TURN), [ec]);
  const longest = Math.max(1, ...shots.map((s) => s.end - s.start));
  const step = narrow ? 6 : 3;
  const hours = hourTicks(span.start, span.end, step, timeZone).filter(
    // An hour under the "Now" label, or cut by the left edge, is left out.
    (t) => x(t) - L > 14 && L + plot - x(t) > 44,
  );
  const line = (points: Reading[], y: (value: number) => number) =>
    points
      .map((p, i) => `${i && p.time - points[i - 1].time <= GAP ? "L" : "M"}${x(p.time).toFixed(1)} ${y(p.value).toFixed(1)}`)
      .join("");

  const reading = at === null ? null : readAt(at, { vwc, ec, shots, phases });
  const near = at === null ? null : nearest(vwcTurns, (t) => Math.abs(x(t.time) - x(at)), SNAP);
  const turnHere = near ? vwcTurns.indexOf(near) : null;
  const point = (event: PointerEvent<HTMLDivElement>) => {
    const frame = event.currentTarget.getBoundingClientRect();
    const px = Math.max(L, Math.min(L + plot, event.clientX - frame.left));
    setMine(true);
    // On a peak or a low when it is this near, so its own value is read and not its slope's.
    const turn = nearest([...vwcTurns, ...ecTurns], (t) => Math.abs(x(t.time) - px), SNAP);
    onAt(turn?.time ?? span.start + ((px - L) / plot) * (span.end - span.start));
  };
  const leave = () => {
    setMine(false);
    onAt(null);
  };
  const keys = (event: KeyboardEvent<HTMLDivElement>) => {
    if (event.key === "Escape") return leave();
    const by = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
    if (!by) return;
    event.preventDefault();
    setMine(true);
    const next = (at ?? span.end) + by * (event.shiftKey ? 60 : 10) * MINUTE;
    onAt(Math.max(span.start, Math.min(span.end, next)));
  };
  const latest = vwc.at(-1) ?? null,
    latestEc = ec.at(-1) ?? null;
  const pct = (value: number) => `${number(value, 1)}%`;
  const summary = [
    `${name}, last 24 hours`,
    latest && `moisture now ${pct(latest.value)}`,
    day24 && `high ${pct(day24.high.value)} at ${clock(day24.high.time, timeZone)}, low ${pct(day24.low.value)} at ${clock(day24.low.time, timeZone)}`,
    band && `target ${number(band[0], 0)} to ${number(band[1], 0)}%`,
    `${shots.length} ${shots.length === 1 ? "shot" : "shots"}`,
    latestEc && `pore EC now ${ecText(latestEc.value)}${poreEc ? `, target ${ecText(poreEc[0])} to ${ecText(poreEc[1])}` : ""}`,
  ].filter(Boolean);
  /** A target band over the hours it applies, its edges dashed where they are on the scale. */
  const target = (range: [number, number], scale: TrendScale, y: (v: number) => number, spans: Span[], series: string) => {
    if (range[1] < scale.min || range[0] > scale.max) return null;
    return spans.map((s) => (
      <g key={s.start} className="trend-target" data-series={series}>
        <rect x={x(s.start)} width={x(s.end) - x(s.start)} y={y(range[1])} height={Math.max(1, y(range[0]) - y(range[1]))} />
        {range
          .filter((v) => v >= scale.min && v <= scale.max)
          .map((v) => (
            <line key={v} x1={x(s.start)} x2={x(s.end)} y1={y(v)} y2={y(v)} />
          ))}
      </g>
    ));
  };
  /** The target's range beside its band, on the right of the plot. */
  const targetLabel = (text: string, range: [number, number], y: (v: number) => number, top: number, end: number) => {
    const middle = Math.max(top + 12, Math.min(end - 14, (y(range[0]) + y(range[1])) / 2));
    return (
      <text x={L + plot + 8} y={middle - 2} className="trend-target-label">
        Target
        <tspan x={L + plot + 8} dy={14}>
          {text}
        </tspan>
      </text>
    );
  };
  return (
    <div className="zone-trend" data-zone-trend>
      <div
        ref={box}
        className="zone-trend-plot"
        role="group"
        tabIndex={0}
        aria-label={`${summary.join("; ")}. Left and right arrow keys read it at a time.`}
        style={{ height }}
        onPointerMove={point}
        onPointerDown={point}
        onPointerLeave={leave}
        onKeyDown={keys}
        onBlur={leave}
      >
        {width > 0 && (
          <svg width={width} height={height} aria-hidden="true">
            {phases.map((p, i) => {
              const from = x(p.start),
                w = x(Math.min(p.end, span.end)) - from;
              const full = `${p.phase} ${PHASE_NAME[p.phase] ?? ""}`;
              return (
                <g key={i} className="trend-phase" data-phase={p.phase}>
                  <rect x={from} y={0} width={Math.max(0, w - 1.5)} height={TREND.ribbon} rx={3} />
                  {w > 17 && (
                    <text x={from + (w > 30 ? 7 : (w - 1.5) / 2)} y={13} textAnchor={w > 30 ? undefined : "middle"}>
                      {w > full.length * 6.6 + 14 ? full : p.phase}
                    </text>
                  )}
                </g>
              );
            })}
            {titled && (
              <>
                <text className="trend-title" x={L} y={vwcTop - 6}>
                  VWC
                </text>
                <text className="trend-title" x={L} y={ecTop - 6}>
                  Pore EC
                </text>
              </>
            )}
            {nights.map((n) => (
              <g key={n.start} className="trend-night">
                <rect x={x(n.start)} width={x(n.end) - x(n.start)} y={vwcTop} height={shotsEnd - vwcTop} />
                <rect x={x(n.start)} width={x(n.end) - x(n.start)} y={ecTop} height={TREND.ec} />
                {x(n.end) - x(n.start) > 70 && (
                  <text x={x(n.end) - 6} y={shotsEnd - 6} textAnchor="end">
                    Lights off
                  </text>
                )}
              </g>
            ))}
            {scales.vwc.ticks.map((v) => (
              <g key={v}>
                <line className="trend-grid" x1={L} x2={L + plot} y1={yVwc(v)} y2={yVwc(v)} />
                <text className="trend-axis" x={L - 7} y={yVwc(v) + 4} textAnchor="end">
                  {number(v, 0)}%
                </text>
              </g>
            ))}
            {scales.ec.ticks.map((v) => (
              <g key={v}>
                <line className="trend-grid" x1={L} x2={L + plot} y1={yEc(v)} y2={yEc(v)} />
                <text className="trend-axis" x={L - 7} y={yEc(v) + 4} textAnchor="end">
                  {ecText(v)}
                </text>
              </g>
            ))}
            {band && target(band, scales.vwc, yVwc, lit, "vwc")}
            {poreEc && target(poreEc, scales.ec, yEc, [span], "ec")}
            {band && targetLabel(`${number(band[0], 0)}–${number(band[1], 0)}%`, band, yVwc, vwcTop, vwcEnd)}
            {poreEc && targetLabel(poreEc.map((v) => ecText(v).replace(/\.0$/, "")).join("–"), poreEc, yEc, ecTop, ecEnd)}
            <text className="trend-axis" x={L - 7} y={shotsEnd - 5} textAnchor="end">
              Shots
            </text>
            <line className="trend-base" x1={L} x2={L + plot} y1={shotsEnd} y2={shotsEnd} />
            {shots.map((s) => {
              const tall = 7 + 13 * ((s.end - s.start) / longest);
              return (
                <rect
                  key={s.start}
                  className="trend-shot"
                  data-open={s.open || undefined}
                  x={Math.min(x(s.start), L + plot - 4)}
                  y={shotsEnd - tall}
                  width={narrow ? 2.5 : 4}
                  height={tall}
                  rx={1}
                />
              );
            })}
            {vwc.length > 0 && <path className="trend-line" data-series="vwc" d={line(vwc, yVwc)} />}
            {ec.length > 0 && <path className="trend-line" data-series="ec" d={line(ec, yEc)} />}
            <TurnMarks list={vwcTurns} series="vwc" x={x} y={yVwc} left={L} right={L + plot} text={(v) => v.toFixed(1)} />
            <TurnMarks list={ecTurns} series="ec" x={x} y={yEc} left={L} right={L + plot} text={ecText} />
            {latest && <circle className="trend-now" data-series="vwc" cx={x(latest.time)} cy={yVwc(latest.value)} r={4.5} />}
            {latestEc && <circle className="trend-now" data-series="ec" cx={x(latestEc.time)} cy={yEc(latestEc.value)} r={4.5} />}
            {hours.map((t) => (
              <text key={t} className="trend-axis" x={x(t)} y={height - 4} textAnchor="middle">
                {clock(t, timeZone)}
              </text>
            ))}
            <text className="trend-axis trend-axis-now" x={L + plot} y={height - 4} textAnchor="end">
              Now
            </text>
            {!vwc.length && (
              <text className="trend-axis" x={L + 10} y={vwcTop + TREND.vwc / 2}>
                {zone ? "No moisture readings in the last 24 hours" : "Loading the last 24 hours…"}
              </text>
            )}
            {!ec.length && zone && (
              <text className="trend-axis" x={L + 10} y={ecTop + TREND.ec / 2 + 4}>
                No pore EC readings
              </text>
            )}
            {at !== null && (
              <g className="trend-cursor">
                <line x1={x(at)} x2={x(at)} y1={vwcTop} y2={ecEnd} />
                {reading?.vwc != null && <circle data-series="vwc" cx={x(at)} cy={yVwc(reading.vwc)} r={4} />}
                {reading?.ec != null && <circle data-series="ec" cx={x(at)} cy={yEc(reading.ec)} r={4} />}
              </g>
            )}
          </svg>
        )}
        {at !== null && reading && width > 0 && (
          <Readout
            left={x(at)}
            flip={x(at) > L + plot / 2}
            announce={mine}
            head={`${clock(at, timeZone)}${reading.phase ? ` · ${reading.phase} ${PHASE_NAME[reading.phase] ?? ""}` : ""}`}
            rows={[
              ["vwc", "VWC", reading.vwc === null ? "no reading" : pct(reading.vwc)],
              ["ec", "Pore EC", reading.ec === null ? "no reading" : ecText(reading.ec)],
              ...(turnHere === null
                ? []
                : [["turn", vwcTurns[turnHere].kind === "peak" ? "Peak" : "Low", turnWords(vwcTurns, turnHere, shots, nights)] as [string, string, string]]),
              ...(reading.shot
                ? [["shot", "Shot", `${clock(reading.shot.start, timeZone)}, ${duration(reading.shot.end - reading.shot.start)}`] as [string, string, string]]
                : []),
            ]}
          />
        )}
      </div>
    </div>
  );
}

/** A turn this close to the pointer, in px, is the one meant. */
const SNAP = 6;
function nearest<T>(items: readonly T[], away: (item: T) => number, within: number): T | null {
  let best: T | null = null;
  for (const item of items) if (away(item) <= within && (!best || away(item) < away(best))) best = item;
  return best;
}

const hoursMinutes = (ms: number) => {
  const minutes = Math.round(ms / MINUTE);
  return [Math.floor(minutes / 60) && `${Math.floor(minutes / 60)} h`, minutes % 60 && `${minutes % 60} min`].filter(Boolean).join(" ") || "0 min";
};
/** How far the line moved to this turn, and why. */
function turnWords(list: Turn[], index: number, shots: Shot[], dark: Span[]) {
  const { change } = list[index];
  const cause = turnCause(list, index, shots, dark);
  if (change === null || !cause) return "start of this graph";
  if ("shots" in cause)
    return `up ${change.toFixed(1)} ${cause.shots ? `after ${cause.shots} ${cause.shots === 1 ? "shot" : "shots"}` : "with no shot recorded"}`;
  return `down ${(-change).toFixed(1)} over ${hoursMinutes(cause.dried)}${cause.overnight ? ", overnight" : ""}`;
}

/** The value of every peak above it and of every low below it. Where they would cover each other the
 * highest, the lowest and then the bigger swings are named, and the rest keep their mark (the readout and the list give them all). */
export function TurnMarks({
  list,
  series,
  x,
  y,
  left,
  right,
  text,
  dots = true,
}: {
  list: Turn[];
  series: "vwc" | "ec";
  x: (time: number) => number;
  y: (value: number) => number;
  left: number;
  right: number;
  text: (value: number) => string;
  dots?: boolean;
}) {
  const ends = extremes(list);
  const labels = fitLabels(
    list.map((turn) => {
      const words = text(turn.value);
      const half = (words.length * 6.6) / 2;
      const middle = Math.max(left + half, Math.min(right - half, x(turn.time)));
      const base = y(turn.value) + (turn.kind === "peak" ? -7 : 17);
      return { turn, words, middle, base, left: middle - half, right: middle + half, top: base - 10, bottom: base + 2, rank: turn === ends?.high || turn === ends?.low ? 1000 + turn.size : turn.size };
    }),
  );
  return (
    <g className="trend-turns" data-series={series}>
      {dots && list.map((turn) => <circle key={turn.time} cx={x(turn.time)} cy={y(turn.value)} r={2.5} />)}
      {labels.map(({ turn, words, middle, base }) => (
        <text key={turn.time} data-turn={turn.kind} x={middle} y={base} textAnchor="middle">
          {words}
        </text>
      ))}
    </g>
  );
}

/** Every peak and low of a zone's moisture, newest first: when, how much, what moved it there, and
 * the pore EC at that moment. */
export function TurnList({
  zone,
  dark,
  timeZone,
  ecText,
}: {
  zone: Pick<ZoneDay, "vwc" | "ec" | "shots">;
  dark: Span[];
  timeZone: string;
  ecText: (value: number) => string;
}) {
  const list = turns(zone.vwc, VWC_TURN);
  if (!list.length) return <p className="muted small">No peak or low yet: the moisture has not turned by a point.</p>;
  return (
    <table className="turn-list">
      <thead>
        <tr>
          <th scope="col">Time</th>
          <th scope="col">VWC</th>
          <th scope="col">What happened</th>
          <th scope="col">Pore EC</th>
        </tr>
      </thead>
      <tbody>
        {list
          .map((turn, index) => {
            const poreEc = valueAtTime(zone.ec, turn.time, GAP);
            return (
              <tr key={turn.time} data-turn={turn.kind}>
                <td>{clock(turn.time, timeZone)}</td>
                <td>
                  <span>{turn.kind === "peak" ? "Peak" : "Low"}</span> <strong>{turn.value.toFixed(1)}%</strong>
                </td>
                <td>{turnWords(list, index, zone.shots, dark)}</td>
                <td>{poreEc === null ? "—" : ecText(poreEc)}</td>
              </tr>
            );
          })
          .reverse()}
      </tbody>
    </table>
  );
}

/** The list, folded under a room's chart. */
export function TurnDetails({ name, day, zone, ...rest }: { name: string; day: RoomDay; zone: ZoneDay; timeZone: string; ecText: (value: number) => string }) {
  const vwc = zone.vwc.filter((p) => p.time >= day.span.start && p.time <= day.span.end);
  const count = turns(vwc, VWC_TURN).length;
  if (!count) return null;
  return (
    <details className="turn-details">
      <summary aria-label={`${name}: all ${count} peaks and lows`}>All {count} peaks and lows</summary>
      <TurnList zone={{ ...zone, vwc }} dark={day.nights} {...rest} />
    </details>
  );
}

function Readout({
  left,
  flip,
  announce,
  head,
  rows,
}: {
  left: number;
  flip: boolean;
  announce: boolean;
  head: string;
  rows: [string, string, ReactNode][];
}) {
  return (
    <div
      className="trend-readout"
      data-flip={flip || undefined}
      style={{ left }}
      role={announce ? "status" : undefined}
      aria-hidden={announce ? undefined : true}
    >
      <strong>{head}</strong>
      <dl>
        {rows.map(([series, label, value]) => (
          <div key={label} data-series={series}>
            <dt>{label}</dt>
            <dd>{value}</dd>
          </div>
        ))}
      </dl>
    </div>
  );
}

/** Every line at one moment, and a shot running within ten minutes of it. */
function readAt(time: number, zone: { vwc: Reading[]; ec: Reading[]; shots: Shot[]; phases: PhaseBand[] }) {
  const near = zone.shots
    .map((shot) => ({ shot, away: time < shot.start ? shot.start - time : Math.max(0, time - shot.end) }))
    .filter(({ away }) => away <= 10 * MINUTE)
    .sort((a, b) => a.away - b.away)[0];
  return {
    vwc: valueAtTime(zone.vwc, time, GAP),
    ec: valueAtTime(zone.ec, time, GAP),
    phase: zone.phases.find((p) => time >= p.start && time <= p.end)?.phase ?? null,
    shot: near?.shot ?? null,
  };
}

/** The legend for a room's trend charts: what is not already named on them. */
export function trendKeyItems(day: RoomDay): KeyItem[] {
  return [
    { mark: "line", color: "var(--series-vwc)", label: "VWC", detail: "breaks where readings stop" },
    { mark: "line", color: "var(--series-ec)", label: "Pore EC" },
    { mark: "band", color: "var(--band-vwc-edge)", label: "Target now", detail: "VWC while the lights are on; pore EC all day" },
    { mark: "bar", color: "var(--series-vwc)", label: "Shot", detail: "taller ran longer" },
    ...(day.nights.length
      ? [{ mark: "band", color: "color-mix(in srgb, var(--foreground) 20%, transparent)", label: "Lights off" } as KeyItem]
      : []),
  ];
}
