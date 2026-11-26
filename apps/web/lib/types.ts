import type { UIMessage } from "ai";

/** Data parts streamed by the brain (AI SDK v7 `data-*` parts). Mirrors services/api/app/obs/events.py. */
export type StepData = { node: string; label: string; status: "running" | "done" | "error" | "waiting" };

export type Hit = {
  id: string;
  doc_id: string;
  doc_title: string;
  section_path: string;
  tiers: string[];
  rrf: number;
  dense_rank: number | null;
  fts_rank: number | null;
  rerank: number;
  snippet: string;
};

export type RetrievalData = {
  query: string;
  tiers: string[];
  mode: "hybrid" | "keyword" | "unavailable";
  candidates: number;
  top_score: number;
  hits: Hit[];
};

export type GuardrailData = {
  kind: "injection" | "scope" | "retrieval" | "grounding";
  verdict: string;
  score?: number;
  decision?: string;
  top_score?: number;
  answerable?: number | null;
  supported?: number | null;
  contradicts?: number | null;
  buffered?: boolean;
  regenerated?: boolean;
  thresholds?: Record<string, number>;
  threshold?: number;
};

export type ConfirmData = {
  interrupt_id: string;
  action: string;
  params: Record<string, unknown>;
  summary: string;
};

export type EscalationData = {
  ticket_id?: string;
  priority?: string;
  eta?: string;
  reason: string;
  error?: string;
  updated?: boolean; // an existing ticket got the new message instead of a second ticket being opened
  raised?: boolean;
};

export type EligibilityData = {
  action: string;
  eligible: boolean;
  reason: string;
  params: Record<string, unknown>;
  summary: string;
  policy_refs: string[];
  already_completed?: string;
};

export type JudgmentData = {
  source: "decision-1" | "llm-fallback" | "heuristic";
  latency_ms: number;
  injection: number;
  topic: string;
  topic_p: Record<string, number>;
  user_act: string;
  user_act_p: Record<string, number>;
  intent: string;
  intent_p: Record<string, number>;
  frustration: number;
  approves: number | null;
  route: string;
  thresholds: Record<string, number>;
};

export type SpanData = {
  id: string;
  name: string;
  kind: "llm" | "decision" | "tool" | "node" | "retrieval";
  start_ms: number;
  duration_ms: number;
  status: "ok" | "error";
  attrs: Record<string, unknown>;
};

export type PlanData = {
  source: "playbook" | "planner";
  intent: string | null;
  tools: string[];
  query: string;
  action: string | null;
  reason: string;
};

export type FallbackData = { role: string; from: string; to: string | null; reason: string };

export type VoiceMetricData = {
  kind: "voice_turn";
  role: "user" | "assistant";
  interrupted: boolean;
  text: string;
  metrics: Record<string, number>;
};

export type SupportDataParts = {
  step: StepData;
  retrieval: RetrievalData;
  guardrail: GuardrailData;
  confirm: ConfirmData;
  escalation: EscalationData;
  eligibility: EligibilityData;
  judgment: JudgmentData;
  span: SpanData;
  plan: PlanData;
  fallback: FallbackData;
  metric: VoiceMetricData;
};

export type Usage = {
  input_tokens: number;
  output_tokens: number;
  cached_tokens: number;
  cost_usd: number;
  llm_calls: number;
  decision_calls: number;
  tool_calls: number;
  errors: number;
  fallbacks: number;
  latency_ms: number;
  ttft_ms: number | null;
};

/** [used, limit] over the window. */
export type QuotaWindow = [number, number];

/** The API's client-side view of free-tier limits (see services/api/app/llm/quota.py). */
export type QuotaStatus = {
  tracked: { model: string; rpm: QuotaWindow; tpm: QuotaWindow; rpd: QuotaWindow; cooldown_s: number; rate_limited: number }[];
  cooling_down: Record<string, number>;
};

export type MessageMetadata = {
  turn_id?: string;
  channel?: "chat" | "voice";
  session_id?: string;
  usage?: Usage;
  quota?: QuotaStatus;
  interrupted?: boolean;
};

export type SupportMessage = UIMessage<MessageMetadata, SupportDataParts>;

export type Persona = {
  name: string;
  company: string | null;
  tier: string;
  email: string;
  account_number: string;
  code: string;
  scenario: string;
};

export type ChaosFlags = {
  tool_timeout: boolean;
  tool_error: boolean;
  llm_429: boolean;
  llm_timeout: boolean;
  rag_down: boolean;
  decision_down: boolean;
};
