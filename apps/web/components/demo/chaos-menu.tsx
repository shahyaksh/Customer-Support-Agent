"use client";

import { FlaskConical } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import type { ChaosFlags } from "@/lib/types";

const FLAGS: { key: keyof ChaosFlags; label: string; hint: string }[] = [
  { key: "tool_error", label: "Account services return 503", hint: "retries, then a graceful 'can't reach' reply" },
  { key: "tool_timeout", label: "Account services time out", hint: "per-tool timeout + retry" },
  { key: "llm_429", label: "Primary model rate-limited (429)", hint: "fails over to the next model" },
  { key: "llm_timeout", label: "Primary model times out", hint: "first-token timeout + failover" },
  { key: "rag_down", label: "Vector search down", hint: "keyword-only retrieval fallback" },
  { key: "decision_down", label: "Decisions API down", hint: "LLM classifier, then heuristics" },
];

export function ChaosMenu({ sessionId }: { sessionId: string }) {
  const [open, setOpen] = useState(false);
  const [flags, setFlags] = useState<Partial<ChaosFlags>>({});
  const ref = useRef<HTMLDivElement>(null);
  const active = Object.values(flags).filter(Boolean).length;
  useEffect(() => {
    const close = (e: MouseEvent) => ref.current && !ref.current.contains(e.target as Node) && setOpen(false);
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, []);
  useEffect(() => {
    setFlags({});
  }, [sessionId]);
  const toggle = async (key: keyof ChaosFlags) => {
    const next = { ...flags, [key]: !flags[key] };
    setFlags(next);
    try {
      setFlags(await api.setChaos(sessionId, { [key]: next[key] }));
    } catch {
      setFlags(flags);
    }
  };
  return (
    <div ref={ref} className="relative">
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        className={`inline-flex items-center gap-1.5 rounded-md border px-2.5 py-1.5 text-xs ${
          active
            ? "border-rose-300 bg-rose-50 text-rose-700 dark:border-rose-500/40 dark:bg-rose-500/10 dark:text-rose-200"
            : "border-neutral-200 hover:bg-neutral-50 dark:border-neutral-800 dark:hover:bg-neutral-900"
        }`}
      >
        <FlaskConical className="h-3.5 w-3.5" /> Chaos{active ? ` · ${active}` : ""}
      </button>
      {open && (
        <div className="absolute right-0 z-40 mt-2 w-[min(92vw,320px)] space-y-1 rounded-lg border border-neutral-200 bg-white p-2 text-xs shadow-lg dark:border-neutral-800 dark:bg-neutral-950">
          <p className="px-1 pb-1 text-neutral-500">Inject failures into this session to see the fallbacks.</p>
          {FLAGS.map((f) => (
            <label key={f.key} className="flex cursor-pointer items-start gap-2 rounded p-1.5 hover:bg-neutral-50 dark:hover:bg-neutral-900">
              <input type="checkbox" checked={!!flags[f.key]} onChange={() => toggle(f.key)} className="mt-0.5" />
              <span>
                <span className="font-medium">{f.label}</span>
                <span className="block text-neutral-500">{f.hint}</span>
              </span>
            </label>
          ))}
        </div>
      )}
    </div>
  );
}
