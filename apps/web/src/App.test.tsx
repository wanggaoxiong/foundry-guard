import { describe, expect, it } from "vitest";
import { formatNumber, formatUsd } from "./lib/api";

const RAW_TSX_MODULES = import.meta.glob("./**/*.tsx", {
  query: "?raw",
  import: "default",
  eager: true,
}) as Record<string, string>;

describe("Foundry Guard formatting & security red-line iron gates", () => {
  it("formats token counts cleanly in tabular shorthand", () => {
    expect(formatNumber(850)).toBe("850");
    expect(formatNumber(150000)).toBe("150.0K");
    expect(formatNumber(2400000)).toBe("2.40M");
  });

  it("formats micro-dollar invocation costs and larger totals accurately", () => {
    expect(formatUsd(0.0155)).toBe("$0.0155");
    expect(formatUsd(42.5)).toBe("$42.50");
  });

  it("enforces zero raw password-type inputs across all frontend TSX components (prevents browser autofill pollution)", () => {
    const entries = Object.entries(RAW_TSX_MODULES).filter(([filePath]) => !filePath.endsWith(".test.tsx"));
    expect(entries.length).toBeGreaterThanOrEqual(8);
    for (const [, content] of entries) {
      expect(content).not.toMatch(/type\s*=\s*["']password["']/);
    }

    const primitives = RAW_TSX_MODULES["./components/ActionPrimitives.tsx"] || "";
    expect(primitives).toContain('data-1p-ignore="true"');
    expect(primitives).toContain('autoComplete="off"');
  });

  it("preserves Live/Demo workspace badge visibility on mobile/iPad viewports (<1024px) and includes dev viewport switcher", () => {
    const appSource = RAW_TSX_MODULES["./App.tsx"] || "";
    expect(appSource).toContain("Azure Live");
    expect(appSource).toContain("devViewport");
    expect(appSource).not.toContain("hidden items-center gap-2 lg:flex");
  });
});
