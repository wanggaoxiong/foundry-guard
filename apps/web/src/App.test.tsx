import { describe, expect, it } from "vitest";
import { formatNumber, formatUsd } from "./lib/api";

describe("Foundry Guard formatting utilities", () => {
  it("formats token counts cleanly in tabular shorthand", () => {
    expect(formatNumber(850)).toBe("850");
    expect(formatNumber(150000)).toBe("150.0K");
    expect(formatNumber(2400000)).toBe("2.40M");
  });

  it("formats micro-dollar invocation costs and larger totals accurately", () => {
    expect(formatUsd(0.0155)).toBe("$0.0155");
    expect(formatUsd(42.5)).toBe("$42.50");
  });
});
