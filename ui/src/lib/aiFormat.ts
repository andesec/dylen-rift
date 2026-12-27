import type { AiCall, AiModel, AiTotals, ThinkingLevel } from "./types";

export function modelName(model: AiModel): string {
  return model.reported.name ?? model.reported.id;
}

const LEVEL_NAMES: Record<ThinkingLevel, string> = {
  off: "Off",
  minimal: "Minimal",
  low: "Low",
  medium: "Medium",
  high: "High",
  xhigh: "Extra high",
  max: "Max",
};

/** A model that can only think or not has no "Medium" to speak of. */
export function levelName(level: ThinkingLevel, choices: readonly ThinkingLevel[] = []): string {
  const isSwitch = choices.length === 2 && choices.includes("off") && level !== "off";
  return isSwitch ? "On" : LEVEL_NAMES[level];
}

export function formatTokens(count: number): string {
  if (count >= 1_000_000) return `${Number((count / 1_000_000).toFixed(1))}M`;
  if (count >= 10_000) return `${Math.round(count / 1_000)}K`;
  if (count >= 1_000) return `${Number((count / 1_000).toFixed(1))}K`;
  return String(count);
}

export function formatUsd(amount: number): string {
  if (amount === 0) return "$0";
  return `$${amount >= 1 ? amount.toFixed(2) : Number(amount.toPrecision(2))}`;
}

export function formatShare(part: number, whole: number): string {
  return `${Math.round((part / whole) * 100)}%`;
}

/** What a call cost. A price worked out from the list gets a "~", and an unknown one says so. */
export function callCost(call: AiCall): string {
  if (call.status === "pending") return "…";
  if (call.runsOn === "own_device") return "Free";
  if (call.usage.reportedCost !== null) return formatUsd(call.usage.reportedCost);
  if (call.calculatedCost !== null) {
    return call.calculatedCost === 0 ? "$0" : `~${formatUsd(call.calculatedCost)}`;
  }
  return "Unknown";
}

export function unknownCosts(totals: AiTotals): string {
  if (totals.unknownCosts === 0) return "";
  return `plus ${totals.unknownCosts} unknown`;
}
