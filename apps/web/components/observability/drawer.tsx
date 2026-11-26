"use client";

import { Activity, X } from "lucide-react";
import { useMemo, useState } from "react";
import { type Turn, useObs } from "@/lib/store";
import type { SpanData } from "@/lib/types";

const TABS = ["Trace", "Decisions", "Retrieval", "Metrics", "Events"] as const;
type Tab = (typeof TABS)[number];

const KIND_COLOR: Record<string, string> = {
  decision: "bg-violet-500",
  llm: "bg-sky-500",
  tool: "bg-emerald-500",
  retrieval: "bg-amber-500",
  node: "bg-neutral-400",
};

export function ObservabilityDrawer({ open, onClose }: { open: boolean; onClose: () => void }) {
  const { turns, selectedTurn, select } = useObs();
  const [tab, setTab] = useState<Tab>("Trace");
  const turn = useMemo(
    () => turns.find((t) => t.key === selectedTurn) ?? turns.at(-1),
    [turns, selectedTurn],
  );

  return (
    <aside
      aria-label="Observability"
      className={`fixed inset-y-0 right-0 z-30 flex w-full max-w-[min(100%,520px)] flex-col border-l border-neutral-200 bg-white shadow-xl transition-transform dark:border-neutral-800 dark:bg-neutral-950 ${
        open ? "translate-x-0" : "translate-x-full"
      }`}
    >
      <header className="flex items-center gap-2 border-b border-neutral-200 px-4 py-3 dark:border-neutral-800">
        <Activity className="h-4 w-4 text-indigo-500" />
        <h2 className="text-sm font-semibold">Observability</h2>
        <select
          className="ml-auto max-w-[55%] truncate rounded border border-neutral-200 bg-transparent px-2 py-1 text-xs dark:border-neutral-700"
          value={turn?.key ?? ""}
          onChange={(e) => select(e.target.value || null)}
          aria-label="Turn"
        >
          {turns.length === 0 && <option value="">No turns yet</option>}
          {turns.map((t, i) => (
            <option key={t.key} value={t.key}>
              #{i + 1} {t.channel === "voice" ? "🎙" : "💬"} {t.userText.slice(0, 40) || "(confirmation)"}
            </option>
          ))}
        </select>
        <button type="button" onClick={onClose} className="rounded p-1 hover:bg-neutral-100 dark:hover:bg-neutral-800" aria-label="Close">
          <X className="h-4 w-4" />
        </button>
      </header>
      <nav className="flex gap-1 border-b border-neutral-200 px-2 dark:border-neutral-800">
        {TABS.map((t) => (
          <button
            key={t}
            type="button"
            onClick={() => setTab(t)}
            className={`border-b-2 px-3 py-2 text-xs font-medium ${
              tab === t ? "border-indigo-500 text-indigo-600 dark:text-indigo-300" : "border-transparent text-neutral-500"
            }`}
          >
            {t}
          </button>
        ))}
      </nav>
      <div className="min-h-0 flex-1 overflow-y-auto p-4 text-xs">
        {!turn ? (
          <p className="text-neutral-500">Send a message to see traces, decisions, retrieval scores, tokens and cost.</p>
        ) : tab === "Trace" ? (
          <TraceTab turn={turn} />
        ) : tab === "Decisions" ? (
          <DecisionsTab turn={turn} />
        ) : tab === "Retrieval" ? (
          <RetrievalTab turn={turn} />
        ) : tab === "Metrics" ? (
          <MetricsTab turn={turn} />
        ) : (
          <EventsTab />
        )}
      </div>
    </aside>
  );
}

