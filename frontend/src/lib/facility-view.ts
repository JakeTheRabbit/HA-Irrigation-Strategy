import { irrigationMode } from "./facility";
import { zoneAttention, type AttentionLevel, type AttentionReason, type ZoneFacts } from "./attention";
import { formatEc, formatTemp, formatVolume } from "./display-units";
import { readJev, jevIds, parseJevSetpoints, type JevStage } from "./jev";
import { buildRoom, numeric, readable, roomStatus } from "./model";
import { newestFirst, openAlerts } from "./open-alerts";
import { reservoirView, type ReservoirView } from "./reservoir";
import { routeHash } from "./routes";
import { buildSetpointPreview } from "./setpoint-preview";
import {
  dosingStatusId,
  readStatus,
  stockTanks,
  stockState,
  type DosingStatus,
  type StockState,
  type StockTankReading,
} from "./dosing";
import { tankTelemetry } from "./tank-telemetry";
import { eventTimes } from "./timeline";
import type { CsEvent } from "./parity-types";
import type { Controller, EntityState, LogEvent, Metric, States, Zone } from "./types";
import { dailyWater } from "./water-delivery";
import { roomPlants } from "./water-view";
import { climateReadings, rootZoneSensor, type ClimateReading } from "./zone-extras";
import { PROBE_TONE, zoneProbes, type Probe, type ProbeHealth } from "./probes";

/** A physical substrate sensor: its moisture and EC probes paired by entity id (sensor.f1_z1_front_vwc
 * and sensor.f1_z1_front_ec are one sensor), with the worse of their two healths. */
export interface ZoneSensor {
  key: string;
  name: string;
  vwc: Probe | null;
  ec: Probe | null;
  health: ProbeHealth;
  text: string;
}
const HEALTH_RANK: Record<ProbeHealth, number> = {
  "no-reading": 0,
  "out-of-range": 1,
  stale: 2,
  stuck: 3,
  "left-out": 4,
  "not-counted": 5,
  ok: 6,
};
const KIND_SUFFIX = /[_ ](vwc|moisture|water_content|wc|ec|pwec|pw_ec|pore_ec|porewater_ec|bulk_ec|conductivity)$/i;
export function zoneSensors(probes: readonly Probe[]): ZoneSensor[] {
  const groups = new Map<string, ZoneSensor>();
  for (const probe of probes) {
    const key = probe.id.replace(/^sensor\./, "").replace(KIND_SUFFIX, "");
    const name = probe.name.replace(/\s*(VWC|moisture|water content|pore EC|pwEC|EC|conductivity)\s*$/i, "").trim() || key;
    const group = groups.get(key) ?? { key, name, vwc: null, ec: null, health: "ok" as ProbeHealth, text: "" };
    group[probe.kind] = probe;
    if (HEALTH_RANK[probe.health] < HEALTH_RANK[group.health]) {
      group.health = probe.health;
      group.text = probe.text;
    }
    groups.set(key, group);
  }
  // Probes whose ids do not share a stem but whose names do (one sensor's moisture and EC
  // entities named alike) are still one sensor.
  const byName = new Map<string, ZoneSensor>();
  for (const group of groups.values()) {
    const same = byName.get(group.name);
    if (same && !(same.vwc && group.vwc) && !(same.ec && group.ec)) {
      same.vwc ??= group.vwc;
      same.ec ??= group.ec;
      if (HEALTH_RANK[group.health] < HEALTH_RANK[same.health]) {
        same.health = group.health;
        same.text = group.text;
      }
    } else byName.set(group.name + (same ? `#${group.key}` : ""), group);
  }
  return [...byName.values()];
}

/** Where a zone stands with the automation, the most limiting first. */
export type ZoneMode = "room-off" | "offline" | "paused" | "watering-off" | "watering" | "timer" | "automated";
export const ZONE_MODE: Record<ZoneMode, string> = {
  "room-off": "Room off",
  offline: "Offline",
  paused: "Paused",
  "watering-off": "Watering off",
  watering: "Watering now",
  timer: "Timer",
  automated: "Automated",
};

/** Why a zone's reading is not usable: the controller's rule is a fresh, readable number. */
export function readingIssue(metric: Metric, states: States): string | null {
  if (metric.value !== null) return null;
  const entity = metric.entityId ? states[metric.entityId] : undefined;
  if (!entity) return "not mapped";
  if (!readable(entity) || numeric(entity) === null) return "not reporting";
  return "not reporting lately";
}
/** The probes a zone's combined reading leaves out (the integration's fused sensor attributes), but
 * not those the zone's setup chose not to count. */
