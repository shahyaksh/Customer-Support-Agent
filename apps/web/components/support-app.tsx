"use client";

import { useChat } from "@ai-sdk/react";
import { DefaultChatTransport, readUIMessageStream, type UIMessageChunk } from "ai";
import { Activity, Mic, RotateCcw, SendHorizontal } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { MessageView } from "@/components/chat/message-view";
import { ChaosMenu } from "@/components/demo/chaos-menu";
import { PersonasMenu } from "@/components/demo/personas";
import { ObservabilityDrawer } from "@/components/observability/drawer";
import { VoiceDock } from "@/components/voice/voice-dock";
import { api, API_URL, type SessionSnapshot } from "@/lib/api";
import { useSessionId } from "@/lib/session";
import { useObs } from "@/lib/store";
import type { SupportMessage } from "@/lib/types";

const SUGGESTIONS = [
  "We had an outage last week. Are we owed service credits?",
  "Can I get a refund for this month's charge?",
  "Our contract expired. Do we still have SSO?",
  "What plans do you offer?",
  "What's the weather in Boston?",
];

export function SupportApp() {
  const [sessionId, resetSession] = useSessionId();
  if (!sessionId) return <div className="min-h-dvh" />;
  return (
    <Conversation
      key={sessionId}
      sessionId={sessionId}
      onNewSession={() => {
        useObs.getState().reset();
        resetSession();
      }}
    />
  );
}

function toUIMessages(snapshot: SessionSnapshot): SupportMessage[] {
  const messages: SupportMessage[] = snapshot.messages.map((m) => ({
    id: m.id,
    role: m.role,
    parts: [{ type: "text", text: m.text }],
    metadata: { channel: (m.channel as "chat" | "voice" | null) ?? "chat", interrupted: m.interrupted },
  }));
  for (const pending of snapshot.pending_confirm) {
    messages.push({
      id: `confirm-${pending.interrupt_id}`,
      role: "assistant",
      parts: [{ type: "data-confirm", id: pending.interrupt_id, data: pending }],
      metadata: { channel: "chat" },
    });
  }
  return messages;
}

