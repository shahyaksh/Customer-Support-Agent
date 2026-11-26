"use client";

import { Mic, User } from "lucide-react";
import { useState } from "react";
import type {
  ConfirmData,
  EligibilityData,
  EscalationData,
  GuardrailData,
  RetrievalData,
  StepData,
  SupportMessage,
} from "@/lib/types";
import { Markdown } from "./markdown";
import {
  ConfirmCard,
  EligibilityLine,
  EscalationCard,
  GuardrailBadges,
  Sources,
  StepTimeline,
  ToolCard,
  type ToolPartView,
} from "./parts";

type AnyPart = { type: string; [key: string]: unknown };

export function MessageView({
  message,
  isLast,
  busy,
  onDecide,
}: {
  message: SupportMessage;
  isLast: boolean;
  busy: boolean;
  onDecide: (approved: boolean) => void;
}) {
  const [cite, setCite] = useState<number | null>(null);
  const parts = message.parts as unknown as AnyPart[];
  const voice = message.metadata?.channel === "voice";

  if (message.role === "user") {
    const text = parts.filter((p) => p.type === "text").map((p) => String(p.text)).join("");
    return (
      <div className="flex justify-end gap-2">
        <div className="max-w-[85%] rounded-2xl rounded-br-sm bg-indigo-600 px-4 py-2 text-sm text-white">
          {voice && <Mic className="mb-0.5 mr-1 inline h-3.5 w-3.5 opacity-80" aria-label="spoken" />}
          {text}
        </div>
        <User className="mt-1 h-5 w-5 shrink-0 text-neutral-400" aria-hidden />
      </div>
    );
  }

  const steps = parts.filter((p) => p.type === "data-step").map((p) => p.data as StepData);
  const tools = parts.filter((p) => p.type === "dynamic-tool") as unknown as ToolPartView[];
  const text = parts.filter((p) => p.type === "text").map((p) => String(p.text)).join("");
  const retrieval = parts.filter((p) => p.type === "data-retrieval").map((p) => p.data as RetrievalData).at(-1);
  const guardrails = parts.filter((p) => p.type === "data-guardrail").map((p) => p.data as GuardrailData);
  const eligibility = parts.filter((p) => p.type === "data-eligibility").map((p) => p.data as EligibilityData).at(-1);
  const confirm = parts.filter((p) => p.type === "data-confirm").map((p) => p.data as ConfirmData).at(-1);
  const escalation = parts.filter((p) => p.type === "data-escalation").map((p) => p.data as EscalationData).at(-1);

  return (
    <div className="flex gap-2">
      <div className="mt-1 flex h-6 w-6 shrink-0 items-center justify-center rounded-full bg-gradient-to-br from-indigo-500 to-sky-500 text-[10px] font-bold text-white">
        A
      </div>
      <div className="min-w-0 max-w-[92%] flex-1 space-y-2">
        <StepTimeline steps={steps} />
        {tools.length > 0 && (
          <div className="space-y-1.5">
            {tools.map((t) => (
              <ToolCard key={t.toolCallId} part={t} />
            ))}
          </div>
        )}
        {eligibility && <EligibilityLine e={eligibility} />}
        {text && (
          <div className="rounded-2xl rounded-tl-sm bg-white px-4 py-3 text-sm shadow-sm ring-1 ring-neutral-200 dark:bg-neutral-900 dark:ring-neutral-800">
            {voice && <Mic className="mb-1 h-3.5 w-3.5 text-neutral-400" aria-label="spoken reply" />}
            <Markdown text={text} onCite={(n) => setCite(cite === n ? null : n)} />
            {message.metadata?.interrupted && (
              <div className="mt-1 text-[11px] italic text-neutral-400">interrupted by the caller</div>
            )}
          </div>
        )}
        {retrieval && <Sources retrieval={retrieval} highlight={cite} />}
        <GuardrailBadges guardrails={guardrails} />
        {confirm && <ConfirmCard data={confirm} active={isLast && !busy} onDecide={onDecide} />}
        {escalation && <EscalationCard data={escalation} />}
      </div>
    </div>
  );
}
