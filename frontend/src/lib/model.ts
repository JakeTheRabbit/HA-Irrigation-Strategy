import type {
  Change,
  Choice,
  EntityState,
  LogEvent,
  Metric,
  Notice,
  Room,
  RoomStatus,
  RoomView,
  Setting,
  States,
  Zone,
} from "./types";
import { parseAutoSetpoints } from "./auto-setpoints";
import { readWaiting } from "./waiting-for";
import { PHASE_GROUPS, settingWords } from "./setting-words";
import { growerWords } from "./words";
import { roomDisplay } from "./display";
import { volumeToLitres } from "./units";
import { numberLimits, registeredControl } from "./features";
import { ageText, controllerZoneLabel, readHeartbeat, RESTING } from "./controller-health";
import { humanHoldOrBlock } from "./plain-english";
import { unreadableState } from "./utils";

const ROOT = "crop_steering_";
export const ZONE_PARAMETERS = new Set([
  "p1_target_vwc",
  "p2_vwc_threshold",
  "p2_shot_size",
  "p1_initial_shot_size",
  "p1_shot_size_increment",
  "p1_minimum_shots",
  "p1_maximum_shots",
  "p1_maximum_extra_shots",
  "p1_rise_pts",
  "p1_time_between_shots",
  "vegetative_dryback_target",
  "generative_dryback_target",
  "p0_maximum_wait_time",
  "p0_additional_dryback",
  "p3_emergency_vwc_threshold",
  "p3_emergency_shot_size",
  "max_daily_volume",
  "field_capacity",
  "maximum_ec",
  "watchdog_hours",
  "substrate_volume",
  "plant_count",
  "drippers_per_plant",
  "dripper_flow_rate",
  "min_floor_drown_ceiling",
  "min_daily_ml_per_plant",
]);
export const ROOM_PARAMETERS = new Set([
  "dripper_flow_rate",
  "lights_on_hour",
  "lights_off_hour",
  "irrigation_ec_min",
  "irrigation_ec_max",
  "irrigation_ph_min",
  "irrigation_ph_max",
  "max_shot_duration",
  "maximum_shot_duration",
  "sump_power_threshold_w",
]);
export const emptyRoom: Room = {
  id: "",
  name: "No room discovered",
  prefix: "",
};
/** Room-only controller cap: a present canonical entity always shadows its legacy alias. */
export function roomDurationCapEntityId(
  states: States,
  room: Room,
  settings: Setting[] = [],
): string | undefined {
  return ["max_shot_duration", "maximum_shot_duration"]
    .map((suffix) => `number.${ROOT}${room.prefix}${suffix}`)
    .find((id) => !!states[id] || settings.some((field) => field.entityId === id));
}
export function numeric(entity?: EntityState): number | null {
  if (!entity || unreadableState(entity.state)) return null;
  const value = Number(entity.state);
  return Number.isFinite(value) ? value : null;
}
export function readable(entity?: EntityState): boolean {
  return !!entity && !unreadableState(entity.state);
}
function boolean(entity?: EntityState): boolean | null {
  return entity?.state === "on" ? true : entity?.state === "off" ? false : null;
}
const roomActiveId = (room: Room) => `switch.${ROOT}${room.prefix}room_active`;
/** Off means nothing is growing: the engine neither irrigates nor alerts. A missing or
 * unreadable switch is never treated as off, so an unknown state cannot hide warnings. */
export function roomIsActive(states: States, room: Room): boolean {
  return states[roomActiveId(room)]?.state !== "off";
}
function lastIrrigation(entity: EntityState | undefined, now: number): Zone["lastIrrigation"] {
  const result: Zone["lastIrrigation"] = {
    entityId: entity?.entity_id || null,
    timestamp: null,
    issue: "No irrigation timestamp reported",
  };
  if (!entity) return result;
  if (!readable(entity)) return { ...result, issue: "Irrigation timestamp unavailable" };
  // Only a dated, timezone-aware event state proves when irrigation happened.
  // last_updated/last_changed describe publication, not irrigation. Old retained
  // event timestamps remain valid, even when there are no recent sensor updates.
  const parts = entity.state.match(
    /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})$/,
  );
  const timestamp = Date.parse(entity.state);
  const calendar = parts && new Date(`${parts[1]}-${parts[2]}-${parts[3]}T00:00:00Z`);
  if (
    !parts ||
    !Number.isFinite(timestamp) ||
    calendar?.getUTCFullYear() !== Number(parts[1]) ||
    (calendar?.getUTCMonth() ?? -1) + 1 !== Number(parts[2]) ||
    calendar?.getUTCDate() !== Number(parts[3]) ||
    Number(parts[4]) > 23 ||
    Number(parts[5]) > 59 ||
    Number(parts[6]) > 59
  )
    return { ...result, issue: "Invalid irrigation timestamp" };
  if (timestamp > now) return { ...result, issue: "Irrigation timestamp is in the future" };
  return { ...result, timestamp: new Date(timestamp).toISOString(), issue: null };
}
function title(value: string) {
  return value
    .replaceAll("_", " ")
    .replace(/\b\w/g, (s) => s.toUpperCase())
    .replace(/\bVwc\b/g, "VWC")
    .replace(/\bEc\b/g, "EC");
}
export function descriptor(states: States, room: Room): EntityState | undefined {
  if (!room.id) return undefined;
  return Object.values(states).find(
    (e) =>
      /^sensor\.crop_steering_.*engine_config$/.test(e.entity_id) &&
      e.attributes.prefix === room.prefix,
  );
}
/** The slug a new room's entity ids get from its name, made as the integration makes it: every
 * new room has one, so its ids read crop_steering_<slug>_... Only a room from an older install
 * keeps un-prefixed ids, and "default" is reserved for it. */