export function excludedProbes(entity: EntityState | undefined, kind: "vwc" | "ec") {
  const excluded = entity?.attributes.excluded;
  return excluded && typeof excluded === "object" && !Array.isArray(excluded)
    ? Object.entries(excluded as Record<string, unknown>)
        .filter(([, reason]) => reason !== "not counted")
        .map(([probe, reason]) => ({
          probe,
          reason: typeof reason === "string" && reason ? reason : "left out",
          kind,
        }))
    : [];
}
/** A shot in P3 is a rescue: the controller waters overnight only below the rescue floor. */
export const isRescue = (event: LogEvent) =>
  event.zoneId !== undefined &&
  event.type === "water" &&
  /\bP3\b|rescue|emergency/i.test(event.message);

const finite = (value: unknown) =>
  typeof value === "number" && Number.isFinite(value) ? value : null;

/** One zone at a glance: its moisture against today's peak and its targets, its pore EC against the
 * stage's band, its root-zone temperature, and whatever needs the grower. */
export interface FacilityZone {
  zone: Zone;
  /** Today's highest moisture since lights-on and how far the zone has dried back from it, in VWC
   * points (the controller's dryback sensor); null where the controller does not report it. */
  peak: number | null;
  drybackPoints: number | null;
  /** The zone's saved targets: the rescue floor, the re-water point and the peak target. */
  rescue: number | null;
  rewater: number | null;
  target: number | null;
  rootTemp: number | null;
  rootUnit: string;
  mlPerPlant: number | null;
  /** Water delivered to the zone today, in litres. */
  waterL: number | null;
  mode: ZoneMode;
  /** Watered by the room's timer programs (its irrigation mode), not steered: it has no phase. */
  timer: boolean;
  sensors: ZoneSensor[];
  attention: AttentionReason[];
  /** Waiting for the pump: its place in line, 1 = next (`position` counts the zones ahead). From the
   * zone's newest Journal intent.queued while no shot.started follows it, else binary_sensor
   * shot_queued's `queue` (the controller writes that only at a pass's end, so it rarely reads on). */
  queued: { place: number } | null;
  /** The last shot's metered over commanded water (zone_N_flow_ratio, 0–1); null without a meter. */
  flowRatio: number | null;
  /** Under 0.8 of the water arrived: the last shot's dot is drawn hollow. */
  lastShotHollow: boolean;
  /** "Last shot: 1.9 of 2.4 L arrived (79%)" when the last shot came up short, else null. */
  lastShotText: string | null;
  /** The zone's newest open alert, else why its reading is not usable. */
  problem: string | null;
  /** `problem` is an open alert (an alarm), not the dashboard's own advisory. */
  problemIsAlert: boolean;
}
export interface FacilityRoom {
  room: Controller["rooms"][number];
  view: ReturnType<typeof buildRoom>;
  status: ReturnType<typeof roomStatus>;
  stage: JevStage | null;
  climate: ClimateReading[];
  zones: FacilityZone[];
  tank: ReturnType<typeof tankTelemetry>;
  reservoir: ReservoirView;
  stock: (StockTankReading & { state: StockState })[];
  /** Water delivered today across the zones that report it, and per plant over the zones that also
   * know their plant count. */
  waterL: number | null;
  litresPerPlant: number | null;
  /** The grow plan's day (grow_day, days_to_harvest, stage), else the stage arc's. `of` and
   * `daysLeft` are null for an open-ended plan. */
  growDay: { day: number; of: number | null; daysLeft: number | null; stage: string } | null;
  /** binary_sensor.crop_steering_<prefix>calibration_due: a feed probe is due. */
  feedCalibrationDue: boolean;
  /** The room's open alerts, counted once each. */
  alertCount: number;
  /** The last batch's mix check when it did not pass (and no batch is running): what it was and
   * when, else null. */
  mixFailed: { title: string; at: string | null } | null;
  /** switch.crop_steering_<prefix>steer_on_room_average is on: every zone steers on the room's mean
   * moisture, over the zones that are switched on and read (null when none does). Null with it off. */
  roomAverage: { vwc: number | null } | null;
}

/** Every zone of the room steers on the room's mean moisture: the peak and dryback the controller
 * publishes are then one figure for the room, not each zone's own. */
export const steersOnRoomAverage = (states: States, prefix: string) =>
  states[`switch.crop_steering_${prefix}steer_on_room_average`]?.state === "on";

