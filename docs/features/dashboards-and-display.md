# Dashboards and display

The dashboard organises every workspace into eight single-click sidebar sections: four primary daily workspaces (**Overview**, **Watering**, **Dosing & Tank** and **AI Assistant**) and four management workspaces under **Manage** (**Hardware**, **History**, **Alerts** and **System**). Each workspace shows its pages as horizontal tabs at the top, and a compact room switcher sits at the top of the sidebar. Two focused views (**Zone** and **Dryback drivers**) open directly from zone cards or links. This page goes through every workspace on a desktop and on a phone, then covers the per-room display units and clock, and the wall, tablet and dosing-station dashboards that Crop Steering can write into Home Assistant for you.

Nothing on this page waters, opens a valve or changes a setpoint. Units, clock, theme, landing page and extra panels change only what the screen shows. A wall dashboard holds built-in Home Assistant cards and switches nothing when it is created.

## Getting around

### Desktop (wider than 720 px)

- **Left sidebar.** Starts with the **Room switcher** popover at the top (`All rooms` plus every configured room with its status dot and alert badge), followed by the four primary workspaces (**Overview**, **Watering**, **Dosing & Tank**, **AI Assistant**) and, under **Manage**, the four setup and reference workspaces (**Hardware**, **History**, **Alerts**, **System**). Switching rooms keeps you in the current workspace, or jumps to **All rooms**.
- **Workspace tabs.** Inside every workspace with more than one page, horizontal tabs sit above the content so you can switch pages in one click without expanding nested sidebar menus.
- **Top bar.**
  - A Home Assistant menu button, shown when the dashboard runs inside Home Assistant.
  - A **Demo data** pill in the demo.
  - The age of the selected room's latest controller report, or **Offline**, **Connecting…** or **No controller data**.
  - **Jump to…** (`Ctrl+K`) command palette to jump straight to any room, zone, page or alert code.
  - The selected room's **Watering** kill switch and **Stop `<room>`** safety control.
- **Safety scope.** The watering and stop controls in the top bar apply **only to the selected room**. The stop button names that room so you can always see which room it acts on.
- **Chart legends.** Dense multi-series chart legends sit inside a compact **Legend** popover button above each chart so the data stays front and centre.
- **Banners.**
  - A full-width band appears while the selected room's controller is not reporting. The numbers you see are then its last report, and the band links to **Hardware › Probes & offsets**.
  - A connection banner appears when Home Assistant is offline or needs attention, with a button to the connection settings.

### Phone (720 px and narrower)

![Overview › All rooms on a 390 px phone in the dark theme, with the bottom navigation bar](../screens/status-all-rooms-phone-dark.png)

