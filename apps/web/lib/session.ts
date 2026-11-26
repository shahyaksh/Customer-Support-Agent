"use client";

import { useCallback, useEffect, useState } from "react";

const KEY = "acme-support-session";

function newId(): string {
  return `s_${crypto.randomUUID().replace(/-/g, "")}`;
}

/** One session id per browser = one LangGraph thread shared by chat and voice. */
export function useSessionId(): [string | null, () => void] {
  const [id, setId] = useState<string | null>(null);
  useEffect(() => {
    let stored: string | null = null;
    try {
      stored = localStorage.getItem(KEY);
    } catch {
      /* storage blocked: fall back to an in-memory session */
    }
    const value = stored ?? newId();
    try {
      localStorage.setItem(KEY, value);
    } catch {
      /* ignore */
    }
    setId(value);
  }, []);
  const reset = useCallback(() => {
    const value = newId();
    try {
      localStorage.setItem(KEY, value);
    } catch {
      /* ignore */
    }
    setId(value);
  }, []);
  return [id, reset];
}
