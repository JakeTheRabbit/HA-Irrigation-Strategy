import { describe, expect, it } from "vitest";
import { extractAlertCodes } from "./alert-code-text";

describe("alert code extraction", () => {
  it("extracts unique CS-xxx codes from fault messages", () => {
    expect(extractAlertCodes("URGENT, the zone is dry (CS-207)")).toEqual(["CS-207"]);
    expect(extractAlertCodes("CS-710 and CS-207 and CS-710 again")).toEqual(["CS-710", "CS-207"]);
    expect(extractAlertCodes("No codes in this line")).toEqual([]);
  });
});
