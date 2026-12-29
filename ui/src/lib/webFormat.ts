import type { HttpRow } from "./types";

export function formatCount(count: number): string {
  return count.toLocaleString("en-US");
}

/** "1 request", "1,204 requests" */
export function requestCount(count: number): string {
  return `${formatCount(count)} ${count === 1 ? "request" : "requests"}`;
}

export function formatSize(bytes: number): string {
  if (bytes < 1_000) return `${bytes} B`;
  if (bytes < 1_000_000) return `${Number((bytes / 1_000).toFixed(1))} kB`;
  if (bytes < 1_000_000_000) return `${Number((bytes / 1_000_000).toFixed(1))} MB`;
  return `${Number((bytes / 1_000_000_000).toFixed(1))} GB`;
}

export function formatTook(ms: number): string {
  return ms < 1_000 ? `${ms} ms` : `${Number((ms / 1_000).toFixed(1))} s`;
}

/** The host, with its port unless that is the usual one. */
export function hostOf(row: HttpRow): string {
  const usual = row.method !== null && row.port === (row.encrypted ? 443 : 80);
  if (usual) return row.host;
  return row.host.includes(":") ? `[${row.host}]:${row.port}` : `${row.host}:${row.port}`;
}

/** How a request ended, in words. Never a code that the target didn't send. */
export function endingOf(row: HttpRow): string {
  switch (row.outcome) {
    case "blocked":
      return "Blocked by scope";
    case "outside_hours":
      return "Outside testing hours";
    case "not_sent":
      return "Not sent";
    case "no_answer":
      return "No answer";
    case "answered":
      return row.status === null ? "Answered" : String(row.status);
  }
}

/** Rift stopped it, rather than the target not answering. */
export function wasStopped({ outcome }: HttpRow): boolean {
  return outcome === "blocked" || outcome === "outside_hours" || outcome === "not_sent";
}

/** The filter that finds the requests to a host or endpoint in Files & logins. */
export function filterForAsset(name: string): string {
  // Nuclei adds what it looked for, as in "https://shop.example/x [template]".
  const place = name.replace(/ \[[^\]]*\]$/, "");
  const described = /^([A-Z]+) (\/\S*)$/.exec(place);
  if (described) {
    // An API description writes "/orders/{id}", and requests have a value there.
    return `method:${described[1]} path:${described[2].split("{")[0]}`;
  }
  if (!place.includes("://")) return `host:${place}`;
  try {
    const url = new URL(place);
    const host = `host:${url.hostname.replace(/^\[|\]$/g, "")}`;
    return url.pathname === "/" ? host : `${host} path:${url.pathname}`;
  } catch {
    return place;
  }
}
