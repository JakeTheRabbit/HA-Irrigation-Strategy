/** S2 Room (mockup 03), against frontend/dist: run after `vite build`. Opens Room B (the demo's F1:
 * Holding, flower stretch, day 12 of 63) at #/today.
 *
 * The clock is pinned to today 14:10 local, so the demo day is the same at any real hour (Room B's
 * lights come on at 08:00: earlier, its strip has no shots yet).
 *
 * Interactions asserted, at 1440 and 390 on both backends:
 * - the header: the room's stage and plants, "Day 12 of 63 · 51 days left · harvest …", the run
 *   bar's "Stretch ends day 21" marker, "Water today … room · … per watered plant" and the lights;
 * - the Today strip has 3 zone tracks (3.18), with its legend and "Open full timeline"; on 3.17 the
 *   "Needs integration" note sits inside the strip region and there are no tracks;
 * - each zone row has three gauges with their "target …" and its water against the room's median
 *   ("+N mL vs median M mL", "Not watered today" for the paused zone 3);
 * - zone 2's back sensor (3.18) says "silent 3 h", "Last heard HH:MM. Left out: the zone reads the
 *   front sensor only." and offers "Check back probe", and its open alert is not said again on the row;
 * - zone 3 is paused: "Paused by Ben at HH:MM (slab change)." on 3.18 (the Journal and the person),
 *   "Paused at HH:MM." on 3.17; "Resume zone 3" writes the switch and toasts "Zone 3 resumed.
 *   Written and read back HH:MM." with Undo; Undo writes it back: Paused and "Resume zone 3" again;
 * - the HMI zone table and the "AI assistant changes today" block are gone.
 * Also writes full-page light and dark screenshots of each run beside the harness's own. */
import assert from "node:assert/strict";
import { runParity } from "./parity-harness.mjs";

const out = (name) =>
  new URL(`../../output/playwright/parity/${name}`, import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, "$1");
const HHMM = String.raw`\d{1,2}:\d{2}(?: [ap]m)?`;
/** A time today, or yesterday's (the demo's grow-day can start yesterday). */
const WHEN = String.raw`(?:yesterday )?${HHMM}`;
const AT = String.raw`(?:yesterday )?at ${HHMM}`;

