"use client";

import {
  AlertTriangle,
  BadgeCheck,
  Check,
  ChevronDown,
  CircleDashed,
  FileText,
  Hourglass,
  LifeBuoy,
  Loader2,
  RotateCw,
  ShieldAlert,
  ShieldCheck,
  Wrench,
  X,
} from "lucide-react";
import { useState } from "react";
import type { ConfirmData, EligibilityData, EscalationData, GuardrailData, RetrievalData, StepData } from "@/lib/types";

export function StepTimeline({ steps }: { steps: StepData[] }) {
  if (steps.length === 0) return null;
  return (
    <ol className="flex flex-wrap items-center gap-1.5 text-[11px]" aria-label="Agent steps">
      {steps.map((s, i) => (
        <li
          key={i}
          className={`inline-flex items-center gap-1 rounded-full border px-2 py-0.5 ${
            s.status === "error"
              ? "border-rose-300 text-rose-700 dark:border-rose-500/40 dark:text-rose-300"
              : s.status === "running"
                ? "border-indigo-300 text-indigo-700 dark:border-indigo-500/40 dark:text-indigo-300"
                : s.status === "waiting"
                  ? "border-amber-300 text-amber-700 dark:border-amber-500/40 dark:text-amber-300"
                  : "border-neutral-200 text-neutral-500 dark:border-neutral-700 dark:text-neutral-400"
          }`}
        >
          {s.status === "running" ? (
            <Loader2 className="h-3 w-3 animate-spin" />
          ) : s.status === "error" ? (
            <X className="h-3 w-3" />
          ) : s.status === "waiting" ? (
            <Hourglass className="h-3 w-3" />
          ) : (
            <Check className="h-3 w-3" />
          )}
          {s.label}
        </li>
      ))}
    </ol>
  );
}

export type ToolPartView = {
  toolCallId: string;
  toolName: string;
  title?: string;
  state: string;
  input?: unknown;
  output?: unknown;
  errorText?: string;
  preliminary?: boolean;
};

export function ToolCard({ part }: { part: ToolPartView }) {
  const [open, setOpen] = useState(false);
  const out = (part.output ?? {}) as Record<string, unknown>;
  const running = part.state !== "output-error" && (part.state !== "output-available" || part.preliminary);
  const retrying = running && out.status === "retrying";
  const failed = part.state === "output-error";
  return (
    <div
      className={`rounded-lg border text-xs ${
        failed
          ? "border-rose-200 bg-rose-50/60 dark:border-rose-500/30 dark:bg-rose-500/10"
          : "border-neutral-200 bg-white dark:border-neutral-800 dark:bg-neutral-900"
      }`}
    >
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        className="flex w-full items-center gap-2 px-3 py-2 text-left"
        aria-expanded={open}
      >
        {failed ? (
          <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-rose-500" />
        ) : retrying ? (
          <RotateCw className="h-3.5 w-3.5 shrink-0 animate-spin text-amber-500" />
        ) : running ? (
          <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin text-indigo-500" />
        ) : (
          <Wrench className="h-3.5 w-3.5 shrink-0 text-emerald-600" />
        )}
        <span className="font-medium">{part.title ?? part.toolName}</span>
        <code className="text-[10px] text-neutral-400">{part.toolName}</code>
        <span className="ml-auto text-neutral-500">
          {failed
            ? part.errorText
            : retrying
              ? `retrying (attempt ${String(out.attempt)})`
              : running
                ? "running…"
                : summarize(part.toolName, out)}
        </span>
        <ChevronDown className={`h-3.5 w-3.5 shrink-0 text-neutral-400 transition ${open ? "rotate-180" : ""}`} />
      </button>
      {open && (
        <div className="grid gap-2 border-t border-neutral-100 px-3 py-2 dark:border-neutral-800 sm:grid-cols-2">
          <Json label="input" value={part.input} />
          <Json label={failed ? "error" : "output"} value={failed ? part.errorText : part.output} />
        </div>
      )}
    </div>
  );
}

function summarize(tool: string, out: Record<string, unknown>): string {
  if (tool === "verify_identity") return String(out.status ?? "done").replace(/_/g, " ");
  if (tool === "get_subscription") return `${String(out.tier)} · ${String(out.status)}`;
  if (tool === "get_contract_status") return out.has_contract ? `${String(out.status)} · SLA ${String(out.sla_uptime)}%` : "no contract";
  if (tool === "get_incident_history") return `${(out.incidents as unknown[] | undefined)?.length ?? 0} incident(s)`;
  if (tool === "search_policies") return `${(out.hits as unknown[] | undefined)?.length ?? 0} sources · ${String(out.mode)}`;
  if (tool === "create_handoff_ticket") return `ticket ${String(out.ticket_id)}`;
  if (tool === "execute_action") return `${String(out.status).replace(/_/g, " ")} · ${String(out.reference_id)}`;
  return "done";
}

function Json({ label, value }: { label: string; value: unknown }) {
  return (
    <div className="min-w-0">
      <div className="mb-1 text-[10px] uppercase tracking-wide text-neutral-400">{label}</div>
      <pre className="max-h-48 overflow-auto rounded bg-neutral-50 p-2 text-[11px] leading-snug dark:bg-neutral-950">
        {typeof value === "string" ? value : JSON.stringify(value, null, 2)}
      </pre>
    </div>
  );
}

