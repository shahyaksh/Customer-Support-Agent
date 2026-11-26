"use client";

import { Copy, Users } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { api } from "@/lib/api";
import type { Persona } from "@/lib/types";

export function PersonasMenu({ onUse }: { onUse: (text: string) => void }) {
  const [open, setOpen] = useState(false);
  const [personas, setPersonas] = useState<Persona[]>([]);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (open && personas.length === 0) api.personas().then(setPersonas).catch(() => setPersonas([]));
  }, [open, personas.length]);
  useEffect(() => {
    const close = (e: MouseEvent) => ref.current && !ref.current.contains(e.target as Node) && setOpen(false);
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, []);
  return (
    <div ref={ref} className="relative">
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        className="inline-flex items-center gap-1.5 rounded-md border border-neutral-200 px-2.5 py-1.5 text-xs hover:bg-neutral-50 dark:border-neutral-800 dark:hover:bg-neutral-900"
      >
        <Users className="h-3.5 w-3.5" /> Demo accounts
      </button>
      {open && (
        <div className="absolute right-0 z-40 mt-2 w-[min(92vw,380px)] space-y-2 rounded-lg border border-neutral-200 bg-white p-3 text-xs shadow-lg dark:border-neutral-800 dark:bg-neutral-950">
          <p className="text-neutral-500">
            Mock customers. Ask a question, then give the account number and the one-time code when asked.
          </p>
          {personas.map((p) => (
            <div key={p.account_number} className="rounded-md border border-neutral-100 p-2 dark:border-neutral-900">
              <div className="flex items-center justify-between">
                <span className="font-semibold">
                  {p.name} <span className="font-normal capitalize text-neutral-500">· {p.tier}</span>
                </span>
                <button
                  type="button"
                  onClick={() => {
                    onUse(`My account is ${p.account_number} and my code is ${p.code}`);
                    setOpen(false);
                  }}
                  className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-indigo-600 hover:bg-indigo-50 dark:text-indigo-300 dark:hover:bg-indigo-500/10"
                  title="Put credentials in the composer"
                >
                  <Copy className="h-3 w-3" /> use
                </button>
              </div>
              <div className="font-mono text-[11px] text-neutral-600 dark:text-neutral-300">
                {p.account_number} · code {p.code} · {p.email}
              </div>
              <div className="mt-0.5 text-neutral-500">{p.scenario}</div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