export function roomSlug(name: string): string {
  return (
    name
      .trim()
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, "_")
      .replace(/^_+|_+$/g, "") || "room"
  );
}
export function discoverRooms(states: States): Room[] {
  const rooms: Room[] = [];
  for (const entity of Object.values(states)) {
    if (!/^sensor\.crop_steering_.*engine_config$/.test(entity.entity_id)) continue;
    if (entity.attributes.active === false) continue;
    const { prefix, slug, num_zones, room_name, friendly_name } = entity.attributes;
    if (
      typeof prefix !== "string" ||
      !/^(?:[a-z0-9_]+_)?$/.test(prefix) ||
      !Number.isInteger(Number(num_zones)) ||
      Number(num_zones) < 1 ||
      Number(num_zones) > 64
    )
      continue;
    if (rooms.some((r) => r.prefix === prefix)) continue;
    // ':' cannot occur in a validated prefix, including named "f2"/"default".
    const id = `room:${prefix}`;
    // The sensor's HA friendly name can be generic or retained from an older setup.
    // The descriptor publishes the actual user-configured room name.
    const configuredName = typeof room_name === "string" ? room_name.trim() : "";
    const name =
      typeof friendly_name === "string"
        ? friendly_name.replace(/\s*(?:engine configuration|engine config)$/i, "").trim()
        : "";
    rooms.push({
      id,
      prefix,
      name:
        configuredName ||
        name ||
        (typeof slug === "string" && slug
          ? title(slug)
          : prefix
            ? title(prefix.slice(0, -1))
            : "Default room"),
    });
  }
  // By name (F1 before F2, Room 2 before Room 10); the un-prefixed older room has no special place.
  return rooms.sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true }));
}

export function resolveRequestedRoom(rooms: Room[], requested: string | null): Room | undefined {
  if (!requested) return undefined;
  const canonical = rooms.find((room) => room.id === requested);
  if (canonical) return canonical;
  // Legacy links name a real prefix first. F2 means the unprefixed room only
  // when no named f2_ room exists. Canonical IDs never participate in aliases.
  if (requested.startsWith("room:")) return undefined;
  const named = rooms.find((room) => room.prefix === `${requested}_`);
  return named || (requested === "f2" ? rooms.find((room) => room.prefix === "") : undefined);
}

// Legacy F1 integration sensors had a system_ namespace. Explicit aliases from
// www/f2-classic.html; never apply these to any other named/default room.
const F1_ALIASES: Record<string, string> = {
  average_vwc_all_zones: "sensor.crop_steering_system_average_vwc_all_zones",
  average_ec_all_zones: "sensor.crop_steering_system_average_ec_all_zones",
  daily_water_usage: "sensor.crop_steering_system_daily_water_usage",
  zone_1_status: "sensor.crop_steering_system_zone_1_status",
  zone_2_status: "sensor.crop_steering_system_zone_2_status",
  zone_3_status: "sensor.crop_steering_system_zone_3_status",
  zone_1_daily_water_usage: "sensor.crop_steering_system_zone_1_daily_water_usage",
  zone_2_daily_water_usage: "sensor.crop_steering_system_zone_2_daily_water_usage",
  zone_3_daily_water_usage: "sensor.crop_steering_system_zone_3_daily_water_usage",
  zone_1_irrigations_today: "sensor.crop_steering_system_zone_1_irrigations_today",
  zone_2_irrigations_today: "sensor.crop_steering_system_zone_2_irrigations_today",
  zone_3_irrigations_today: "sensor.crop_steering_system_zone_3_irrigations_today",
};
function resolve(
  states: States,
  room: Room,
  domain: string,
  ...suffixes: string[]
): EntityState | undefined {
  for (const suffix of suffixes) {
    const id = `${domain}.${ROOT}${room.prefix}${suffix}`;
    // Existing unavailable primary entities stay unavailable: never hide faults.
    if (states[id]) return states[id];
    if (
      room.prefix === "f1_" &&
      domain === "sensor" &&
      F1_ALIASES[suffix] &&
      states[F1_ALIASES[suffix]]
    )
      return states[F1_ALIASES[suffix]];
  }
}
/** Which integration and which controller are actually RUNNING for this room, as they report
 * themselves: the integration in its room descriptor, the controller in its heartbeat. Nothing
 * here is a number baked into the dashboard, so a release has no third place to bump. `null`
 * means that half is not reporting one (older than 2.19.1 / 0.16.1, or not running). */
export function runningVersions(
  states: States,
  room: Room,
): { integration: string | null; controller: string | null } {
  const text = (value: unknown) =>
    typeof value === "string" && value.trim() && value !== "unknown" ? value.trim() : null;
  return {
    integration: text(descriptor(states, room)?.attributes.integration_version),
    controller: text(
      resolve(states, room, "sensor", "ai_heartbeat")?.attributes.controller_version,
    ),
  };
}
export function roomEntities(states: States, room: Room): EntityState[] {
  if (!room.id) return [];
  const prefixes = [
    ...new Set([
      "f1_",
      ...discoverRooms(states)
        .map((r) => r.prefix)
        .filter(Boolean),
    ]),
  ].sort((a, b) => b.length - a.length);
  const aliases = new Set(Object.values(F1_ALIASES));
  return Object.values(states).filter((e) => {
    if (aliases.has(e.entity_id)) return room.prefix === "f1_";
    const suffix = e.entity_id.split(".")[1];
    if (!suffix?.startsWith(ROOT)) return false;
    const key = suffix.slice(ROOT.length);
    const owner = prefixes.find((prefix) => key.startsWith(prefix)) || "";
    return owner === room.prefix;
  });
}
function metric(entity: EntityState | undefined, label: string, unit: string): Metric {
  return {
    entityId: entity?.entity_id || null,
    label,
    unit: String(entity?.attributes.unit_of_measurement || unit),
    value: numeric(entity),
  };
}
/** A zone's water today in litres, from whatever volume unit the entity reports (Home Assistant can
 * display the integration's sensor in gallons); a unit it cannot convert reads as unavailable. */
