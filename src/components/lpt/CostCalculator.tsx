import * as React from "react";
import { ArrowRight, ArrowUpRight, Check, Link2 } from "lucide-react";
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Separator } from "@/components/ui/separator";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { computeModelCost, formatUsd, type LptDataset } from "@/lib/pricing";
import { updateCalcState, useCalcState } from "@/lib/calc-store";

interface CostCalculatorProps {
  dataset: LptDataset;
}

const PRESETS = [
  { id: "coding", label: "Coding agent", inM: 50, outM: 2, cachePct: 85 },
  { id: "chat", label: "Chatbot", inM: 5, outM: 1, cachePct: 20 },
  { id: "batch", label: "Batch job", inM: 20, outM: 5, cachePct: 0 },
];

export function CostCalculator({ dataset }: CostCalculatorProps) {
  const { model, inM, outM, cachePct, activePreset } = useCalcState();
  const [copied, setCopied] = React.useState(false);

  const selectedModel = React.useMemo(
    () => dataset.models.find((m) => m.slug === model) || dataset.models[0],
    [dataset.models, model]
  );

  const share = cachePct / 100;
  const breakdown = React.useMemo(
    () => computeModelCost(selectedModel, dataset.fee, inM, outM, share),
    [selectedModel, dataset.fee, inM, outM, share]
  );

  const monthlySavings = Math.max(breakdown.list - breakdown.best.v, 0);
  const annualSavings = monthlySavings * 12;
  const onModelPage =
    typeof window !== "undefined" &&
    window.location.pathname.startsWith("/models/");
  const saygmCalcUrl = `${dataset.base}/go/${onModelPage ? "model" : "home"}-calc/`;
  const engyCalcUrl = `${dataset.base}/go/engy-${onModelPage ? "model" : "home"}-calc/`;

  const copyShareUrl = async () => {
    const u = new URL(window.location.origin + window.location.pathname);
    u.searchParams.set("model", selectedModel.slug);
    u.searchParams.set("in", String(inM));
    u.searchParams.set("out", String(outM));
    u.searchParams.set("cache", String(cachePct));
    const urlStr = `${u.toString()}#calculator`;
    try {
      await navigator.clipboard.writeText(urlStr);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      // Fallback if clipboard API blocked
      setCopied(false);
    }
  };

  return (
    <Card className="border border-border bg-card shadow-none ring-0">
      <CardContent className="grid gap-8 p-5 sm:p-7 lg:grid-cols-[minmax(0,1.15fr)_minmax(0,0.85fr)]">
        <div className="space-y-5">
          <div className="space-y-2">
            <div className="text-xs font-medium text-muted-foreground">
              Example workloads
            </div>
            <div className="flex flex-wrap gap-2">
              {PRESETS.map((p) => {
                const isActive =
                  activePreset === p.id ||
                  (inM === p.inM && outM === p.outM && cachePct === p.cachePct);
                return (
                  <Button
                    key={p.id}
                    type="button"
                    variant={isActive ? "default" : "outline"}
                    size="sm"
                    className="max-sm:min-h-11 max-sm:px-3.5"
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
          </div>

          <div className="space-y-1.5">
            <label
              htmlFor="lpt-calc-model"
              className="text-sm font-medium text-foreground"
            >
              Model
            </label>
            <Select
              value={selectedModel.slug}
              onValueChange={(v) => {
                if (v) updateCalcState({ model: v, activePreset: null });
              }}
            >
              <SelectTrigger id="lpt-calc-model" className="h-9 w-full">
                <SelectValue>{selectedModel.n}</SelectValue>
              </SelectTrigger>
              <SelectContent>
                {dataset.models.map((m) => (
                  <SelectItem key={m.slug} value={m.slug}>
                    {m.n}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
            <div className="space-y-1.5">
              <label
                htmlFor="lpt-calc-in"
                className="text-sm font-medium text-foreground"
              >
                Input tokens / month (M)
              </label>
              <Input
                id="lpt-calc-in"
                type="number"
                min={0}
                step={1}
                inputMode="decimal"
                value={inM}
                onChange={(e) => {
                  const n = parseFloat(e.target.value);
                  updateCalcState({
                    inM: Number.isFinite(n) && n >= 0 ? n : 0,
                    activePreset: null,
                  });
                }}
                className="h-9 font-mono tabular-nums"
              />
            </div>

            <div className="space-y-1.5">
              <label
                htmlFor="lpt-calc-out"
                className="text-sm font-medium text-foreground"
              >
                Output tokens / month (M)
              </label>
              <Input
                id="lpt-calc-out"
                type="number"
                min={0}
                step={1}
                inputMode="decimal"
                value={outM}
                onChange={(e) => {
                  const n = parseFloat(e.target.value);
                  updateCalcState({
                    outM: Number.isFinite(n) && n >= 0 ? n : 0,
                    activePreset: null,
                  });
                }}
                className="h-9 font-mono tabular-nums"
              />
            </div>
          </div>

          <div className="space-y-3 pt-1">
            <div className="flex items-center justify-between text-sm">
              <label htmlFor="calc-cache" className="font-medium text-foreground">
                Input served from cache
              </label>
              <span className="font-mono text-sm font-semibold tabular-nums text-foreground">
                {Math.round(cachePct)}%
              </span>
            </div>
            <input
              id="calc-cache"
              type="range"
              min={0}
              max={95}
              step={5}
              value={cachePct}
              onChange={(e) => {
                const next = Number(e.target.value);
                if (Number.isFinite(next)) {
                  updateCalcState({ cachePct: next, activePreset: null });
                }
              }}
              className="h-2 w-full cursor-pointer appearance-none rounded-full bg-muted accent-emerald-600 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
            />
            {share > 0 && !breakdown.best.c ? (
              <p className="m-0 text-xs text-muted-foreground">
                {breakdown.best.name} has no published cache price for{" "}
                {selectedModel.n}, so its input is counted as uncached.
              </p>
            ) : null}
          </div>
        </div>

        <div className="flex flex-col justify-between rounded-xl border border-border bg-accent/55 p-5">
          <div>
            <CardHeader className="p-0 pb-3">
              <CardDescription className="text-xs font-medium text-muted-foreground">
                Lowest tracked route / month
              </CardDescription>
              <CardTitle className="font-mono text-4xl font-bold tracking-tight tabular-nums text-emerald-600 dark:text-emerald-400">
                {formatUsd(breakdown.best.v)}
              </CardTitle>
              <p className="m-0 pt-1 text-xs font-semibold text-emerald-700 dark:text-emerald-300">
                {monthlySavings > 0 && breakdown.pFair
                  ? `${breakdown.best.name} (${breakdown.p}% below maker list price)`
                  : breakdown.list > 0
                    ? `${breakdown.best.name} is lowest for this workload`
                    : "Enter monthly token volumes to compare routes"}
              </p>
            </CardHeader>

            <Separator className="my-4" />

            <dl className="m-0 space-y-2.5 text-sm">
              <div className="flex items-center justify-between gap-4">
                <dt className="text-muted-foreground">Maker list price</dt>
                <dd className="m-0 font-mono font-medium tabular-nums text-foreground">
                  {formatUsd(breakdown.list)}
                </dd>
              </div>
              <div className="flex items-center justify-between gap-4">
                <dt className="text-muted-foreground">
                  OpenRouter, incl. 5.5% fee
                </dt>
                <dd className="m-0 font-mono font-medium tabular-nums text-foreground">
                  {formatUsd(breakdown.or)}
                </dd>
              </div>
              <div className="flex items-center justify-between gap-4">
                <dt className="text-muted-foreground">
                  <a
                    href={saygmCalcUrl}
                    rel="sponsored noopener"
                    target="_blank"
                    className="inline-flex items-center gap-0.5 text-muted-foreground underline decoration-border underline-offset-4 hover:text-foreground"
                  >
                    SayGM
                    <ArrowUpRight className="size-3" />
                  </a>{" "}
                  <span className="text-[11px]">(affiliate)</span>
                </dt>
                <dd className="m-0 font-mono font-medium tabular-nums text-foreground">
                  {formatUsd(breakdown.sg)}
                </dd>
              </div>
              {breakdown.en != null ? (
                <div className="flex items-center justify-between gap-4">
                  <dt className="text-muted-foreground">
                    <a
                      href={engyCalcUrl}
                      rel="sponsored noopener"
                      target="_blank"
                      className="inline-flex items-center gap-0.5 text-muted-foreground underline decoration-border underline-offset-4 hover:text-foreground"
                    >
                      Engy
                      <ArrowUpRight className="size-3" />
                    </a>{" "}
                    <span className="text-[11px]">(affiliate)</span>
                  </dt>
                  <dd className="m-0 font-mono font-medium tabular-nums text-foreground">
                    {formatUsd(breakdown.en)}
                  </dd>
                </div>
              ) : null}
              <div className="my-2 h-px w-full bg-border" aria-hidden="true" />
              <div className="flex items-center justify-between gap-4">
                <dt className="font-medium text-foreground">
                  Annual savings vs list
                </dt>
                <dd className="m-0 font-mono font-semibold tabular-nums text-emerald-700 dark:text-emerald-300">
                  {formatUsd(annualSavings)}
                </dd>
              </div>
            </dl>
          </div>

          <div className="mt-5 flex flex-wrap items-center gap-2 pt-2">
            {breakdown.best.name === "SayGM" ? (
              <a
                href={saygmCalcUrl}
                rel="sponsored noopener"
                target="_blank"
                className="inline-flex h-9 items-center justify-center gap-1.5 rounded-lg bg-primary px-3.5 text-xs font-medium text-primary-foreground no-underline transition-opacity hover:opacity-90 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring max-sm:min-h-11"
              >
                Open SayGM (affiliate)
                <ArrowUpRight className="size-3.5" />
              </a>
            ) : breakdown.best.name === "Engy" ? (
              <a
                href={engyCalcUrl}
                rel="sponsored noopener"
                target="_blank"
                className="inline-flex h-9 items-center justify-center gap-1.5 rounded-lg bg-primary px-3.5 text-xs font-medium text-primary-foreground no-underline transition-opacity hover:opacity-90 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring max-sm:min-h-11"
              >
                Open Engy (affiliate)
                <ArrowUpRight className="size-3.5" />
              </a>
            ) : null}
            <a
              href={`${dataset.base}/alternatives/openrouter/`}
              className="inline-flex h-9 items-center justify-center gap-1.5 rounded-lg border border-border bg-background px-3.5 text-xs font-medium text-foreground no-underline transition-colors hover:bg-muted focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring max-sm:min-h-11"
            >
              Compare all gateways
              <ArrowRight className="size-3.5" />
            </a>
            <Button
              type="button"
              variant="ghost"
              size="sm"
              onClick={copyShareUrl}
              className="text-xs text-muted-foreground hover:text-foreground max-sm:min-h-11"
            >
              {copied ? (
                <>
                  <Check className="size-3.5 text-emerald-600 dark:text-emerald-400" />
                  Link copied
                </>
              ) : (
                <>
                  <Link2 className="size-3.5" />
                  Copy share link
                </>
              )}
            </Button>
          </div>
        </div>
      </CardContent>
    </Card>
  );
}