function Conversation({ sessionId, onNewSession }: { sessionId: string; onNewSession: () => void }) {
  const [drawerOpen, setDrawerOpen] = useState(false);
  const [voiceOn, setVoiceOn] = useState(false);
  const [input, setInput] = useState("");
  const [apiUp, setApiUp] = useState<boolean | null>(null);
  const bottom = useRef<HTMLDivElement>(null);

  const transport = useMemo(
    () =>
      new DefaultChatTransport<SupportMessage>({
        api: `${API_URL}/v1/chat`,
        prepareSendMessagesRequest: ({ messages, body }) => {
          const last = messages.at(-1);
          const text =
            last?.parts.map((p) => (p.type === "text" ? p.text : "")).join("") ?? "";
          return { body: { session_id: sessionId, text, message_id: last?.id, ...(body ?? {}) } };
        },
      }),
    [sessionId],
  );

  const { messages, sendMessage, setMessages, status, error, clearError } = useChat<SupportMessage>({
    id: sessionId,
    transport,
    onData: (part) => useObs.getState().ingest(part as { type: string; data?: unknown }),
    onFinish: ({ message }) => useObs.getState().finishTurn(message.metadata),
  });
  const busy = status === "submitted" || status === "streaming";

  useEffect(() => {
    api.health().then(() => setApiUp(true)).catch(() => setApiUp(false)); // also wakes a scaled-down API
    api
      .session(sessionId)
      .then((s) => s.messages.length && setMessages(toUIMessages(s)))
      .catch(() => undefined);
  }, [sessionId, setMessages]);

  useEffect(() => {
    // Block body on purpose: Chromium's scrollIntoView() now returns a Promise, and an effect must not return one.
    void bottom.current?.scrollIntoView({ behavior: "smooth", block: "end" });
  }, [messages]);

  const send = (text: string) => {
    const trimmed = text.trim();
    if (!trimmed || busy) return;
    clearError();
    useObs.getState().beginTurn(trimmed, "chat");
    void sendMessage({ text: trimmed });
    setInput("");
  };

  const decide = (approved: boolean) => {
    const text = approved ? "Yes, please go ahead." : "No, please don't do that.";
    useObs.getState().beginTurn(text, "chat");
    void sendMessage({ text }, { body: { resume: { approved } } });
  };

  // ── voice bridge: brain parts arriving on the voice socket become messages in the same list ──
  const voiceController = useRef<ReadableStreamDefaultController<UIMessageChunk> | null>(null);
  const voiceReplyId = useRef<string | null>(null); // the reply the controller is assembling
  const messagesRef = useRef(messages);
  const droppedReplies = useRef(new Set<string>()); // replies of turns the caller talked over
  const mergeNextUtterance = useRef(false);
  useEffect(() => {
    messagesRef.current = messages;
  }, [messages]);
  const upsert = useCallback(
    (message: SupportMessage) =>
      setMessages((prev) => {
        const i = prev.findIndex((m) => m.id === message.id);
        if (i === -1) return [...prev, message];
        const next = prev.slice();
        next[i] = message;
        return next;
      }),
    [setMessages],
  );
  const onVoicePart = useCallback(
    (part: UIMessageChunk) => {
      const store = useObs.getState();
      if (part.type.startsWith("data-")) store.ingest(part as { type: string; data?: unknown });
      if (part.type === "start") {
        voiceReplyId.current = part.messageId ?? null;
        voiceController.current?.close();
        const stream = new ReadableStream<UIMessageChunk>({
          start: (controller) => {
            voiceController.current = controller;
          },
        });
        void (async () => {
          for await (const message of readUIMessageStream<SupportMessage>({ stream })) {
            if (droppedReplies.current.has(message.id)) continue;
            upsert({ ...message, metadata: { ...(message.metadata ?? {}), channel: "voice" } });
          }
        })();
      }
      voiceController.current?.enqueue(part);
      if (part.type === "finish") {
        store.finishTurn(part.messageMetadata as SupportMessage["metadata"]);
        voiceController.current?.close();
        voiceController.current = null;
      }
    },
    [upsert],
  );
  const onUserUtterance = useCallback(
    (text: string) => {
      // If the caller kept talking over a turn the brain had started, it answers both utterances as one turn
      // (and stores them as one message), so show them as one bubble too.
      const last = messagesRef.current.at(-1);
      const merge = mergeNextUtterance.current && last?.role === "user" && last.metadata?.channel === "voice";
      mergeNextUtterance.current = false;
      const said = merge ? `${last.parts.map((p) => (p.type === "text" ? p.text : "")).join("")} ${text}` : text;
      useObs.getState().beginTurn(said, "voice");
      upsert({
        id: merge ? last.id : `voice-${crypto.randomUUID()}`,
        role: "user",
        parts: [{ type: "text", text: said }],
        metadata: { channel: "voice" },
      });
    },
    [upsert],
  );
  const onCutShort = useCallback(
    (replyId: string | null) => {
      mergeNextUtterance.current = true;
      if (!replyId) return;
      droppedReplies.current.add(replyId);
      if (voiceReplyId.current === replyId) {
        voiceController.current?.close();
        voiceController.current = null;
      }
      setMessages((prev) => prev.filter((m) => m.id !== replyId));
    },
    [setMessages],
  );
  const onInterrupted = useCallback(
    () =>
      setMessages((prev) => {
        const i = prev.findLastIndex((m) => m.role === "assistant");
        if (i === -1) return prev;
        const next = prev.slice();
        next[i] = { ...next[i], metadata: { ...(next[i].metadata ?? {}), interrupted: true } };
        return next;
      }),
    [setMessages],
  );

  return (
    <div className="flex min-h-dvh flex-col bg-neutral-50 text-neutral-900 dark:bg-neutral-950 dark:text-neutral-100">
      <header className="sticky top-0 z-20 border-b border-neutral-200 bg-white/90 backdrop-blur dark:border-neutral-800 dark:bg-neutral-950/90">
        <div className="mx-auto flex max-w-3xl flex-wrap items-center gap-2 px-4 py-2.5">
          <div className="flex items-center gap-2">
            <div className="flex h-7 w-7 items-center justify-center rounded-lg bg-gradient-to-br from-indigo-500 to-sky-500 text-xs font-bold text-white">
              A
            </div>
            <div>
              <h1 className="text-sm font-semibold leading-tight">Acme Cloud Support</h1>
              <p className="flex items-center gap-1 text-[11px] text-neutral-500">
                <span className={`h-1.5 w-1.5 rounded-full ${apiUp === null ? "bg-amber-400" : apiUp ? "bg-emerald-500" : "bg-rose-500"}`} />
                {apiUp === false ? "agent offline" : "chat + voice agent"}
              </p>
            </div>
          </div>
          <div className="ml-auto flex flex-wrap items-center gap-1.5">
            <PersonasMenu onUse={(text) => setInput(text)} />
            <ChaosMenu sessionId={sessionId} />
            <button
              type="button"
              onClick={() => setDrawerOpen((o) => !o)}
              className="inline-flex items-center gap-1.5 rounded-md border border-neutral-200 px-2.5 py-1.5 text-xs hover:bg-neutral-50 dark:border-neutral-800 dark:hover:bg-neutral-900"
            >
              <Activity className="h-3.5 w-3.5" /> Observability
            </button>
            <button
              type="button"
              onClick={onNewSession}
              className="rounded-md border border-neutral-200 p-1.5 hover:bg-neutral-50 dark:border-neutral-800 dark:hover:bg-neutral-900"
              aria-label="New conversation"
              title="New conversation"
            >
              <RotateCcw className="h-3.5 w-3.5" />
            </button>
          </div>
        </div>
      </header>

      <main className="mx-auto flex w-full max-w-3xl flex-1 flex-col gap-4 px-4 py-6">
        {messages.length === 0 && (
          <section className="space-y-3 py-8 text-center">
            <h2 className="text-lg font-semibold">How can we help?</h2>
            <p className="mx-auto max-w-md text-sm text-neutral-500">
              Ask about service credits, refunds, contracts or security, by text or voice. Use a demo account
              when the agent asks you to verify your identity.
            </p>
            <div className="flex flex-wrap justify-center gap-2 pt-2">
              {SUGGESTIONS.map((s) => (
                <button
                  key={s}
                  type="button"
                  onClick={() => send(s)}
                  className="rounded-full border border-neutral-200 bg-white px-3 py-1.5 text-xs hover:border-indigo-300 dark:border-neutral-800 dark:bg-neutral-900"
                >
                  {s}
                </button>
              ))}
            </div>
          </section>
        )}
        {messages.map((m, i) => (
          <MessageView key={m.id} message={m} isLast={i === messages.length - 1} busy={busy} onDecide={decide} />
        ))}
        {status === "submitted" && <div className="pl-8 text-xs text-neutral-400">Agent is thinking…</div>}
        {error && (
          <div className="rounded-lg border border-rose-200 bg-rose-50 p-3 text-xs text-rose-800 dark:border-rose-500/30 dark:bg-rose-500/10 dark:text-rose-200">
            The connection to the agent dropped ({error.message}). Your conversation is saved; send your message again.
          </div>
        )}
        <div ref={bottom} />
      </main>

      <footer className="sticky bottom-0 z-10 border-t border-neutral-200 bg-white/95 backdrop-blur dark:border-neutral-800 dark:bg-neutral-950/95">
        <div className="mx-auto max-w-3xl space-y-2 px-4 py-3">
          {voiceOn && (
            <VoiceDock
              sessionId={sessionId}
              onClose={() => setVoiceOn(false)}
              onPart={onVoicePart}
              onUserUtterance={onUserUtterance}
              onInterrupted={onInterrupted}
              onCutShort={onCutShort}
            />
          )}
          <form
            onSubmit={(e) => {
              e.preventDefault();
              send(input);
            }}
            className="flex items-end gap-2"
          >
            <button
              type="button"
              onClick={() => setVoiceOn((v) => !v)}
              className={`rounded-full p-2.5 ${voiceOn ? "bg-rose-600 text-white" : "border border-neutral-200 dark:border-neutral-800"}`}
              aria-label={voiceOn ? "End voice" : "Start voice"}
              title={voiceOn ? "End voice" : "Talk to the agent"}
            >
              <Mic className="h-4 w-4" />
            </button>
            <textarea
              value={input}
              onChange={(e) => setInput(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  send(input);
                }
              }}
              rows={1}
              placeholder="Type a message…"
              className="max-h-32 min-h-10 flex-1 resize-none rounded-xl border border-neutral-200 bg-white px-3 py-2.5 text-sm outline-none focus:border-indigo-400 dark:border-neutral-800 dark:bg-neutral-900"
            />
            <button
              type="submit"
              disabled={busy || !input.trim()}
              className="rounded-full bg-indigo-600 p-2.5 text-white disabled:opacity-40"
              aria-label="Send"
            >
              <SendHorizontal className="h-4 w-4" />
            </button>
          </form>
        </div>
      </footer>

      <ObservabilityDrawer open={drawerOpen} onClose={() => setDrawerOpen(false)} />
    </div>
  );
}
