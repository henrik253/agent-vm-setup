// The live connection: one EventSource for the whole app. Pages either listen to its
// messages (the feed, a transcript) or simply get their data fetched again.

import type { QueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { api, type Step } from "./api";

export type LiveMessage =
  | { type: "hello"; live: boolean }
  | { type: "event"; event: Step }
  | { type: "session"; id: string }
  | { type: "vm"; id: string }
  | { type: "usage" }
  | { type: "worklog" }
  | { type: "claims" }
  | { type: "resync" };

/** connected: steps arrive as they happen. polling: the server cannot follow the
    database, pages refresh on a timer. reconnecting: the connection is down. */
export type LiveState = "connecting" | "connected" | "polling" | "reconnecting";

const listeners = new Set<(message: LiveMessage) => void>();

export function onLive(listener: (message: LiveMessage) => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** Runs `listener` for every live message while the component is mounted. */
export function useLive(listener: (message: LiveMessage) => void): void {
  const latest = useRef(listener);
  latest.current = listener;
  useEffect(() => onLive((message) => latest.current(message)), []);
}

const HIDDEN_GRACE = 60_000;

// How often each kind of data is fetched again at most, however fast changes arrive.
const REFRESH: Record<string, number> = { overview: 1500, sessions: 3000, session: 1500, usage: 10_000, worklog: 500, claims: 500 };

/** Opens the connection while `enabled` and keeps the query cache up to date. */
export function useLiveConnection(enabled: boolean, queries: QueryClient): LiveState {
  const [state, setState] = useState<LiveState>("connecting");

  useEffect(() => {
    if (!enabled) return;
    const timers = new Map<string, number>();
    const refresh = (key: string) => {
      if (timers.has(key)) return;
      timers.set(key, window.setTimeout(() => {
        timers.delete(key);
        void queries.invalidateQueries({ queryKey: [key] });
      }, REFRESH[key] ?? 1000));
    };
    const deliver = (message: LiveMessage) => listeners.forEach((listener) => listener(message));

    // A browser allows about six connections to one server. A tab in the background
    // gives its connection back after a minute, and at once when the page is left.
    let source: EventSource | null = null;
    let dropped = false;
    let hiding: number | undefined;

    const onMessage = (received: MessageEvent) => {
      let message: LiveMessage;
      try {
        message = JSON.parse(received.data as string) as LiveMessage;
      } catch {
        return;
      }
      switch (message.type) {
        case "hello":
          setState(message.live ? "connected" : "polling");
          if (dropped) {
            // Whatever happened while the connection was down is fetched again.
            dropped = false;
            void queries.invalidateQueries();
            deliver({ type: "resync" });
          }
          return;
        case "resync":
          void queries.invalidateQueries();
          break;
        case "session":
          refresh("overview");
          refresh("sessions");
          refresh("session");
          break;
        case "vm":
          refresh("overview");
          break;
        case "usage":
          refresh("usage");
          break;
        case "worklog":
        case "claims":
          refresh(message.type);
          break;
        case "event":
          break;
      }
      deliver(message);
    };
    const open = () => {
      if (source) return;
      const opened = new EventSource("/api/stream");
      source = opened;
      opened.onmessage = onMessage;
      opened.onerror = () => {
        dropped = true;
        setState("reconnecting");
        // The browser tries again by itself, except after "login required". Asking
        // /api/me finds that out and sends the person to the login.
        if (opened.readyState === EventSource.CLOSED) void api.me().catch(() => undefined);
      };
    };
    const close = () => {
      if (!source) return;
      source.close();
      source = null;
      dropped = true; // whatever happens meanwhile is fetched when the tab comes back
    };
    const onVisibility = () => {
      window.clearTimeout(hiding);
      if (document.visibilityState === "visible") open();
      else hiding = window.setTimeout(close, HIDDEN_GRACE);
    };
    const onShow = () => {
      if (document.visibilityState === "visible") open();
    };
    document.addEventListener("visibilitychange", onVisibility);
    window.addEventListener("pagehide", close);
    window.addEventListener("pageshow", onShow);
    if (document.visibilityState === "visible") open();

    return () => {
      document.removeEventListener("visibilitychange", onVisibility);
      window.removeEventListener("pagehide", close);
      window.removeEventListener("pageshow", onShow);
      window.clearTimeout(hiding);
      source?.close();
      timers.forEach((timer) => window.clearTimeout(timer));
    };
  }, [enabled, queries]);

  return state;
}

// A clock that ticks for everything that shows "12s ago".
const tickers = new Set<() => void>();
let now = Date.now();
let ticking: number | undefined;

function subscribeNow(listener: () => void): () => void {
  tickers.add(listener);
  if (ticking === undefined) {
    ticking = window.setInterval(() => {
      now = Date.now();
      tickers.forEach((ticker) => ticker());
    }, 1000);
  }
  return () => {
    tickers.delete(listener);
    if (tickers.size === 0 && ticking !== undefined) {
      window.clearInterval(ticking);
      ticking = undefined;
    }
  };
}

/** The current time, updated every second. */
export function useNow(): number {
  return useSyncExternalStore(subscribeNow, () => now);
}
