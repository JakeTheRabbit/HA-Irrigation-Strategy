/**
 * What each irrigation setting is called and what it does, for every page that shows one: the
 * Irrigation plan, the Schedule, the planning curve and the sensor charts. One table, so a
 * setting never has two names.
 *
 * Names use the words growers commonly use for the thing. Every help line says what the engine does (crop-steering-engine `decide()` and the controller's reads of
 * these numbers), not what the setting was meant for: change a line only together with that code.
 */

/** Which way a level acts. */
export type SettingTag = "fills" | "waters" | "dries" | "rescues" | "ceiling" | "time";

export interface SettingWords {
  label: string;
  /** The same name where a full label does not fit: chart lines and sentences. */
  short: string;
  /** One line under the field. */
  help: string;
  /** What a change to it does, in a few words: the note on a reviewed change. */
  effect?: string;
  tag?: SettingTag;
  /** The "?" beside the field. */
  detail?: SettingDetail;
}

/** What the "?" beside an irrigation setting says, in the order shown. */
export interface SettingDetail {
  what: string;
  when: string;
  affects?: string;
  stacking?: string;
  auto?: string;
  practice?: string;
}
export const DETAIL_HEADINGS: ReadonlyArray<readonly [keyof SettingDetail, string]> = [
  ["what", "What it is"],
  ["when", "When it acts"],
  ["affects", "What it affects"],
  ["stacking", "With EC stacking on"],
  ["auto", "With Auto setpoints on"],
  ["practice", "In practice"],
];

/** The phase groups, in order; the Irrigation plan files the EC targets under them too. */
export const PHASE_GROUPS = [
  "P0 · Extra dryback",
  "P1 · Ramp",
  "P2 · Maintenance",
  "P3 · Overnight dryback",
] as const;
export const GROUP_HELP: Record<string, string> = {
  [PHASE_GROUPS[0]]:
    "Transpiration before irrigation: the plants start drinking before the first shot.",
  [PHASE_GROUPS[1]]: "The first shots after lights-on: small, spaced out, up to the peak target.",
  [PHASE_GROUPS[2]]:
    "Maintenance shots through the day, whenever the substrate dries below the trigger.",
  [PHASE_GROUPS[3]]: "The substrate dries back until the first shot of the next day.",
  Substrate: "What this substrate can hold.",
  "Hardware sizing": "What turns a shot’s percentage into litres and seconds.",
  Schedule: "When the lights come on and go off. A grow-day runs from one lights-on to the next.",
  Safety: "Limits that hold, shorten or add watering.",
};

const OF_SUBSTRATE = "as a percentage of each plant’s substrate volume";

