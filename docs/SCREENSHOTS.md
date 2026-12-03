# Current workspace screenshots

[Open the interactive demo](https://jaketherabbit.github.io/HA-Irrigation-Strategy/dashboard.html?demo=1).

Captured on 4 December 2026 (3.21.0 with the redesigned V2 dashboard) from `www/dashboard.html?demo=1`, with isolated sample data, the app clock fixed at 15:50 on 18 October 2026 (the manifest in `img/screenshots.json` records it) and the light theme. These are current UI examples, not photographs or live facility readings.

## Overview: All rooms

![All rooms and zones grouped by room, with the top room switcher and focused sidebar](../img/all-zones.png)

## Overview on a phone

![All rooms on a 390 px phone, with the room switcher at the top and primary views in the bottom bar](../img/mobile-all-rooms.png)

## Overview: Room view

![Room view with grow-day progress hero, floating zone cards with one-tap quick edit, shot timeline and AI summary](../img/operator-dashboard.png)

## Dosing & Tank: Tank and pump

![Graphical tank level, pump/fill reports and water-quality readings](../img/tank-status.png)

## Dosing & Tank: Tank EC and pH history

![The tank's EC and pH over 24 hours, 7 days or 30 days, with the feed-water limits](../img/tank-history.png)

## Dosing & Tank: Tank level and watering

![The tank's level over 24 hours with each zone's shots, the pump's runs, the tank filling and each recorded fill](../img/tank-level.png)

## History: Water & flow

![Today, this week, this grow and an estimate for the whole grow, with litres per grow week](../img/water-use.png)

## Dosing & Tank: Stock tanks

![Nutrient stock tanks with their levels, low marks and batches left](../img/stock-tanks.png)

## Watering: Grow plan

![Zone planning and steering controls](../img/grow-plan.png)

## Watering: Targets curve, recorded evidence and projected day

![Targets, recorded VWC/EC and the projected P0-P3 day on one graph with popover legend](../img/plan-graph.png)

## History: Explorer

![History explorer with recorded VWC and pore EC, range selection and previous-run overlays](../img/sensor-history.png)

## Watering: Targets beside the plan graph

![Flush-aligned targets curve and phase settings with segmented phase tabs and draft review](../img/manual-setpoints.png)

## Room switched off

![Room off: readings shown, no irrigation and no alerts](../img/room-off.png)

## History: Compare runs

![Compare VWC and EC over the same grow age](../img/run-comparison.png)

## User-authored recipe library

![Save and reuse your own plans as local drafts](../img/recipe-library.png)

## Hardware: Setup & supply

![Room setup, valves, probes and water supply](../img/rooms-setup.png)

## Mobile room view

![Mobile room view with floating zone cards and bottom navigation bar](../img/mobile-overview.png)

Reproduce every published screenshot with `node frontend/scripts/capture-readme.mjs` after building the frontend. The script reads only the checked-out compiled demo, blocks external and Home Assistant API requests, and fails on browser runtime errors. It writes all 27 screenshots to `img/` and records their route, selector, viewport and source SHA-256 in [the screenshot manifest](../img/screenshots.json). The logo is a brand asset and is not a dashboard capture.

The stable filenames are shared by README, this gallery and the website. Copy the images from this publication set when refreshing the website. Never use screenshots from `output/ha-ui-deploy`, real Home Assistant sessions or private facility data. Browser verification scripts also create test evidence and may overwrite individual images; run the publication capture last, after verification, to publish one consistent set.

## Release screenshots (refreshed for V2 dashboard)

The pictures in [the feature pages](features/) and on the website are in [`docs/screens/`](screens/): nineteen full pages, plus the Presets panel and a room's Upgrade report on their own, each at 1440 × 900 in the light theme (`*-desktop-light.png`) and 390 × 844 in the dark theme (`*-phone-dark.png`). They come from the compiled demo with the clock fixed at 15:50 on 18 October 2026, so two runs give identical files. Rebuild the frontend, then run `node frontend/scripts/capture-screens.mjs` and `python scripts/optimise_screens.py`.