- The desktop sidebar is hidden. A compact **Room switcher** button at the top left opens a bottom sheet with **All rooms** and every room and zone; the top right holds the room's safety status and quick switch.
- A **bottom bar** holds the primary daily views within thumb reach: **Home** (Room view), **Watering** (Timeline), **Targets**, **Tank** (Dosing & Tank) and **More**. **More** opens a drawer with all eight workspaces (**Overview**, **Watering**, **Dosing & Tank**, **AI Assistant**, **Hardware**, **History**, **Alerts** and **System**). A badge on **Targets** counts unsaved target drafts.
- **Floating zone cards & Quick Edit.** On **Room view**, each zone sits on a floating card showing VWC, Pore EC and Dryback with status tags, shot count and water per plant. Tap a card to open the zone's full day chart, or tap its quick-edit button to adjust common targets in a bottom sheet without leaving the room view.
- **Workspace tabs.** Horizontal tabs above the page switch between pages inside the active workspace.
- When a page asks you to choose rooms or zones (for example **Copy to room…**), a picker opens as a bottom sheet with checkboxes and **Done**/**Cancel**. On a desktop the same picker opens in the sidebar.

### Old links still work

Bookmarks and notification links from earlier releases open the page that now holds their content. For example, `#/sensors` opens `#/equipment/probes`, `#/history/timeline` opens **History › Explorer**, and the old `?view=` links of the single-page dashboards open their current pages. The full table is in `frontend/src/lib/routes.ts` (`LEGACY_PAGES`, `LEGACY_VIEWS`).

### Inside Home Assistant

When opened inside a compatible Home Assistant shell, Crop Steering temporarily collapses the HA sidebar. Use **Home Assistant** at the bottom of Crop Steering's navigation, or the house button in its top bar, to open the HA menu over the workspace. The top-bar button stays available on mobile.

Leaving Crop Steering restores the prior kiosk state. This does not change Home Assistant's saved sidebar preference. Standalone demos and unsupported or cross-origin embeddings retain their normal navigation.

#### Verified native panel behavior

Opening the native panel hides the Home Assistant sidebar, and the **Home Assistant** button brings it back. This was checked on a real installation; companion apps and third-party kiosk extensions may behave differently.

The workspace combines the former Manual setpoints and Grow plan entries into **Watering › Targets** and **Watering › Grow plan**. Those are Crop Steering's own navigation views; they do not replace the Home Assistant menu button. Existing `#/strategy` and `#/grow-plan` bookmarks remain valid. Every page and its address is listed in [Dashboards and display](#the-pages).

Crop Steering can also write wall, tablet and dosing-station dashboards into Home Assistant's own **Settings › Dashboards**, built from Home Assistant's built-in cards only. They are separate from this sidebar panel; see [Wall, tablet and dosing-station dashboards](#wall-tablet-and-dosing-station-dashboards). Shell behavior was verified in the native HA panel on 2.16.1; current navigation is covered by the compiled-demo browser checks.

#### Implementation references

The connector independently uses Home Assistant's temporary kiosk/menu interface, the mechanism used by Music Assistant. It does not copy the Music Assistant application or change HA's parent styles.

- [Music Assistant's HA messaging integration](https://github.com/music-assistant/frontend/blob/362b321da460f8d234c1abbfd007eb19e26d7859/src/plugins/homeassistant.ts): ingress subscription with `kioskMode` and `home-assistant/toggle-menu`.
- [Home Assistant ingress handler](https://github.com/home-assistant/frontend/blob/c3cc2217bfd3b2ac576da2a147a4679a3af6b1a8/src/panels/app/ha-panel-app.ts): subscription cleanup restores temporary kiosk mode.
- [Home Assistant sidebar state](https://github.com/home-assistant/frontend/blob/c3cc2217bfd3b2ac576da2a147a4679a3af6b1a8/src/state/sidebar-mixin.ts): temporary `hass-kiosk-mode` is separate from persisted sidebar docking.

Ingress uses the host messaging interface. The standard same-origin iframe panel uses HA's kiosk and menu events directly, because that panel does not implement ingress messages. It checks host capabilities before hiding anything. No cross-origin parent access is attempted beyond guarded capability discovery.

`frontend/scripts/verify-ha-shell.mjs` checks desktop/mobile menu recovery, restoring prior state when leaving, preserving preexisting kiosk mode, and standalone behavior against an isolated host fixture. Compatibility with every HA companion app and third-party kiosk extension is not implied.

## The pages

Each page's address is shown after its name. `?zone=N` keeps a zone in focus on **Targets**, **Grow plan** and **Explorer**.

### Overview

![Overview › All rooms: every room and zone on one page](../screens/status-all-rooms-desktop-light.png)

![Overview › Room view: room hero, floating zone cards and daily shot strip](../screens/status-room-desktop-light.png)

![A zone's page](../screens/zone-desktop-light.png)

| Page | Address | What it shows |
|---|---|---|
| All rooms | `#/all-zones` | The whole facility: each room's run, water today, climate, feed and stock tanks, and per-zone steering lanes with VWC, dryback, pore EC and root temperature. Problems are flagged where they happen. Tap a room or zone to open it. |
| Room view | `#/today` | One room's day: a compact room hero with grow-day progress bar, water, lights and climate, floating zone cards with VWC/EC/dryback status and one-tap Quick Edit, a strip of today's shots, and the AI assistant summary. |
| Zone | `#/zone/N` | One zone: what it did today and why, recorded VWC and pore EC day chart with projected rest of day, probe trust and combined reading, shot log, AI overlays (keep or undo), next action, zone scheduling switch, test shot and ask AI. Open it from any zone card. |

### Watering

![Watering › Targets: flush-aligned planning curve and phase settings](../screens/irrigation-current-day-desktop-light.png)

| Page | Address | What it shows |
|---|---|---|
| Timeline | `#/plan/watering` | Past and planned shots for every room and zone over a span you choose, timer program runs, skipping a planned timer run, and undo. On a phone it shows all rooms for one day. |
| Targets | `#/plan/targets` | Flush-aligned daily VWC/EC planning curve beside phase-by-phase targets (`All`, `P0`, `P1`, `P2`, `P3`), markers on AI-managed targets, and draft edits with **Review & apply**. Locked while a grow plan is armed. |
| Timers | `#/plan/timers` | The room's timer programs: a list, an editor that reads each amount as a sentence, a 24-hour preview, daily limit and pump, and each zone's irrigation mode. Changes go through **Review & apply** and are read back. |
| Grow plan | `#/plan/schedule` | Whole-grow schedule calendar: stage guide, per-zone profiles by grow day, validate, arm or disarm, plus the **Presets** panel to save, apply and copy settings between zones and rooms. |

### Dosing & Tank

![Dosing & Tank › Batch & pumps: each dosing pump with its solution, stock and doses](../screens/feed-dosing-desktop-light.png)

| Page | Address | What it shows |
|---|---|---|
| Batch & pumps | `#/equipment/dosing` | The batch tank (level, float, EC, pH, temperature), linked stock bottles, pump cards for dosing by hand, making a batch, history, the recipe by week and dosing setup. |
| Stock tanks | `#/equipment/stock` | Stock tanks: which runs out next, levels against their low marks, refill or set level, batches left, litres drawn per week, and refills from the journal with undo. |
| Pump calibration | `#/equipment/pump-calibration` | Prime a dosing pump's line while the button is held, run it for a measured time and save the mL/min you measured. |
| Feed pH/EC cal. | `#/equipment/feed-calibration` | Two-point calibration of the feed pH and EC probes in buffer solutions, applied only when committed. |

### AI Assistant

| Page | Address | What it shows |
|---|---|---|
| Status & decisions | `#/today/ai` | The assistant's state, today's budget, its last decision, what each judge may do, its recent decisions, and outcomes. |
| Judges & settings | `#/settings/ai` | Per-room switches, today's budget, dry run, model, exact controller-built instructions, reviewed room context, cache breakpoints and permissions. |

### Hardware (Manage)

| Page | Address | What it shows |
|---|---|---|
| Probes & offsets | `#/equipment/probes` | The room's probes with trust and health, moisture probe offsets matched to a handheld meter, substrate curves, placement guidance, feed-water probe calibration, the room map and all sensors. |
| Setup & supply | `#/equipment/setup` | Administrator setup: rooms and zones, plumbing type, pump, main line and valve mapping, probes per zone, plant count, substrate and dripper sizing, commissioning, test shot, catch test, the supply editor and the long-history connection. |

### History (Manage)

| Page | Address | What it shows |
|---|---|---|
| Explorer | `#/history/explorer` | The room's readings on stacked charts under its phase and shot lanes, notes where something happened, one crosshair, the last run beside it, and a CSV of what is charted. Pick a zone to add its probes, targets and other grows. |
| Water & flow | `#/history/water` | Each zone's litres today, this grow week and since grow start, an estimate for the whole grow, bars per grow week, and today's water per plant. |
| Compare runs | `#/history/compare` | This run against a run you choose, week by week (VWC and dryback, pore EC, water per plant, shots per day), as charts and a table, plus largest differences, full-resolution overlay and data coverage. |
| Grows | `#/history/grows` | Run records, up to six grows side by side by grow day, harvest results and yield plots. |
| Changes | `#/history/changes` | Every setting change by day: who made it and why, the old and new value, and how it worked out. Filter by who, what, room or zone. An administrator can put a change back. |
| Dryback drivers | `#/history/drivers` | For the last 14 nights, each zone's lights-off to lights-on dryback rate against the room's climate (nights with a shot excluded). Type `#/history/drivers` in the address; requires `show_dryback_drivers` enabled under **System › Display & HA › More display options › Display**. |

### Alerts (Manage)

| Page | Address | What it shows |
|---|---|---|
| Notifications | `#/settings/notifications` | Which phone gets a push for which kind of alert, room scoping, high priority for emergencies, test push and the shots-stopped delay. |
| Alert rules | `#/settings/alerts` | Your own alert rules, built as sentences and replayed over yesterday before you save. Rules only notify and never touch watering. |

### System (Manage)

| Page | Address | What it shows |
|---|---|---|
| Status & upgrades | `#/settings/system` | A health ring, software versions, Upgrade report, heartbeat and every mapped device, each with its open alerts which you can acknowledge. |
| Display & HA | `#/settings` | Units and clock, where the app opens, wall and tablet dashboards, keep-screen-on, and more display options. See below. |
| Capabilities | `#/settings/features` | A read-only, searchable list of every capability and setting with its current value. Each item links to the one page where you change it. |
| Help & codes | `#/help` | Searchable alert codes (`#/help?code=CS-101`), a glossary and What's new. |

## System › Display & HA

![System › Display & HA](../screens/dashboards-display-desktop-light.png)

From top to bottom, the page holds:

1. **Units**: EC, temperature, volume and clock for the selected room.
2. **Where the app opens**: the landing page for this browser.
3. **Wall and tablet dashboards**: one card per template.
4. **Keep this screen on while open**: a checkbox shown only on browsers that support it. It keeps a wall tablet awake while the page is open.
5. **More display options** (collapsed):
   - Home Assistant connection
   - Appearance, with the water today display
   - Display
   - Pot and dripper units
   - In the demo only, **Reset demo session…**

### Units and clock

The units are display only. Readings are stored, and every service and the MCP server answer, in **mS/cm, °C and litres**. Switch back and you see exactly the same numbers again.

| Option (`display_save` key) | Choices | Default |
|---|---|---|
| EC (`ec_unit`) | `mS/cm`, `ppm500`, `ppm700` | `mS/cm` |
| Temperature (`temp_unit`) | `C`, `F` | `C` |
| Volume (`volume_unit`) | `auto`, `L`, `gal` | `auto` |
| Clock (`clock`) | `24`, `12` (numbers, not strings) | `24` |

- **ppm.** ppm500 is mS/cm × 500, and ppm700 is mS/cm × 700. Both are shown as whole ppm. For example, 1.8 mS/cm shows as 900 ppm on the 500 scale and 1260 ppm on the 700 scale. When you type an EC into the dashboard while it shows ppm, the number is read as ppm and converted back to mS/cm. Typing `mS/cm` or `ppm` after the number overrides that.
- **Volume `auto`** follows Home Assistant's unit system. Without one it uses this browser's last pot and dripper volume choice, and otherwise litres. US gallons are litres ÷ 3.785411784.
- **Clock.** 24-hour shows `14:02`, and 12-hour shows `2:02 pm`. Times always use Home Assistant's time zone.
- **Per room.** The settings belong to the room, so everyone who opens that room on any browser or phone sees the same units. Each row shows a live example taken from the room's own readings.
- **Saving.** Choosing an option saves it at once, then reads it back. When the read-back matches you see "Saved and read back HH:MM" with **Undo**. Undo puts the old value back only if nobody has changed it since. If somebody has, it tells you and leaves the value alone.
- **Who can change them.** Only a Home Assistant administrator. Anyone signed in can read them.
- **Older integration.** With an integration that has no unit options (3.17), the page saves the units in this browser only and says so.
- **Upgrade.** On the 3.18 upgrade, a room whose Home Assistant uses °F gets `temp_unit: F`, unless the room already had a temperature choice. The upgrade report also asks you to choose an EC scale, and on °F sites a clock style.

For automations and scripts:

```yaml
action: crop_steering.display_get
data:
  room_id: "room:f2_"
response_variable: display
```

```yaml
action: crop_steering.display_save
data:
  room_id: "room:f2_"
  expected_revision: 4        # the revision display_get returned
  options:
    ec_unit: ppm500
    clock: 12
```

`display_save` refuses a save when no option is given, when the options have changed since your read (stale revision), when a key is unknown, or when a value is not one of its choices (on/off options must be real booleans). It also refuses an unknown or ambiguous `room_id`, and a room whose stored options could not be loaded. When a signed-in user calls it, that user must be an administrator. An automation with no user can call it. The room's options are also published as `sensor.crop_steering_<prefix>display`: its state is the revision and each option is an attribute.

### Where the app opens

This sets which page opens when you go to the dashboard without a page in the address. It is stored **in this browser only**, under `crop-steering-landing-view`. The choices are:

- Overview · All rooms (the default)
- Overview · Room view
- Watering · Targets
- Watering · Grow plan
- History · Explorer
- History · Water & flow
- Hardware · Setup & supply

A link to a page always opens that page. If the browser blocks storage, the app opens on **Overview · All rooms**.

### More display options

- **Home Assistant connection.** Shows **Connected**, **Demo mode**, **Connection pending** or **Offline**. You can use the current Home Assistant session, or enter a Home Assistant URL and a long-lived access token for this tab.
- **Appearance.** The theme can be **Home Assistant or system**, **Light** or **Dark**. It is stored in this browser.
- **Water today display.** Choose **Zone total** or **For each plant**. This writes the room's `water_today_view` select, so everyone sees the same choice and the controller's vitals notification follows it. Per plant is a zone's water today divided by its plant count from **Hardware › Setup & supply**.
- **Display.** Extra panels for the room. Each is off until someone turns it on, and everyone who opens the room sees the same choice. A change opens a review first, and only an administrator can save it.

| Panel | Where | Key |
|---|---|---|
| Tank readout | Room view | `today_tank_readout` |
| Room climate | Zone page | `show_climate` |
| Root-zone temperature | Zone page | `show_substrate_temp` |
| Today against yesterday | Zone page | `zone_day_deltas` |
| Room camera | Zone page | `show_camera` |
| Hardware panel | Zone page | the room's own `manual_hardware_enabled` switch |
| Equipment lanes | History | `show_equipment_lanes` |
| Zone lanes | History | `show_room_day_lanes` |
| Dryback drivers | History | `show_dryback_drivers` |
| Reference rows | Plan | `planner_reference_rows` |
| Day curve in the planner | Plan | `planner_day_curve` |

`today_zone_layout` is still stored, but it is not offered because the room page uses floating zone cards.

- **Pot and dripper units.** How pot volume and dripper flow are shown and typed, in this browser only.

## Wall, tablet and dosing-station dashboards

Crop Steering can write a normal Home Assistant dashboard for a wall screen, a room tablet or a dosing station. It uses only Home Assistant's built-in cards (entities, gauge, tile and history graph), and only entities the chosen rooms actually have. A card with nothing to show is left out.

| Template | Rooms | What it shows |
|---|---|---|
| Facility wall (`facility_wall`) | Any number | For each room: an average VWC gauge, then phase, average VWC, average EC, `room_active` and `engine_enabled`. A 24-hour VWC history graph at the foot. |
| Room tablet (`room_tablet`) | Exactly one | The room's phase and `room_active`. For each active zone: a status tile, then VWC, EC, last irrigation, shots today and water today. A 24-hour zone VWC graph at the foot. |
| Dosing station (`dosing_station`) | Any number | For each room: feed EC (0–4) and feed pH (4–8) gauges, using the corrected feed sensor when there is one and the raw one otherwise. Then the raw feed EC and pH sensors, dosing config, stock low, the corrected feed sensors, and the mapped tank EC, pH, temperature, water level and last-fill sensors. A 24-hour feed history graph at the foot. |

### Making one

1. Open **System › Display & HA**, then **Wall and tablet dashboards**.
2. On a template's card, pick the rooms. The selected room is picked to start with, and a room tablet takes one room.
3. Press **Create in Home Assistant**. Only an administrator can do this.

What happens next:

- Crop Steering creates a storage dashboard in **Home Assistant › Settings › Dashboards**, shown in the sidebar with a sprout icon and open to all users.
- It saves the cards, then **reads them back**. If the read-back does not match, the half-made dashboard is removed again and you see an error.
- Its address is `/crop-steering-<template>-<n>`, where `n` is the lowest free number. For example, `/crop-steering-facility_wall-1`.
- The card then shows "Created *day time* for *rooms* as /*address*" with **Open in Home Assistant**.
- The creation is written to each room's journal as a settings change, so it appears on **History › Changes**.

**Create again** makes a new dashboard with the next number and leaves the old one as it was. Crop Steering never edits or deletes a dashboard after making it, and never touches dashboards you made yourself. Use **Create again** after you add hardware or zones, then delete the old dashboard in Home Assistant if you no longer want it. Edit the cards freely in Home Assistant's own dashboard editor.

### Services

```yaml
action: crop_steering.dashboard_create
data:
  template: room_tablet       # facility_wall | room_tablet | dosing_station
  rooms: ["room:f2_"]
  title: "F2 tablet"          # optional; default "Room tablet: F2"
```

The service answers with `url_path` and `title`. It refuses a call in these cases:

- the template is unknown
- no room is given
- a room tablet is given more than one room
- the chosen rooms have none of the entities the template uses
- Home Assistant's dashboards have not finished loading
- the caller is a signed-in user who is not an administrator
- a room id is unknown or matches more than one room
- Crop Steering's dashboard store could not be loaded
- the Home Assistant version has no dashboards collection Crop Steering can find

`crop_steering.dashboard_list` takes no fields and needs no administrator. For each dashboard Crop Steering made, it returns `url_path`, `title`, `template`, `rooms` and `created_at`. `exists` is `false` once the dashboard has been deleted in Home Assistant. It also returns the template list. The list is kept in the store `crop_steering.dashboards`.

## Related

- [UPGRADING.md](../UPGRADING.md): the 3.18 upgrade and its report, including the units rows.
- [Inside Home Assistant](#inside-home-assistant): adding the dashboard itself to Home Assistant's sidebar.
- [USER_GUIDE.md](../USER_GUIDE.md): daily use.
