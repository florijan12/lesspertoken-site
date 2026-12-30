import * as React from "react";
import { ArrowUpRight } from "lucide-react";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { computeModelCost, formatUsd, type LptDataset } from "@/lib/pricing";
import { updateCalcState, useCalcState } from "@/lib/calc-store";

interface HeroChartProps {
  dataset: LptDataset;
}

export function HeroChart({ dataset }: HeroChartProps) {
  const { inM, outM, cachePct } = useCalcState();
  const share = cachePct / 100;

  const rows = React.useMemo(() => {
    return dataset.models
      .filter((m) => m.c)
      .map((m) => ({ m, ...computeModelCost(m, dataset.fee, inM, outM, share) }))
      .sort((a, b) => b.p - a.p || b.list - a.list);
  }, [dataset, inM, outM, share]);

  const maxCost = React.useMemo(() => {
    return Math.max(...rows.map((r) => Math.max(r.list, r.best.v)), 0.0001);
  }, [rows]);

  const presets = [
    { label: "10M / 2M std", inM: 10, outM: 2, cachePct: 0, id: "std" },
    { label: "Coding agent (85% cached)", inM: 50, outM: 2, cachePct: 85, id: "coding" },
    { label: "Chatbot (20% cached)", inM: 5, outM: 1, cachePct: 20, id: "chat" },
  ];

  return (
    <Card className="mt-8 w-full border border-border/90 bg-card/95 shadow-xl shadow-stone-900/10 backdrop-blur-sm ring-0 dark:bg-card/95 dark:shadow-black/50">
      <CardHeader className="gap-3 border-b border-border pb-4 sm:flex sm:flex-row sm:items-center sm:justify-between">
        <div className="space-y-1">
          <CardTitle className="font-heading text-lg font-medium tracking-tight text-foreground">
            Monthly cost at {inM}M input + {outM}M output tokens
            {cachePct > 0 ? `, ${Math.round(cachePct)}% cached` : ""}
          </CardTitle>
          <CardDescription className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted-foreground">
            <span className="inline-flex items-center gap-1.5">
              <span className="inline-block size-2.5 rounded-[3px] bg-[var(--or)] opacity-75" />
              Maker list price
            </span>
            <span className="inline-flex items-center gap-1.5">
              <span className="inline-block size-2.5 rounded-[3px] bg-primary" />
              Lowest tracked route
            </span>
          </CardDescription>
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          {presets.map((p) => {
            const active =
              inM === p.inM && outM === p.outM && cachePct === p.cachePct;
            return (
              <Button
                key={p.id}
                type="button"
                variant={active ? "default" : "outline"}
                size="sm"
                className="h-8 px-3 text-xs max-sm:min-h-11 max-sm:px-3.5"
                onClick={() =>
                  updateCalcState({
                    inM: p.inM,
                    outM: p.outM,
                    cachePct: p.cachePct,
                    activePreset: p.id,
                  })
                }
              >
                {p.label}
              </Button>
            );
          })}
        </div>
      </CardHeader>
      <CardContent className="pt-3">
        <div className="divide-y divide-border/60">
          {rows.map((r) => {
            const uncached = share > 0 && !r.best.c;
            const listPct = Math.max((r.list / maxCost) * 100, 1.5);
            const bestPct = Math.max((r.best.v / maxCost) * 100, 1.5);

            return (
              <div
                key={r.m.slug}
                className="grid grid-cols-1 items-center gap-2 py-3 transition-colors hover:bg-muted/40 sm:grid-cols-[minmax(10rem,13.5rem)_minmax(0,1fr)_6.5rem] sm:gap-4 sm:px-2 sm:rounded-lg"
              >
                <div className="min-w-0">
                  <a
                    href={`${dataset.base}/models/${r.m.slug}/`}
                    className="group inline-flex items-center gap-1 text-sm font-semibold text-foreground no-underline hover:underline"
                  >
                    <span className="truncate">
                      {r.m.n}
                      {uncached ? "*" : ""}
                    </span>
                    <ArrowUpRight className="size-3.5 shrink-0 text-muted-foreground opacity-0 transition-opacity group-hover:opacity-100" />
                  </a>
                  <div className="text-xs text-muted-foreground">
                    Lowest:{" "}
                    {r.best.name === "SayGM" ? (
                      <a
                        href={`${dataset.base}/go/home-hero/`}
                        rel="sponsored noopener"
                        target="_blank"
                        className="font-medium text-foreground underline decoration-border underline-offset-2 hover:decoration-foreground"
                      >
                        SayGM
                      </a>
                    ) : r.best.name === "Engy" ? (
                      <a
                        href={`${dataset.base}/go/engy-home-hero/`}
                        rel="sponsored noopener"
                        target="_blank"
                        className="font-medium text-foreground underline decoration-border underline-offset-2 hover:decoration-foreground"
                      >
                        Engy
                      </a>
                    ) : (
                      r.best.name
                    )}
                  </div>
                </div>

                <div className="space-y-1.5">
                  <div className="grid grid-cols-[minmax(0,1fr)_4.75rem] items-center gap-2.5">
                    <div className="h-2 overflow-hidden rounded-full bg-muted">
                      <div
                        className="h-full rounded-full bg-[var(--or)] opacity-70 transition-[width] duration-300"
                        style={{ width: `${listPct.toFixed(1)}%` }}
                      />
                    </div>
                    <span className="text-right font-mono text-xs tabular-nums text-muted-foreground">
                      {formatUsd(r.list)}
                    </span>
                  </div>
                  <div className="grid grid-cols-[minmax(0,1fr)_4.75rem] items-center gap-2.5">
                    <div className="h-2 overflow-hidden rounded-full bg-muted">
                      <div
                        className="h-full rounded-full bg-primary transition-[width] duration-300"
                        style={{ width: `${bestPct.toFixed(1)}%` }}
                      />
                    </div>
                    <span className="text-right font-mono text-xs font-medium tabular-nums text-foreground">
                      {formatUsd(r.best.v)}
                    </span>
                  </div>
                </div>

                <div className="flex items-center justify-between sm:justify-end">
                  <span className="text-xs text-muted-foreground sm:hidden">
                    Vs list
                  </span>
                  <span
                    className={
                      r.p > 0 && r.pFair
                        ? "inline-flex items-center rounded-md border border-emerald-500/25 bg-emerald-500/10 px-2 py-0.5 font-mono text-xs font-semibold tabular-nums text-emerald-700 dark:text-emerald-300"
                        : "inline-flex items-center rounded-md border border-border bg-muted px-2 py-0.5 font-mono text-xs font-medium tabular-nums text-muted-foreground"
                    }
                    title={
                      r.pFair
                        ? undefined
                        : "Maker cache price not published, so the spread is not like-for-like"
                    }
                  >
                    {r.p > 0 && r.pFair ? `−${r.p}%` : r.pFair ? "list" : "n/a"}
                  </span>
                </div>
              </div>
            );
          })}
        </div>
        <p className="mt-3 border-t border-border/60 pt-3 text-xs text-muted-foreground">
          Each row labels the lowest tracked route today and how much it differs
          from maker list price.{" "}
          {rows.some((r) => !r.pFair)
            ? "n/a marks a model whose maker cache price is not published, so a cached workload cannot be compared like for like."
            : "*Lowest route has no published cache rate, so its input is counted as uncached."}
        </p>
      </CardContent>
    </Card>
  );
}