/** The mix check's failure, as Feed & dosing names it; null when it passed or a batch runs. */
function mixFailed(status: DosingStatus | null): FacilityRoom["mixFailed"] {
  const mix = status?.mix;
  if (!mix || status.batch.step !== "idle") return null;
  const title = mix.gave_up_at
    ? "Mix check not done"
    : mix.verdict === "off target"
      ? "Mix check failed"
      : mix.verdict === "not read"
        ? "Mix check could not read the tank"
        : null;
  return title ? { title, at: mix.checked_at ?? mix.gave_up_at } : null;
}

/** An entity's state, with "unknown" and "unavailable" read as absent. */
const known = (entity: EntityState | undefined) =>
  entity && entity.state !== "unknown" && entity.state !== "unavailable" ? entity.state : null;
const numberOf = (state: string | null) => {
  const value = state === null || state.trim() === "" ? NaN : Number(state);
  return Number.isFinite(value) ? value : null;
};

const mean = (values: (number | null | undefined)[]) => {
  const read = values.filter((value): value is number => typeof value === "number" && Number.isFinite(value));
  return read.length ? read.reduce((sum, value) => sum + value, 0) / read.length : null;
};

const digitsOf = (value: number) => (String(value).split(".")[1] ?? "").length;

/** A zone page's address that opens in the zone's own room: the page's query with `room` set, then
 * the zone's hash, so a new tab or a copied link lands on the same zone. */
export function zoneHref(search: string, roomId: string, zone: number): string {
  const query = new URLSearchParams(search);
  query.set("room", roomId);
  return `?${query}${routeHash(zone > 0 ? { page: "zone", zone } : { page: "today" })}`;
}

/** The room's water today for its header: per plant (when known) and the room, in the display's
 * volume unit. */
export function drinkLine(waterL: number | null, litresPerPlant: number | null) {
  if (waterL === null) return null;
  return {
    perPlant: litresPerPlant === null ? null : formatVolume(litresPerPlant, 2),
    room: formatVolume(waterL, 1),
  };
}

/** Under this share of the commanded water, a shot came up short. */
const SHORT_FLOW = 0.8;
function lastShot(entity: EntityState | undefined) {
  const ratio = numberOf(known(entity));
  const hollow = ratio !== null && ratio < SHORT_FLOW;
  let text: string | null = null;
  if (hollow) {
    const commanded = finite(entity!.attributes.commanded_l);
    const metered = finite(entity!.attributes.metered_l);
    const pct = `${Math.round(ratio * 100)}%`;
    if (commanded !== null && metered !== null) {
      // Both litres at the digits the meter gave (at most 2), the unit once.
      const digits = Math.min(2, Math.max(digitsOf(commanded), digitsOf(metered)));
      const arrived = formatVolume(metered, digits).replace(/\s\S+$/, "");
      text = `Last shot: ${arrived} of ${formatVolume(commanded, digits)} arrived (${pct})`;
    } else text = `Last shot: ${pct} arrived`;
  }
  return { flowRatio: ratio, lastShotHollow: hollow, lastShotText: text };
}

/** Each zone of the room whose newest intent.queued has no shot.started after it: the zones ahead of
 * it (`data.position`), null when the event does not say. A zone whose shot started is not waiting. */
function journalWaits(events: readonly CsEvent[], roomId: string): Map<number, number | null> {
  const waits = new Map<number, number | null>();
  for (const e of events) {
    if (e.room_id !== roomId || e.zone === null) continue;
    if (e.kind === "intent.queued") waits.set(e.zone, finite(e.data.position));
    else if (e.kind === "shot.started") waits.delete(e.zone);
  }
  return waits;
}

/** Every room read from the one live snapshot, for any room (not only the selected one): nothing
 * here fetches history or calls the controller. The not-watered rule needs today's readings and so
 * stays on the room's own page. */