function waterToday(entity: EntityState | undefined): Metric {
  return { ...metric(entity, "Water today", ""), unit: "L", value: waterLitres(entity) };
}
/** A water counter's reading in litres, whatever unit its entity reports; null when unreadable. */
export function waterLitres(entity: EntityState | undefined): number | null {
  return volumeToLitres(numeric(entity), String(entity?.attributes?.unit_of_measurement ?? ""));
}
function telemetryIssue(
  entity: EntityState | undefined,
  maxAgeS: number,
  now: number,
): string | null {
  if (numeric(entity) === null) return "reading unavailable";
  // Like the controller's read path, use last_updated, never last_changed.
  // Missing/invalid timestamps cannot prove freshness. Allow 60s clock skew.
  const updated = entity?.last_updated ? Date.parse(entity.last_updated) : NaN;
  if (!Number.isFinite(updated)) return "freshness unknown (missing or invalid update time)";
  if (updated > now + 60_000) return "freshness unknown (update time is in the future)";
  if (now - updated > maxAgeS * 1000)
    return `stale (older than ${Number((maxAgeS / 60).toFixed(2))} minutes)`;
  return null;
}
function readingMetric(
  entity: EntityState | undefined,
  label: string,
  unit: string,
  maxAgeS: number,
  now: number,
): Metric {
  const result = metric(entity, label, unit);
  return telemetryIssue(entity, maxAgeS, now) ? { ...result, value: null } : result;
}
function group(key: string) {
  if (/^p0_/.test(key)) return PHASE_GROUPS[0];
  if (/^p1_/.test(key)) return PHASE_GROUPS[1];
  if (/^p2_/.test(key)) return PHASE_GROUPS[2];
  // The dryback targets are P3's: what the substrate dries back by overnight.
  if (/^p3_|dryback/.test(key)) return PHASE_GROUPS[3];
  if (/^ec_target/.test(key)) return "EC targets";
  if (key === "field_capacity") return "Substrate";
  if (/substrate|plant_count|dripper/.test(key)) return "Hardware sizing";
  if (/light.*hour/.test(key)) return "Schedule";
  if (
    /max_|maximum_shot_duration|maximum_ec|watchdog|irrigation_(ec|ph)|drown|sump|min_daily/.test(
      key,
    )
  )
    return "Safety";
  return "General";
}
function setting(entity: EntityState, room: Room): Setting | null {
  const key = entity.entity_id.replace(`number.${ROOT}${room.prefix}`, "");
  const match = key.match(/^zone_(\d+)_(.*)$/);
  const param = match?.[2] || key;
  if (
    !ZONE_PARAMETERS.has(param) &&
    !/^ec_target_(veg|gen)_p[012]$/.test(param) &&
    (match || !ROOM_PARAMETERS.has(param))
  )
    return null;
  const { min, max, step } = entity.attributes;
  if (
    ![min, max, step].every((v) => typeof v === "number" && Number.isFinite(v)) ||
    Number(min) > Number(max) ||
    Number(step) <= 0
  )
    return null;
  const words = settingWords(param);
  return {
    entityId: entity.entity_id,
    label: words?.label ?? title(param),
    description:
      words?.help ??
      (match
        ? `Zone ${match[1]} configuration.`
        : "Room default; an available zone-specific value takes precedence."),
    value: numeric(entity),
    min: Number(min),
    max: Number(max),
    step: Number(step),
    unit: String(entity.attributes.unit_of_measurement || ""),
    group: group(param),
    ...(match ? { zoneId: Number(match[1]) } : {}),
  };
}
export function eventsForRoom(states: States, room: Room): LogEvent[] {
  const log = resolve(states, room, "sensor", "activity_log");
  if (!log || !readable(log)) return [];
  if (Array.isArray(log.attributes.events))
    return log.attributes.events
      .filter(
        (e): e is LogEvent =>
          !!e &&
          typeof e === "object" &&
          typeof e.message === "string" &&
          typeof e.timestamp === "string" &&
          typeof e.id === "string",
      )
      .map((e) => ({
        ...e,
        message: growerWords(e.message),
        type: ["water", "phase", "warning", "info"].includes(e.type) ? e.type : "info",
      }));
  if (typeof log.attributes.feed !== "string") return [];
  const named = discoverRooms(states)
    .filter((r) => r.prefix)
    .map((r) => String(descriptor(states, r)?.attributes.slug || r.prefix.slice(0, -1)));
  const slug = String(descriptor(states, room)?.attributes.slug || room.prefix.slice(0, -1));
  return log.attributes.feed.split("\n").flatMap((line, i): LogEvent[] => {
    const match = line.match(/^(\d{2}:\d{2})\s+(.+)$/);
    if (!match) return [];
    let message = match[2];
    if (room.prefix) {
      if (!message.startsWith(`${slug} `)) return [];
      message = message.slice(slug.length + 1);
    } else if (named.some((name) => message.startsWith(`${name} `)) || !/^Z\d+\s/.test(message))
      return [];
    const zone = message.match(/\bZ(?:one\s*)?(\d+)\b/i);
    return [
      {
        id: `${log.entity_id}:${i}:${line}`,
        timestamp: match[1],
        message: growerWords(message),
        type: /block|fault|hold|unavailable/i.test(message)
          ? "warning"
          : /P[0-3].*(?:→|->)/.test(message)
            ? "phase"
            : /shot|watered|irrigat/i.test(message)
              ? "water"
              : "info",
        ...(zone ? { zoneId: Number(zone[1]) } : {}),
      },
    ];
  });
}

const SEVERITY_RANK: Record<Notice["severity"], number> = { critical: 0, warning: 1, info: 2 };
/** A short notice list: every critical notice, then the next ones up to `limit`. Expects
 * `buildRoom` order (most severe first). */
export function leadingNotices(alerts: Notice[], limit = 3): Notice[] {
  return alerts.filter((notice, index) => notice.severity === "critical" || index < limit);
}

/** The zone whose valve a running shot holds open, or null. A shot holds the controller's loop, so
 * a controller that does not report during one goes quiet until it ends. Only a valve that opened
 * no longer ago than the maximum shot length counts: the one the controller last sized a shot with
 * (its heartbeat's `max_shot_s`), else the room's setting. A valve open longer is not a shot, and
 * with neither known nothing reads as watering: a controller that stopped mid-shot never must. */
