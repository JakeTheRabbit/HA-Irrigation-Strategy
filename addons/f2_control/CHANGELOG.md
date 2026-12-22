# 3.22.1

Pair with integration 3.22.1. **C3.** #289: CS-320 (warning) when the sump pump is on for 30 min without a stop; a sump run is counted once however many history reads saw it (`runoff_balance.merge`), and saved runs are repaired when `state.json` loads. An old `state.json` loads unchanged otherwise. No new option. Physical safeguards unchanged: nothing here waters, holds or switches a device.

# 3.22.0

Pair with integration 3.22.0. **C3.** #280: redesigned V2 bundled dashboard; P1 micro-pulse ramp settings (`p1_minimum_shots`, `p1_rise_pts`, `p1_maximum_extra_shots`) and GrowLabs rockwool doctrine updates; per-pass Home Assistant state cache (`ha_pass_cache.py`, bypassed during active shots and post-write readbacks) and modular controller decomposition; lock-free SIGTERM signal handling; dosing overfill fail-closed guard, pH target clamping, and NNLS runoff solver scaling; persisted `room_avg` and interrupted-shot `opened_at`/`opened_done` recovery; non-root `run.sh` privilege drop with `F2_DATA_DIR` and mode-aware `nginx.conf`. #279: CI action pins. Released under approved rehearsal by owner decision.

# 3.21.0

Pair with integration 3.21.0. **C2.** #281: optional room-average steering (switch off by default). No state-file change.

# 3.20.1

Pair with integration 3.20.1. **C0.** Screenshots and Academy stills only; the controller code is unchanged from 3.20.0.

# 3.20.0