const WORDS: Record<string, SettingWords> = {
  p0_maximum_wait_time: {
    label: "Latest first shot",
    short: "Latest first shot",
    tag: "time",
    help: "The ramp starts this long after lights-on at the latest; sooner if moisture falls to the rescue floor.",
  },
  p0_additional_dryback: {
    label: "Extra dryback",
    short: "Extra dryback",
    tag: "dries",
    help: "The ramp starts once moisture is this far below the highest reading since lights-on. 0 is off: P0 waits for the whole dryback target, so in practice for the latest first shot.",
  },
  p1_target_vwc: {
    label: "Peak VWC target",
    short: "Peak target",
    tag: "fills",
    effect: "P1 stops ramping at this level",
    help: "The morning ramp waters up to this: the top of the day. It is capped at full saturation.",
  },
  p1_initial_shot_size: {
    label: "First P1 shot",
    short: "First P1 shot",
    help: `The ramp’s first shot, ${OF_SUBSTRATE}.`,
  },
  p1_shot_size_increment: {
    label: "Each P1 shot adds",
    short: "Each P1 shot adds",
    help: "Every ramp shot is this much bigger than the one before.",
  },
  p1_time_between_shots: {
    label: "Time between P1 shots",
    short: "Time between P1 shots",
    help: "Lets each ramp shot soak in before the next: commonly 15 to 20 minutes in rockwool.",
  },
  p1_minimum_shots: {
    label: "Minimum P1 shots",
    short: "Min P1 shots",
    help: "At least this many morning ramp shots fire before P1 can hand over to P2 (8 to 10 small pulses in rockwool).",
  },
  p1_maximum_shots: {
    label: "Most P1 shots",
    short: "Most P1 shots",
    help: "The ramp ends after this many total shots (ramp plus extra shots), even if VWC is still climbing.",
  },
  p1_maximum_extra_shots: {
    label: "Maximum extra P1 shots",
    short: "Max extra P1 shots",
    help: "After reaching the peak target, P1 keeps giving extra shots while settled VWC keeps rising, up to this many.",
  },
  p1_rise_pts: {
    label: "Extra shot minimum rise",
    short: "Extra shot min rise",
    help: "Extra P1 shots keep firing until a shot lifts settled VWC by less than this many points.",
  },
  p2_vwc_threshold: {
    label: "Maintenance shot when below",
    short: "Re-water point",
    tag: "waters",
    effect: "P2 waters when VWC falls to this",
    help: "Through the day, a maintenance shot fires whenever moisture reads below this. The peak VWC target down to here is the daytime dryback.",
  },
  p2_shot_size: {
    label: "Maintenance shot size",
    short: "Maintenance shot",
    help: `Each maintenance shot, ${OF_SUBSTRATE}.`,
  },
  p3_emergency_vwc_threshold: {
    label: "Rescue shot when below",
    short: "Rescue floor",
    tag: "rescues",
    effect: "P3 fires a rescue shot below this",
    help: "In P3, a rescue shot fires whenever moisture reads below this. Keep it above the wilting point.",
  },
  p3_emergency_shot_size: {
    label: "Rescue shot size",
    short: "Rescue shot",
    help: `Each rescue shot, ${OF_SUBSTRATE}.`,
  },
  field_capacity: {
    label: "Full saturation (most it holds)",
    short: "Full saturation",
    tag: "ceiling",
    help: "The wettest this substrate gets; the peak VWC target is capped here. Field capacity, the most it holds before it drains, is lower.",
  },
  max_daily_volume: {
    label: "Daily water limit",
    short: "Daily water limit",
    help: "The most water that a zone gets in one grow-day, in litres. Maintenance shots, extra ramp shots, dilution shots and P0 EC flushes stop at this limit. Ramp shots, rescue shots, watchdog shots and high-EC flushes can go past it.",
  },
  maximum_ec: {
    label: "Maximum pore EC",
    short: "Maximum EC",
    help: "The highest pore EC that the controller accepts in a zone. At or above this level, the controller gives a flush in any phase when the feed EC is lower than the pore EC. When the feed EC is not lower, or the zone does not drain, the zone gets no shot of any type.",
  },
  watchdog_hours: {
    label: "Watchdog interval",
    short: "Watchdog interval",
    help: "The longest time that a zone can go without a shot while the lights are on. When this time is past and VWC is below the re-water point, the controller gives a watchdog shot. The watchdog does not operate in P0.",
  },
  min_floor_drown_ceiling: {
    label: "Daily minimum stops at",
    short: "Daily minimum stops at",
    help: "Shots that make up a zone’s daily minimum water only fire while moisture reads below this.",
  },
  min_daily_ml_per_plant: {
    label: "Daily minimum water per plant",
    short: "Daily minimum",
    help: "The least water that each plant gets in one grow-day, in millilitres. The controller gives it at any probe reading. It spreads the water through the day, so that it is complete 3 h before lights-off.",
  },
  irrigation_ec_min: {
    label: "Feed EC, lowest",
    short: "Feed EC, lowest",
    help: "The lowest feed EC at which the controller starts shots. While the feed EC is below this value, all shots in the room wait. It operates only when the controller app has a feed EC sensor.",
  },
  irrigation_ec_max: {
    label: "Feed EC, highest",
    short: "Feed EC, highest",
    help: "The highest feed EC at which the controller starts shots. While the feed EC is above this value, all shots in the room wait. It operates only when the controller app has a feed EC sensor.",
  },
  irrigation_ph_min: {
    label: "Feed pH, lowest",
    short: "Feed pH, lowest",
    help: "The lowest feed pH at which the controller starts shots. While the feed pH is below this value, all shots in the room wait. It operates only when the controller app has a feed pH sensor.",
  },
  irrigation_ph_max: {
    label: "Feed pH, highest",
    short: "Feed pH, highest",
    help: "The highest feed pH at which the controller starts shots. While the feed pH is above this value, all shots in the room wait. It operates only when the controller app has a feed pH sensor.",
  },
  sump_power_threshold_w: {
    label: "Sump pump run power",
    short: "Sump pump runs above",
    help: "The power above which the sump pump counts as on. If the sump pump draws no power above this value for the hours set in the controller app, the controller sends a CS-311 alert.",
  },
  max_shot_duration: {
    label: "Longest shot",
    short: "Longest shot",
    help: "The longest time that a valve in this room stays open for one shot. The controller cuts a longer planned shot to this time, and that shot gives less water than planned.",
  },
  substrate_volume: {
    label: "Substrate per plant",
    short: "Substrate per plant",
    help: "The litres of substrate for each plant, for example the volume of one block or pot. All shot sizes are a percentage of this volume. The water of a shot is the shot size, times this volume, times the plant count.",
  },
  plant_count: {
    label: "Plants",
    short: "Plants",
    help: "The number of plants in this zone. The water of a shot is the shot size, times the substrate per plant, times this number.",
  },
  drippers_per_plant: {
    label: "Drippers per plant",
    short: "Drippers per plant",
    help: "The number of drippers on each plant. With the dripper flow and the plant count, it gives the zone flow. The shot time is the water of the shot divided by the zone flow.",
  },
  dripper_flow_rate: {
    label: "Dripper flow",
    short: "Dripper flow",
    help: "The litres per hour that one dripper gives. The controller uses it to calculate how long each shot runs.",
  },
  lights_on_hour: {
    label: "Lights on",
    short: "Lights on",
    help: "The hour the lights come on, on the controller’s clock. The grow-day and P0 start here.",
  },
  lights_off_hour: {
    label: "Lights off",
    short: "Lights off",
    help: "The hour the lights go off. Any zone not yet in P3 moves to P3.",
  },
};