function TraceTab({ turn }: { turn: Turn }) {
  const [picked, setPicked] = useState<SpanData | null>(null);
  const total = Math.max(1, turn.usage?.latency_ms ?? 0, ...turn.spans.map((s) => s.start_ms + s.duration_ms));
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap gap-3 text-[11px] text-neutral-500">
        {Object.entries(KIND_COLOR).slice(0, 4).map(([k, c]) => (
          <span key={k} className="inline-flex items-center gap-1">
            <span className={`h-2 w-2 rounded-sm ${c}`} />
            {k}
          </span>
        ))}
        <span className="ml-auto">{Math.round(total)} ms total</span>
      </div>
      <ul className="space-y-1">
        {turn.spans.map((s) => (
          <li key={s.id}>
            <button type="button" onClick={() => setPicked(picked?.id === s.id ? null : s)} className="w-full text-left">
              <div className="flex items-center justify-between gap-2">
                <span className={`truncate ${s.status === "error" ? "text-rose-600" : ""}`}>
                  {s.name}
                  {s.attrs.fallback_from ? <span className="ml-1 text-amber-600">(fallback)</span> : null}
                </span>
                <span className="shrink-0 tabular-nums text-neutral-500">{Math.round(s.duration_ms)} ms</span>
              </div>
              <div className="relative mt-0.5 h-2 rounded bg-neutral-100 dark:bg-neutral-900">
                <div
                  className={`absolute h-2 rounded ${s.status === "error" ? "bg-rose-500" : (KIND_COLOR[s.kind] ?? "bg-neutral-400")}`}
                  style={{
                    left: `${(s.start_ms / total) * 100}%`,
                    width: `${Math.max(0.8, (s.duration_ms / total) * 100)}%`,
                  }}
                />
              </div>
            </button>
            {picked?.id === s.id && <SpanDetails span={s} />}
          </li>
        ))}
      </ul>
      {turn.fallbacks.length > 0 && (
        <div className="rounded border border-amber-200 bg-amber-50 p-2 dark:border-amber-500/30 dark:bg-amber-500/10">
          <div className="mb-1 font-medium">Failovers</div>
          {turn.fallbacks.map((f, i) => (
            <div key={i}>
              {f.role}: {f.from} → {f.to ?? "template"} · {f.reason}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

function SpanDetails({ span }: { span: SpanData }) {
  const messages = span.attrs["gen_ai.input.messages"] as { role: string; content: string }[] | undefined;
  const rest = Object.fromEntries(Object.entries(span.attrs).filter(([k]) => k !== "gen_ai.input.messages"));
  return (
    <div className="mt-1 space-y-2 rounded border border-neutral-200 p-2 dark:border-neutral-800">
      {messages && (
        <details>
          <summary className="cursor-pointer font-medium">Prompt ({messages.length} messages, PII-masked)</summary>
          <div className="mt-1 space-y-1">
            {messages.map((m, i) => (
              <div key={i} className="rounded bg-neutral-50 p-1.5 dark:bg-neutral-900">
                <div className="text-[10px] uppercase text-neutral-400">{m.role}</div>
                <pre className="whitespace-pre-wrap break-words text-[11px]">{m.content}</pre>
              </div>
            ))}
          </div>
        </details>
      )}
      <pre className="max-h-64 overflow-auto whitespace-pre-wrap break-words text-[11px]">{JSON.stringify(rest, null, 2)}</pre>
    </div>
  );
}

function Prob({ label, value, threshold }: { label: string; value: number; threshold?: number }) {
  return (
    <div className="space-y-0.5">
      <div className="flex justify-between">
        <span>{label}</span>
        <span className="tabular-nums text-neutral-500">{value.toFixed(3)}</span>
      </div>
      <div className="relative h-1.5 rounded bg-neutral-100 dark:bg-neutral-900">
        <div className="h-1.5 rounded bg-violet-500" style={{ width: `${Math.min(100, value * 100)}%` }} />
        {threshold !== undefined && (
          <div className="absolute -top-0.5 h-2.5 w-0.5 bg-rose-500" style={{ left: `${threshold * 100}%` }} title={`threshold ${threshold}`} />
        )}
      </div>
    </div>
  );
}

function DecisionsTab({ turn }: { turn: Turn }) {
  const j = turn.judgment;
  return (
    <div className="space-y-4">
      {!j ? (
        <p className="text-neutral-500">No judgment on this turn (confirmations resume the paused run directly).</p>
      ) : (
        <>
          <div className="text-neutral-500">
            Judge: <b className="text-neutral-800 dark:text-neutral-100">{j.source}</b> · {Math.round(j.latency_ms)} ms ·
            route → <b className="text-neutral-800 dark:text-neutral-100">{j.route}</b>
          </div>
          <section className="space-y-1.5">
            <h3 className="font-semibold">Guardrails</h3>
            <Prob label="prompt injection" value={j.injection} threshold={j.thresholds.injection} />
            <Prob label="off-topic" value={j.topic_p.off_topic ?? 0} threshold={j.thresholds.off_topic} />
            <Prob label="wants a human" value={j.user_act_p.wants_human ?? 0} threshold={j.thresholds.human} />
            <Prob label="frustration (0–4 → 0–1)" value={j.frustration / 4} threshold={0.75} />
            {j.approves !== null && <Prob label="approves pending action" value={j.approves} threshold={0.7} />}
          </section>
          <section className="space-y-1.5">
            <h3 className="font-semibold">Intent · {j.intent}</h3>
            {Object.entries(j.intent_p)
              .sort((a, b) => b[1] - a[1])
              .slice(0, 5)
              .map(([k, v]) => (
                <Prob key={k} label={k} value={v} threshold={j.thresholds.intent} />
              ))}
          </section>
          <section className="space-y-1.5">
            <h3 className="font-semibold">User act · {j.user_act}</h3>
            {Object.entries(j.user_act_p)
              .sort((a, b) => b[1] - a[1])
              .slice(0, 4)
              .map(([k, v]) => (
                <Prob key={k} label={k} value={v} />
              ))}
          </section>
        </>
      )}
      {turn.plan && (
        <section className="space-y-1">
          <h3 className="font-semibold">Plan ({turn.plan.source})</h3>
          <div>tools: {turn.plan.tools.join(", ") || "none"}</div>
          {turn.plan.action && <div>action: {turn.plan.action}</div>}
          <div className="text-neutral-500">{turn.plan.reason}</div>
        </section>
      )}
      {turn.guardrails.length > 0 && (
        <section>
          <h3 className="mb-1 font-semibold">Gate verdicts</h3>
          <pre className="whitespace-pre-wrap break-words text-[11px]">{JSON.stringify(turn.guardrails, null, 2)}</pre>
        </section>
      )}
    </div>
  );
}

function RetrievalTab({ turn }: { turn: Turn }) {
  const r = turn.retrieval;
  if (!r) return <p className="text-neutral-500">No policy search on this turn.</p>;
  const gate = turn.guardrails.find((g) => g.kind === "retrieval");
  return (
    <div className="space-y-3">
      <div>
        <div className="text-neutral-500">query</div>
        <div className="font-medium">{r.query}</div>
      </div>
      <div className="flex flex-wrap gap-3 text-neutral-500">
        <span>mode: {r.mode}</span>
        <span>tiers: {r.tiers.join(", ")}</span>
        <span>candidates: {r.candidates}</span>
        {gate && <span>gate: <b className="text-neutral-800 dark:text-neutral-100">{gate.verdict}</b></span>}
      </div>
      <table className="w-full text-left">
        <thead className="text-neutral-400">
          <tr>
            <th className="py-1 font-normal">#</th>
            <th className="font-normal">section</th>
            <th className="font-normal">dense</th>
            <th className="font-normal">fts</th>
            <th className="font-normal">rrf</th>
            <th className="font-normal">rerank</th>
          </tr>
        </thead>
        <tbody>
          {r.hits.map((h, i) => (
            <tr key={h.id} className="border-t border-neutral-100 align-top dark:border-neutral-900">
              <td className="py-1">{i + 1}</td>
              <td className="pr-2">
                {h.section_path.split(" › ").slice(-1)[0]}
                <div className="text-[10px] text-neutral-400">{h.tiers.join(", ")}</div>
              </td>
              <td>{h.dense_rank ?? "–"}</td>
              <td>{h.fts_rank ?? "–"}</td>
              <td className="tabular-nums">{h.rrf.toFixed(4)}</td>
              <td className="tabular-nums font-medium">{h.rerank.toFixed(3)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {gate && (
        <div className="space-y-1.5">
          <Prob label="top rerank (sigmoid)" value={gate.top_score ?? 0} threshold={gate.thresholds?.rerank_low} />
          {typeof gate.answerable === "number" && (
            <Prob label="answerable (Decision 1)" value={gate.answerable} threshold={gate.thresholds?.answerable} />
          )}
        </div>
      )}
    </div>
  );
}

const compact = (n: number) => (n >= 1000 ? `${(n / 1000).toFixed(n >= 10_000 ? 0 : 1)}K` : String(n));

function QuotaBar({ label, window: [used, limit] }: { label: string; window: [number, number] }) {
  const pct = limit > 0 ? Math.min(100, (used / limit) * 100) : 0;
  const tone = pct >= 90 ? "bg-rose-500" : pct >= 70 ? "bg-amber-500" : "bg-emerald-500";
  return (
    <div className="grid grid-cols-[6.5rem_1fr_5.5rem] items-center gap-2">
      <span className="text-neutral-500">{label}</span>
      <div className="h-1.5 rounded bg-neutral-100 dark:bg-neutral-900">
        <div className={`h-1.5 rounded ${tone}`} style={{ width: `${pct}%` }} />
      </div>
      <span className="text-right tabular-nums">
        {compact(used)} / {compact(limit)}
      </span>
    </div>
  );
}

function QuotaSection() {
  const quota = useObs((s) => s.quota);
  const cooling = Object.entries(quota?.cooling_down ?? {});
  return (
    <section>
      <h3 className="mb-1 font-semibold">Free-tier quota (this API instance)</h3>
      {!quota || quota.tracked.length === 0 ? (
        <p className="text-neutral-500">No Decision 1 calls yet.</p>
      ) : (
        quota.tracked.map((q) => (
          <div key={q.model} className="space-y-1">
            <div className="text-neutral-500">
              {q.model}
              {q.cooldown_s > 0 ? ` · paused ${Math.ceil(q.cooldown_s)} s after a 429` : ""}
            </div>
            <QuotaBar label="tokens / min" window={q.tpm} />
            <QuotaBar label="requests / min" window={q.rpm} />
            <QuotaBar label="requests / day" window={q.rpd} />
          </div>
        ))
      )}
      {cooling.map(([label, seconds]) => (
        <p key={label} className="mt-1 text-amber-600 dark:text-amber-400">
          {label} answered 429 · skipped for {Math.ceil(seconds)} s
        </p>
      ))}
      <p className="mt-1 text-neutral-500">
        Above 90% of a limit, turns use the fallback judge instead of risking a 429; grounding checks yield at 70%.
      </p>
    </section>
  );
}

function MetricsTab({ turn }: { turn: Turn }) {
  const { turns, voiceMetrics } = useObs();
  const u = turn.usage;
  const session = turns.reduce(
    (acc, t) => ({
      cost: acc.cost + (t.usage?.cost_usd ?? 0),
      tokens: acc.tokens + (t.usage ? t.usage.input_tokens + t.usage.output_tokens : 0),
      turns: acc.turns + 1,
    }),
    { cost: 0, tokens: 0, turns: 0 },
  );
  const rows: [string, string][] = u
    ? [
        ["latency", `${Math.round(u.latency_ms)} ms`],
        ["time to first text", u.ttft_ms ? `${Math.round(u.ttft_ms)} ms` : "–"],
        ["input / output tokens", `${u.input_tokens} / ${u.output_tokens}`],
        ["cached input tokens", String(u.cached_tokens)],
        ["LLM / Decision / tool calls", `${u.llm_calls} / ${u.decision_calls} / ${u.tool_calls}`],
        ["errors · failovers", `${u.errors} · ${u.fallbacks}`],
        ["est. cost (list price)", `$${u.cost_usd.toFixed(5)}`],
      ]
    : [];
  return (
    <div className="space-y-4">
      <section>
        <h3 className="mb-1 font-semibold">This turn</h3>
        {rows.length === 0 ? (
          <p className="text-neutral-500">Turn still running…</p>
        ) : (
          <dl className="grid grid-cols-2 gap-x-3 gap-y-1">
            {rows.map(([k, v]) => (
              <div key={k} className="contents">
                <dt className="text-neutral-500">{k}</dt>
                <dd className="text-right tabular-nums">{v}</dd>
              </div>
            ))}
          </dl>
        )}
      </section>
      <section>
        <h3 className="mb-1 font-semibold">Session</h3>
        <div>
          {session.turns} turns · {session.tokens} tokens · est. ${session.cost.toFixed(5)} at list price
        </div>
        <p className="mt-1 text-neutral-500">Billed $0: Gemini and Groq free tiers.</p>
      </section>
      <QuotaSection />
      <section>
        <h3 className="mb-1 font-semibold">Voice pipeline</h3>
        {voiceMetrics.length === 0 ? (
          <p className="text-neutral-500">No voice turns yet.</p>
        ) : (
          <ul className="space-y-1.5">
            {voiceMetrics.slice(-8).map((m, i) => (
              <li key={i} className="rounded border border-neutral-100 p-1.5 dark:border-neutral-900">
                <div className="flex justify-between">
                  <span>
                    {m.role}
                    {m.interrupted ? " · interrupted" : ""}
                  </span>
                  <span className="truncate pl-2 text-neutral-400">{m.text.slice(0, 40)}</span>
                </div>
                <div className="text-neutral-500">
                  {Object.entries(m.metrics)
                    .filter(([, v]) => typeof v === "number")
                    .map(([k, v]) => `${k}=${Math.round((v as number) * 1000)}ms`)
                    .join(" · ") || "no timing"}
                </div>
              </li>
            ))}
          </ul>
        )}
      </section>
    </div>
  );
}

function EventsTab() {
  const events = useObs((s) => s.events);
  return (
    <ul className="space-y-1 font-mono text-[10px]">
      {events
        .slice(-150)
        .reverse()
        .map((e, i) => (
          <li key={i} className="break-words border-b border-neutral-100 pb-1 dark:border-neutral-900">
            <span className="text-neutral-400">{new Date(e.at).toLocaleTimeString()}</span>{" "}
            <span className="text-indigo-600 dark:text-indigo-300">{e.type}</span>{" "}
            {JSON.stringify(e.data).slice(0, 220)}
          </li>
        ))}
    </ul>
  );
}