Pair with integration 3.20.0. **C3.** A stop sends OFF to the switch the running shot was still opening and keeps the shot record (#259). An interrupted shot's switches are closed whatever the Watering switch reads (#261), and a shot record from a room with no main line or no pump is no longer dropped as unreadable (#264). A grow-day without water no longer moves a plan to follow the probe (#262). A copying zone skips a sibling's daily-minimum shot once its own floor is met (#254). The controller reports each open shot to the integration for the CS-617 backstop (#266). New `healthcheck.py` for the standalone container (#260). Alerts name Settings → Help → Alert codes (#270). Physical safeguards unchanged.

# 3.19.0

Pair with integration 3.19.0. **C3.** The grow plan follows the probe: a new pure `plan_follow.py` keeps the last 3 grow-days' peaks per zone (zone state `plan_follow`, an old `state.json` loads a fresh record) and sets the zone's plan offset through `strategy_zone_offset` when the peaks disagree with the plan (CS-714). An armed plan that has not started no longer holds the room (`strategy_runtime.parse_snapshot`). certifi 2026.10.23 (GHSA-6q48). Physical safeguards unchanged.

# 3.18.1

Pair with integration 3.18.1. **C1.** Documentation, plus two dashboard display fixes in the bundled dashboard (a readable Today strip on phones and a decluttered daily plan card). Controller code, engine, state, options and physical safeguards are unchanged; only path comments in `guards.py` and `zone_history.py` moved with the docs.

# 3.18.0

**⚠️ This is a very large upgrade.** Almost every page of the dashboard is new or
rebuilt: timer programs, presets, alert rules, a new History section, feed and pump calibration, pump
supply sharing, quiet hours and an Upgrade report.

**If you are running this on a live grow, do NOT just click update** unless you have time for a big
configuration session straight after. Watering will not stop, but there is a lot to set up and check.

**Get your AI to configure it from the new docs.** Point your AI assistant (Claude, ChatGPT, or any
assistant connected through the Crop Steering MCP server) at the new documentation and have it work
through the Upgrade report with you, one line at a time, asking you before each save.

**Your settings come across as far as they can.** The update keeps every zone watering and dosing
exactly as before, and carries your current settings into the new features wherever it can do that
without guessing. Nothing new that waters or doses is switched on for you.

- **Carried across:** every zone keeps watering by steering; each recipe stage you had edited is
  copied as a preset; a "before 3.18 update" preset of your current settings is saved as a rollback
  point; temperatures in °F if Home Assistant uses °F; every notification recipient; your pH up/down
  pumps keep their role; your earlier setting changes, stock moves, calibrations and dosing records
  are imported into History; a room with no feed EC probe keeps the old 3.0 mS/cm assumption so it
  flushes as before.
- **Needs you:** the irrigation supply (each pump's real flow, how many zones it feeds at once, its
  flow meter: nothing is saved until you save it); the 2-point feed pH and EC probe calibration;
  the solution and a pump calibration for each nutrient pump; ppm instead of mS/cm if that is how
  you work; automations that still use a retired entity; grow-plan recipes saved only in your
  browser (export them). Optional: alert rules, quiet hours, camera, CO2 and light panels, new
  dashboards.
- Each room's **Upgrade report** lists exactly what was carried and what needs you: Crop Steering →
  Settings → System status, and a card in Home Assistant's Settings → Repairs.

**What it looks like.** Screenshots of the 3.18 dashboard running on its built-in demo data (sample
rooms, not a real facility); the phone view is in the dark theme.

- **Status: all rooms.** Every room and every zone on one page: phase, moisture and water today.

  ![Status, all rooms](https://raw.githubusercontent.com/JakeTheRabbit/HA-Irrigation-Strategy/v3.18.0/docs/screens/status-all-rooms-desktop-light.png)

- **Zone page.** One zone in full: moisture, EC, what it is waiting for and every shot today.

  ![Zone page](https://raw.githubusercontent.com/JakeTheRabbit/HA-Irrigation-Strategy/v3.18.0/docs/screens/zone-desktop-light.png)

- **Timeline.** The day's phases and shots for a room on one line, so you can see what happened when.

  ![Irrigation timeline](https://raw.githubusercontent.com/JakeTheRabbit/HA-Irrigation-Strategy/v3.18.0/docs/screens/irrigation-timeline-desktop-light.png)

- **Timer programs.** Each zone can water by steering (as before), by timer programs, or be off.

  ![Timer programs](https://raw.githubusercontent.com/JakeTheRabbit/HA-Irrigation-Strategy/v3.18.0/docs/screens/timer-programs-desktop-light.png)

- **Grow plan & presets.** Save a room's or a zone's targets, phase timing and limits, and copy them to other rooms or zones.

  ![Grow plan and presets](https://raw.githubusercontent.com/JakeTheRabbit/HA-Irrigation-Strategy/v3.18.0/docs/screens/grow-plan-presets-desktop-light.png)

- **History: explorer.** Any reading, any room, any period, on one chart.

  ![History explorer](https://raw.githubusercontent.com/JakeTheRabbit/HA-Irrigation-Strategy/v3.18.0/docs/screens/history-explorer-desktop-light.png)

- **History: changes.** Every setting change, who made it and when, including what the upgrade carried across.

  ![History of changes](https://raw.githubusercontent.com/JakeTheRabbit/HA-Irrigation-Strategy/v3.18.0/docs/screens/history-changes-desktop-light.png)

- **Feed & dosing.** Each dosing pump with its solution, its stock tank and its doses.

  ![Feed and dosing](https://raw.githubusercontent.com/JakeTheRabbit/HA-Irrigation-Strategy/v3.18.0/docs/screens/feed-dosing-desktop-light.png)

- **Feed pH/EC calibration.** A guided 2-point calibration at the tank; nothing changes until you commit it.

  ![Feed probe calibration](https://raw.githubusercontent.com/JakeTheRabbit/HA-Irrigation-Strategy/v3.18.0/docs/screens/feed-calibration-desktop-light.png)

- **Setup: pumps & valves.** Your pumps, main line and valves, and the new pump supply: real flow and zones at once.

  ![Setup, pumps and valves](https://raw.githubusercontent.com/JakeTheRabbit/HA-Irrigation-Strategy/v3.18.0/docs/screens/setup-pumps-valves-desktop-light.png)

- **Alert rules.** Your own notifications, with a preview of how often each would have fired.

  ![Alert rules](https://raw.githubusercontent.com/JakeTheRabbit/HA-Irrigation-Strategy/v3.18.0/docs/screens/alert-rules-desktop-light.png)

- **System status.** The health of every part, and each room's Upgrade report.

  ![System status](https://raw.githubusercontent.com/JakeTheRabbit/HA-Irrigation-Strategy/v3.18.0/docs/screens/system-status-desktop-light.png)

- **AI assistant.** The exact instructions it works from, your room notes and what it costs.

  ![AI assistant settings](https://raw.githubusercontent.com/JakeTheRabbit/HA-Irrigation-Strategy/v3.18.0/docs/screens/ai-assistant-desktop-light.png)

- **On your phone.** Every page works on a phone in the grow room.

  ![Phone view](https://raw.githubusercontent.com/JakeTheRabbit/HA-Irrigation-Strategy/v3.18.0/docs/screens/status-all-rooms-phone-dark.png)

**Update the integration BEFORE the add-on.** Update Crop Steering in HACS first and restart Home
Assistant, then update the Crop Steering controller app. The integration runs the upgrade and writes
the Upgrade report; the 3.18 controller reads what it writes.

**Upgrade guide and AI setup.**

- [3.18 upgrade report, line by line](https://github.com/JakeTheRabbit/HA-Irrigation-Strategy/blob/v3.18.0/docs/UPGRADING.md): one section per Upgrade report line, written so an AI can
  follow it step by step.
- [Upgrade to 3.18: the plan](https://github.com/JakeTheRabbit/HA-Irrigation-Strategy/blob/v3.18.0/docs/UPGRADING-TO-PARITY.md): what stays the same, a first-hour
  checklist and how to go back.
- [Set up an install with an AI assistant](https://github.com/JakeTheRabbit/HA-Irrigation-Strategy/blob/v3.18.0/docs/AI-SETUP.md): start read-only and approve each change,
  and [Configure Crop Steering through MCP](https://github.com/JakeTheRabbit/HA-Irrigation-Strategy/blob/v3.18.0/docs/MCP.md): connect an assistant to your Home Assistant.
- [User guide](https://github.com/JakeTheRabbit/HA-Irrigation-Strategy/blob/v3.18.0/docs/USER_GUIDE.md), [AI assistant](https://github.com/JakeTheRabbit/HA-Irrigation-Strategy/blob/v3.18.0/docs/AI_ASSISTANT.md) and the
  [Crop Steering Academy](https://jaketherabbit.github.io/HA-Irrigation-Strategy/learn/).

Pair: **controller 3.18.0**. **C3: the parity release.** The controller, the engine, the integration,
entities, add-on behaviour, persisted state and the dashboard all change. **Approved rehearsal, no
staging soak:** the owner approved releasing and promoting this candidate without the staging soak
on 2026-10-23 (docs/RELEASING.md step 5, `approved-rehearsal`). It passed CI (including the real Home
Assistant tier on the newest and oldest supported versions, the add-on image builds and the controller
container smoke), a 216-visit route sweep of the dashboard and a final code review. **Nothing in this
release has been run on real plumbing**: no staging photoperiod, no catch test and no fault drills.

## In plain English

**New in 3.18 (the parity release)**

- **Timer programs and watering modes.** Each zone waters by steering (as before), by timer
  programs, or is off.
- **Pump sharing and flow checks.** Say how much each pump really delivers and how many zones it can
  feed at once; shots queue instead of starving each other. A flow meter checks each shot's water
  against what was asked for, and the controller looks for leaks.
- **Calibration.** A guided 2-point feed pH and EC probe calibration, and a prime-and-calibrate wizard
  for each dosing pump. Nothing changes until you commit it.
- **Presets and copy.** Save a room's or a zone's targets, phase timing and limits as a preset and
  copy them to other rooms or zones. Grow-plan recipes saved in your browser import as presets in one
  click.
- **History.** An explorer for any reading over any period, a change journal of every setting change
  (who, when, and what the upgrade carried across) with put back and undo, and a compare view.
- **Alerts.** Your own alert rules, tested against yesterday before you save them, an alerts inbox and
  quiet hours per phone.
- **Display and dashboards.** Display units (ppm or mS/cm, °F or °C), and dashboards made from
  templates.
- **System status.** The health of every part and each room's Upgrade report in one place.
- **Feed & dosing.** Every dosing pump with its solution, stock tank and doses; dosing refusals are
  recorded with their reason.
- **The upgrade itself.** Your settings carried across where that was safe, with a report of the rest.

**Fixed**

- A shot that fails after its valve opened now counts the water it delivered.
- The controller reads the pump, the main-line valve and the zone valve back ON at the start of every
  shot. A dead relay or an offline plug now cancels the shot with an alert instead of counting water
  that never flowed, and a zone that keeps failing backs off.
- P0 now waits for the plants to start drinking after lights-on. Only a zone at its rescue floor skips
  the wait (#195). Rooms that skipped P0 every morning now take their first shot later, up to the
  zone's P0 maximum wait.
- A zone with a dead moisture probe gets its minimum daily water again, only with the lights on and
  outside P0. Its fallback timer shot no longer fires at night or outside P1/P2.
- With no feed EC probe and no recipe feed EC, the controller no longer invents a feed EC of 3.0 on a
  new room; such a room gets one card saying EC flushing is off. Rooms that had it before the update
  keep the 3.0 assumption (see the Upgrade report).
- A failed read of the shot-length cap no longer lifts it to 900 s, an unreadable feed EC/pH band
  holds the shots, and a failed Home Assistant read or write is never taken as a real value.
- An error in one room's pass no longer stops the other rooms, and a shot-start error can no longer
  wedge the controller.
- Lights-on and lights-off set to the same hour are not used.
- A setpoint the controller failed to write is no longer credited to it in History.
- The phase sensor never makes up a phase, and the controller says so when it has no next-shot
  estimate.
- One source of truth for the derived watering values (shot length, adjusted re-water point, EC ratio,
  room averages, shots today). Settings that only fed retired sensors are hidden, and Repairs names any
  automation that still uses one.
- The dashboard shows the controller's own dryback, peak and next shot, its own limits, EC band and
  tank marks, reads water volumes in the unit Home Assistant reports, shows every time on Home
  Assistant's clock, and its links land where they say.
- All rooms is a visual page with slabs and tanks, without duplicate pickers.
- The dosing form uses the room's own dose limits.
- `apply_recipe` and `save_recipe` act on one room, and the Recipe stage select shows a stage only once
  it is applied.
- Long-term history reads the sensors from this room's archived runs.
- The MCP server accepts what the integration accepts (pumps, valves, probe units).

**Deprecated.** The named-stage recipe system (the Recipe stage and Irrigation phase selects, and the
`apply_recipe` and `save_recipe` services) is marked as going away in **a future major release**. It
still works; the first use after a restart raises a Repairs notice saying what to use instead.

**Documentation.** A shorter README, a [documentation index](https://github.com/JakeTheRabbit/HA-Irrigation-Strategy/blob/v3.18.0/docs/README.md), one page per new feature
in [docs/features](https://github.com/JakeTheRabbit/HA-Irrigation-Strategy/blob/v3.18.0/docs/README.md#using-it), the system map and ranked system audit, and help text that
follows the 3.18 page names.

## Technical notes

- **Upgrade migration:** `custom_components/crop_steering/migration.py`, a run-once, versioned ledger
  (`crop_steering.migration` store) per room and site. Every seeded value is journaled as
  `config.changed` with actor `migration`; old stores are read only. The report is served by
  `crop_steering.migration_report` and raised as the Repairs issue `upgrade_report_3_18` (CS-616)
  while a room has a "Needs you" line. M15 keeps controller 3.17.0's 3.0 mS/cm feed EC for a room with
  no feed EC probe and no recipe feed EC. Row by row: [docs/UPGRADING.md](https://github.com/JakeTheRabbit/HA-Irrigation-Strategy/blob/v3.18.0/docs/UPGRADING.md).
- **Parity backend (#230):** one ordered GuardChain for every shot check, with dosing refusals through
  it and journalled; pump capacity and an exclusive-valve queue; timer programs and per-zone watering
  modes (an unparseable `timers_config` falls back to the engine under each zone's mode); timed pump
  prime and calibration runs; metered-vs-commanded water reconcile per shot (`flow.py`, baseline from
  the pass's own reading, never a read before the pump opens) and CS-319 leak detection; calibrated
  feed probes for the source-water gate, mix check and pH correct; journal outbox and backfill;
  integration APIs for site, timers, presets and copy, alert rules and inbox, changes, timeline, system
  status, dashboards, probe offsets and calibration. New error codes CS-612, CS-615, CS-616.
- **Parity dashboard (#230):** Feed & dosing, Pumps & valves, Prime & calibrate a pump, Feed
  calibration, Stock, Water & flow, Timer programs, History explorer/changes/compare, Alerts,
  Notifications, System status and AI pages. Bundles rebuilt deterministically (three copies
  byte-identical). Route sweep: every page × desktop/phone × light/dark × 3.18/3.17 demo backends,
  216 of 216 visits clean.
- **Fix pull requests merged through #229:** #196 All rooms visual slabs and tanks; #197 shot error
  after the valve opened counts its water; #198 docs follow 3.17 section names; #199 water volumes in
  Home Assistant's unit; #200 dosing form uses room dose limits; #201 failed shot-cap read no longer
  lifts the cap (CS-203); #202 unreadable feed EC/pH band holds shots; #203 blind fallback shot only
  with lights on, in P1/P2; #204 one room's error no longer stops the others (CS-212); #205
  `apply_recipe`/`save_recipe` scoped to one room; #206 recipe stage select shows a stage once applied;
  #207 `current_phase` never invents a phase; #208 pump, main line and valve read back ON at shot start
  (CS-302/303/304, backoff after 3 cancelled shots); #209 equal lights-on/off hours unused; #210
  shot-start error cannot wedge the controller (CTL-032); #211 controller's own dryback, peak and next
  shot on the dashboard; #212 system map and ranked audit; #213 Academy local URL; #214 MCP accepts
  pumps, valves, probe units; #215 failed Home Assistant read/write never a real value; #216 blind-zone
  minimum daily water and no invented feed EC (CTL-031, CTL-008, CS-907); #217 every dashboard and
  Academy browser check on pull requests; #218 no next-shot estimate said so; #219 dashboard links land
  where they say; #220 `history_long` reads this room's archived runs; #221 recipe system deprecated
  (CS-613), stage applied once, dashboard follows the controller's steering mode; #222 one source of
  truth for derived watering values (`shot_length.py`, CS-614); #223 failed setpoint write takes back
  its claim (CTL-035); #224 actions pinned to commits, honest `run_ci.sh`, faster container smoke;
  #225 dashboard one source for limits, bands, time and readability; #226 README and feature matrix;
  #227 P0 bypass only at the rescue floor (#195); #228 help text catch-up.
- **Deprecation (#221):** new `deprecations.py` (`note_deprecated`): a log warning on every use and
  one Repairs issue (`deprecated_<key>`, CS-613) per Home Assistant run. `apply_recipe` no longer
  calls `select.select_option` (INT-003); `buildRoom` picks the EC target family as the controller's
  `_veg()` does (INT-014).
- **Documentation:** new `docs/README.md`, `docs/UPGRADING-TO-PARITY.md`, `docs/AI-SETUP.md`,
  `docs/features/*.md`; `docs/ENTITIES.md` gains the 3.18 entities. The screenshots in `docs/screens/`
  are captured from the compiled demo with the clock pinned
  (`node frontend/scripts/capture-screens.mjs`, then `python scripts/optimise_screens.py`).
- Rolling back to 3.17.0, and what 3.17.0 does not read after the update, is covered in
  [Upgrading to 3.18](https://github.com/JakeTheRabbit/HA-Irrigation-Strategy/blob/v3.18.0/docs/UPGRADING-TO-PARITY.md).

# 3.17.0

Pair with integration 3.17.0. **C1.** Updated dashboard package only: room and zone tree in the menu, phone bottom section bar, the selected room in the page address, Overview renamed Status and Settings & help renamed Settings, room water totals on All rooms. Controller, engine, state, options and physical safeguards are unchanged; the controller code is byte-identical to 3.16.1.

# 3.16.1

Pair with integration 3.16.1. **C0.** Adds the Crop Steering Academy teaching course and website publication. Controller, engine, state, options and physical safeguards are unchanged; the controller code is byte-identical to 3.16.0.

# 3.16.0

Pair with integration 3.16.0. **C1.** Updated dashboard package: all-room All zones landing, browser starting-page preference, consolidated Irrigation workspace and canonical settings ownership. Controller, engine, state and physical safeguards are unchanged. Published after an owner-requested UI rehearsal; no full photoperiod or physical plumbing soak is claimed. Rebuild/update both halves for matching packaged assets.

# 3.15.0

Pair with integration 3.15.0. **C3.** Restored opt-in phase, safety, sensing, runoff estimate and dosing controls; additive state migration; persisted waste policy fails closed when unreadable; pH dosing faults survive unknown enable readings. Includes revised generated AI instructions, revisioned room context and cache controls, and the answer-choice schema mitigation while set_values stays strict. New features retain neutral defaults. Approved rehearsal release; no plumbing soak claimed.

# 3.14.0

Pair with integration 3.14.0. **C2.** #162: the AI assistant is Claude only and asks every judge by default (ramp included); `ai_judges` replaces `jev_judges` (read as a fallback), `jev_*` tuning options become `ai_*`, the Cloudflare/TypeSafe route is removed with old keys still accepted; package `jev/` is now `brain/`. No state-file change.

# 3.13.0

Pair with integration 3.13.0. **C2.** #158: P1 ends when the ramp stalls under its target (two non-rising shots), with a day-scoped re-water under the stalled peak; state gains `p1_flat`/`p1_stall` (optional keys, an old file loads unchanged). #156: AI assistant powers per room, with the AI setting targets and shot sizes itself when ticked; goal scorecard, rules and controller brief in the cached prompt. Includes 3.12.2.

# 3.12.2

Pair with integration 3.12.2. **C3.** #149: a missing hold entity is named at start and in the block message (CS-210), still fail-closed. #151: the why-evidence names the kill switch and holds. #150: one log line when a copied `jev_judges` leaves out newer judges. No state-file change.

# 3.12.1

Pair with integration 3.12.1. **C3.** #147: optional `anthropic_base_url`, so the Claude brain can call an Anthropic-compatible router (tolerant reply parsing, router-prefixed model ids). Blank keeps the direct Anthropic path. No state-file change.

# 3.12.0

Pair with integration 3.12.0. **C3.** The Jev edition 3.11.1 brought into this repository, plus the controller side of the 13 change groups in #133 to #145: container mode (one image, app or plain Docker), a bounded safe-off on stop, the duplicate-controller hold, safety ports (settings wait, fail-closed holds, max-run latch, settled P1 rise, guarded probe use, test shot, stopped heartbeat, P3 time between shots), engine ports (P0 extra dryback, P2 spacing, P3 hold, EC interval, zone-sized caps), change log and read-back, decaying re-notify, shot-landed check, dosing on the main loop with tank level and reservoir minimum, the optional Claude Haiku brain with its judges and plan adherence (CS-713), and STE text. The state file gains optional keys only; an old file loads unchanged.

# 3.11.1

Pair with integration 3.11.1. **C3.** The ladder fix (#42). The four setpoints that follow the zone's highest readings stay inside each number's own min and max as well as the engine's bounds, are written top-down when field capacity rises and bottom-up when it falls, and a refused write stops the rest, so the ladder never inverts (6 Oct: F2 zone 2's floor of 17.9 was refused under 20 after its threshold had moved). Nothing moves until a lights-on has kept a day before (`peak_prev`): the day in progress is no stand-in. No state-file change.

# 3.11.0

Pair with integration 3.11.0. **C3.** The owner's P1 rules (#40). The P1 target is the zone's highest reading of the grow-day before (zone key `peak_prev`, kept at lights-on), with no 2-points-a-day limit; field capacity is the higher of today's and the day before's highest readings, and the re-water threshold and rescue floor move with it. P1 ends when a shot at the target no longer raises the zone's highest reading by 0.5 (the engine's `p1_extra` shots), or at the maximum shots; pore EC no longer holds P1 open. A zone on the blind path keeps its peak at lights-on too; until the first lights-on after the update, the grow-day in progress stands in for the day before only once its P1 is over. The learner writes neither the P1 target nor field capacity. New zone keys `peak_prev`, `p1_reached`, `p1_peak_before`, `p1_extra`; a 3.10.0 state file loads with them empty, and 3.10.0 ignores them after a rollback.

# 3.10.0

Pair with integration 3.10.0. **C3.** EC flushes (#37): the capped corrections (P0 flush, P1 flush, P2 dilute) need dilutive feed and a table that drains (`ZoneSnapshot.backed_up`, set from the CS-310 hold), not a moisture reading under field capacity - 2; the cap-exempt anti-lockout and P2 rescue keep that test, and a dilutive zone that reads full falls through to the capped rules instead of being blocked from all water. Field capacity follows the sensor (#38): the zone's highest reading 20 minutes or more after a shot, today or yesterday, never under the P1 target + 2, tracked every loop from the probe (learner keys `full_date`, `full_day`, `full_prev`) and written for blind zones too; when the probe moves it by a point or more, the P1 target, P2 re-water threshold and rescue floor move by the same points. A 3.9.0 state file loads with the new keys empty; 3.9.0 ignores them after a rollback.

# 3.9.0

Pair with integration 3.9.0. **C3.** One writer per setpoint under Jev's Setpoints judge (#34): the Auto setpoints learner writes the P1 target, field capacity and rescue floor, the judge the P2 shot size and re-water threshold; a learned P1 target rises at most 2 points a day and only after that day's ramp reached it, and a stale target goes to 2 points over the reading P1 began at, capped at the learned peak plus 1 (learner keys `day_ceiling`, `p1_entry`, `stale_target`). Each zone's plateau and nights are kept in the state file and logged every morning (#31); `decide()` is unchanged. Jev's availability (#32): TypeSafe then Cloudflare with retries, stale questions dropped, second looks, the stricter gate, CS-706 and CS-707; new options `jev_budget_warn_pct`, `jev_retries`, `jev_reask_max`, `jev_unsure_below`, `jev_strict_after` and `jev_strict_prob`, and `jev_daily_calls` defaults to 5000. A 3.8.0 state file loads with the new keys empty; 3.8.0 ignores them after a rollback.

# 3.8.0

Pair with integration 3.8.0. **C3.** Tables backing up (#26): CS-310 (critical) when a zone's moisture rises by 3 points within an hour while its valve (the controller's or a person's) stayed shut for that time and the 45 minutes before; the zone's daily minimum is held until the reading has not risen for an hour. CS-311 (critical) when the sump pump named in the new option `sump_power_sensor` (one sensor or `room=sensor` pairs) shows no run in Home Assistant's history for `sump_silent_hours` (default 3) while the room is on. New options only; no change to the state file.

# 3.7.0

Pair with integration 3.7.0. **C3.** The minimum-daily floor (`input_number.crop_steering_<prefix>zone_N_min_daily_ml_per_plant` x plant count) is paced (#24): never in P0, then due only while the zone is behind a straight line to the whole minimum 3 hours before lights-off, so a zone behind at the end of P0 catches up in P1 and the rest is spaced through P2; past that point it fires until met. It still waters whatever the probe reads (only the drown ceiling and the 10-minute spacing hold it). The snapshot now carries `hours_since_lights_on`. No change to options or the state file.

# 3.6.0

Pair with integration 3.6.0. **C3.** Who gets which phone push (#22): once any phone is set up on Settings & help › Notifications, each alert's push goes through the integration's `crop_steering.notify` to the phones whose row ticks its kind; with none, or when that call fails, it goes to `notify_service` exactly as before, and so does an emergency that reached no phone. Phase changes and Jev's moves are sent after the loop's shots, one push per room, within 10 s; a pump whose turn_on errored (CS-302) and a mix pump that did not start (CS-805) are switched off before their alert. New: pushes for a zone changing phase and for Jev moving a setting (through the routing only), and CS-209 when a room with its lights on has watered nothing for the set hours. No change to options or the state file.

# 3.5.0

Pair with integration 3.5.0. **C3.** Batch-tank dosing: the controller runs single doses and batches requested from the new Equipment › Dosing page, holds watering during a batch, draws each dose from its linked stock tank, and recovers after a restart (#19). New file `/data/dosing_state.json`; new app option `timeout: 30` (Supervisor stop timeout); no change to existing options or the state file. Not run on hardware.

# 3.4.2

Pair with integration 3.4.2. **C3.** A switch that has not reported OFF 6 s after a close is sent OFF again and read back for 10 s more before a hardware hold (#18). No change to add-on options or the state file. Not run on hardware.

# 3.4.1

Pair with integration 3.4.1. **C1.** The app's documentation page describes Jev and its options, and the install guide's buttons add this repository (#16); the dashboard demo shows Jev's re-water range as the controller bands it (#15). No change to the controller, its options or the state file. Not run on hardware.

# 3.4.0

Pair with integration 3.4.0. **C3.** Jev's Pore EC judge is asked only while EC stacking is on; journal outcomes name their decision (`of`) in words; the day's Jev usage survives restarts (`/data/jev_usage.json`); each zone's Jev sensor publishes its `setpoints` range (#12). The dashboard is rebuilt to five pages (#13). No change to add-on options or the state file. Not run on hardware.

# 3.3.0

Pair with integration 3.3.0. **C3.** Jev's doctrine gains Athena's Grow Guide Handbook as a second cited source (24 rules after the owner's, 123 in all; #7). The dashboard's grow day and live Jev log (#10) ship with the integration and this app's page. No change to add-on options or the state file. Not run on hardware.

# 3.2.0

Pair with integration 3.2.0. **C3.** The Setpoints judge: one notch a night on a zone's own P2 shot size or re-water threshold, inside a range around the operator's value, while the room's Auto setpoints switch is on; a rescue shot after a change puts it back and pauses the zone 48 h; the base Auto Setpoints learner never writes while it runs (#6). New file `/data/jev_setpoints.json`; no change to add-on options or the state file. Not run on hardware.

# 3.1.0

Pair with integration 3.1.0. **C3.** Jev's decisions are journalled (`/data/jev_journal.jsonl`) and published as `sensor.crop_steering_<prefix>jev_log` for the dashboard's live log; the room's Jev sensor gains `stage` (#5). No change to add-on options or the state file. Not run on hardware.

# 3.0.1

Pair with integration 3.0.1. **C3.** Jev's zones judge compares each zone's water per plant with the room's median zone, itself included, instead of its thirstiest sibling, so only the odd zone out gets the CS-702 alert (#3). Advice only: no water decision changes. No change to add-on options or the state file. Not run on hardware.

# 3.0.0

The Jev edition. Pair with integration 3.0.0. **C3.** Jev judges the engine's decisions inside a code envelope (docs/JEV.md); with no Jev key it runs exactly as 2.25.1. New options: `typesafe_api_key`, `jev_enabled`, `jev_judges`, `jev_daily_calls`, `jev_flower_start`, `jev_flower_days`. No state-file change. Not run on hardware.

# 2.25.1

Pair with integration 2.25.1. **No controller change:** the version moves with the pair (the integration's zone sensors now combine a zone's probes, #130). No change to add-on options or the state file.

# 2.25.0

Pair with integration 2.25.0. **C3.** Like 2.24.0, a bundled release of several changes, for the owner to approve; not run on hardware before release. No change to add-on options or the state file.

- **Retired switches.** `_carry_retired_switches` switches the room's engine switch off while System Enabled or Auto Irrigation Enabled reads off (CS-208), and `_blocked` no longer gates on them; a missing or unreadable one changes nothing. While an interrupted shot is still being settled it leaves the engine switch alone, so the cleanup that closes that shot's valve is not taken for a person taking over.
- **A zone switched off stops its running shot.** `_wait_shot` reads the zone's `switch.crop_steering_<prefix>zone_N_enabled` every round with the engine switch, Room Active and manual override; CS-305 names the switch that stopped the shot.
- **An unreadable zone switch holds the zone.** `_blocked` returns `<entity> unreadable (reads neither on nor off)` when `switch.crop_steering_<prefix>zone_N_enabled` is missing, `unknown` or `unavailable`, so a room whose integration is not running is not watered on the backup timer. A running shot still ends only on a definite OFF.
- **Publishes what each zone waits for.** `sensor.crop_steering_<prefix>zone_N_waiting_for_app` every pass, from the engine's `waiting_for`: for the phase the zone is in after this pass, and an empty list for a zone with no usable probe or a room that is off.
- **The vitals follow the room.** A room with no feed EC probe leaves feed EC out of its line, and one whose probe reads nothing usable says "unreadable". When the room's `select.crop_steering_<prefix>water_today_view` says `PER_PLANT`, each zone's water today is divided by its plant count: "344 mL/plant day".
- **The dashboard the app serves** is the 2.25.0 build: each zone's "Next:", the switch over every zone, Water today per plant and What's new.

# 2.24.0

Pair with integration 2.24.0. **C3.** Owner-approved rehearsal release without a staging soak (26 Sep 2026); not run on hardware before release. No change to add-on options. One new key in the state file, `_room_off_since` in a room's block, which an old state file does not have and does not need.

- **No shot while a switch is offline.** `_blocked` returns `<switches> offline (reads neither on nor off)` when the zone's pump, main line or valve reads anything but `on`/`off`, checked last so every other reason keeps priority. Nothing is opened and no hardware hold latches; the zone waters once the switch reads again. A switch that goes offline during a shot still latches CS-301.
- **A dead probe waits 15 minutes.** `BLIND_GRACE_MIN` = 15: a zone whose probe has been unreadable for less than that in this run gets no timer shot, sibling copy or CS-102 alert (`blind_wait`); the time rules still apply.
- **A room switched back on within a day carries on.** The switch-off time is saved as `_room_off_since`; switched on less than `ROOM_RESUME_H` = 24 h later, the room keeps its phases, today's counters and learned state. Longer, or unknown, starts the fresh run as before.
- **A zone can be moved to a phase by hand** with the integration's new `select.crop_steering_zone_N_set_phase`. `_apply_phase_request` resets the select to Keep and only then moves the zone, once; it actuates nothing and does not need the kill switch.
- **Keeps reporting during a shot.** `_wait_shot` repeats the room's heartbeat and zone labels once they are a minute old (at most two short writes per round, so the kill switch is still read about every 2 s), and a room is reported before its first shot after a restart or a switch-on.
- **The dashboard the app serves** is the 2.24.0 build: the setting names and explainers, the Watering switch in the status line and Settings, and the zone's Phase section.
# 2.23.0

Pair with integration 2.23.0. **C1** for the controller app: no behaviour change; its code changes in comments only (the syntax tree is unchanged). Owner-approved rehearsal release without a staging soak (25 Sep 2026). No change to add-on options, the state file or irrigation.

- **The dashboard the app serves** is the 2.23.0 build: each zone's lane on the Overview's grow-day chart shows its target, yesterday and the projected rest of the day.
- **Configuration tab:** `instance_name`, `hold_entities` and `rediscover_seconds` now have a name and a description, and the `notify_service` example is neutral.

# 2.22.0

Pair with integration 2.22.0. **C1** for the controller app: no controller code change. Owner-approved rehearsal release without a staging soak (25 Sep 2026). No change to add-on options, the state file or irrigation.

- **The dashboard the app serves** (`www/public/dashboard.html`) is the 2.22.0 build: the Stock tanks page, mini visuals on every page, water use per zone, typing the balance into the whole-grow table, the tank's EC and pH history, and "Watering" instead of "Controller not running" while a shot holds the controller.

# 2.21.0

Pair with integration 2.21.0, one number for both halves from this release on. **C3.** Owner-approved rehearsal release without a staging soak (25 Sep 2026); not run on hardware before release. No change to add-on options or the state file.

- **C3. A shot interrupted by a Home Assistant restart is closed, not left running.** After a restart (or a switch reconnecting) Home Assistant reports every switch as changed at that moment, so `_inflight_plan` took the interrupted shot's own open valve for a person's and left it on without an alert. When `last_changed` falls outside `INFLIGHT_OPEN_WINDOW_S`, the new `ha_history()` + `_on_since_shot()` read the recorder: ON since the shot opened it, with only `unavailable`/`unknown` between, is the shot's and is closed; an OFF since, or ON before the shot, is a person's; no history is `unsure` (CS-309, retried every loop). Not run on hardware. No change to options or the state file.
- **C1, dashboard only.** The dashboard the app serves (`www/public/dashboard.html`) is rebuilt with the Overview's grow-day timeline and the dashboard changes in the integration's changelog (the Overview's layout and a calmer look on every page). No change to options, the state file or irrigation.
- **C3. A shot that something else cuts short ends there, and only its water is counted.** 23 Sep, 11:25: the batch tank ran empty 4 s into a 170 s shot, the dosing hold came on and a guard closed the feed path, and the controller waited out and counted all 170 s. `_wait_shot` now also ends a shot when a `hold_entities` entity reads ON or the shot's own valve reads OFF after being seen ON, with the same bounded reads and ≤2 s cadence; the kill switch, room switch and override are read first and still win. `_close_cut_short` switches off the shot's valve and main line unless they read OFF, and its pump unless it reads OFF or a hold is ON. It reads back only what it switched off, clears `shot_inflight` as a normal close does, and never latches a hardware hold for a feed path somebody else closed. Counted time: the valve's `last_changed` when it falls inside the shot, else when the interruption was seen; the shot counts as a kill-switch abort does. One debounced alert names the entity and the seconds delivered against planned. Not run on hardware. No change to options or the state file.

# 0.16.5

Pair with integration 2.19.5. **C3.** Owner-approved rehearsal release without a staging soak (23 Sep 2026); not run on hardware before release. No change to add-on options or the state file.

- **A held grow plan never stops an emergency, watchdog or minimum-daily shot.** Each zone the plan holds is decided with the engine's new `ZoneSnapshot.steering_held`, so `decide()` returns the rescue behind a routine shot; `_blocked` and the shot preflight let `PLAN_HOLD_EXEMPT` kinds (`p3_emergency`, `watchdog`, `min_daily`, and for a blind zone `blind_fallback` and `blind_copy_rescue`) through the plan hold, and every other gate still applies. A held zone that is not firing shows the hold as its block. No change to options or the state file. Pairs with the integration's plan fixes in the same release (a plan no longer holds a room all day over a missed lights-on).
- **Zone status has one writer.** The controller publishes each zone's label, with its reason, on `sensor.crop_steering_<prefix>zone_N_status_app` (`Room off` included) and no longer writes `zone_N_status`, which the integration now mirrors from it. With an older integration, `zone_N_status` shows that integration's fixed-threshold label until it is updated. No change to options, the state file or irrigation.

# 0.16.4

Pair with integration 2.19.4. **C1.** No controller code change: the dashboard served by the app is the 2.19.4 build (controller-health status line, live updates instead of polling). No change to options, the state file or irrigation.

# 0.16.3

Pair with integration 2.19.3. **C3.** Owner-approved rehearsal release without a staging soak (23 Sep 2026); not run on hardware before release. No change to add-on options.

- **A room deleted and set up again is adopted afresh** (#50): the descriptor's `entry_id` changing re-opens adoption through the usual gate (kill switch and hardware OFF); first sight changes nothing, so a running room resumes without a disarm cycle.
- Installed only from `JakeTheRabbit/HA-Irrigation-Strategy`; the `f2-control` mirror is retired. `url` in `config.yaml` now points here. No change to options, the state file or irrigation.

- **The daily limit is a budget with typed exemptions.** The watchdog, P3 emergency and high-EC flushes (anti-lockout, P2 rescue) pass it, and so does the P1 ramp, which always runs in full. Top-ups, P1/P2/P0 EC-correction shots and the min-daily floor stop at it. A shot that would cross it is cut to what is left (under 5 s: held, `BLOCK daily-cap (x L left)`). The "flush" in a reason's text no longer makes a shot exempt.
- **A zone over budget and starving gets the watchdog shot** instead of nothing (22 Sep: Z1 dry 14:06-22:00). No watchdog in P0: the night no longer counts as "no water" at lights-on.
- **P1 at its ceiling, held open only by pore EC, completes once the budget is spent.**
- **Pore EC is settled EC.** Every EC rule uses the last reading taken 45 minutes after a shot, held in between; EC corrections wait for the next settled reading. Only settled readings feed the EC offset step / PID. Published as `ec_settled` on each zone's safety status.
- **A new grow-day resets a zone found in P1/P2** (the controller was not running across lights-off), and yesterday's EC offset is cleared before the first tick of the day.
- **Interrupted shots.** Each shot writes down what it will open before opening it; the next loop closes exactly that, only while the room's kill switch is ON and only switches ON continuously since the shot opened them. Anything a person has switched since (hand-watering, tank circulation), everything upstream of it, the main line and pump while another valve on the line is open, and the pump while a hold is on, are left alone. Nothing is switched off on a timer.
- **Stopping the app closes only what is in flight.** SIGTERM (stop, update, restart) used to switch off every mapped pump and valve; it now closes only the shot running, by the same rules, and counts its water. With no shot running it switches nothing off, so tank circulation and hand-watering carry on through an update. The error-cleanup read-back is as patient as the normal one (no false hold from a late Zigbee OFF report); alerts are only silenced once Home Assistant has them, and a hardware hold latched while it was unreachable is announced once it is back.
- State file: additive `_shot_inflight` (room block), `ec_settled` / `ec_settled_at` (zone). An old file loads; the 0.16.2 controller loads the new one.

# 0.16.2

Pair with integration 2.19.2. **C3.** Found on the first real install (a one-zone tent); the fixes themselves were not run on hardware before release.

- **Zones are never invented.** Started before the integration was set up, the controller fell back to the shipped `num_zones: 3` and reported zones 2 and 3 of a one-zone tent as "no hardware mapped". It now has no zones until a room exists, checks every loop, and picks the room up by itself: no restart needed. The log says so: *"the Crop Steering integration has not published a room yet..."*. `num_zones` is still the fallback when Home Assistant cannot be reached at start, and a hand-mapped `hardware` option still keeps its zone count. A state file that already holds the phantom zones loads as before.
- **Switch-on is no longer an irrigation event.** New switch-on timestamps are explicitly marked by `last_shot_is_anchor` and published as `unknown` until an irrigation is recorded, also for a room that is off. An old file without the flag keeps its timestamp: zero daily counters or missing history cannot establish whether an old timestamp was switch-on or irrigation. Electrical operation alone does not prove water delivery.
- Final review fixes keep the descriptor's complete zone list when HA sensors appear gradually, preserve old irrigation timestamps after daily rollover, and keep legacy numeric-string/malformed excluded-volume state loadable. Regression tests cover each case.
- The dashboard served by the app is the 2.19.2 build (the side menu scrolls on small screens).
- No change to add-on options. No change to what a working install waters, or when.

# 0.16.1

Pair with integration 2.19.1. Not run on hardware before release.

- The controller reports its own version: `controller_version` in every room's `ai_heartbeat`, and in the first log line (`f2-control 0.16.x starting | rooms ...`). The dashboard's sidebar shows it next to the integration's. It is read from the `config.yaml` the image was built from (copied in as `/app/addon.yaml`), so there is no second number to keep in step.
- No change to irrigation behaviour, options or the state file.

# 0.16.0

Pair with integration 2.19.0. **C3.** Released without a staging soak by decision of its two operators; not run on hardware before release.

- A room can DECLARE its plumbing (`plumbing` in the engine descriptor, set in the integration's setup). Declared: the mapped pump and main-line have to match it, or the room is held with a reason, nothing opens and nothing is counted. This closes the 2.18.0 case where a pumped room with no pump mapped was watered with the valve open and no pump, and the shot counted as delivered.
- **Never declared (every existing install): no change**, and no disarm cycle after the update. The layout joins the saved setup fingerprint only when it is present, so the fingerprint 0.15.x saved still matches.
- A layout this controller does not know (a newer integration) is held, not guessed.
- No change to add-on options or to the state file.

# 0.15.2

Pair with integration 2.18.1. No change to irrigation behaviour, options or saved state.

- Test seam: the state file location can be overridden with the `F2_STATE_PATH` environment variable. **Unset, as on every install, it is `/data/state.json` exactly as before.** The constructor reads that file, and on adopting a setup writes it, before a test can redirect it; GitHub runners have no `/data`, so CI never noticed, but on any machine where `/data` exists and is writable (a devcontainer, this add-on's own container) the test suite wrote a real file there and leaked it into the next test.
- Bundles nothing new; the dashboard is the 2.18.0 build.

# 0.15.1

- A room switched off stays off while Home Assistant restarts. The room's on/off switch reads unavailable for a moment during a core restart, and unavailable used to mean on: an empty room began a fresh run and raised its probe alerts again. The controller now keeps the last value it read (also across its own restart) and only treats a switch it has never seen as on, which is what keeps integrations older than the switch watering.

# 0.15.0

Pair with integration 2.18.0. Existing options, engine flags, room IDs, counters and learned state are kept.
Updating from 0.14.0 resumes by itself; no kill-switch cycle is needed.

- A zone needs only its valve. Pump and main-line valve are optional, so a room with one smart plug or solenoid per zone irrigates. Lead times are skipped with the hardware they belong to; the close read-back and the hardware-fault latch cover whatever the room has. Three-switch rooms run exactly as before.
- The source-water EC probe may report µS/cm; it is converted to mS/cm before the sanity range and the gate. Previously such a probe read as out of range and the gate blocked every shot without saying why.
- The Cloudflare judge manages P2. With Auto Setpoints on and `cf_account_id` + `cf_api_token` set, `typesafe/jev` is asked once per clock hour during P2 (lights on, no dated plan). It may move the zone's `p2_shot_size` within 1-4 % and hold the working peak within 2 points of the learned one: one bounded step per lever per grow-day. A tripped guard, a low-confidence answer, or no answer in 5 s changes nothing; irrigation never waits on it. Status attributes `jev_last`, `jev_changed_today`, `working_peak_adjust`.
- Bundles the 2.18.0 dashboard (setup helpers in Rooms & setup).

# 0.14.0

Pair with integration 2.17.0. Existing options, engine flags, room IDs, counters and learned state are kept.
**After this update, turn the engine kill switch off and on once**: the previous build saved no record of the
setup it had accepted, so this first start has nothing to resume from. Later restarts and reboots carry on by themselves.

- Room on/off: `switch.crop_steering_<prefix>room_active` off means no irrigation of any kind and no alerts for that room.
- P1 no longer ends on a clock. It runs until the target is recovered after `p1_minimum_shots`, or `p1_maximum_shots` is reached.
- Auto Setpoints (off by default): learns each zone's ceiling, gain and dry-down; on a P1 plateau hands over to P2 and carries the achieved peak forward. Optional Cloudflare `typesafe/jev` check via the new `cf_*` options.
- The accepted setup revision is saved with a fingerprint, so an unchanged setup resumes after a restart with the kill switch left on (hardware must read off). A pending setup raises a notification naming what must read off.
- Switch read-back after a shot re-reads for up to 6 s instead of once at 1 s: a late Zigbee report no longer latches a false hardware hold.
- Bundles the 2.17.0 dashboard (recorded sensor data and the projected P0-P3 day on the Today graph).

# 0.13.3

- Combine daily targets and dated plans under Irrigation plan, with Today and Schedule views.
- Join schematic VWC and EC references through the night and into the next day.
- Show effective scheduled targets instead of disabled manual fallback fields when a schedule owns the room.
- Dashboard-only correction; controller decisions and stored settings are unchanged.

# 0.13.2

- Bundle graphical tank/pump telemetry and current zone state with last irrigation timestamps.
- Publish irrigation event timestamps with an explicit timezone offset.
- Include synthetic demo recipes/runs and the Home Assistant sidebar recovery button.

# Changelog — Crop Steering add-on

The full project changelog (integration + add-on) lives at
<https://github.com/JakeTheRabbit/HA-Irrigation-Strategy/blob/main/CHANGELOG.md>.

## 0.13.1

- Read the same-room legacy maximum-shot-duration entity when the canonical entity is absent, matching the dashboard calculator and reviewed edits. Reject an invalid existing duration cap before actuation.
- Bundle the user-authored recipe library and pair with integration 2.15.0. Existing room identities, options and persistent controller data remain compatible.

## 0.13.0

- Pair with integration 2.14.0 for reactive manual setpoint previews, run comparisons and clear zone/per-plant water calculations.
- Calculate new delivery counters from configured zone flow and elapsed valve runtime, including capped/truncated/minimum shots and partial aborts. Snapshot sizing before each shot so a mid-shot configuration edit cannot rewrite its volume.
- Keep existing options, engine flags, room IDs, learned state and old daily/weekly totals. Delivery remains a flow-based estimate, not a meter reading.

## 0.12.1

- Correct room names in the bundled workspace when HA descriptor sensors share a generic friendly name.
- Pair with integration 2.13.2. Irrigation decisions, options and persistent state format are unchanged from 0.12.0.

## 0.12.0

Update the Crop Steering integration to 2.13.0 before updating this controller. Existing options, enable flags, room IDs and persistent runtime data are retained.

- Serve the native dashboard with per-zone day/week grow plans and a combined VWC/EC planning graph.
- Read versioned setup and strategy snapshots, with explicit configuration acknowledgement and safe holds for invalid required plans.
- Correct low-flow sizing, elapsed duration accounting, volume caps, stale sequential decisions and shared-hardware recovery.
- Remove historical package examples from the installation bundle; sensor and equipment mapping belongs to the integration.

- Missing pore EC keeps base VWC shot sizing and pauses EC offset/PID adaptation, with a visible degraded status.
- Feed EC/pH and pore readings require finite values and valid, fresh, timezone-aware timestamps (60 seconds future-skew tolerance).
- Weekly delivery estimates persist seven grow-day buckets, include interrupted delivery and expose incomplete legacy history.

## 0.11.0

> **⚠️ Update the Crop Steering integration BEFORE rebuilding this add-on.** The engine now reads
> the default room's pump/mainline/valves from the integration's `sensor.crop_steering_engine_config`.
> On an old integration that doesn't publish it, the default room **holds safe (no watering)** until
> the integration is updated (the engine re-checks every 5 minutes and resumes on its own).

- **Portability:** default-room hardware comes from the integration's engine_config descriptor —
  the hardcoded F2 pump/valve fallback is gone. An unmapped room holds safe with a clear
  "no hardware mapped" reason instead of actuating another install's entities.
- **Kill switch works mid-shot:** shots are delivered in ≤2 s slices that re-check the kill switch
  and the zone's manual override; an abort closes the valve immediately and counts only the water
  actually delivered.
- **`notify_service` default is now empty** — unset means persistent notifications only (no more
  default pointing at the developer's phone). If you had it set explicitly, nothing changes.
- **Dosing/fill/flush holds are now the `hold_entities` option (empty default).** The previously
  hardcoded F2 hold entities (`input_boolean.nutrient_dosing_active`, `input_boolean.f2_fill_mode`,
  `input_boolean.f2_flush_mode`, `switch.tank_filling`) are no longer checked automatically —
  add yours to `hold_entities` in the Configuration tab or that gate stays off.
- **Live room discovery:** rooms added in the integration UI join within `rediscover_seconds`
  (default 300 s) without an add-on restart, fail-safe OFF.
- **Missing-setpoint alerts:** if a `number.crop_steering_*` setpoint entity disappears (per-zone
  AND global) for 3+ loops, you get one rate-limited alert + a vitals line instead of the engine
  silently running built-in defaults.
- **Timezone hardening:** tzdata baked into the image; startup logs the effective local time and
  alerts if the container clock disagrees with Home Assistant's configured zone.
- Heartbeat sensors publish the room's `enable_flag` (used by the integration's Repairs health
  checks); vitals title uses the new `instance_name` option.

## 0.10.5
- **Fix: zones could freeze in P2 if the fused-sensor entity_id didn't match.** The engine read
  each zone's probe at `sensor.crop_steering_<room>vwc_zone_N` / `ec_zone_N`, but on a box first set
  up under an older integration the HA registry keeps the legacy id `..._zone_N_vwc` / `_zone_N_ec`
  forever. The mismatch made every zone read as "blind" → `decide()` was skipped → the P0-P3 phase
  machine stopped (it never even forced P3 at lights-off), and the zones sat on a blind timer. The
  engine now resolves each fused sensor under **both** naming conventions (and `_detect_zones` counts
  either), so it finds the probe regardless of which id the registry assigned.
- **Hardening — a dead probe can no longer strand the daily cycle.** A blind zone still honours the
  time-based phase forces (lights-off → P3, P3 → P0 at the new photoperiod) even while VWC-driven
  steering is paused, so it can't freeze overnight. The "probe dead" alert now **repeats** (every
  ~30 min while blind) with the exact entity_id the engine is looking for, instead of firing once and
  going silent.

## 0.10.4
- **Engine Log panel now works.** It used to tail `/local/f2_engine.log`, which the add-on can't write
  (no `/config` map) — so it was always empty. It now reads the engine's published decision feed
  (`sensor.crop_steering_activity_log`), room-scoped, and only re-renders when the feed changes (also
  removes the 4s render churn).
- **"Next" on the irrigation-frequency card.** The engine now publishes a per-zone next-shot estimate
  `sensor.crop_steering_<room>_prediction_zone_N_next_irrigation_hours` (P2: time for VWC to dry to the
  re-water threshold at the current dryback rate; "—" when not computable).
- **Safety (HA-down observability):** the shot CLOSE sequence now checks every `turn_off` and reads the
  valve back HA-aware — a failed/unconfirmed close (e.g. HA unreachable mid-shot) raises a CRITICAL
  alert instead of silently reading as "closed". The shot is still counted (water was delivered) so the
  daily cap stays honest. NOTE: software cannot close a valve when HA is down — the hardware fail-safe
  (NC valves, pump-relay default-off, an independent watchdog) is the real guarantee.

## 0.10.3
- **Diagnostic:** f2.html logs one `[f2-perf]` console line per 30s tick (JS heap, DOM-node count +
  delta, Chart-instance count) to pinpoint the dashboard lag. Open the console, filter `[f2-perf]`,
  leave it until it lags, and watch which number climbs. Harmless; removed once the leak is found.

## 0.10.2
- **Fix: per-zone "Volume fed vs daily cap" + "Irrigation frequency" tiles were blank (—).** The engine
  now publishes `sensor.crop_steering_<room>_zone_N_daily_water_app` (litres fed today) and
  `..._irrigation_count_app` (shots today) — the data was already tracked in zone state, just not
  republished. Resets at the lights-on (P3→P0) rollover like the other daily counters. (Per room.)

## 0.10.1
- **Per-room dashboards (`?room=<slug>`).** The operator console (`f2.html`) and the mobile one-pager
  (`overview.html`) now scope to an additional room with `?room=f1` etc. — every `crop_steering_*`
  read/write is routed to that room's entities (two chokepoints, no per-id edits), the kill-switch
  button controls the **room's** kill switch, and a badge shows which room you're viewing. No `?room=`
  (default room) is unchanged.

## 0.10.0
- **Multi-room engine.** One add-on now drives **every** configured room, not just the first.
  Refactored around a `Room` abstraction; each room is a fully self-contained control loop with its
  own pump/mainline/valves, reservoir pH/EC feed gate, photoperiod, kill switch and durable state,
  namespaced `crop_steering_<slug>_*`. Additional rooms are discovered from the integration's published
  `sensor.crop_steering_<prefix>engine_config` descriptors and come up **fail-safe OFF**
  (`switch.crop_steering_<slug>_engine_enabled`, default off). The default room is byte-identical to
  before. `/data/state.json` is nested by room; an old flat single-room file still loads transparently.

## 0.9.1
- New logo (cannabis leaf + green growth chart + rising arrow, with the Home Assistant and Python
  marks). Updated the add-on icon and logo.

## 0.9.0
- **Vmax advisory.** The engine now watches each zone's morning P1 wet-up and publishes the detected
  field-capacity ceiling as `sensor.crop_steering_zone_N_vmax_detected` (with a confidence attribute).
  Advisory only — it does **not** change any irrigation decision. Pairs with the integration's
  named-stage recipes (2.10.0).
- Re-synced the vendored `crop_steering_engine` with the canonical source.

## 0.8.3
- Use the original Open Crop Steering logo artwork (leaf + water-drop in a green ring) for the
  add-on icon and logo, instead of the redrawn version.

## 0.8.2
- New logo (cannabis leaf + growth chart), matching the project mark.

## 0.8.1
- Fix: the dripper flow rate + drippers/plant now drive shot length even if a per-zone plant
  count is unset (it used to fall back to a generic flow value). Plant count cancels out of the
  duration maths, so it no longer gates the dripper settings.

## 0.8.0
- Generic out of the box: the source-water pH/EC feed gate is now **optional**. Set
  `feed_ec_sensor` / `feed_ph_sensor` to your reservoir probes to enable it; leave them blank to
  disable it (dosing / tank-fill holds still apply). Removed the hardcoded F2 probe defaults; the
  substrate/flow fallbacks are neutral placeholders.

## 0.7.0
- Renamed **F2 Control → Crop Steering** with a new logo. Proper description + feature list
  (Documentation tab) and this changelog. The dashboards are served as a sidebar panel
  (toggle **Show in sidebar** on the Info tab).

## 0.6.0
- **Configure once**: lights hours and zone count are now read from the integration, so the
  add-on options for them are just fallbacks. Ends the "lights out of sync" class of bug.

## 0.5.0
- The engine reads each zone's **fused** sensor (`sensor.crop_steering_vwc_zone_N` /
  `ec_zone_N`), so you can add **any number of probes per zone** in the integration UI and the
  engine uses all of them (averaged, outliers rejected). Removed the hardcoded zone sensors.

## 0.4.0
- Bundled the operator **dashboards into the add-on**, served over Home Assistant **ingress**
  (sidebar panel) with a Live/Demo chooser — no more copying `f2.html` to `/config/www`.

## 0.3.0
- Friendlier title + **custom icon**; help **tooltips** on every Configuration option.

## 0.2.0
- First standalone add-on release: pure crop-steering engine + REST IO + 30-min vitals,
  gated by the kill switch. Replaces the retired legacy engine.