export function shotRunning(states: States, room: Room, now: number): string | null {
  const valves = descriptor(states, room)?.attributes.valves;
  const longest =
    [
      resolve(states, room, "sensor", "ai_heartbeat")?.attributes.max_shot_s,
      Number(resolve(states, room, "number", "max_shot_duration", "maximum_shot_duration")?.state),
    ].find((cap): cap is number => typeof cap === "number" && Number.isFinite(cap) && cap >= 5) ??
    null;
  if (longest === null) return null;
  if (!valves || typeof valves !== "object" || Array.isArray(valves)) return null;
  for (const [zone, id] of Object.entries(valves as Record<string, unknown>)) {
    const valve = typeof id === "string" ? states[id] : undefined;
    if (valve?.state !== "on") continue;
    if (now - Date.parse(valve.last_changed ?? valve.last_updated ?? "") <= longest * 1000)
      return zone;
  }
  return null;
}

const OLDER_CONTROLLER_MAX_AGE_S = 20 * 60;

export function buildRoom(states: States, room: Room): RoomView {
  const config = descriptor(states, room);
  const entities = roomEntities(states, room);
  const settings = entities
    .filter((e) => e.entity_id.startsWith("number."))
    .filter(
      (e) =>
        e.entity_id !== `number.${ROOT}${room.prefix}maximum_shot_duration` ||
        e.entity_id === roomDurationCapEntityId(states, room),
    )
    .map((e) => setting(e, room))
    .filter((s): s is Setting => s !== null);
  const choices: Choice[] = entities.flatMap((entity) => {
    const key = entity.entity_id.replace(`select.${ROOT}${room.prefix}`, "");
    if (
      !entity.entity_id.startsWith("select.") ||
      !/^(zone_\d+_)?steering_mode$/.test(key) ||
      !Array.isArray(entity.attributes.options)
    )
      return [];
    const options = entity.attributes.options.filter((v): v is string => typeof v === "string");
    const zone = key.match(/^zone_(\d+)_/);
    return [
      {
        entityId: entity.entity_id,
        label: zone ? `Zone ${zone[1]} steering mode` : "Room steering mode",
        value: readable(entity) ? entity.state : null,
        options,
        ...(zone ? { zoneId: Number(zone[1]) } : {}),
      },
    ];
  });
  const heartbeat = resolve(states, room, "sensor", "ai_heartbeat");
  // The controller's heartbeat says how old a reading it uses may be. A controller from before it
  // did (3.17 and older) read with 20 minutes, fixed.
  const maxAgeS =
    [heartbeat?.attributes.max_sensor_age_s, config?.attributes.max_sensor_age_s].find(
      (value): value is number => typeof value === "number" && Number.isFinite(value) && value > 0,
    ) ?? OLDER_CONTROLLER_MAX_AGE_S;
  const strategyEntity = resolve(states, room, "sensor", "strategy_plan");
  const strategyAttrs = strategyEntity?.attributes || {};
  const strategyEngaged =
    strategyAttrs.enabled === true || heartbeat?.attributes.strategy_required === true;
  const strategyUpdated =
    typeof strategyAttrs.updated_at === "string" ? Date.parse(strategyAttrs.updated_at) : NaN;
  const strategyValidUntil =
    typeof strategyAttrs.valid_until === "string" ? Date.parse(strategyAttrs.valid_until) : NaN;
  const strategyValid =
    strategyAttrs.snapshot_version === 1 &&
    strategyAttrs.room_id === room.id &&
    ["active", "disarming"].includes(strategyEntity?.state || "") &&
    Number.isFinite(strategyUpdated) &&
    Date.now() - strategyUpdated <= 180000 &&
    strategyUpdated - Date.now() <= 60000 &&
    Number.isFinite(strategyValidUntil) &&
    strategyValidUntil > Date.now();
  const now = Date.now();
  const beat = readHeartbeat(heartbeat, now);
  const live = beat.health === "fresh" && !beat.error; // CS-212: its last pass of this room failed
  const decision = resolve(states, room, "sensor", "current_decision");
  const flag = heartbeat?.attributes.enable_flag ?? config?.attributes.enable_flag;
  const engineEntity =
    typeof flag === "string" && /^(switch|input_boolean)\./.test(flag) ? states[flag] : undefined;
  const configuredIds = Array.from(
    { length: config ? Number(config.attributes.num_zones) : 0 },
    (_, i) => i + 1,
  );
  const activeIds = Array.isArray(config?.attributes.active_zone_ids)
    ? configuredIds.filter((id) => (config!.attributes.active_zone_ids as unknown[]).includes(id))
    : configuredIds;
  const names = config?.attributes.zone_names as Record<string, unknown> | undefined;
  const cultivars = config?.attributes.zone_cultivars as Record<string, unknown> | undefined;
  const valves = config?.attributes.valves;
  const activeSwitch = room.id ? states[roomActiveId(room)] : undefined;
  const roomActive = !room.id || roomIsActive(states, room);
  const autoSwitch = room.id ? resolve(states, room, "switch", "auto_setpoints") : undefined;
  const waterSelect = room.id ? resolve(states, room, "select", "water_today_view") : undefined;
  const predictSwitch = room.id ? resolve(states, room, "switch", "notify_predictions") : undefined;
  const zones: Zone[] = activeIds.map((id) => {
    const z = `zone_${id}_`;
    const phase = resolve(states, room, "sensor", `${z}phase`);
    const setPhase = resolve(states, room, "select", `${z}set_phase`);
    const enabled = resolve(states, room, "switch", `${z}enabled`);
    const status = resolve(states, room, "sensor", `${z}status`, `${z}safety_status`);
    const mappedValve =
      valves && typeof valves === "object" && !Array.isArray(valves)
        ? (valves as Record<string, unknown>)[String(id)]
        : undefined;
    const valveEntity =
      typeof mappedValve === "string" && /^switch\.[a-z0-9_]+$/.test(mappedValve)
        ? mappedValve
        : null;
    const plannedZone = Array.isArray(strategyAttrs.zones)
      ? (strategyAttrs.zones.find(
          (item: unknown) =>
            !!item && typeof item === "object" && (item as { zone_id?: number }).zone_id === id,
        ) as { parameters?: Record<string, number>; status?: string } | undefined)
      : undefined;
    const plannedMetric = (key: string | null, fallback: Metric): Metric => {
      if (!strategyEngaged) return fallback;
      const value =
        key && strategyValid && plannedZone?.status === "active"
          ? plannedZone.parameters?.[key]
          : undefined;
      return {
        ...fallback,
        entityId: strategyEntity?.entity_id || null,
        label: "Plan · " + fallback.label,
        value: typeof value === "number" && Number.isFinite(value) ? value : null,
      };
    };
    const targetKey =
      phase?.state === "P1"
        ? "p1_target_vwc"
        : phase?.state === "P2"
          ? "p2_vwc_threshold"
          : phase?.state === "P3"
            ? "p3_emergency_vwc_threshold"
            : null;
    const target = targetKey
      ? resolve(states, room, "number", `${z}${targetKey}`, targetKey)
      : undefined;
    // The controller's order (_veg): the zone's own steering mode, else the room's growth stage,
    // else Generative. The room's steering_mode select is not read by the controller.
    const mode = [
      resolve(states, room, "select", `${z}steering_mode`),
      resolve(states, room, "select", "growth_stage"),
    ].find(readable);
    const family = mode?.state.toLowerCase().startsWith("veg") ? "veg" : "gen";
    const p = /^P[012]$/.test(phase?.state || "") ? phase!.state.toLowerCase() : null;
    // The controller posts this status with a reason; the integration's fixed-threshold sensor
    // writes the same entity without one. While the controller is live, show the controller's.
    const label =
      (live &&
        !(status && "reason" in status.attributes) &&
        controllerZoneLabel(id, phase, decision)) ||
      (readable(status) ? status!.state : "Unavailable");
    return {
      id,
      name: typeof names?.[id] === "string" ? String(names[id]) : "Zone " + id,
      cultivar:
        typeof cultivars?.[id] === "string" && String(cultivars[id]).trim()
          ? String(cultivars[id]).trim()
          : null,
      enabledEntity: enabled?.entity_id || null,
      enabled: boolean(enabled),
      setPhaseEntity: setPhase?.entity_id || null,
      valveEntity,
      valveOn: valveEntity ? boolean(states[valveEntity]) : null,
      lastIrrigation: lastIrrigation(
        resolve(states, room, "sensor", `${z}last_irrigation_app`, `${z}last_irrigation`),
        now,
      ),
      phase: readable(phase) ? phase!.state : "Unavailable",
      vwc: readingMetric(
        resolve(states, room, "sensor", `vwc_zone_${id}`, `${z}vwc`),
        "VWC",
        "%",
        maxAgeS,
        now,
      ),
      ec: readingMetric(
        resolve(states, room, "sensor", `ec_zone_${id}`, `${z}ec`),
        "EC",
        "mS/cm",
        maxAgeS,
        now,
      ),
      target: plannedMetric(
        targetKey,
        metric(
          target,
          phase?.state === "P2"
            ? "P2 base VWC threshold"
            : phase?.state === "P3"
              ? "Emergency VWC floor"
              : "VWC target",
          "%",
        ),
      ),
      ecTarget: plannedMetric(
        p ? "ec_target_" + p : null,
        metric(
          family && p
            ? resolve(
                states,
                room,
                "number",
                `${z}ec_target_${family}_${p}`,
                `ec_target_${family}_${p}`,
              )
            : undefined,
          "EC target",
          "mS/cm",
        ),
      ),
      water: waterToday(
        resolve(states, room, "sensor", `${z}daily_water_app`, `${z}daily_water_usage`),
      ),
      shots: metric(
        resolve(states, room, "sensor", `${z}irrigation_count_app`, `${z}irrigations_today`),
        "Shots today",
        "",
      ),
      // Overnight dryback is intended: the fixed threshold's "needs water" never applies in P3.
      status: !roomActive
        ? "Room off"
        : phase?.state === "P3" && label === "Dry - Needs Water"
          ? RESTING.P3
          : label,
      stale: roomActive && !live,
      fields: settings.filter((s) => s.zoneId === id),
      sensors: entities.filter(
        (e) =>
          e.entity_id.startsWith("sensor.") &&
          (e.entity_id.includes(`_zone_${id}_`) || e.entity_id.endsWith(`_zone_${id}`)),
      ),
      auto: parseAutoSetpoints(resolve(states, room, "sensor", `${z}auto_setpoints`)),
      // What would move the zone next, for the phase shown: only while the controller waters it.
      waiting:
        roomActive && live && boolean(engineEntity) !== false && boolean(enabled) !== false
          ? readWaiting(resolve(states, room, "sensor", `${z}waiting_for_app`), now, phase?.state)
          : null,
    };
  });
  const aggregate = (
    key: "vwc" | "ec" | "water" | "shots",
    label: string,
    unit: string,
    average = false,
  ): Metric => {
    const values = zones.map((z) => z[key].value);
    return {
      entityId: null,
      label,
      unit,
      key,
      value:
        values.length && values.every((v) => v !== null)
          ? values.reduce<number>((a, b) => a + b!, 0) / (average ? values.length : 1)
          : null,
    };
  };
  // Zones with the identical problem share one notice instead of one each.
  const problems = new Map<string, { kind: "sensors" | "status"; detail: string; zones: Zone[] }>();
  for (const zone of zones) {
    const problem =
      zone.vwc.value === null || zone.ec.value === null
        ? {
            kind: "sensors" as const,
            detail:
              [zone.vwc, zone.ec]
                .flatMap((reading) => {
                  const issue = telemetryIssue(
                    reading.entityId ? states[reading.entityId] : undefined,
                    maxAgeS,
                    now,
                  );
                  return issue ? [`${reading.label}: ${issue}.`] : [];
                })
                .join(" ") +
              " Check probes and update times before relying on automatic irrigation.",
          }
        : /fault|blocked|unsafe|error/i.test(zone.status)
          ? { kind: "status" as const, detail: zone.status }
          : null;
    if (!problem) continue;
    const key = `${problem.kind}\n${problem.detail}`;
    problems.set(key, { ...problem, zones: [...(problems.get(key)?.zones ?? []), zone] });
  }
  const alerts = [...problems.values()].map<Notice>(({ kind, detail, zones: group }) => {
    const one = group.length === 1 ? group[0] : null;
    const names = group.map((zone) => zone.name);
    const list = one ? one.name : `${names.slice(0, -1).join(", ")} and ${names.at(-1)}`;
    return {
      id: one
        ? `zone-${one.id}-${kind}`
        : `zones-${group.map((zone) => zone.id).join("-")}-${kind}`,
      title:
        kind === "sensors"
          ? `${list}: sensor data unavailable`
          : `${list} ${one ? "needs" : "need"} attention`,
      detail,
      severity: kind === "sensors" ? "warning" : "critical",
      zoneIds: group.map((zone) => zone.id),
      ...(one ? { zoneId: one.id } : {}),
    };
  });
  if (
    typeof heartbeat?.attributes.hardware_fault === "string" &&
    heartbeat.attributes.hardware_fault
  )
    alerts.unshift({
      id: `${room.id}-hardware-fault`,
      severity: "critical",
      title: "Hardware fault — irrigation inhibited",
      detail: `${heartbeat.attributes.hardware_fault}. Switch watering off, physically resolve the stuck hardware, verify all recorded devices are off, then switch watering back on.`,
    });
  if (strategyEngaged)
    alerts.unshift({
      id: room.id + "-strategy",
      severity: strategyValid ? "info" : "critical",
      title: strategyValid ? "Grow plan controls this room" : "Grow plan snapshot unavailable",
      detail: strategyValid
        ? "Displayed VWC and EC references come from the active plan. Manual setpoints are retained for use after the plan is disarmed."
        : "The controller needs a valid plan snapshot. The targets are unavailable until the plan status is available again. Do not use the old number values as active targets.",
    });
  const shot = config && beat.health === "stale" ? shotRunning(states, room, now) : null;
  if (shot)
    alerts.push({
      id: `${room.id}-controller`,
      severity: "info",
      title: "Watering",
      detail: `Zone ${shot}'s valve is open: a shot is running, and the controller reports again when it ends (last report ${ageText(now - beat.at!)} ago). Zone phases and statuses are its last report, not live.`,
    });
  else if (config && beat.health === "stopped")
    alerts.push({
      id: `${room.id}-controller`,
      severity: "warning",
      title: "Controller stopped",
      detail: `${stoppedText(beat, now)} After an update or a restart it starts again by itself, which can take a few minutes; if it doesn't, start the controller app and check its log. Zone phases and statuses are its last report, not live.`,
    });
  else if (config && beat.error)
    alerts.push({
      id: `${room.id}-controller`,
      severity: "critical",
      title: "Controller error in this room",
      detail: `${beat.error}. The controller gives this room no shots until the error stops, and tries it again each minute (CS-212). Read the controller log. Zone phases and statuses are its last report, not live.`,
    });
  else if (config && !live)
    alerts.push({
      id: `${room.id}-controller`,
      severity: "critical",
      title: "Controller not running",
      detail:
        (beat.health === "stale"
          ? `The controller last reported ${ageText(now - beat.at!)} ago`
          : beat.health === "missing"
            ? `There is no controller heartbeat (sensor.${ROOT}${room.prefix}ai_heartbeat is missing)`
            : `The controller heartbeat has no readable time`) +
        ", so nothing confirms this room is being watered. Start or restart the controller app and check its log. Zone phases and statuses are its last report, not live.",
    });
  if (config && boolean(engineEntity) === null)
    alerts.unshift({
      id: `${room.id}-engine-unavailable`,
      severity: "warning",
      title: "Watering switch unavailable",
      detail:
        typeof flag === "string" && flag
          ? `The kill switch of this room, ${flag}, is missing or unavailable in Home Assistant, so the controller operates as if it is off.`
          : "The controller did not report the switch that lets it water this room. Examine the controller app and its log.",
    });
  // The integration's stock sensor lists every stock tank; the low ones get one notice.
  const stockTanks = resolve(states, room, "sensor", "stock_low")?.attributes.tanks;
  const lowStock = (Array.isArray(stockTanks) ? stockTanks : []).filter(
    (tank): tank is { name: string; level_l: number; batches_left: number | null } =>
      !!tank && typeof tank === "object" && (tank as { low?: unknown }).low === true,
  );
  if (lowStock.length)
    alerts.push({
      id: `${room.id}-stock-low`,
      severity: "warning",
      title: `Stock ${lowStock.length === 1 ? "tank" : "tanks"} running low`,
      detail:
        lowStock
          .map(
            (tank) =>
              `${tank.name}: ${tank.level_l} L` +
              (typeof tank.batches_left === "number"
                ? `, about ${tank.batches_left} batch${tank.batches_left === 1 ? "" : "es"} left`
                : ""),
          )
          .join("; ") + ". Refill, then press Refilled on the Stock tanks page.",
    });
  return {
    room,
    zones,
    engine: {
      entityId: engineEntity?.entity_id || null,
      enabled: boolean(engineEntity),
    },
    metrics: [
      aggregate("vwc", "Average VWC", "%", true),
      aggregate("ec", "Average EC", "mS/cm", true),
      aggregate("water", "Water today", "L"),
      aggregate("shots", "Shots today", ""),
    ],
    events: eventsForRoom(states, room),
    entities,
    settings,
    choices,
    strategy: {
      status: strategyEntity?.state || "manual",
      engaged: strategyEngaged,
      valid: strategyValid,
    },
    // An off room is empty: probe, heartbeat and status warnings are noise there.
    // Physically stuck hardware is the one notice that still matters.
    alerts: (roomActive
      ? alerts
      : alerts.filter((alert) => alert.id === `${room.id}-hardware-fault`)
    ).sort((a, b) => SEVERITY_RANK[a.severity] - SEVERITY_RANK[b.severity]),
    roomActive,
    roomActiveEntity: activeSwitch?.entity_id ?? null,
    autoSetpoints: {
      entityId: autoSwitch?.entity_id ?? null,
      enabled: boolean(autoSwitch),
    },
    waterView: {
      entityId: waterSelect?.entity_id ?? null,
      view: waterSelect?.state === "Per plant" ? "plant" : "zone",
    },
    notifyPredictions: {
      entityId: predictSwitch?.entity_id ?? null,
      enabled: boolean(predictSwitch),
    },
    display: roomDisplay(states, room.prefix),
  };
}

