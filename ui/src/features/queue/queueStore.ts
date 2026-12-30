import { useSyncExternalStore } from "react";
import { listen } from "@tauri-apps/api/event";
import { api } from "../../lib/api";
import type { QueueItem, QueueView } from "../../lib/types";

/** How many requests and connections left during the last second, by engagement. */
let speeds: Record<string, number> = {};

/** The queues of all engagements, kept up to date for as long as the app is open. */
let queues: Record<string, QueueView> = {};
const listeners = new Set<() => void>();

function put(view: QueueView): void {
  queues = { ...queues, [view.engagementId]: view };
  for (const listener of listeners) listener();
}

function subscribe(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function useQueues(): Record<string, QueueView> {
  return useSyncExternalStore(subscribe, () => queues);
}

/** How fast an engagement really goes, in requests per second. */
export function useSpeed(engagementId: string): number {
  return useSyncExternalStore(subscribe, () => speeds[engagementId] ?? 0);
}

/** Starts listening. Called once, before anything can be put into a queue. */
export async function startQueueEvents(): Promise<() => void> {
  const stops = await Promise.all([
    listen<QueueView>("queue-event", ({ payload }) => put(payload)),
    listen<{ engagementId: string; perSecond: number }>("speed-event", ({ payload }) => {
      speeds = { ...speeds, [payload.engagementId]: payload.perSecond };
      for (const listener of listeners) listener();
    }),
  ]);
  return () => stops.forEach((stop) => stop());
}

export async function loadQueue(engagementId: string): Promise<void> {
  try {
    put(await api.getQueue(engagementId));
  } catch (err) {
    console.error("[Dylen Rift] queue", err);
  }
}

export function forgetQueue(engagementId: string): void {
  const rest = { ...queues };
  delete rest[engagementId];
  queues = rest;
  for (const listener of listeners) listener();
}

/** It has started and isn't over: it runs or is on hold. */
export function isActive(item: QueueItem): boolean {
  return (
    item.state === "running" || item.state === "held_by_hours" || item.state === "held_by_target"
  );
}

/** Why an item that waits hasn't started, in the user's words. */
export function whyWaiting(item: QueueItem, view: QueueView): string {
  if (item.state === "needs_approval") return "Needs your approval";
  if (view.switches.queuePaused) {
    return view.switches.pausedByRestart
      ? "Paused, because Rift was restarted"
      : "The queue is paused";
  }
  if (view.switches.agentPaused && item.askedBy === "agent") return "The agent is paused";
  switch (view.hold?.kind) {
    case "container_off":
      return "The container is off";
    case "unsafe":
      return "The firewall check failed";
    case "testing_hours":
      return view.hoursChangeAt
        ? `Testing hours start ${clockTime(view.hoursChangeAt)}`
        : "Outside the testing hours";
    default:
      return view.open.some((other) => isActive(other) && other.request === null) &&
        !item.alongside &&
        item.request === null
        ? "After the current run"
        : "Starting";
  }
}

/** "at 22:00", or with the day when that isn't today. */
export function clockTime(iso: string): string {
  const date = new Date(iso);
  const time = date.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  const today = new Date();
  if (date.toDateString() === today.toDateString()) return `at ${time}`;
  return `${date.toLocaleDateString([], { weekday: "short" })} at ${time}`;
}

export function elapsed(since: string, now: number): string {
  const seconds = Math.max(0, Math.floor((now - Date.parse(since)) / 1000));
  if (seconds < 60) return `${seconds} s`;
  const minutes = Math.floor(seconds / 60);
  return minutes < 60 ? `${minutes} min` : `${Math.floor(minutes / 60)} h ${minutes % 60} min`;
}
