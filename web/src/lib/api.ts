import type { ObsEvent, ResultsResponse, Session } from "./types";

const TERMINAL_STATUSES = new Set(["done", "failed", "review", "cancelled"]);

/** The agent stops before the orchestrator closes the task. Events emitted in
 *  the same second are ordered by meaning, not by insertion (legacy sessions
 *  recorded the status before activation.end). */
function eventRank(event: ObsEvent): number {
  if (event.kind === "activation.end") return 1;
  if (
    event.kind === "task.status" &&
    TERMINAL_STATUSES.has(String(event.payload?.to ?? ""))
  ) {
    return 2;
  }
  if (event.kind === "activation.returned") return 3;
  return 0;
}

export function compareEvents(a: ObsEvent, b: ObsEvent): number {
  return (
    a.ts.localeCompare(b.ts) ||
    eventRank(a) - eventRank(b) ||
    a.id - b.id
  );
}

export function orderEvents(events: ObsEvent[]): ObsEvent[] {
  return [...events].sort(compareEvents);
}

export async function fetchSession(sessionId: string): Promise<Session | null> {
  const response = await fetch(
    `/api/obs/sessions/${encodeURIComponent(sessionId)}`,
  );
  if (response.status === 404) return null;
  if (!response.ok) throw new Error(`session: HTTP ${response.status}`);
  return (await response.json()) as Session;
}

export async function fetchSessionEvents(sessionId: string): Promise<ObsEvent[]> {
  const response = await fetch(
    `/api/obs/sessions/${encodeURIComponent(sessionId)}/events?limit=20000`,
  );
  if (response.status === 404) return [];
  if (!response.ok) throw new Error(`events: HTTP ${response.status}`);
  const data = (await response.json()) as { events: ObsEvent[] };
  return orderEvents(data.events);
}

export function sessionIsLive(session: Session | null): boolean {
  return !!session && !session.ended_at;
}

export async function fetchResults(): Promise<ResultsResponse> {
  const response = await fetch("/api/obs/results");
  if (!response.ok) throw new Error(`results: HTTP ${response.status}`);
  return (await response.json()) as ResultsResponse;
}
