"use client";

import type { UIMessageChunk } from "ai";
import { Headphones, Loader2, Mic, MicOff, PhoneOff, Volume2 } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { API_URL } from "@/lib/api";
import { useObs } from "@/lib/store";

type Status = "connecting" | "connected" | "unconfigured" | "busy" | "error" | "ended" | "time_limit";
type AgentState = "listening" | "thinking" | "speaking";
type VoiceEvent = { type: string; [key: string]: unknown };
type ServerMessage =
  | { type: "status"; status: Status; mode?: string; detail?: string; max_seconds?: number }
  | { type: "part"; part: UIMessageChunk }
  | { type: "event"; event: VoiceEvent }
  | { type: "interrupted"; heard: string }
  | { type: "cut_short"; message_id: string | null };

const INPUT_RATE = 16000; // linear16 sent to Deepgram
const OUTPUT_RATE = 24000; // linear16 Aura-2 sends back
const DEFAULT_CALL_LIMIT_S = 600; // until the API says otherwise (its VOICE_MAX_SECONDS)
const FILLER = "One moment while I check that."; // the API speaks this while tools run (FILLER in app/voice.py)
const AGENT_BARS = 7;
const MIC_BARS = 5;

const mmss = (s: number) => `${Math.floor(s / 60)}:${String(Math.floor(s % 60)).padStart(2, "0")}`;

/** Centre-out order, so the loudest (lowest) band sits in the middle bar. */
function centreOut(n: number): number[] {
  const order = new Array<number>(n);
  const mid = Math.floor(n / 2);
  for (let band = 0; band < n; band++) order[mid + (band % 2 ? -1 : 1) * Math.ceil(band / 2)] = band;
  return order;
}

function drawBars(analyser: AnalyserNode, data: Uint8Array<ArrayBuffer>, bars: (HTMLSpanElement | null)[]) {
  analyser.getByteFrequencyData(data);
  const lo = 1;
  const hi = Math.min(data.length, 28); // ≈ 100 Hz – 5 kHz at 48 kHz / fftSize 256: the speech band
  const per = (hi - lo) / bars.length;
  const order = centreOut(bars.length);
  bars.forEach((el, i) => {
    if (!el) return;
    const band = order[i];
    const a = Math.floor(lo + band * per);
    const b = Math.max(a + 1, Math.floor(lo + (band + 1) * per));
    let sum = 0;
    for (let k = a; k < b; k++) sum += data[k];
    const level = sum / (b - a) / 255;
    el.style.transform = `scaleY(${Math.max(0.12, Math.min(1, level * 1.7))})`;
  });
}

/**
 * Live voice through the API's own pipeline at /v1/voice/ws (the Deepgram key never reaches the browser). The mic
 * streams up as 16 kHz PCM; the server runs Deepgram Flux (speech-to-text, turn-taking), the same brain and thread
 * as chat, and Deepgram Aura (text-to-speech). The agent's 24 kHz PCM is scheduled gaplessly and flushed the moment
 * the caller talks over it. The brain's UI parts (steps, tool cards, spans) arrive on the same socket for `onPart`.
 */
