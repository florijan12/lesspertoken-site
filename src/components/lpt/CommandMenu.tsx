import * as React from "react";
import { Check, Menu, Moon, Palette, Search, Sun } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";

interface SearchEntry {
  t: string;
  u: string;
  k: string;
}

const SUGGEST_URLS = [
  "/check/",
  "/price-index/",
  "/cheapest-llm-api/",
  "/models/claude-sonnet-5-5/",
  "/models/gpt-6-3-astra/",
  "/guides/claude-prompt-caching-not-working/",
];

function scoreEntry(e: SearchEntry, words: string[]): number {
  const t = e.t.toLowerCase();
  const k = e.k.toLowerCase();
  let s = 0;
  for (const w of words) {
    const i = t.indexOf(w);
    if (i < 0) {
      if (k.startsWith(w)) {
        s += 1;
        continue;
      }
      return -1;
    }
    s += i === 0 ? 30 : /[\s(\-–:]/.test(t[i - 1]) ? 20 : 8;
  }
  return s + (e.k === "Model" ? 5 : e.k === "Page" ? 3 : 0) - t.length / 100;
}

function getInitialDark(): boolean {
  const root = document.documentElement;
  if (root.classList.contains("dark") || root.dataset.theme === "dark") {
    return true;
  }
  if (root.dataset.theme === "light") return false;
  return window.matchMedia("(prefers-color-scheme: dark)").matches;
}

function applyTheme(dark: boolean) {
  const root = document.documentElement;
  root.classList.toggle("dark", dark);
  root.dataset.theme = dark ? "dark" : "light";
  try {
    localStorage.setItem("theme", dark ? "dark" : "light");
  } catch {
    // ignore storage errors
  }
}

type PaletteId = "sage" | "cobalt" | "terracotta" | "plum";

const PALETTES: {
  id: PaletteId;
  label: string;
  desc: string;
  swatch: string;
  bgSwatch: string;
}[] = [
  {
    id: "sage",
    label: "Botanical Sage",
    desc: "Warm parchment & green",
    swatch: "#2b5e40",
    bgSwatch: "#f7f3eb",
  },
  {
    id: "cobalt",
    label: "Cobalt Blueprint",
    desc: "Crisp paper & blue",
    swatch: "#2563eb",
    bgSwatch: "#f6f9fe",
  },
  {
    id: "terracotta",
    label: "Warm Terracotta",
    desc: "Alabaster & sienna",
    swatch: "#b4532a",
    bgSwatch: "#faf5ef",
  },
  {
    id: "plum",
    label: "Nordic Plum",
    desc: "Soft mist & mulberry",
    swatch: "#6d3b7d",
    bgSwatch: "#f8f6fb",
  },
];

function getInitialPalette(): PaletteId {
  if (typeof document === "undefined") return "sage";
  const p = document.documentElement.dataset.palette;
  if (p === "cobalt" || p === "terracotta" || p === "plum") return p;
  return "sage";
}

function applyPalette(palette: PaletteId) {
  const root = document.documentElement;
  if (palette === "sage") {
    delete root.dataset.palette;
  } else {
    root.dataset.palette = palette;
  }
  try {
    localStorage.setItem("palette", palette);
  } catch {
    // ignore storage errors
  }
}

interface HeaderActionsProps {
  base: string;
}

export function HeaderActions({ base }: HeaderActionsProps) {
  const [open, setOpen] = React.useState(false);
  const [paletteOpen, setPaletteOpen] = React.useState(false);
  const [isDark, setIsDark] = React.useState(getInitialDark);
  const [palette, setPalette] = React.useState<PaletteId>(getInitialPalette);
  const [query, setQuery] = React.useState("");
  const [index, setIndex] = React.useState<SearchEntry[] | null>(null);
  const [loadErr, setLoadErr] = React.useState(false);
  const [activeIdx, setActiveIdx] = React.useState(0);
  const inputRef = React.useRef<HTMLInputElement | null>(null);
  const paletteRef = React.useRef<HTMLDivElement | null>(null);

  const isMac = React.useMemo(
    () =>
      typeof navigator !== "undefined" &&
      /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent),
    []
  );

  React.useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setOpen((prev) => !prev);
      } else if (
        e.key === "/" &&
        !(e.target as HTMLElement | null)?.closest(
          "input,textarea,select,[contenteditable]"
        ) &&
        !open
      ) {
        e.preventDefault();
        setOpen(true);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [open]);

  React.useEffect(() => {
    if (!open) return;
    setQuery("");
    setActiveIdx(0);
    setTimeout(() => inputRef.current?.focus(), 20);
    if (!index && !loadErr) {
      fetch(`${base}/search.json`)
        .then((r) => r.json())
        .then((d: SearchEntry[]) => setIndex(d))
        .catch(() => setLoadErr(true));
    }
  }, [open, index, loadErr, base]);

  const results = React.useMemo(() => {
    if (!index) return [];
    const trimmed = query.trim().toLowerCase();
    if (!trimmed) {
      return SUGGEST_URLS.map((u) => index.find((e) => e.u.endsWith(u))).filter(
        (x): x is SearchEntry => Boolean(x)
      );
    }
    const words = trimmed.split(/\s+/);
    return index
      .map((e) => [scoreEntry(e, words), e] as const)
      .filter(([sc]) => sc >= 0)
      .sort((a, b) => b[0] - a[0])
      .slice(0, 8)
      .map(([, e]) => e);
  }, [index, query]);

  React.useEffect(() => {
    setActiveIdx(0);
  }, [query]);

  React.useEffect(() => {
    if (!paletteOpen) return;
    const onPointerDown = (e: MouseEvent) => {
      if (paletteRef.current && !paletteRef.current.contains(e.target as Node)) {
        setPaletteOpen(false);
      }
    };
    const onEsc = (e: KeyboardEvent) => {
      if (e.key === "Escape") setPaletteOpen(false);
    };
    document.addEventListener("mousedown", onPointerDown);
    window.addEventListener("keydown", onEsc);
    return () => {
      document.removeEventListener("mousedown", onPointerDown);
      window.removeEventListener("keydown", onEsc);
    };
  }, [paletteOpen]);

  const toggleTheme = () => {
    const next = !isDark;
    setIsDark(next);
    applyTheme(next);
  };

  const selectPalette = (next: PaletteId) => {
    setPalette(next);
    applyPalette(next);
    setPaletteOpen(false);
  };

  const openMobileSheet = () => {
    const sheet = document.getElementById("sheet") as HTMLDialogElement | null;
    if (sheet && !sheet.open) sheet.showModal();
  };

  const onInputKeyDown = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (!results.length) return;
    if (e.key === "ArrowDown") {
      e.preventDefault();
      setActiveIdx((i) => (i + 1) % results.length);
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      setActiveIdx((i) => (i - 1 + results.length) % results.length);
    } else if (e.key === "Enter" && results[activeIdx]) {
      e.preventDefault();
      window.location.href = results[activeIdx].u;
    }
  };

  return (
    <div className="flex items-center gap-2">
      <Button
        type="button"
        variant="outline"
        size="sm"
        onClick={() => setOpen(true)}
        aria-label="Search models and guides"
        className="h-9 gap-2 px-3 text-muted-foreground hover:text-foreground max-[900px]:h-11 max-[900px]:min-w-11 max-[900px]:px-0"
      >
        <Search className="size-4" />
        <span className="hidden pr-2 text-xs font-normal min-[901px]:inline">
          Search models…
        </span>
        <kbd className="hidden rounded border border-border bg-muted px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground min-[901px]:inline">
          {isMac ? "⌘K" : "Ctrl K"}
        </kbd>
      </Button>

      <div ref={paletteRef} className="relative">
        <Button
          type="button"
          variant="ghost"
          size="icon"
          onClick={() => setPaletteOpen((v) => !v)}
          aria-label="Choose color theme"
          aria-expanded={paletteOpen}
          aria-haspopup="menu"
          title="Color theme"
          className="h-9 w-9 text-muted-foreground hover:text-foreground max-[900px]:h-11 max-[900px]:w-11"
        >
          <Palette className="size-4" />
        </Button>

        {paletteOpen ? (
          <div
            role="menu"
            aria-label="Color themes"
            className="absolute right-0 top-full z-50 mt-2 w-56 rounded-xl border border-border bg-popover p-1.5 text-popover-foreground shadow-lg"
          >
            <div className="px-2.5 py-1.5 text-xs font-medium text-muted-foreground">
              Color palette
            </div>
            {PALETTES.map((item) => {
              const active = palette === item.id;
              return (
                <button
                  key={item.id}
                  type="button"
                  role="menuitemradio"
                  aria-checked={active}
                  onClick={() => selectPalette(item.id)}
                  className={`flex w-full items-center gap-2.5 rounded-lg px-2.5 py-2 text-left text-sm transition-colors ${
                    active
                      ? "bg-accent text-accent-foreground"
                      : "text-foreground hover:bg-muted"
                  }`}
                >
                  <span
                    aria-hidden="true"
                    className="flex size-5 shrink-0 items-center justify-center rounded-full border border-border"
                    style={{ background: item.bgSwatch }}
                  >
                    <span
                      className="size-2.5 rounded-full"
                      style={{ background: item.swatch }}
                    />
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="block truncate text-xs font-medium">
                      {item.label}
                    </span>
                    <span className="block truncate text-[11px] text-muted-foreground">
                      {item.desc}
                    </span>
                  </span>
                  {active ? <Check className="size-3.5 shrink-0" /> : null}
                </button>
              );
            })}
          </div>
        ) : null}
      </div>

      <Button
        type="button"
        variant="ghost"
        size="icon"
        onClick={toggleTheme}
        aria-label="Switch between light and dark mode"
        title="Light or dark mode"
        className="h-9 w-9 text-muted-foreground hover:text-foreground max-[900px]:h-11 max-[900px]:w-11"
      >
        {isDark ? <Sun className="size-4" /> : <Moon className="size-4" />}
      </Button>

      <Button
        type="button"
        variant="outline"
        size="icon"
        onClick={openMobileSheet}
        aria-label="Open menu"
        className="h-11 w-11 min-[901px]:hidden"
      >
        <Menu className="size-4" />
      </Button>

      <Dialog open={open} onOpenChange={setOpen}>
        <DialogContent
          showCloseButton={false}
          className="gap-0 overflow-hidden p-0 sm:max-w-lg"
        >
          <DialogHeader className="sr-only">
            <DialogTitle>Search models, guides, and pages</DialogTitle>
          </DialogHeader>
          <div className="flex items-center gap-2 border-b border-border px-3 py-2">
            <Search className="size-4 shrink-0 text-muted-foreground" />
            <Input
              ref={inputRef}
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              onKeyDown={onInputKeyDown}
              placeholder="Search models, guides and pages…"
              autoComplete="off"
              spellCheck={false}
              className="h-9 border-0 bg-transparent px-0 text-sm shadow-none focus-visible:ring-0"
            />
            <kbd className="rounded border border-border bg-muted px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground">
              Esc
            </kbd>
          </div>

          <div className="max-h-80 overflow-y-auto p-1.5">
            {loadErr ? (
              <div className="py-8 text-center text-sm text-muted-foreground">
                Search is unavailable right now.
              </div>
            ) : !index ? (
              <div className="py-8 text-center text-sm text-muted-foreground">
                Loading index…
              </div>
            ) : results.length === 0 ? (
              <div className="py-8 text-center text-sm text-muted-foreground">
                No matches. Try a model name like “sonnet” or “deepseek”.
              </div>
            ) : (
              <div>
                {!query.trim() ? (
                  <div className="px-2.5 py-1.5 text-xs font-medium text-muted-foreground">
                    Popular
                  </div>
                ) : null}
                <ul className="m-0 list-none p-0">
                  {results.map((item, idx) => (
                    <li key={item.u}>
                      <a
                        href={item.u}
                        onMouseEnter={() => setActiveIdx(idx)}
                        className={`flex items-center justify-between gap-3 rounded-lg px-2.5 py-2 text-sm no-underline transition-colors ${
                          idx === activeIdx
                            ? "bg-accent text-accent-foreground"
                            : "text-foreground hover:bg-muted/60"
                        }`}
                      >
                        <span className="truncate font-medium">{item.t}</span>
                        <span className="shrink-0 font-mono text-[11px] text-muted-foreground">
                          {item.k}
                        </span>
                      </a>
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </div>

          <div className="flex items-center gap-4 border-t border-border bg-muted/40 px-3 py-2 text-xs text-muted-foreground">
            <span className="inline-flex items-center gap-1">
              <kbd className="rounded border border-border bg-background px-1 font-mono text-[10px]">
                ↑
              </kbd>
              <kbd className="rounded border border-border bg-background px-1 font-mono text-[10px]">
                ↓
              </kbd>
              to move
            </span>
            <span className="inline-flex items-center gap-1">
              <kbd className="rounded border border-border bg-background px-1 font-mono text-[10px]">
                ↵
              </kbd>
              to open
            </span>
          </div>
        </DialogContent>
      </Dialog>
    </div>
  );
}
