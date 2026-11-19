import { bytes } from "./ui";
import type { components } from "./generated/api";
export type UsageMetric = components["schemas"]["UsageMetric"];
export type UsageView = components["schemas"]["UsageView"];
export function canViewUsage(role: string): boolean {
  return ["owner", "admin", "builder"].includes(role);
}
export function usageAmount(
  value: number | null,
  unit: UsageMetric["unit"],
  known = true,
): string {
  if (!known) return unit === "microusd" ? "Not priced" : "Not known";
  if (value === null) return "Not set";
  if (!Number.isSafeInteger(value) || value < 0) return "Not known";
  if (unit === "bytes") return bytes(value);
  if (unit === "microusd") {
    const integer = BigInt(value);
    const whole = (integer / 1_000_000n).toLocaleString("en-US");
    const fraction = String(integer % 1_000_000n)
      .padStart(6, "0")
      .replace(/0+$/, "");
    return `USD ${whole}${fraction ? `.${fraction}` : ""}`;
  }
  const singular = {
    runs: "run",
    notices: "notice",
    tokens: "token",
    requests: "request",
    imports: "import",
  }[unit];
  const label = value === 1 ? singular : `${singular}s`;
  return `${value.toLocaleString("en-US")} ${label}`;
}
export function usageUtc(value: string): string {
  const instant = new Date(value);
  if (!Number.isFinite(instant.getTime())) return "Unavailable";
  return `${instant.toISOString().slice(0, 10)} ${instant.toISOString().slice(11, 19)} UTC`;
}