export function facilityView(
  controller: Controller,
  format: { clock: (time: number) => string; number: (value: number, digits?: number) => string; perPlant: (ml: number) => string },
  now = Date.now(),
): FacilityRoom[] {
  const { states } = controller;
  const alerts = openAlerts(controller).sort(newestFirst);
  return controller.rooms.map((room) => {
    const view = buildRoom(states, room);
    const scoped = { ...controller, room: view, roomId: room.id };
    const prefix = room.prefix;
    const stage = readJev(states, prefix).room?.stage ?? null;
    const plants = roomPlants(scoped);
    let waterL: number | null = null;
    let plantL = 0;
    let plantCount = 0;
    const queue = states[`binary_sensor.crop_steering_${prefix}shot_queued`]?.attributes.queue;
    const waits = journalWaits(controller.recentEvents, room.id);
    const zones = view.zones.map((zone) => {
      const saved = buildSetpointPreview(view, states, zone.id, {}).saved.parameters;
      const water = dailyWater(zone, plants[zone.id] ?? null);
      if (water.zoneL !== null) {
        waterL = (waterL ?? 0) + water.zoneL;
        const count = plants[zone.id];
        if (count !== null && count !== undefined && count > 0) {
          plantL += water.zoneL;
          plantCount += count;
        }
      }
      const dryback = states[`sensor.crop_steering_${prefix}zone_${zone.id}_dryback_app`];
      const rootId = rootZoneSensor(states, room, zone.id);
      const vwcIssue = readingIssue(zone.vwc, states);
      const ecIssue = readingIssue(zone.ec, states);
      const inQueue = Array.isArray(queue)
        ? (queue as { zone?: unknown; position?: unknown }[]).find((entry) => entry?.zone === zone.id)
        : undefined;
      const ahead = waits.has(zone.id) ? waits.get(zone.id)! : finite(inQueue?.position);
      const stopped =
        !view.roomActive || zone.stale || view.engine.enabled === false || zone.enabled === false;
      const facts: ZoneFacts = {
        id: zone.id,
        name: zone.name,
        phase: zone.phase,
        vwc: zone.vwc.value,
        ec: zone.ec.value,
        vwcIssue,
        ecIssue,
        excluded: [
          ...excludedProbes(zone.vwc.entityId ? states[zone.vwc.entityId] : undefined, "vwc"),
          ...excludedProbes(zone.ec.entityId ? states[zone.ec.entityId] : undefined, "ec"),
        ],
        mlPerPlant: water.mlPerPlant,
        rewater: saved.p2_vwc_threshold ?? null,
        readings: [],
        lastShot: zone.lastIrrigation.timestamp ? Date.parse(zone.lastIrrigation.timestamp) : null,
        jevPausedUntil:
          parseJevSetpoints(states[jevIds(prefix).zone(zone.id)])?.pausedUntil ?? null,
        watering: !stopped,
      };
      return {
        facts,
        item: {
          zone,
          peak: finite(dryback?.attributes.peak_vwc),
          drybackPoints: finite(dryback?.attributes.dryback_points),
          rescue: saved.p3_emergency_vwc_threshold ?? null,
          rewater: saved.p2_vwc_threshold ?? null,
          target: saved.p1_target_vwc ?? null,
          rootTemp: rootId ? numeric(states[rootId]) : null,
          rootUnit: rootId ? String(states[rootId]?.attributes.unit_of_measurement || "°C") : "°C",
          mlPerPlant: water.mlPerPlant,
          waterL: water.zoneL,
          mode: (!view.roomActive
            ? "room-off"
            : zone.stale
              ? "offline"
              : zone.enabled === false
                ? "paused"
                : view.engine.enabled === false
                  ? "watering-off"
                  : zone.valveOn === true
                    ? "watering"
                    : irrigationMode(states, room, zone.id) === "timer"
                      ? "timer"
                      : "automated") as ZoneMode,
          timer: irrigationMode(states, room, zone.id) === "timer",
          sensors: zoneSensors(zoneProbes(zone, states, now)),
          attention: [] as AttentionReason[],
          queued: ahead === null || ahead < 0 ? null : { place: ahead + 1 },
          ...lastShot(states[`sensor.crop_steering_${prefix}zone_${zone.id}_flow_ratio`]),
          // Worded as the attention rule words a probe, so the card says it once.
          problemIsAlert: alerts.some((alert) => alert.roomId === room.id && alert.zone === zone.id),
          problem:
            alerts.find((alert) => alert.roomId === room.id && alert.zone === zone.id)?.title ??
            (vwcIssue
              ? `Moisture probe ${vwcIssue}`
              : ecIssue
                ? `Pore EC probe ${ecIssue}`
                : null),
        } satisfies FacilityZone,
      };
    });
    const times = eventTimes(view.events, now);
    const rescues = view.events.flatMap((event, index) => {
      const time = isRescue(event) ? times[index] : null;
      return time === null ? [] : [{ zoneId: event.zoneId!, time }];
    });
    const attention = zoneAttention({
      now,
      zones: zones.map((z) => z.facts),
      poreEc: stage?.poreEc ?? null,
      notices: view.alerts,
      rescues,
      format,
    });
    for (const z of zones) z.item.attention = attention.get(z.item.zone.id) ?? [];
    const day = numberOf(known(states[`sensor.crop_steering_${prefix}grow_day`]));
    const left = numberOf(known(states[`sensor.crop_steering_${prefix}days_to_harvest`]));
    const growDay =
      // An open-ended plan (days_to_harvest unknown) still has its day: shown alone, never swapped
      // for the stage arc's.
      day !== null
        ? {
            day,
            of: left === null ? null : day + left,
            daysLeft: left,
            stage: known(states[`sensor.crop_steering_${prefix}stage`]) ?? stage?.name ?? "",
          }
        : stage?.day != null && stage.days != null
          ? {
              day: stage.day,
              of: stage.days,
              daysLeft: Math.max(0, stage.days - stage.day),
              stage: stage.name ?? "",
            }
          : null;
    return {
      room,
      view,
      status: roomStatus(states, room, now),
      stage,
      climate: climateReadings(states, room),
      zones: zones.map((z) => z.item),
      tank: tankTelemetry(states, room, now),
      reservoir: reservoirView(states, prefix),
      stock: stockTanks(states, prefix).map((tank) => ({ ...tank, state: stockState(tank) })),
      waterL,
      litresPerPlant: plantCount > 0 ? plantL / plantCount : null,
      growDay,
      feedCalibrationDue: states[`binary_sensor.crop_steering_${prefix}calibration_due`]?.state === "on",
      alertCount: alerts.filter((alert) => alert.roomId === room.id).length,
      mixFailed: mixFailed(readStatus(states[dosingStatusId(prefix)])),
      roomAverage:
        steersOnRoomAverage(states, prefix)
          ? { vwc: mean(zones.filter((z) => z.item.mode !== "paused").map((z) => z.item.zone.vwc.value)) }
          : null,
    };
  });
}