const EC_WORDS: Record<string, SettingWords> = {
  "0": {
    label: "Substrate EC target, P0",
    short: "P0 EC target",
    help: "In P0, a flush fires when substrate EC is more than 2.5 times this.",
  },
  "1": {
    label: "Substrate EC target, P1",
    short: "P1 EC target",
    help: "At the peak VWC target, the ramp ends only once substrate EC is no more than 15% above this (or after the most P1 shots).",
  },
  "2": {
    label: "Substrate EC target, P2",
    short: "P2 EC target",
    help: "Maintenance shots are sized against this; more than 20% above it, a dilution shot runs.",
  },
};

const DRYBACK_WORDS: SettingWords = {
  label: "P3 dryback target",
  short: "P3 dryback target",
  tag: "dries",
  effect: "How far P3 dries back from the day’s peak",
  help: "How far to dry back overnight, relative to the day’s peak: a 30% dryback from a 60% peak ends at 42%.",
};

// The "?" text: what the engine does, from decide() and the controller's parameter reads, and
// under "In practice" the common grower guidance, in this dashboard's own words.
const AUTO = "The controller adjusts this zone’s value itself. Auto setpoints is off by default.";
const EC_STAGES =
  "Substrate EC is steered by growth stage: Irrigation › Calendar lists each stage’s pore EC band.";
