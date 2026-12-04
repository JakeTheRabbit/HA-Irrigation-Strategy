import type { Waiting } from "./waiting-for";

/** Plain-English name for an external hold entity or flag (e.g. tank refill / dosing). */
export function humanHoldName(rawName: string): string {
  const cleaned = rawName.replace(/^(?:input_boolean|switch|binary_sensor)\./i, "").trim();
  const lower = cleaned.toLowerCase();
  if (/(dosing|dose|injecting)/.test(lower)) return "batch tank filling / dosing";
  if (lower.includes("fill")) return "batch tank filling";
  if (lower.includes("flush")) return "tank flushing";
  return cleaned.replace(/_/g, " ").trim() || "external hold";
}

/** Translates controller block / decision strings (including raw HA entity IDs) into plain English
 * while leaving already-readable phrases unchanged. */
export function humanHoldOrBlock(raw: string): string {
  const text = raw.trim();
  if (!text) return "";
  const prefixMatch = /^(Z\d+\s+P[0-3]\s+)(.+)$/i.exec(text);
  const prefix = prefixMatch ? prefixMatch[1] : "";
  const body = prefixMatch ? prefixMatch[2].trim() : text;

  const extHold = /^external hold \(([^)]+)\)/i.exec(body);
  if (extHold) {
    const label = humanHoldName(extHold[1]);
    return prefix ? `${prefix}paused — ${label}` : `Paused — ${label}`;
  }
  if (/^disabled \(kill switch off\)/i.test(body)) {
    return prefix ? `${prefix}paused — watering switch is off` : "Paused — watering switch is off";
  }
  if (/waited long for its pump/i.test(body)) {
    return "Waited in queue behind other zones for the shared pump";
  }
  const feedOut = /^feed\s+(EC|pH)\s+(.+)$/i.exec(body);
  if (feedOut && /out of (?:range|band)|outside|limit/i.test(feedOut[2])) {
    return `Waiting — feed ${feedOut[1]} ${feedOut[2]}`;
  }
  return text;
}

/** True when a room's `holding` status detail describes an active hold (tank filling/dosing, feed
 * limits, external switch, or safety cap) that a grower should see clearly on the room screen. */
export function isActiveHold(detail: string): boolean {
  if (!detail.trim()) return false;
  return /batch tank|tank flushing|external hold|watering switch is off|feed\s+(?:ec|ph)|daily water|maximum ec|safety ceiling/i.test(
    detail,
  );
}

export interface ZoneNowInput {
  phase: string;
  timer: boolean;
  paused: boolean;
  valveOn: boolean | null;
  shots: number | null;
  p1Min?: number | null;
  p1Max?: number | null;
  rewater?: number | null;
  waiting: Waiting | null;
  heldReason?: string | null;
  format: {
    number: (value: number, digits?: number) => string;
    clock: (time: number) => string;
  };
}

/** One short, plain-English line telling a grower what a zone is doing right now and what comes next. */
export function zoneNowSummary(input: ZoneNowInput): string {
  const { phase, timer, paused, valveOn, shots, p1Min, p1Max, rewater, waiting, heldReason, format } = input;
  if (paused) return "Paused — tap Resume when ready";
  if (valveOn === true) return "Watering now — valve open";
  if (heldReason) {
    const clean = humanHoldOrBlock(heldReason);
    if (clean) return clean;
  }
  if (timer) return "Running on timer schedule";

  const find = (rule: string) => waiting?.conditions.find((c) => c.rule === rule);
  const at = (inMin?: number) =>
    waiting && typeof inMin === "number" && inMin > 0
      ? format.clock(waiting.at + inMin * 60_000)
      : null;

  if (phase === "P0") {
    const timeout = find("p0_timeout");
    const startAt = at(timeout?.in_min);
    const levels = [find("p0_bypass"), find("p0_dryback")].filter(
      (c): c is NonNullable<typeof c> => c?.value !== undefined,
    );
    const first = levels.sort((a, b) => (b.value ?? 0) - (a.value ?? 0))[0];
    if (startAt && first?.value !== undefined)
      return `Morning dryback — ramp by ${startAt} or at ${format.number(first.value, 0)}% VWC`;
    if (startAt) return `Morning dryback — first ramp shot by ${startAt}`;
    return "Morning dryback — waiting for plants to wake and drink";
  }

  if (phase === "P1") {
    const ramp = find("p1_ramp");
    const nextAt = at(ramp?.in_min);
    const range =
      p1Min && p1Max && p1Min !== p1Max
        ? `${Math.round(p1Min)}–${Math.round(p1Max)}`
        : p1Max
          ? String(Math.round(p1Max))
          : null;
    const count =
      shots !== null
        ? range
          ? `shot ${shots} of ${range}`
          : `${shots} shot${shots === 1 ? "" : "s"}`
        : null;
    const next = nextAt ? `next ${nextAt}` : ramp ? "next shot due" : null;
    return ["Morning ramp", count, next].filter(Boolean).join(" · ");
  }

  if (phase === "P2") {
    const topup = find("p2_topup");
    const nextAt = at(topup?.in_min);
    if (nextAt && topup?.now != null && topup.value != null && topup.now < topup.value) {
      return `Daytime maintenance — next shot at ${nextAt}`;
    }
    const trigger = topup?.value ?? rewater ?? null;
    if (trigger !== null) {
      return `Daytime maintenance — waters below ${format.number(trigger, 0)}% VWC`;
    }
    return "Daytime maintenance — holding target moisture";
  }

  if (phase === "P3") {
    const on = find("lights_on");
    const onAt = at(on?.in_min);
    if (onAt) return `Overnight dryback — lights on at ${onAt}`;
    return "Overnight dryback — resting until lights on";
  }

  return "";
}
