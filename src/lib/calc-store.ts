import { useSyncExternalStore } from "react";
import type { LptDataset } from "./pricing";

export interface CalcState {
  model: string;
  inM: number;
  outM: number;
  cachePct: number;
  activePreset: string | null;
}

const STORAGE_KEY = "lpt-calc";

let initialized = false;
let state: CalcState = {
  model: "claude-sonnet-5-5",
  inM: 10,
  outM: 2,
  cachePct: 0,
  activePreset: null,
};

const listeners = new Set<() => void>();

function notify() {
  for (const l of listeners) l();
}

function persist(next: CalcState) {
  try {
    localStorage.setItem(
      STORAGE_KEY,
      JSON.stringify({
        model: next.model,
        in: String(next.inM),
        out: String(next.outM),
        cache: String(next.cachePct),
      })
    );
  } catch {
    // ignore storage errors
  }
}

export function initCalcStore(dataset: LptDataset) {
  if (initialized) return;
  initialized = true;

  let saved: Record<string, string> = {};
  try {
    saved = JSON.parse(localStorage.getItem(STORAGE_KEY) || "{}");
  } catch {
    saved = {};
  }

  const qp = new URLSearchParams(window.location.search);
  const fromUrl = ["model", "in", "out", "cache"].some((k) => qp.has(k));
  const onModelPage = window.location.pathname.startsWith("/models/");

  const src = fromUrl
    ? {
        model: qp.get("model"),
        in: qp.get("in"),
        out: qp.get("out"),
        cache: qp.get("cache"),
      }
    : saved;

  let model = dataset.start || dataset.models[0]?.slug || "";
  if (
    src.model &&
    (!onModelPage || fromUrl) &&
    dataset.models.some((m) => m.slug === src.model)
  ) {
    model = src.model;
  }

  const parsedIn = src.in != null ? Number(src.in) : 10;
  const parsedOut = src.out != null ? Number(src.out) : 2;
  const parsedCache = src.cache != null ? Number(src.cache) : 0;

  state = {
    model,
    inM: Number.isFinite(parsedIn) && parsedIn >= 0 ? parsedIn : 10,
    outM: Number.isFinite(parsedOut) && parsedOut >= 0 ? parsedOut : 2,
    cachePct:
      Number.isFinite(parsedCache) && parsedCache >= 0 && parsedCache <= 95
        ? parsedCache
        : 0,
    activePreset: null,
  };

  if (fromUrl) {
    const calcEl = document.getElementById("calculator");
    if (calcEl) {
      setTimeout(() => calcEl.scrollIntoView({ block: "start" }), 60);
    }
  }
}

export function updateCalcState(partial: Partial<CalcState>) {
  state = { ...state, ...partial };
  persist(state);
  notify();
}

export function useCalcState(): CalcState {
  return useSyncExternalStore(
    (cb) => {
      listeners.add(cb);
      return () => listeners.delete(cb);
    },
    () => state,
    () => state
  );
}
