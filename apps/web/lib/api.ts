import type { ChaosFlags, Persona } from "./types";

// Empty (the production image) means the API is on the same origin as the page; dev talks to the local API.
export const API_URL = (process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000").replace(/\/$/, "");

/** WebSocket URL for an API path: ws(s):// on the API's origin, or on the page's own origin in production. */
export function wsUrl(path: string): string {
  const base = API_URL || window.location.origin;
  return `${base.replace(/^http/, "ws")}${path}`;
}

export type SessionSnapshot = {
  session_id: string;
  messages: { id: string; role: "user" | "assistant"; text: string; channel: string | null; interrupted: boolean }[];
  customer: { id: string; name: string; tier: string; company: string | null } | null;
  verification: { verified: boolean; awaiting: string | null };
  pending_confirm: { interrupt_id: string; action: string; params: Record<string, unknown>; summary: string }[];
  chaos: ChaosFlags;
};

async function json<T>(res: Response): Promise<T> {
  if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
  return (await res.json()) as T;
}

export const api = {
  health: () => fetch(`${API_URL}/healthz`).then((r) => json<Record<string, unknown>>(r)),
  personas: () => fetch(`${API_URL}/v1/demo/personas`).then((r) => json<Persona[]>(r)),
  session: (id: string) => fetch(`${API_URL}/v1/sessions/${id}`).then((r) => json<SessionSnapshot>(r)),
  setChaos: (id: string, flags: Partial<ChaosFlags>) =>
    fetch(`${API_URL}/v1/sessions/${id}/chaos`, {
      method: "PUT",
      headers: { "content-type": "application/json" },
      body: JSON.stringify(flags),
    }).then((r) => json<ChaosFlags>(r)),
};
