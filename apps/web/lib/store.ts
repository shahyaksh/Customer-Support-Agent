"use client";

import { create } from "zustand";
import type {
  FallbackData,
  GuardrailData,
  JudgmentData,
  MessageMetadata,
  PlanData,
  QuotaStatus,
  RetrievalData,
  SpanData,
  Usage,
  VoiceMetricData,
} from "./types";

export type Turn = {
  key: string;
  userText: string;
  channel: "chat" | "voice";
  startedAt: number;
  spans: SpanData[];
  judgment?: JudgmentData;
  plan?: PlanData;
  retrieval?: RetrievalData;
  guardrails: GuardrailData[];
  fallbacks: FallbackData[];
  usage?: Usage;
  turnId?: string;
};

export type LoggedEvent = { at: number; type: string; data: unknown };

type ObsState = {
  turns: Turn[];
  quota?: QuotaStatus;
  voiceMetrics: (VoiceMetricData & { at: number })[];
  events: LoggedEvent[];
  selectedTurn: string | null;
  beginTurn: (userText: string, channel: "chat" | "voice") => void;
  ingest: (part: { type: string; data?: unknown }) => void;
  finishTurn: (metadata: MessageMetadata | undefined) => void;
  select: (key: string | null) => void;
  reset: () => void;
};

const MAX_EVENTS = 400;

function patchCurrent(turns: Turn[], patch: (t: Turn) => Turn): Turn[] {
  if (turns.length === 0) return turns;
  const next = turns.slice();
  next[next.length - 1] = patch(next[next.length - 1]);
  return next;
}

export const useObs = create<ObsState>((set) => ({
  turns: [],
  voiceMetrics: [],
  events: [],
  selectedTurn: null,
  beginTurn: (userText, channel) =>
    set((s) => ({
      turns: [
        ...s.turns,
        { key: `t${Date.now()}`, userText, channel, startedAt: Date.now(), spans: [], guardrails: [], fallbacks: [] },
      ],
      selectedTurn: null,
    })),
  ingest: (part) =>
    set((s) => {
      const events = [...s.events, { at: Date.now(), type: part.type, data: part.data }].slice(-MAX_EVENTS);
      const d = part.data as never;
      switch (part.type) {
        case "data-span":
          return { events, turns: patchCurrent(s.turns, (t) => ({ ...t, spans: [...t.spans, d] })) };
        case "data-judgment":
          return { events, turns: patchCurrent(s.turns, (t) => ({ ...t, judgment: d })) };
        case "data-plan":
          return { events, turns: patchCurrent(s.turns, (t) => ({ ...t, plan: d })) };
        case "data-retrieval":
          return { events, turns: patchCurrent(s.turns, (t) => ({ ...t, retrieval: d })) };
        case "data-guardrail":
          return { events, turns: patchCurrent(s.turns, (t) => ({ ...t, guardrails: [...t.guardrails, d] })) };
        case "data-fallback":
          return { events, turns: patchCurrent(s.turns, (t) => ({ ...t, fallbacks: [...t.fallbacks, d] })) };
        case "data-metric":
          return { events, voiceMetrics: [...s.voiceMetrics, { ...(d as VoiceMetricData), at: Date.now() }] };
        default:
          return { events };
      }
    }),
  finishTurn: (metadata) =>
    set((s) => ({
      turns: patchCurrent(s.turns, (t) => ({ ...t, usage: metadata?.usage ?? t.usage, turnId: metadata?.turn_id })),
      quota: metadata?.quota ?? s.quota,
    })),
  select: (key) => set({ selectedTurn: key }),
  reset: () => set({ turns: [], voiceMetrics: [], events: [], selectedTurn: null }),
}));
