/** V2 navigation & room-switcher helpers for Playwright verification scripts. */

export async function pickRoom(page, id) {
  const trigger = page.locator(".desktop-sidebar [data-sidebar-room-switcher]");
  await trigger.click();
  await page.locator(`.room-switcher-item[data-room="${id}"]`).click();
}

export async function selectedRoom(page) {
  const trigger = page.locator(".desktop-sidebar [data-sidebar-room-switcher]");
  if ((await trigger.count()) === 0) return null;
  return trigger.getAttribute("data-room");
}

const V1_TO_V2 = {
  "All rooms": ["overview", "All rooms"],
  Room: ["overview", null],
  Today: ["overview", null],
  Status: ["overview", "All rooms"],
  Timeline: ["watering", "Timeline"],
  Watering: ["watering", "Timeline"],
  "Current day": ["watering", "Targets"],
  Targets: ["watering", "Targets"],
  Timers: ["watering", "Timers"],
  "Grow plan": ["watering", "Grow plan"],
  Calendar: ["watering", "Grow plan"],
  "Feed & dosing": ["dosing", "Batch & pumps"],
  "Batch & pumps": ["dosing", "Batch & pumps"],
  Stock: ["dosing", "Stock tanks"],
  "Stock tanks": ["dosing", "Stock tanks"],
  "Pump calibration": ["dosing", "Pump calibration"],
  "Feed calibration": ["dosing", "Feed pH/EC cal."],
  "Feed pH/EC cal.": ["dosing", "Feed pH/EC cal."],
  "Probes & offsets": ["hardware", "Probes & offsets"],
  Setup: ["hardware", "Setup & supply"],
  "Setup & supply": ["hardware", "Setup & supply"],
  Explorer: ["history", "Explorer"],
  "Water & flow": ["history", "Water & flow"],
  "Compare runs": ["history", "Compare runs"],
  Grows: ["history", "Grows"],
  Changes: ["history", "Changes"],
  "AI Assistant": ["ai", "Status & decisions"],
  AI: ["ai", "Judges & settings"],
  Notifications: ["alerts", "Notifications"],
  "Alert rules": ["alerts", "Alert rules"],
  "System status": ["system", "Status & upgrades"],
  "Status & upgrades": ["system", "Status & upgrades"],
  "Dashboards & display": ["system", "Display & HA"],
  "Display & HA": ["system", "Display & HA"],
  Capabilities: ["system", "Capabilities"],
  Help: ["system", "Help & codes"],
  "Help & codes": ["system", "Help & codes"],
};

export async function openPage(page, legacySection, label) {
  const mapped = V1_TO_V2[label];
  const section = mapped ? mapped[0] : legacySection;
  const tab = mapped ? mapped[1] : label;
  const nav = page.locator('.desktop-sidebar nav[aria-label="Main navigation"]');
  await nav.locator(`[data-nav-section="${section}"]`).click();
  if (!tab) return;
  const dialog = page.getByRole("dialog");
  if ((await dialog.count()) > 0 && (await dialog.first().isVisible().catch(() => false))) return;
  const tabs = page.locator(".page-tabs");
  if (await tabs.isVisible().catch(() => false)) {
    const escaped = tab.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const target = tabs.getByRole("tab", { name: new RegExp(`^${escaped}`) });
    if ((await target.count()) > 0 && (await target.getAttribute("aria-selected")) !== "true") {
      await target.click();
    }
  }
}