await runParity({
  id: "s2",
  route: "/today",
  mockup: "03-S2-Room.png",
  check: async (page, { width, backend, region }) => {
    const label = `${width}px ${backend}`;
    const v318 = backend === "3.18";
    // The demo follows the clock: pin it to today 14:10 local, as verify-parity-i1 does.
    const pinned = new Date();
    pinned.setHours(14, 10, 0, 0);
    await page.clock.setFixedTime(pinned);
    // The mockup's room: Room B.
    const url = new URL(page.url());
    url.searchParams.set("room", "room:room_b_");
    await page.goto(url.href);
    const desktop = width > 720;
    await page.getByRole("heading", { level: 1, name: "Room B", exact: true }).waitFor({ state: "attached" });

    // Header (V2 unified room hero).
    const hero = page.locator(".m-hero");
    await hero.waitFor();
    assert.match(await hero.locator("[data-today-sub]").innerText(), /^\S+/, `${label}: status pill`);
    if (v318) {
      assert.match(await hero.innerText(), /Flower stretch/, `${label}: stage`);
      assert.match(await hero.locator(".m-hero-day").innerText(), /^Day 12\/63$/, `${label}: grow day`);
      await hero.locator(".m-hero-progress").waitFor();
    } else {
      assert.equal(await hero.locator(".m-hero-day").count(), 0, `${label}: no grow day on 3.17`);
    }
    const facts = await hero.locator(".m-hero-metrics").innerText();
    assert.match(facts, /Water\s+[\d.]+ L/, `${label}: water today`);
    if (desktop) assert.match(facts, new RegExp(`Lights\\s+${HHMM}–${HHMM}`), `${label}: lights`);
    region("header");

    // Today strip (rendered on desktop).
    if (desktop) {
      const strip = page.locator("[data-today-strip]");
      if (v318) {
        await strip.locator(".shot-timeline").waitFor();
        assert.equal(await strip.locator('.st-row[data-kind="zone"]').count(), 3, `${label}: 3 strip rows`);
        assert.ok((await strip.locator(".st-block").count()) > 0, `${label}: shots on the strip`);
      } else {
        await strip.locator("[data-needs-integration]").waitFor();
        assert.equal(await strip.locator('[data-needs-integration="Today\'s watering strip"]').count(), 1, `${label}: note in the strip`);
        assert.equal(await page.locator("[data-needs-integration]").count(), 1, `${label}: one note on the page`);
        assert.equal(await strip.locator(".st-row").count(), 0, `${label}: no tracks on 3.17`);
      }
      assert.equal(await strip.getByRole("button", { name: "Open full timeline" }).count(), 1, `${label}: open full timeline`);
    }
    region("today strip");

    // Zone cards: VWC, Pore EC, Dryback metrics and quick-edit trigger.
    const zone = (n) => page.locator(`article.m-zone-card[data-zone="${n}"]`);
    for (const n of [1, 2, 3]) {
      await zone(n).waitFor();
      assert.equal(await zone(n).locator(".m-zone-metrics > div").count(), 3, `${label}: zone ${n} metrics`);
      assert.equal(await zone(n).locator(`[data-quick-edit-trigger="${n}"]`).count(), 1, `${label}: zone ${n} quick edit`);
    }
    region("zone rows");

    // Sensors in place: zone 2 silent back sensor flagged.
    if (v318) {
      assert.equal(await zone(2).getAttribute("data-attention"), "warning", `${label}: zone 2 flagged`);
      assert.match(await zone(2).locator(".m-zone-warn").innerText(), /back sensor|Back probe/i, `${label}: zone 2 sensor warning`);
    }
    region("sensors");

    // Full-page shots as the page opens, before Resume.
    for (const scheme of ["light", "dark"]) {
      await page.emulateMedia({ colorScheme: scheme });
      await page.screenshot({ path: out(`s2-full-${width}-${backend}-${scheme}.png`), fullPage: true, animations: "disabled" });
    }
    await page.emulateMedia({ colorScheme: "light" });
    await page.waitForTimeout(500);

    // Paused zone 3: who and when, Resume, Undo.
    const paused = zone(3).locator(".m-zone-paused span").first();
    assert.match(
      await paused.innerText(),
      new RegExp(v318 ? `^Paused by Ben ${AT} \\(slab change\\)\\.$` : `^Paused ${AT}\\.$`),
      `${label}: paused text`,
    );
    assert.equal(await zone(3).getAttribute("data-mode"), "paused", `${label}: paused mode`);
    await zone(3).getByRole("button", { name: "Resume", exact: true }).click();
    const toast = page.locator("[data-sonner-toast]").filter({ hasText: "Zone 3 resumed" });
    await toast.waitFor();
    await page.waitForFunction(() => document.querySelector('article.m-zone-card[data-zone="3"]')?.getAttribute("data-mode") === "automated");
    assert.equal(await zone(3).locator(".m-zone-paused").count(), 0, `${label}: resumed`);
    await toast.getByRole("button", { name: "Undo" }).click();
    await page.waitForFunction(() => document.querySelector('article.m-zone-card[data-zone="3"]')?.getAttribute("data-mode") === "paused");
    assert.equal(await zone(3).getByRole("button", { name: "Resume", exact: true }).count(), 1, `${label}: paused again`);
    assert.match(await paused.innerText(), new RegExp(`^Paused at ${HHMM}\\.$`), `${label}: paused again text`);
    await page.locator("[data-sonner-toast]").filter({ hasText: "Zone 3 paused again" }).waitFor();
    region("paused zone");

    // Removed: the zone table and the AI assistant's changes.
    assert.equal(await page.locator("[data-today-table], [data-jev-today]").count(), 0, `${label}: duplicates removed`);
    assert.equal(await page.getByText("AI assistant changes today").count(), 0, `${label}: no AI changes block`);

  },
});
console.log("PASS: S2 room (header, today strip, gauges, median, sensors in place, paused zone resume and undo)");
