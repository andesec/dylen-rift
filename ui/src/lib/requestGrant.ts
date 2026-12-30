import type { CapabilityTier } from "./types";

/** What an approval for requests of the agent covers, or `null` when it is for a tool. */
export function requestGrantName(
  toolId: string,
  tier: CapabilityTier,
  loginLabel: (loginId: string) => string | null,
): string | null {
  const [kind, ...logins] = toolId.split("@");
  if (kind !== "request" && kind !== "request_change") return null;
  const what =
    kind === "request_change"
      ? "Requests that change something"
      : tier === "tier1_discovery"
        ? "Requests that look around"
        : "Requests that test something";
  const as = logins.map((login) =>
    login === "kept"
      ? "with the login of a saved request"
      : `as ${loginLabel(login) ?? "a login that was deleted"}`,
  );
  return [what, ...as].join(", ");
}