export function Sources({ retrieval, highlight }: { retrieval: RetrievalData; highlight: number | null }) {
  const [open, setOpen] = useState<number | null>(null);
  const shown = highlight ?? open;
  if (retrieval.hits.length === 0) return null;
  return (
    <div className="space-y-1.5">
      <div className="flex flex-wrap gap-1.5">
        {retrieval.hits.map((h, i) => (
          <button
            key={h.id}
            type="button"
            onClick={() => setOpen(open === i + 1 ? null : i + 1)}
            className={`inline-flex max-w-full items-center gap-1.5 rounded-md border px-2 py-1 text-[11px] ${
              shown === i + 1
                ? "border-indigo-300 bg-indigo-50 dark:border-indigo-500/40 dark:bg-indigo-500/10"
                : "border-neutral-200 dark:border-neutral-800"
            }`}
          >
            <span className="font-semibold text-indigo-600 dark:text-indigo-300">{i + 1}</span>
            <FileText className="h-3 w-3 shrink-0 text-neutral-400" />
            <span className="truncate">{h.section_path.split(" › ").slice(-1)[0]}</span>
            <span className="text-neutral-400">{h.rerank.toFixed(2)}</span>
          </button>
        ))}
      </div>
      {shown && retrieval.hits[shown - 1] && (
        <blockquote className="rounded-md border-l-2 border-indigo-400 bg-neutral-50 px-3 py-2 text-xs text-neutral-600 dark:bg-neutral-900 dark:text-neutral-300">
          <div className="mb-1 font-medium text-neutral-800 dark:text-neutral-100">
            {retrieval.hits[shown - 1].section_path}
          </div>
          {retrieval.hits[shown - 1].snippet}…
        </blockquote>
      )}
    </div>
  );
}

export function GuardrailBadges({ guardrails }: { guardrails: GuardrailData[] }) {
  if (guardrails.length === 0) return null;
  return (
    <div className="flex flex-wrap gap-1.5 text-[11px]">
      {guardrails.map((g, i) => {
        const bad = ["blocked", "off_topic", "escalate", "unsupported", "replaced_with_safe_reply"].includes(g.verdict);
        const Icon = bad ? ShieldAlert : ShieldCheck;
        const label =
          g.kind === "retrieval"
            ? `retrieval: ${g.verdict} (rerank ${fmt(g.top_score)}, answerable ${fmt(g.answerable)})`
            : g.kind === "grounding"
              ? `grounding: ${g.verdict} (${fmt(g.supported)})${g.regenerated ? " · regenerated" : ""}`
              : `${g.kind}: ${g.verdict} (${fmt(g.score)})`;
        return (
          <span
            key={i}
            className={`inline-flex items-center gap-1 rounded-full px-2 py-0.5 ${
              bad
                ? "bg-amber-50 text-amber-800 dark:bg-amber-500/10 dark:text-amber-200"
                : "bg-emerald-50 text-emerald-800 dark:bg-emerald-500/10 dark:text-emerald-200"
            }`}
          >
            <Icon className="h-3 w-3" />
            {label}
          </span>
        );
      })}
    </div>
  );
}

function fmt(v: number | null | undefined): string {
  return typeof v === "number" ? v.toFixed(2) : "n/a";
}

export function EligibilityLine({ e }: { e: EligibilityData }) {
  return (
    <div className="flex items-start gap-1.5 text-[11px] text-neutral-500">
      {e.eligible ? (
        <BadgeCheck className="mt-0.5 h-3.5 w-3.5 shrink-0 text-emerald-600" />
      ) : (
        <CircleDashed className="mt-0.5 h-3.5 w-3.5 shrink-0 text-neutral-400" />
      )}
      <span>
        Policy check · <code>{e.action}</code>: {e.eligible ? "eligible" : "not eligible"}. {e.reason}
        {e.already_completed ? ` Already done (${e.already_completed}).` : ""}
      </span>
    </div>
  );
}

export function ConfirmCard({
  data,
  active,
  onDecide,
}: {
  data: ConfirmData;
  active: boolean;
  onDecide: (approved: boolean) => void;
}) {
  return (
    <div className="rounded-lg border border-amber-300 bg-amber-50 p-3 text-sm dark:border-amber-500/40 dark:bg-amber-500/10">
      <div className="mb-1 text-[11px] font-semibold uppercase tracking-wide text-amber-700 dark:text-amber-300">
        Confirmation needed
      </div>
      <p className="mb-3">{data.summary}</p>
      <div className="flex gap-2">
        <button
          type="button"
          disabled={!active}
          onClick={() => onDecide(true)}
          className="rounded-md bg-emerald-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-emerald-700 disabled:opacity-40"
        >
          Approve
        </button>
        <button
          type="button"
          disabled={!active}
          onClick={() => onDecide(false)}
          className="rounded-md border border-neutral-300 px-3 py-1.5 text-xs font-medium hover:bg-white disabled:opacity-40 dark:border-neutral-700 dark:hover:bg-neutral-900"
        >
          Decline
        </button>
      </div>
    </div>
  );
}

export function EscalationCard({ data }: { data: EscalationData }) {
  return (
    <div className="flex items-start gap-2 rounded-lg border border-sky-200 bg-sky-50 p-3 text-xs dark:border-sky-500/30 dark:bg-sky-500/10">
      <LifeBuoy className="mt-0.5 h-4 w-4 shrink-0 text-sky-600" />
      <div>
        <div className="font-medium">
          {!data.ticket_id
            ? "Handoff failed"
            : data.updated
              ? `Ticket ${data.ticket_id} updated${data.raised ? " · raised to high priority" : ""}`
              : `Handed off to a human · ticket ${data.ticket_id}`}
        </div>
        <div className="text-neutral-500">
          {data.error ?? `${data.priority} priority · reply ${data.eta} · reason: ${data.reason.replace(/_/g, " ")}`}
        </div>
      </div>
    </div>
  );
}