export function VoiceDock({
  sessionId,
  onClose,
  onPart,
  onUserUtterance,
  onInterrupted,
  onCutShort,
}: {
  sessionId: string;
  onClose: () => void;
  onPart: (part: UIMessageChunk) => void;
  onUserUtterance: (text: string) => void;
  onInterrupted?: (heard: string) => void;
  onCutShort?: (messageId: string | null) => void;
}) {
  const [status, setStatus] = useState<Status>("connecting");
  const [detail, setDetail] = useState("");
  const [mode, setMode] = useState<string | null>(null);
  const [limitS, setLimitS] = useState(DEFAULT_CALL_LIMIT_S);
  const [agentState, setAgentState] = useState<AgentState>("listening");
  const [caption, setCaption] = useState<{ who: "you" | "agent"; text: string } | null>(null);
  const [muted, setMuted] = useState(false);
  const [needsTap, setNeedsTap] = useState(false);
  const [elapsed, setElapsed] = useState(0);
  const [latency, setLatency] = useState<{ heard: number; answer: number } | null>(null);
  const agentBars = useRef<(HTMLSpanElement | null)[]>([]);
  const micBars = useRef<(HTMLSpanElement | null)[]>([]);
  const ctxRef = useRef<AudioContext | null>(null);
  const mutedRef = useRef(false);
  const handlers = useRef({ onPart, onUserUtterance, onInterrupted, onCutShort });

  useEffect(() => {
    handlers.current = { onPart, onUserUtterance, onInterrupted, onCutShort };
  });
  useEffect(() => {
    mutedRef.current = muted;
  }, [muted]);

  useEffect(() => {
    if (status !== "connected") return;
    const started = Date.now();
    const timer = setInterval(() => setElapsed((Date.now() - started) / 1000), 1000);
    return () => clearInterval(timer);
  }, [status]);

  useEffect(() => {
    let disposed = false;
    let ws: WebSocket | null = null;
    let stream: MediaStream | null = null;
    let raf = 0;
    const ctx = new AudioContext();
    ctxRef.current = ctx;
    const agentAnalyser = ctx.createAnalyser();
    const micAnalyser = ctx.createAnalyser();
    for (const a of [agentAnalyser, micAnalyser]) {
      a.fftSize = 256;
      a.smoothingTimeConstant = 0.55;
    }
    agentAnalyser.connect(ctx.destination);

    // ── playback: gapless scheduling, flushed instantly on barge-in ──
    const sources = new Set<AudioBufferSourceNode>();
    let playhead = 0;
    let carry: Uint8Array | null = null;
    const flush = () => {
      for (const source of sources) {
        try {
          source.stop();
        } catch {
          /* already stopped */
        }
      }
      sources.clear();
      playhead = 0;
      carry = null;
    };

    // ── turn state, for the agent indicator and the reply-latency readout ──
    let connected = false;
    let brainBusy = false; // the brain is working on a turn (its UI parts are streaming)
    let awaitingAudio = false; // the caller finished a turn and nothing has been heard back yet
    let answerStarted = false; // a real answer sentence (not the filler) has been spoken for this turn
    let answerDueUntil = 0; // the brain finished; its answer is being voiced (bounded, in case it never is)
    let turnEndedAt: number | null = null;
    let replyMetrics: Record<string, number> = {};
    let lastState: AgentState = "listening";
    const newTurn = () => {
      turnEndedAt = performance.now();
      replyMetrics = {};
      awaitingAudio = true;
      answerStarted = false;
    };

    const play = (data: ArrayBuffer) => {
      let bytes = new Uint8Array(data);
      if (carry) {
        const merged = new Uint8Array(carry.length + bytes.length);
        merged.set(carry);
        merged.set(bytes, carry.length);
        bytes = merged;
        carry = null;
      }
      const usable = bytes.length - (bytes.length % 2); // a sample can straddle two frames
      if (usable < bytes.length) carry = bytes.slice(usable);
      if (usable === 0) return;
      const pcm = new Int16Array(bytes.buffer, bytes.byteOffset, usable / 2);
      const buffer = ctx.createBuffer(1, pcm.length, OUTPUT_RATE);
      const channel = buffer.getChannelData(0);
      for (let i = 0; i < pcm.length; i++) channel[i] = pcm[i] / 32768;
      const source = ctx.createBufferSource();
      source.buffer = buffer;
      source.connect(agentAnalyser);
      const startAt = Math.max(ctx.currentTime + 0.04, playhead);
      source.start(startAt);
      playhead = startAt + buffer.duration;
      sources.add(source);
      source.onended = () => sources.delete(source);
      awaitingAudio = false;
      if (turnEndedAt !== null && replyMetrics.first_audio === undefined) {
        replyMetrics.first_audio = (performance.now() - turnEndedAt) / 1000;
      }
    };

    const onVoiceEvent = (event: VoiceEvent) => {
      switch (event.type) {
        case "UserTranscriptUpdate": // the caller's words as they speak (Flux updates every ~0.25 s)
          setCaption({ who: "you", text: String(event.content ?? "") });
          break;
        case "UserStartedSpeaking":
          flush(); // barge-in: silence the agent at once, whatever audio is still queued
          awaitingAudio = false;
          answerDueUntil = 0;
          break;
        case "EndOfTurn":
          newTurn();
          break;
        case "ConversationText": {
          const text = String(event.content ?? "").trim();
          if (!text) break;
          if (event.role === "user") {
            handlers.current.onUserUtterance(text);
            setCaption({ who: "you", text });
            if (!awaitingAudio) newTurn();
          } else {
            setCaption({ who: "agent", text });
            const isReply = (event.kind ?? "reply") === "reply" && text !== FILLER; // not greeting/hold/chat echo
            if (isReply && !answerStarted && turnEndedAt !== null) {
              answerStarted = true;
              answerDueUntil = 0;
              const answer = (performance.now() - turnEndedAt) / 1000;
              replyMetrics.answer_audio = answer;
              setLatency({ heard: replyMetrics.first_audio ?? answer, answer });
              // one drawer entry per reply: caller stops → first sound (often the hold message) → answer
              useObs.getState().ingest({
                type: "data-metric",
                data: { kind: "voice_turn", role: "assistant", interrupted: false, text, metrics: { ...replyMetrics } },
              });
            }
          }
          break;
        }
        case "Error":
          setDetail(String(event.description ?? "voice agent error"));
          break;
      }
    };

    const onMessage = (message: ServerMessage) => {
      switch (message.type) {
        case "status":
          if (message.status === "connected") {
            connected = true;
            setMode(message.mode ?? null);
            if (message.max_seconds) setLimitS(message.max_seconds);
          } else if (message.detail) {
            setDetail(message.detail);
          }
          setStatus(message.status);
          break;
        case "part": {
          const part = message.part;
          if (part.type === "start") brainBusy = true;
          if (part.type === "finish") {
            brainBusy = false;
            const greeting = (part.messageMetadata as { greeting?: boolean } | undefined)?.greeting;
            if (!greeting && !answerStarted) answerDueUntil = performance.now() + 8000; // relay: voiced after the turn
          }
          handlers.current.onPart(part);
          break;
        }
        case "interrupted":
          flush();
          handlers.current.onInterrupted?.(message.heard);
          break;
        case "cut_short":
          brainBusy = false;
          handlers.current.onCutShort?.(message.message_id);
          break;
        case "event":
          onVoiceEvent(message.event);
          break;
      }
    };

    const agentData = new Uint8Array(agentAnalyser.frequencyBinCount);
    const micData = new Uint8Array(micAnalyser.frequencyBinCount);
    const tick = () => {
      drawBars(agentAnalyser, agentData, agentBars.current);
      drawBars(micAnalyser, micData, micBars.current);
      const waiting = brainBusy || awaitingAudio || performance.now() < answerDueUntil;
      const next: AgentState = playhead > ctx.currentTime ? "speaking" : waiting ? "thinking" : "listening";
      if (next !== lastState) {
        lastState = next;
        setAgentState(next);
      }
      raf = requestAnimationFrame(tick);
    };

    (async () => {
      stream = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 },
      });
      if (disposed) return;
      await ctx.audioWorklet.addModule("/worklets/pcm-capture.js");
      if (disposed) return;
      const mic = ctx.createMediaStreamSource(stream);
      const capture = new AudioWorkletNode(ctx, "pcm-capture", { processorOptions: { targetRate: INPUT_RATE } });
      const sink = ctx.createGain();
      sink.gain.value = 0; // keeps the capture node pulled by the graph without playing the mic back
      mic.connect(micAnalyser);
      mic.connect(capture);
      capture.connect(sink);
      sink.connect(ctx.destination);
      await ctx.resume().catch(() => undefined);
      if (ctx.state !== "running") setNeedsTap(true);

      const socket = new WebSocket(
        `${API_URL.replace(/^http/, "ws")}/v1/voice/ws?session_id=${encodeURIComponent(sessionId)}`,
      );
      ws = socket;
      socket.binaryType = "arraybuffer";
      capture.port.onmessage = (e: MessageEvent<ArrayBuffer>) => {
        if (!connected || socket.readyState !== WebSocket.OPEN) return;
        socket.send(mutedRef.current ? new ArrayBuffer(e.data.byteLength) : e.data); // muted: silence keeps the stream alive
      };
      socket.onmessage = (e: MessageEvent<ArrayBuffer | string>) => {
        if (typeof e.data !== "string") play(e.data);
        else onMessage(JSON.parse(e.data) as ServerMessage);
      };
      socket.onerror = () => setDetail((d) => d || "the voice service is unreachable");
      socket.onclose = () => {
        if (disposed) return;
        flush();
        setStatus((s) => (s === "connected" ? "ended" : s === "connecting" ? "error" : s));
      };
      raf = requestAnimationFrame(tick);
    })().catch((err: Error) => {
      if (disposed) return;
      setDetail(err.name === "NotAllowedError" ? "microphone permission was denied" : err.message);
      setStatus("error");
    });

    return () => {
      disposed = true;
      cancelAnimationFrame(raf);
      ws?.close();
      stream?.getTracks().forEach((track) => track.stop());
      flush();
      void ctx.close();
      ctxRef.current = null;
    };
  }, [sessionId]);

  const live = status === "connecting" || status === "connected";
  return (
    <div className="rounded-2xl border border-neutral-200 bg-white p-4 shadow-sm dark:border-neutral-800 dark:bg-neutral-900">
      {live ? (
        <div className="space-y-3">
          <div className="flex items-center gap-4">
            <div className="flex flex-col items-center gap-1">
              <div className="flex h-14 w-32 items-center justify-center gap-1" aria-hidden>
                {Array.from({ length: AGENT_BARS }, (_, i) => (
                  <span
                    key={i}
                    ref={(el) => {
                      if (el && !el.style.transform) el.style.transform = "scaleY(0.12)";
                      agentBars.current[i] = el;
                    }}
                    className={`h-full w-2.5 rounded-full transition-[transform,background-color] duration-100 ${
                      agentState === "speaking"
                        ? "bg-indigo-500"
                        : agentState === "thinking"
                          ? "animate-pulse bg-indigo-300 dark:bg-indigo-700"
                          : "bg-indigo-200 dark:bg-indigo-900"
                    }`}
                  />
                ))}
              </div>
              <span className="text-[11px] uppercase tracking-wide text-neutral-500" aria-live="polite">
                agent · {status === "connecting" ? "connecting…" : agentState}
              </span>
            </div>
            <div className="flex flex-col items-center gap-1">
              <div className="flex h-10 w-20 items-center justify-center gap-1" aria-hidden>
                {Array.from({ length: MIC_BARS }, (_, i) => (
                  <span
                    key={i}
                    ref={(el) => {
                      if (el && !el.style.transform) el.style.transform = "scaleY(0.12)";
                      micBars.current[i] = el;
                    }}
                    className={`h-full w-2 rounded-full transition-transform duration-100 ${
                      muted ? "bg-neutral-300 dark:bg-neutral-700" : "bg-emerald-500"
                    }`}
                  />
                ))}
              </div>
              <span className="text-[11px] uppercase tracking-wide text-neutral-500">you{muted ? " · muted" : ""}</span>
            </div>
            <div className="ml-auto flex items-center gap-2">
              {status === "connected" && (
                <span className="hidden text-xs tabular-nums text-neutral-400 sm:inline" title="Calls have a time limit">
                  {mmss(elapsed)} / {mmss(limitS)}
                </span>
              )}
              <button
                type="button"
                onClick={() => setMuted((m) => !m)}
                className="rounded-full border p-2 dark:border-neutral-700"
                aria-label={muted ? "Unmute" : "Mute"}
                aria-pressed={muted}
              >
                {muted ? <MicOff className="h-4 w-4 text-rose-500" /> : <Mic className="h-4 w-4" />}
              </button>
              <button type="button" onClick={onClose} className="rounded-full bg-rose-600 p-2 text-white" aria-label="End call">
                <PhoneOff className="h-4 w-4" />
              </button>
            </div>
          </div>
          <p className="min-h-5 text-sm text-neutral-600 dark:text-neutral-300" aria-live="polite">
            {status === "connecting" ? (
              <span className="inline-flex items-center gap-2 text-neutral-400">
                <Loader2 className="h-3.5 w-3.5 animate-spin" /> Connecting the voice agent…
              </span>
            ) : caption ? (
              <>
                <span className="mr-1 text-[11px] font-semibold uppercase text-neutral-400">{caption.who}</span>
                {caption.text}
              </>
            ) : (
              <span className="text-neutral-400">Say hello. You can interrupt the agent at any time.</span>
            )}
          </p>
          {needsTap && (
            <button
              type="button"
              onClick={() => void ctxRef.current?.resume().then(() => setNeedsTap(false))}
              className="inline-flex items-center gap-1.5 rounded-md bg-indigo-600 px-2.5 py-1 text-xs text-white"
            >
              <Volume2 className="h-3.5 w-3.5" /> Tap to turn on the agent&apos;s audio
            </button>
          )}
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-neutral-400">
            {latency !== null && (
              <span title="From the end of your turn">
                {latency.answer - latency.heard > 0.3
                  ? `heard back in ${latency.heard.toFixed(1)} s · answer in ${latency.answer.toFixed(1)} s`
                  : `answered in ${latency.answer.toFixed(1)} s`}
              </span>
            )}
            {mode && <span>Deepgram Flux hears · the agent answers · Aura speaks</span>}
            <span className="inline-flex items-center gap-1">
              <Headphones className="h-3 w-3" /> headphones make interrupting smoother
            </span>
          </div>
        </div>
      ) : (
        <div className="flex items-center gap-3 text-sm">
          <span className="text-neutral-600 dark:text-neutral-300">
            {status === "unconfigured" && "Voice isn't configured on this deployment (no Deepgram key). Chat works the same way."}
            {status === "busy" && "Too many voice calls from this network right now. Try again in a moment, or keep chatting."}
            {status === "error" && `Couldn't start voice: ${detail || "unknown error"}. You can keep chatting.`}
            {status === "time_limit" &&
              `Calls end after ${Math.round(limitS / 60)} minutes. Start another, or carry on here in chat.`}
            {status === "ended" && "Voice call ended. The conversation continues here in chat."}
          </span>
          <button type="button" onClick={onClose} className="ml-auto rounded-md border px-2.5 py-1 text-xs dark:border-neutral-700">
            Close
          </button>
        </div>
      )}
    </div>
  );
}