/** The feed tank's live readings as the room cards print them: pH and EC to 2 decimals, as Feed &
 * dosing reads the tank (EC's unit only when it is not mS/cm), the temperature to 1 decimal. Home
 * Assistant's raw floats (3.06599998474121) never reach the page. */
export function tankReadingText(tank: { ph: number | null; ec: number | null; temperature: number | null }) {
  return {
    ph: tank.ph === null ? null : tank.ph.toLocaleString(undefined, { maximumFractionDigits: 2 }),
    ec: tank.ec === null ? null : formatEc(tank.ec, 2).replace(/ mS\/cm$/, ""),
    temperature: tank.temperature === null ? null : formatTemp(tank.temperature, 1),
  };
}

/** What in the room needs a look, for the line under its heading: each zone with a problem, a
 * troubled sensor, a short last shot or an open alert, then the feed's failed mix check, a held
 * tank and low stock. Each opens where it is fixed. */
export function roomAttention(r: FacilityRoom): {
  key: string;
  /** "<place>: <problem>": the zone, tank or stock, then what is wrong there. */
  text: string;
  level: AttentionLevel;
  /** An open alert (an alarm) rather than an advisory the dashboard reads from the room. */
  alert: boolean;
  zone?: number;
  page: "zone" | "equipment/dosing" | "equipment/stock";
}[] {
  const zones = r.zones.flatMap((z) => {
    const sensor = z.sensors.find((s) => s.health !== "ok" && s.health !== "not-counted");
    const why =
      z.problem ??
      z.attention[0]?.text ??
      (sensor ? `${sensor.name}: ${sensor.text}` : null) ??
      (z.lastShotHollow ? "Last shot came up short" : null);
    if (!why) return [];
    const critical =
      z.problem !== null ||
      z.attention.some((a) => a.level === "critical") ||
      (sensor !== undefined && PROBE_TONE[sensor.health] === "off");
    return [
      {
        key: `zone-${z.zone.id}`,
        text: `${z.zone.name}: ${why}`,
        level: (critical ? "critical" : "warning") as AttentionLevel,
        alert: z.problemIsAlert,
        zone: z.zone.id,
        page: "zone" as const,
      },
    ];
  });
  const low = r.stock.filter((tank) => tank.state !== "ok");
  const items = [
    ...zones,
    ...(r.mixFailed
      ? [{ key: "mix", text: `Feed tank: ${r.mixFailed.title}`, level: "critical" as const, alert: false, page: "equipment/dosing" as const }]
      : []),
    ...(r.reservoir.state === "held"
      ? [{ key: "reservoir", text: `Feed tank: ${r.reservoir.label}`, level: "warning" as const, alert: false, page: "equipment/dosing" as const }]
      : []),
    ...(low.length
      ? [{ key: "stock", text: `Stock: ${low.map((tank) => `${tank.name} low`).join(", ")}`, level: "warning" as const, alert: false, page: "equipment/stock" as const }]
      : []),
  ];
  // The worst first; the order within a level stays.
  return [...items.filter((i) => i.level === "critical"), ...items.filter((i) => i.level !== "critical")];
}