const stoppedText = (beat: { at: number | null }, now: number) =>
  beat.at === null
    ? "The controller app has stopped."
    : `The controller app stopped ${ageText(now - beat.at)} ago.`;

/** One line per room from what the controller publishes: watering, holding and why, not watering
 * and what to do, or how old the data is once the controller has stopped reporting. */
/** The band under the header while the room's controller is not reporting: what that means for
 * the numbers on every page. Null while it reports, while a shot holds its loop, and for a room
 * that is off. */
export function staleBanner(states: States, room: Room, now = Date.now()): string | null {
  const status = roomStatus(states, room, now);
  if (status.tone === "stale")
    return `The controller has not reported for ${ageText(now - status.reportedAt!)}. Moisture and phases below are its last report, not live. Watering is held by the controller's own safety rules.`;
  const beat = readHeartbeat(resolve(states, room, "sensor", "ai_heartbeat"), now);
  return status.tone === "stopped" && (beat.health !== "fresh" || beat.error)
    ? `${status.detail} Moisture and phases below are its last report, not live.`
    : null;
}
export function roomStatus(states: States, room: Room, now = Date.now()): RoomStatus {
  const beat = readHeartbeat(resolve(states, room, "sensor", "ai_heartbeat"), now);
  const say = (
    tone: RoomStatus["tone"],
    text: string,
    detail: string,
    action?: RoomStatus["action"],
  ): RoomStatus => ({
    room,
    tone,
    text,
    detail,
    reportedAt: beat.at,
    ...(action ? { action } : {}),
  });
  const note = (key: string) => {
    const value = beat.attributes[key];
    return typeof value === "string" && value.trim() ? value.trim() : null;
  };
  const fault = note("hardware_fault");
  if (fault)
    return say(
      "stopped",
      "Not watering",
      `Hardware fault: ${fault}. Switch watering off, fix the stuck hardware and check it is off, then switch watering back on.`,
    );
  if (!roomIsActive(states, room))
    return say("off", "Room off", "No plants in the room: no shots, no alerts.");
  if (beat.health === "stopped")
    return say(
      "stopped",
      "Not watering",
      `${stoppedText(beat, now)} After an update or a restart it starts again by itself, which can take a few minutes. If it doesn't, start the controller app and check its log.`,
    );
  if (beat.health === "missing" || beat.health === "unreadable")
    return say(
      "stopped",
      "Not watering",
      "The controller is not running. Start the controller app and check its log.",
    );
  const shot = beat.health === "stale" ? shotRunning(states, room, now) : null;
  if (shot)
    return say(
      "watering",
      "Watering",
      `Zone ${shot}'s valve is open. The controller reports again when the shot ends.`,
    );
  if (beat.health === "stale")
    return say(
      "stale",
      `Data ${ageText(now - beat.at!)} old`,
      "The controller stopped reporting. Check the controller app and its log.",
    );
  // CS-212: the last pass of this room ended in an error; nothing it reported before is live.
  if (beat.error)
    return say(
      "stopped",
      "Not watering",
      `Controller error in this room: ${beat.error}. The controller tries the room again each minute, and the other rooms continue. Read the controller log.`,
    );
  const pending = note("setup_pending");
  if (pending)
    return say(
      "stopped",
      "Not watering",
      pending.startsWith("Setup changed")
        ? `${pending}. Switch watering off, wait up to 5 minutes for the controller to adopt the setup, then switch it back on.`
        : `${pending}. Correct the room in Rooms and setup.`,
    );
  // System Enabled and Auto Irrigation Enabled are retired: while one reads off, the controller
  // keeps the engine switch off (CS-208), and an older controller holds every shot itself. Named
  // first, because switching watering on would not last while one of them is off.
  for (const [key, fallback] of [
    ["system_enabled", "System Enabled"],
    ["auto_irrigation_enabled", "Auto Irrigation Enabled"],
  ]) {
    const id = `switch.${ROOT}${room.prefix}${key}`;
    const entity = states[id];
    if (entity?.state !== "off") continue;
    const name = String(entity.attributes.friendly_name || fallback);
    return say(
      "stopped",
      "Not watering",
      `Home Assistant's “${name}” switch (${id}) is off, and nothing is watered in this room while it is. Switch it back on in Home Assistant, then use Watering in the header if it is off.`,
    );
  }
  // The room's engine switch (the "watering" switch here): off, or unreadable, stops every shot.
  const flag = beat.attributes.enable_flag ?? descriptor(states, room)?.attributes.enable_flag;
  const flagId = typeof flag === "string" && /^(switch|input_boolean)\./.test(flag) ? flag : null;
  const engine = flagId ? states[flagId]?.state : undefined;
  if (engine === "off")
    return say(
      "stopped",
      "Not watering",
      "The kill switch (Watering) of this room is off, so the controller opens no valve. It continues to read the probes and to follow the phases. A new room starts with the kill switch at off, so no water flows before you examine its hardware. Use Watering in the header to review switching it on.",
    );
  if (engine !== "on")
    return say(
      "stopped",
      "Not watering",
      `The kill switch of this room${flagId ? `, ${flagId},` : ""} is missing or unavailable in Home Assistant. The controller operates as if it is off, and gives no shots until it reads on.`,
    );
  const plan = note("strategy_error");
  if (plan)
    return say(
      "stopped",
      "Not watering",
      `Grow plan hold: ${plan}. Re-activate or disarm the plan in Irrigation plan.`,
    );
  const decision = resolve(states, room, "sensor", "current_decision");
  const entries = (key: string) => {
    const value = decision?.attributes[key];
    return Array.isArray(value)
      ? value.filter((item): item is string => typeof item === "string")
      : [];
  };
  const fired = entries("fired"),
    blocked = entries("blocked");
  const app = resolve(states, room, "sensor", "app_status")?.state;
  if (fired.length) return say("watering", "Watering", fired.join(" · "));
  if (app === "irrigating") return say("watering", "Watering", "A shot is running.");
  // "error": a fail-closed hold; its block names what failed.
  if (app === "error")
    return say(
      "stopped",
      "Not watering",
      blocked.map(humanHoldOrBlock).join(" · ") || "The controller reports an error. Check its log.",
    );
  if (blocked.length) return say("holding", "Holding", blocked.map(humanHoldOrBlock).join(" · "));
  return say(
    "holding",
    "Holding",
    readable(decision)
      ? humanHoldOrBlock(decision!.state.replace(/^Holding\s*[—-]\s*/, ""))
      : "No decision reported yet.",
  );
}