const DETAILS: Record<string, SettingDetail> = {
  p0_maximum_wait_time: {
    what: "How long after lights-on the first shot can wait: the plants start drinking before the day’s watering does.",
    when: "P0 ends and the ramp starts at the first of: this long after lights-on; moisture at or below the rescue floor; moisture down by the additional dryback (or, while that is 0, the whole dryback target, which in practice the latest first shot reaches first) from its highest reading since lights-on. The ramp’s first shot then fires straight away, unless moisture is still at the peak VWC target.",
    practice:
      "The first shot commonly comes 30 minutes to 2 hours after lights-on. The extra fall before it, the additional dryback, is commonly 1 to 5% and is planned, not a missed shot.",
  },
  p0_additional_dryback: {
    what: "How far moisture dries below its highest reading since lights-on before the first shot of the day, as a percentage of that reading: 3% of a 60% reading is 1.8 points.",
    when: "In P0. The ramp starts once moisture is down by this much, or earlier at the latest first shot or the rescue floor. 0 turns it off, and P0 then waits for the whole dryback target (the overnight percentage, here measured from the highest reading since lights-on), so in practice it ends at the maximum wait.",
    practice: "Commonly 1 to 5% after lights-on, before the first shot.",
  },
  p1_target_vwc: {
    what: "The moisture the morning ramp brings the substrate up to: the top of the day’s range.",
    when: "In P1, a ramp shot fires while moisture is below it (or below full saturation, if that is lower) and the time between P1 shots has passed. P1 hands over to P2 once moisture has reached it, at least the “Minimum P1 shots” have fired, and settled moisture stops rising; or after “Most P1 shots”.",
    affects:
      "Where the day peaks, which the P3 dryback target is measured from, and how much runoff the ramp makes. The re-water point is always kept at least 1 point below it.",
    auto: AUTO,
    practice:
      "Set between field capacity and full saturation, the ramp makes runoff, which steers vegetative; at or below field capacity it holds runoff back, which steers generative.",
  },
  p1_initial_shot_size: {
    what: `The size of the ramp’s first shot, ${OF_SUBSTRATE}.`,
    when: "The first shot of P1. Each later ramp shot adds “Each P1 shot adds” to the one before, until “Most P1 shots”.",
    affects:
      "Ramp shots are sized by substrate EC against the P1 target: up to twice this while EC is well above it, as little as half while it is well below.",
    practice:
      "Small micro-pulses (1.5 to 3.5% in rockwool, 8 to 10 shots spaced 15 to 20 minutes apart) wet the slab laterally and prevent channeling. A 1.6% shot of an 8.3 L slab is about 133 mL.",
  },
  p1_shot_size_increment: {
    what: `How much bigger each ramp shot is than the one before, ${OF_SUBSTRATE}.`,
    when: "Every P1 shot after the first: the third shot, for example, is the first P1 shot plus twice this.",
  },
  p1_time_between_shots: {
    what: "The wait between ramp shots.",
    when: "A ramp shot fires only once this long has passed since the last shot, so each one can soak in.",
    practice:
      "15 to 20 minutes between ramp shots lets water spread sideways through rockwool before the next pulse.",
  },
  p1_minimum_shots: {
    what: "The minimum number of morning ramp shots before P1 can end.",
    when: "Neither the engine nor the AI assistant hands over from P1 to P2 until at least this many ramp shots have run, unless “Most P1 shots” is lower.",
    practice:
      "Set to 8–10 with small 1.5–2.0% initial shots so the morning ramp saturates the slab evenly instead of ending early in 3 big shots.",
  },
  p1_maximum_shots: {
    what: "The most total shots the ramp fires (including extra shots above the peak target).",
    when: "After this many ramp shots P1 hands over to P2, wherever moisture is. P2 then waters whenever moisture reads below the re-water point.",
    practice: "Set high enough (e.g. 16 to 20) to fit both your morning ramp pulses and extra probe-calibration shots past the peak target.",
  },
  p1_maximum_extra_shots: {
    what: "How many extra P1 shots can fire after moisture reaches the peak target while VWC is still rising.",
    when: "Once VWC reaches the peak target, P1 gives an extra shot and keeps giving another whenever settled moisture rises by at least “Extra shot minimum rise”, until moisture stops rising or this limit (or “Most P1 shots”) is reached.",
    practice: "Keep high (e.g. 8 to 12) during probe calibration so P1 pushes VWC higher each day until the slab truly stops taking water instead of cutting over early.",
  },
  p1_rise_pts: {
    what: "The smallest settled VWC rise that earns another extra P1 shot above the peak target.",
    when: "After each extra P1 shot settles, if moisture rose by less than this (or less than 30% of the expected shot gain), P1 treats the slab as full and hands over to P2.",
    practice: "Lower values (e.g. 0.3%) let P1 keep pushing gently until VWC truly flattens out.",
  },
  p2_vwc_threshold: {
    what: "The level that triggers a daytime maintenance shot. The peak VWC target minus this is how far the substrate dries back during the day.",
    when: "Each time the controller checks in P2 (every minute by default), from the end of the ramp until P3: whenever moisture reads below it, a maintenance shot fires. It is a level, not a crossing: moisture does not need to have been above it first, and reading exactly the value does not fire. There is no minimum wait between maintenance shots; the daily water limit still applies.",
    affects:
      "How often maintenance shots fire, runoff and substrate EC. In P0, reaching it ends the wait and starts the ramp. After P0, with lights on, the watchdog waters a zone below it that has had no shot for the watchdog interval. It is always kept at least 1 point below the peak VWC target and 3 points above the rescue floor, whatever is entered.",
    stacking:
      "Moved 1 point down while substrate EC is under 90% of the P2 target (a bigger dryback, less runoff) and 1 point up while it is over 110%, checked every 30 minutes.",
    auto: "The controller adjusts this zone’s value itself: by day, one maintenance shot under the peak VWC target; from the time its plan stops maintenance shots for the dryback (3 hours before lights-off at the earliest on a vegetative zone, the middle of the day on a generative one), under where the P3 dryback target ends, through the night and P0. Auto setpoints is off by default.",
    practice:
      "As plants grow they dry back faster, and more maintenance shots keep the daytime dryback in hand. Here, that means raising this level.",
  },
  p2_shot_size: {
    what: `The size of each maintenance shot, ${OF_SUBSTRATE}.`,
    when: "Every maintenance shot. Watchdog and daily-minimum shots use it as it is; dilution and high-EC flushes are 1.5 times it or more.",
    affects:
      "Maintenance shots are sized by substrate EC against the P2 target, from half to twice this. Bigger shots make more runoff and lower substrate EC.",
    auto: "With the optional judge set up, the controller nudges it at most one step a day, within 1 to 4%. Auto setpoints is off by default.",
    practice: "Bigger shots bring substrate EC down; smaller shots let it rise.",
  },
  p3_emergency_vwc_threshold: {
    what: "The overnight safety level.",
    when: "Each time the controller checks in P3, a rescue shot fires if moisture reads below it. The daily water limit does not hold rescue shots.",
    affects:
      "It can cut the P3 dryback short: if the P3 dryback target ends below this level, a rescue shot fires before the substrate gets there. The re-water point is always kept at least 3 points above it.",
    auto: AUTO,
    practice:
      "Large plants dry back fast overnight: watch that the dryback never reaches the wilting point, and set this above it.",
  },
  p3_emergency_shot_size: {
    what: `The size of each rescue shot, ${OF_SUBSTRATE}.`,
    when: "Every P3 rescue shot. The daily water limit does not hold them.",
  },
  field_capacity: {
    what: "The wettest the substrate can be: the ceiling for the peak VWC target.",
    when: "The ramp stops at the lower of this and the peak VWC target. EC flushes and dilution shots only run while moisture is more than 2 points below it. The zone’s safety status reports approaching saturation within 5 points of it, and over-saturated at or above it.",
    auto: AUTO,
    practice:
      "At full saturation the substrate holds no more water and the peak can rise no further, so a target above it is never reached. That is how this setting behaves. Field capacity, the most the substrate holds before it drains, is lower: enter that here and a vegetative peak target above it is capped and never reached.",
  },
};
const EC_DETAILS: Record<string, SettingDetail> = {
  "0": {
    what: "The substrate (pore water) EC reference for P0.",
    when: "In P0, a 10% flush fires when substrate EC is more than 2.5 times this, the feed is weaker than the substrate and moisture is more than 2 points below full saturation.",
    practice: EC_STAGES,
  },
  "1": {
    what: "The substrate (pore water) EC the ramp checks before it hands over.",
    when: "At the peak VWC target, P1 ends only once substrate EC is no more than 15% above this. Until then, while the feed is weaker than the substrate and there is room below full saturation, the ramp keeps shooting at the ceiling to flush, up to the most P1 shots.",
    affects:
      "Ramp shots are sized 1.2×, 1.5× or 2× while EC is above this (by up to 20%, up to 50%, or more), and 0.7× or 0.5× while it is under 80% or 50% of it.",
    auto: "After a ramp levels off, the controller may raise this (never above the P2 target) so a finished ramp can hand over. Auto setpoints is off by default.",
    practice: EC_STAGES,
  },
  "2": {
    what: "The substrate (pore water) EC the day is steered toward.",
    when: "Maintenance shots are sized against it, from half to twice the maintenance shot size. More than 20% above it, a dilution shot of 1.5 times the maintenance shot runs, if the feed is weaker than the substrate and there is room below full saturation.",
    stacking: "The re-water point moves to steer substrate EC toward it.",
    practice: EC_STAGES,
  },
};
const DRYBACK_DETAIL: SettingDetail = {
  what: "How far the substrate should dry back overnight, as a percentage of the day’s peak: a relative change. A 30% dryback from a 65% peak ends at 45.5%. The zone’s steering mode picks the vegetative or generative one.",
  when: "Overnight nothing waters toward it: the substrate simply dries. It acts in two places. In the last 3 hours before lights-off, maintenance shots stop early if drying this far by lights-on needs the rest of the night (and no more than 12 hours). After lights-on, P0 also ends once moisture drops this much below its highest reading since lights-on; with P3-sized values that rarely comes first.",
  affects: "When P2 ends, and so substrate EC: a bigger dryback raises it.",
  practice:
    "Vegetative steering dries back less and generative more, each measured relative to the day’s peak. Fewer maintenance shots at the end of the day deepen the overnight dryback: stopping them early is how the controller does that.",
};

const MODE: Record<string, string> = {
  veg: "vegetative",
  vegetative: "vegetative",
  gen: "generative",
  generative: "generative",
};
const withMode = (words: SettingWords, mode: string | undefined): SettingWords =>
  mode ? { ...words, label: `${words.label} (${MODE[mode]})` } : words;

/** Words for a setting key: an entity's parameter ("zone_1_" already removed), or the Schedule's
 * mode-resolved key ("dryback_target", "ec_target_p1"). Undefined for a key nobody has named. */
export function settingWords(param: string): SettingWords | undefined {
  const ec = param.match(/^ec_target_(?:(veg|gen)_)?p([012])$/);
  if (ec) return withMode({ ...EC_WORDS[ec[2]], detail: EC_DETAILS[ec[2]] }, ec[1]);
  const dryback = param.match(/^(?:(vegetative|generative)_)?dryback_target$/);
  if (dryback) return withMode({ ...DRYBACK_WORDS, detail: DRYBACK_DETAIL }, dryback[1]);
  const key = param === "maximum_shot_duration" ? "max_shot_duration" : param;
  return WORDS[key] && { ...WORDS[key], ...(DETAILS[key] ? { detail: DETAILS[key] } : {}) };
}
