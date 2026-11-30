import { describe, expect, it } from "vitest";
import { humanHoldName, humanHoldOrBlock, isActiveHold, zoneNowSummary } from "./plain-english";
import type { Waiting } from "./waiting-for";

const AT = Date.UTC(2026, 11, 1, 10, 0);
const fmt = {
  number: (value: number, digits = 1) => Number(value.toFixed(digits)).toString(),
  clock: (time: number) => new Date(time).toISOString().slice(11, 16),
};
const waiting = (...conditions: Waiting["conditions"]): Waiting => ({ at: AT, conditions });

describe("plain-English hold and status helpers", () => {
  it("turns tank dosing and refill entities into plain English", () => {
    expect(humanHoldName("input_boolean.nutrient_dosing_active")).toBe("batch tank filling / dosing");
    expect(humanHoldName("input_boolean.f1_batch_tank_nutrients_injecting_active")).toBe(
      "batch tank filling / dosing",
    );
    expect(humanHoldName("input_boolean.batch_tank_filling")).toBe("batch tank filling");
    expect(humanHoldName("input_boolean.line_flush_active")).toBe("tank flushing");
  });

  it("humanizes external hold and kill-switch blocks while keeping normal phrases intact", () => {
    expect(humanHoldOrBlock("external hold (input_boolean.nutrient_dosing_active)")).toBe(
      "Paused — batch tank filling / dosing",
    );
    expect(humanHoldOrBlock("Z1 P1 external hold (input_boolean.nutrient_dosing_active)")).toBe(
      "Z1 P1 paused — batch tank filling / dosing",
    );
    expect(humanHoldOrBlock("disabled (kill switch off)")).toBe(
      "Paused — watering switch is off",
    );
    expect(humanHoldOrBlock("daily water cap reached")).toBe("daily water cap reached");
  });

  it("distinguishes active holds from quiet waiting", () => {
    expect(isActiveHold("Z1 P1 paused — batch tank filling / dosing")).toBe(true);
    expect(isActiveHold("Waiting — feed EC 0.4 out of range")).toBe(true);
    expect(isActiveHold("Within target band")).toBe(false);
    expect(isActiveHold("No decision reported yet.")).toBe(false);
  });

  it("summarizes each zone's current phase and P1 shot progress in one plain line", () => {
    expect(
      zoneNowSummary({
        phase: "P1",
        timer: false,
        paused: false,
        valveOn: false,
        shots: 4,
        p1Min: 8,
        p1Max: 12,
        waiting: waiting({ rule: "p1_ramp", shot: true, to: null, in_min: 15, value: 54, now: 44 }),
        format: fmt,
      }),
    ).toBe("Morning ramp · shot 4 of 8–12 · next 10:15");

    expect(
      zoneNowSummary({
        phase: "P2",
        timer: false,
        paused: false,
        valveOn: false,
        shots: 10,
        rewater: 45,
        waiting: waiting({ rule: "p2_topup", shot: true, to: null, value: 45, now: 49 }),
        format: fmt,
      }),
    ).toBe("Daytime maintenance — waters below 45% VWC");

    expect(
      zoneNowSummary({
        phase: "P1",
        timer: false,
        paused: false,
        valveOn: false,
        shots: 2,
        waiting: null,
        heldReason: "external hold (input_boolean.nutrient_dosing_active)",
        format: fmt,
      }),
    ).toBe("Paused — batch tank filling / dosing");

    expect(
      zoneNowSummary({
        phase: "P3",
        timer: false,
        paused: false,
        valveOn: false,
        shots: 11,
        waiting: waiting({ rule: "lights_on", shot: false, to: "P0", in_min: 120 }),
        format: fmt,
      }),
    ).toBe("Overnight dryback — lights on at 12:00");
  });
});