/** Whether the zone has a moisture probe to steer by: its VWC reading's entity exists. */
export const zoneHasProbe = (zone: Zone, states: States) => !!zone.vwc.entityId && !!states[zone.vwc.entityId];
export function validateChange(room: RoomView, states: States, change: Change): string | null {
  if (!room.room.id || !readable(descriptor(states, room.room)))
    return "No current readable room descriptor.";
  if (change.entityId === room.waterView.entityId) {
    // How Water today reads is a choice of display for the room, not a target: a plan does not own it.
    const options = states[change.entityId]?.attributes.options;
    return Array.isArray(options) && options.includes(change.value)
      ? null
      : "Choose Zone total or Per plant.";
  }
  // What waters a zone (Timer programs): one of the select's own options, Steering only where the
  // zone has a probe to steer by. It is checked before the plan-engaged refusal below on purpose: a
  // grow plan owns a zone's targets, not whether the zone steers, runs on timers or is off (timers
  // are how a zone without probes is watered at all).
  const moded = room.zones.find((z) => change.entityId === `select.${ROOT}${room.room.prefix}zone_${z.id}_irrigation_mode`);
  if (moded) {
    const options = states[change.entityId]?.attributes.options;
    if (!Array.isArray(options) || !options.includes(change.value)) return "Choose Steering, Timer or Off.";
    return change.value === "steering" && !zoneHasProbe(moded, states) ? `Zone ${moded.id} has no probe, so it can't steer.` : null;
  }
  if (room.strategy.engaged && /^(number|select)[.]/.test(change.entityId))
    return "An active grow plan owns these targets. Disarm the plan before editing manual setpoints.";
  const hardware = discoverRooms(states).flatMap((r) => {
    const attributes = descriptor(states, r)?.attributes || {};
    return [
      attributes.pump,
      attributes.mainline,
      ...Object.values(
        typeof attributes.valves === "object" && attributes.valves ? attributes.valves : {},
      ),
    ];
  });
  if (hardware.includes(change.entityId))
    return "Direct hardware control is not available in this dashboard.";
  if (
    change.entityId === room.engine.entityId &&
    discoverRooms(states).some((other) => {
      if (other.id === room.room.id) return false;
      const otherFlag =
        resolve(states, other, "sensor", "ai_heartbeat")?.attributes.enable_flag ??
        descriptor(states, other)?.attributes.enable_flag;
      return otherFlag === change.entityId;
    })
  )
    return "This watering switch is shared with another room: switching it here would switch that room too.";
  const entity = states[change.entityId];
  if (!entity || !readable(entity)) return "Entity is missing or unavailable.";
  if (room.zones.some((z) => z.setPhaseEntity === change.entityId))
    return typeof change.value === "string" && /^P[0-3]$/.test(change.value)
      ? null
      : "Choose a phase from P0 to P3.";
  const choice = room.choices.find((c) => c.entityId === change.entityId);
  if (choice)
    return typeof change.value === "string" && choice.options.includes(change.value)
      ? null
      : "Select an available steering mode.";
  // A registered number the room's Targets do not list (features.json): its own entity's limits.
  const field =
    room.settings.find((s) => s.entityId === change.entityId) ??
    (registeredControl(room.room.prefix, change.entityId)?.control.domain === "number"
      ? numberLimits(entity)
      : null);
  if (field) {
    if (typeof change.value !== "number" || !Number.isFinite(change.value))
      return "Enter a finite number.";
    if (change.value < field.min || change.value > field.max)
      return `Value must be between ${field.min} and ${field.max}.`;
    const steps = (change.value - field.min) / field.step;
    if (Math.abs(steps - Math.round(steps)) > 1e-6) return `Value must follow step ${field.step}.`;
    return null;
  }
  const safeSwitches = new Set([
    room.engine.entityId,
    room.roomActiveEntity,
    room.autoSetpoints.entityId,
    room.notifyPredictions.entityId,
    // Settings › Display › Hardware panel: the integration checks again that an administrator set it.
    `switch.${ROOT}${room.room.prefix}manual_hardware_enabled`,
    ...room.zones.flatMap((z) => [
      z.enabledEntity,
      `switch.${ROOT}${room.room.prefix}zone_${z.id}_manual_override`,
    ]),
  ]);
  // A registered select of the room (features.json): one of its own options.
  const registered = registeredControl(room.room.prefix, change.entityId);
  if (registered?.control.domain === "select") {
    const options = entity.attributes.options;
    return Array.isArray(options) && options.includes(change.value)
      ? null
      : "Select one of the available options.";
  }
  // What the AI assistant may do in a room (brain.ts AI_POWERS): one switch per power, in any room,
  // since Settings › AI assistant shows every room's judges side by side. Any other switch
  // registered in features.json is a configuration control too.
  const registeredSwitch =
    discoverRooms(states).some((r) => change.entityId.startsWith(`switch.${ROOT}${r.prefix}ai_power_`)) ||
    registered?.control.domain === "switch";
  if (
    (safeSwitches.has(change.entityId) || registeredSwitch) &&
    /^(switch|input_boolean)\./.test(change.entityId) &&
    boolean(entity) !== null &&
    typeof change.value === "boolean"
  )
    return null;
  return "This entity is not an editable configuration control in the current room.";
}
