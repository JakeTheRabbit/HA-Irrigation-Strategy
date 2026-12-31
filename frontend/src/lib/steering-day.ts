import { useEffect, useRef, useState } from "react";
import { phaseId } from "./day-lanes";
import {
  earlierDays,
  growDay,
  joinRows,
  phaseBands,
  readings,
  valveShots,
  type GrowDay,
  type PhaseBand,
  type Reading,
  type Shot,
  type Span,
  type TimelineRows,
} from "./day-timeline";
import { numeric } from "./model";
import { probeGaps } from "./hmi";
import { nights } from "./zone-trend";
import type { Controller, Room, Zone } from "./types";

const H = 3_600_000;

/** One zone's last 24 hours: its recorded VWC and pore EC, its shots (valve open) and its phases. */
export interface ZoneDay {
  vwc: Reading[];
  ec: Reading[];
  shots: Shot[];
  phases: PhaseBand[];
}
/** A room's steering day: the drawn window (the 24 hours to now, so last night's dryback is always
 * on it and no part of it is empty future), the grow-day now falls in, the hours the lights were
 * off, and each zone's readings; `zones` is null until the recorder answers. */
export interface RoomDay {
  span: Span;
  day: GrowDay;
  nights: Span[];
  zones: Map<number, ZoneDay> | null;
}

const lightsHours = (controller: Controller, prefix: string) => ({
  on: numeric(controller.states[`number.crop_steering_${prefix}lights_on_hour`]),
  off: numeric(controller.states[`number.crop_steering_${prefix}lights_off_hour`]),
});
const lightsDay = (controller: Controller, prefix: string, now: number) => {
  const { on, off } = lightsHours(controller, prefix);
  return growDay(on, off, now, controller.timeZone);
};

/** The grow-days before `day` that reach into the window from `start`, newest first: one, or two for
 * the hour after the clocks go forward, as the day before is then an hour short of 24. */
export const daysInto = (start: number, day: GrowDay, hours: Parameters<typeof earlierDays>[2], timeZone: string) =>
  earlierDays(day, 2, hours, timeZone).filter((before) => before.end > start);

const idsOf = (room: Room, zones: Zone[], states: Controller["states"]) =>
  zones.flatMap((zone) => [
    ...(zone.vwc.entityId ? [zone.vwc.entityId] : []),
    ...(zone.ec.entityId ? [zone.ec.entityId] : []),
    ...(zone.valveEntity ? [zone.valveEntity] : []),
    ...(states[phaseId(room.prefix, zone.id)] ? [phaseId(room.prefix, zone.id)] : []),
  ]);

/** Each room's steering day, keyed by room id, re-read about every five minutes. A room without a
 * usable photoperiod is left out. */
export function useSteeringDays(
  controller: Controller,
  rooms: { room: Room; zones: Zone[] }[],
): Map<string, RoomDay> {
  const now = Date.now();
  const tick = Math.floor((controller.lastUpdated ?? 0) / 300_000);
  const plan = rooms.flatMap(({ room, zones }) => {
    const day = lightsDay(controller, room.prefix, now);
    if (!day) return [];
    const span = { start: now - 24 * H, end: now };
    const before = daysInto(span.start, day, () => lightsHours(controller, room.prefix), controller.timeZone);
    return [{ room, zones, day, before, span, ids: idsOf(room, zones, controller.states) }];
  });
  const key = plan.map((p) => [p.room.id, p.day.start, ...p.ids].join(" ")).join("|");
  const [read, setRead] = useState<{ key: string; rows: Map<string, TimelineRows> } | null>(null);
  const ready = controller.connection === "live" || controller.connection === "demo";
  // The grow-day before does not change: it is read once, today again about every five minutes.
  const past = useRef(new Map<string, Promise<TimelineRows>>());
  useEffect(() => {
    if (!ready || !plan.length) return;
    let current = true;
    const load = (ids: string[], day: GrowDay) =>
      controller.timeline({
        entityIds: ids,
        attributeIds: [],
        start: day.start,
        end: Math.min(day.end, Date.now()),
        allRooms: true,
      });
    const loadPast = (ids: string[], day: GrowDay) => {
      const id = [day.start, ...ids].join(" ");
      const kept = past.current.get(id) ?? load(ids, day);
      past.current.set(id, kept);
      return kept.catch(() => {
        past.current.delete(id);
        return {} as TimelineRows;
      });
    };
    Promise.all(
      plan.map(async (p) => {
        if (!p.ids.length) return {} as TimelineRows;
        // One read per grow-day, joined: each starts at its own lights-on.
        return joinRows(
          await Promise.all([
            ...p.before.map((day) => loadPast(p.ids, day)).reverse(),
            load(p.ids, p.day).catch(() => ({}) as TimelineRows),
          ]),
        );
      }),
    ).then((all) => {
      if (current) setRead({ key, rows: new Map(plan.map((p, i) => [p.room.id, all[i]])) });
    });
    return () => {
      current = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [key, ready, tick]);
  const rowsFor = read?.key === key ? read.rows : null;
  return new Map(
    plan.map((p) => {
      const rows = rowsFor?.get(p.room.id);
      const to = now;
      const zones = rows
        ? new Map(
            p.zones.map((zone): [number, ZoneDay] => {
              const rawVwc = readings(zone.vwc.entityId ? rows[zone.vwc.entityId] : [], p.span.start, to);
              const vwc = probeGaps(rawVwc).clean;
              if (zone.vwc.value !== null && zone.vwc.value > 1 && (!vwc.length || vwc.at(-1)!.time < now - 60_000))
                vwc.push({ time: now, value: zone.vwc.value });
              const rawEc = readings(zone.ec.entityId ? rows[zone.ec.entityId] : [], p.span.start, to);
              const ec = probeGaps(rawEc, 0).clean;
              if (zone.ec.value !== null && zone.ec.value > 0 && (!ec.length || ec.at(-1)!.time < now - 60_000))
                ec.push({ time: now, value: zone.ec.value });
              return [
                zone.id,
                {
                  vwc,
                  ec,
                  shots: valveShots(zone.valveEntity ? rows[zone.valveEntity] : [], [], zone.id, p.span.start, to),
                  phases: phaseBands(rows[phaseId(p.room.prefix, zone.id)], p.span.start, to),
                },
              ];
            }),
          )
        : null;
      return [
        p.room.id,
        { span: p.span, day: p.day, nights: nights(p.span, [p.day, ...p.before]), zones },
      ];
    }),
  );
}
