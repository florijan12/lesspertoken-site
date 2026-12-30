import * as React from "react";
import { ArrowUpDown, ArrowUpRight, Search, X } from "lucide-react";
import { Input } from "@/components/ui/input";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { Button } from "@/components/ui/button";
import {
  formatPerM,
  formatUsd,
  routeCost,
  type LptDataset,
  type LptModel,
} from "@/lib/pricing";

type WorkloadMode = "std" | "cache" | "batch";
type SortMode = "maker" | "save" | "cheap";

interface PriceExplorerProps {
  dataset: LptDataset;
  checkedHuman: string;
  checkedAt: string;
}

const MODE_NOTES: Record<WorkloadMode, string> = {
  std: 'Showing standard per-1M input / output rates (5:1 uncached mix for "Vs list"). Switch views to see how prompt caching or direct Batch APIs change which route is cheapest.',
  cache:
    "Showing estimated monthly cost for a coding agent (50M input, 85% cached where published + 2M output). Routes without a published cache rate bill input as uncached.",
  batch:
    "Showing estimated monthly cost for an async batch job (20M input + 5M output). Direct maker Batch APIs (Anthropic, OpenAI, Google) are 50% off list price; gateways bill standard rates.",
};

const SORT_LABELS: Record<SortMode, string> = {
  maker: "Maker",
  save: "Biggest spread vs list",
  cheap: "Lowest cost",
};

interface ComputedRow {
  model: LptModel;
  listText: string;
  listSub?: string;
  cloudText: string | null;
  cloudSub?: string;
  orText: string;
  orSub?: string;
  sgText: string;
  sgSub?: string;
  enText: string | null;
  enSub?: string;
  bestCol: "list" | "cloud" | "or" | "sg" | "en";
  bestRouteName: string;
  /** null when the cached view cannot be compared with the maker's published rate */
  pctVsList: number | null;
  sortCost: number;
}

function computeRow(
  m: LptModel,
  fee: number,
  kind: "frontier" | "open",
  mode: WorkloadMode
): ComputedRow {
  if (mode === "std") {
    const listIn = m.f?.list_in ?? formatPerM(m.li);
    const listOut = m.f?.list_out ?? formatPerM(m.lo);
    const orIn = m.f?.or_in ?? formatPerM(m.oi * (1 + fee));
    const orOut = m.f?.or_out ?? formatPerM(m.oo * (1 + fee));
    const sgIn = m.f?.sg_in ?? formatPerM(m.si);
    const sgOut = m.f?.sg_out ?? formatPerM(m.so);
    const enIn = m.f?.en_in ?? (m.ei != null ? formatPerM(m.ei) : null);
    const enOut = m.f?.en_out ?? (m.eo != null ? formatPerM(m.eo) : null);

    const bestRoute = m.br || m.mk;
    let bestCol: ComputedRow["bestCol"] = "list";
    if (bestRoute === "OpenRouter") bestCol = "or";
    else if (bestRoute === "SayGM") bestCol = "sg";
    else if (bestRoute === "Engy") bestCol = "en";
    else if (
      bestRoute === "AWS Bedrock" ||
      bestRoute === "Google Vertex AI" ||
      bestRoute === "Azure"
    ) {
      bestCol = "cloud";
    }

    return {
      model: m,
      listText: `${listIn} / ${listOut}`,
      cloudText: m.cl ? `${formatPerM(m.cl.i)} / ${formatPerM(m.cl.o)}` : null,
      cloudSub: m.cl?.w,
      orText: `${orIn} / ${orOut}`,
      sgText: `${sgIn} / ${sgOut}`,
      enText: enIn && enOut ? `${enIn} / ${enOut}` : null,
      bestCol,
      bestRouteName: bestRoute,
      pctVsList: m.bvl ?? 0,
      sortCost: m.bb ?? m.li * 10 + m.lo * 2,
    };
  }

  const isCache = mode === "cache";
  const I = isCache ? 50 : 20;
  const O = isCache ? 2 : 5;
  const sh = isCache ? 0.85 : 0;
  const listMult = mode === "batch" && m.bt ? 0.5 : 1;

  const vList = routeCost(m.li, m.lo, m.lc, I, O, sh, listMult);
  const vOr = routeCost(m.oi, m.oo, m.oc, I, O, sh, 1 + fee);
  const vSg = routeCost(m.si, m.so, m.sc, I, O, sh, 1);
  const vEn =
    m.ei != null && m.eo != null
      ? routeCost(m.ei, m.eo, m.ec, I, O, sh, 1)
      : null;
  const vCl = m.cl ? routeCost(m.cl.i, m.cl.o, m.cl.c, I, O, sh, 1) : null;

  const listLabel = mode === "batch" && m.bt ? "Direct Batch" : m.mk;
  const cands: Array<{
    col: ComputedRow["bestCol"];
    name: string;
    v: number;
  }> = [{ col: "list", name: listLabel, v: vList }];

  if (kind === "frontier") {
    if (vCl != null && m.cl) cands.push({ col: "cloud", name: m.cl.w, v: vCl });
    cands.push({ col: "or", name: "OpenRouter", v: vOr });
    cands.push({ col: "sg", name: "SayGM", v: vSg });
  } else {
    cands.push({ col: "or", name: "OpenRouter", v: vOr });
    cands.push({ col: "sg", name: "SayGM", v: vSg });
    if (vEn != null) cands.push({ col: "en", name: "Engy", v: vEn });
  }

  const best = cands.reduce((a, b) => (b.v < a.v ? b : a));
  const stdList = routeCost(m.li, m.lo, m.lc, I, O, sh, 1);
  const pct = stdList > 0 ? Math.round((1 - best.v / stdList) * 100) : 0;
  const pctFair = !(isCache && m.lc == null);

  return {
    model: m,
    listText: formatUsd(vList),
    listSub:
      mode === "batch" && m.bt
        ? "50% batch"
        : isCache && m.lc == null
          ? "uncached"
          : undefined,
    cloudText: vCl != null ? formatUsd(vCl) : null,
    cloudSub: m.cl?.w,
    orText: formatUsd(vOr),
    orSub: isCache && m.oc == null ? "uncached" : undefined,
    sgText: formatUsd(vSg),
    sgSub: isCache && m.sc == null ? "uncached" : undefined,
    enText: vEn != null ? formatUsd(vEn) : null,
    enSub: isCache && m.ec == null ? "uncached" : undefined,
    bestCol: best.col,
    bestRouteName: best.name,
    pctVsList: pctFair ? pct : null,
    sortCost: best.v,
  };
}

export function PriceExplorer({
  dataset,
  checkedHuman,
  checkedAt,
}: PriceExplorerProps) {
  const [mode, setMode] = React.useState<WorkloadMode>("std");
  const [query, setQuery] = React.useState("");
  const [sort, setSort] = React.useState<SortMode>("maker");

  const frontierModels = React.useMemo(
    () =>
      dataset.models.filter((m) =>
        ["Anthropic", "OpenAI", "Google"].includes(m.mk)
      ),
    [dataset.models]
  );

  const openModels = React.useMemo(
    () =>
      dataset.models.filter(
        (m) => !["Anthropic", "OpenAI", "Google"].includes(m.mk)
      ),
    [dataset.models]
  );

  const q = query.trim().toLowerCase();

  const frontierRows = React.useMemo(() => {
    const computed = frontierModels
      .filter((m) => !q || m.n.toLowerCase().includes(q) || m.mk.toLowerCase().includes(q))
      .map((m) => computeRow(m, dataset.fee, "frontier", mode));

    if (sort === "save") {
      return [...computed].sort(
        (a, b) => (b.pctVsList ?? -Infinity) - (a.pctVsList ?? -Infinity),
      );
    }
    if (sort === "cheap") {
      return [...computed].sort((a, b) => a.sortCost - b.sortCost);
    }
    return computed;
  }, [frontierModels, dataset.fee, mode, q, sort]);

  const openRows = React.useMemo(() => {
    const computed = openModels
      .filter((m) => !q || m.n.toLowerCase().includes(q) || m.mk.toLowerCase().includes(q))
      .map((m) => computeRow(m, dataset.fee, "open", mode));

    if (sort === "save") {
      return [...computed].sort(
        (a, b) => (b.pctVsList ?? -Infinity) - (a.pctVsList ?? -Infinity),
      );
    }
    if (sort === "cheap") {
      return [...computed].sort((a, b) => a.sortCost - b.sortCost);
    }
    return computed;
  }, [openModels, dataset.fee, mode, q, sort]);

  const groupedFrontier = React.useMemo(() => {
    if (sort !== "maker" || q) return null;
    const order = ["Anthropic", "OpenAI", "Google"];
    return order
      .map((maker) => ({
        maker,
        rows: frontierRows.filter((r) => r.model.mk === maker),
      }))
      .filter((g) => g.rows.length > 0);
  }, [frontierRows, sort, q]);

  const bestCellClass =
    "bg-emerald-500/10 font-semibold text-emerald-700 dark:text-emerald-300";

  const openReportDialog = () => {
    const btn = document.querySelector<HTMLButtonElement>('[data-open="report"]');
    const dlg = document.getElementById("report") as HTMLDialogElement | null;
    if (dlg && !dlg.open) {
      dlg.showModal();
      const pageInput = document.getElementById("r-page") as HTMLInputElement | null;
      if (pageInput) pageInput.value = window.location.pathname;
      const msgInput = document.getElementById("r-msg") as HTMLTextAreaElement | null;
      if (msgInput) msgInput.focus();
    } else if (btn) {
      btn.click();
    }
  };

  const renderFrontierRow = (r: ComputedRow) => (
    <TableRow key={r.model.slug} className="hover:bg-muted/40">
      <TableCell className="font-medium text-foreground">
        <a
          href={`${dataset.base}/models/${r.model.slug}/`}
          className="text-foreground underline-offset-4 hover:underline"
        >
          {r.model.n}
        </a>
        {r.model.nt ? "*" : ""}
        {r.model.tag ? (
          <span className="ml-1.5 inline-block rounded border border-emerald-500/25 bg-emerald-500/10 px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-emerald-700 dark:text-emerald-300">
            {r.model.tag}
          </span>
        ) : null}
      </TableCell>
      <TableCell
        className={`text-right font-mono text-xs tabular-nums ${
          r.bestCol === "list" ? bestCellClass : "text-foreground"
        }`}
      >
        <div>{r.listText}</div>
        {r.listSub ? (
          <div className="font-sans text-[11px] font-normal text-muted-foreground">
            {r.listSub}
          </div>
        ) : null}
      </TableCell>
      <TableCell
        className={`hidden text-right font-mono text-xs tabular-nums sm:table-cell ${
          r.bestCol === "cloud" ? bestCellClass : "text-foreground"
        }`}
      >
        {r.cloudText ? (
          <>
            <div>{r.cloudText}</div>
            {r.cloudSub ? (
              <div className="font-sans text-[11px] font-normal text-muted-foreground">
                {r.cloudSub}
              </div>
            ) : null}
          </>
        ) : (
          <span className="text-muted-foreground">—</span>
        )}
      </TableCell>
      <TableCell
        className={`text-right font-mono text-xs tabular-nums ${
          r.bestCol === "or" ? bestCellClass : "text-foreground"
        }`}
      >
        <div>{r.orText}</div>
        {r.orSub ? (
          <div className="font-sans text-[11px] font-normal text-muted-foreground">
            {r.orSub}
          </div>
        ) : null}
      </TableCell>
      <TableCell
        className={`text-right font-mono text-xs tabular-nums ${
          r.bestCol === "sg" ? bestCellClass : "text-foreground"
        }`}
      >
        <div>{r.sgText}</div>
        {r.sgSub ? (
          <div className="font-sans text-[11px] font-normal text-muted-foreground">
            {r.sgSub}
          </div>
        ) : null}
      </TableCell>
      <TableCell className="text-right font-mono text-xs tabular-nums">
        <div
          className={
            (r.pctVsList ?? 0) > 0
              ? "font-semibold text-emerald-700 dark:text-emerald-300"
              : "font-medium text-muted-foreground"
          }
          title={
            r.pctVsList == null
              ? "Maker cache price not published, so the cached view is not like-for-like"
              : undefined
          }
        >
          {r.pctVsList == null
            ? "n/a"
            : r.pctVsList > 0
              ? `−${r.pctVsList}%`
              : "list"}
        </div>
        <div className="font-sans text-[11px] font-normal text-muted-foreground">
          {r.bestRouteName === "SayGM" ? (
            <a
              href={`${dataset.base}/go/home-table/`}
              rel="sponsored noopener"
              target="_blank"
              className="underline decoration-border underline-offset-2 hover:text-foreground hover:decoration-foreground"
            >
              SayGM
            </a>
          ) : r.bestRouteName === "Engy" ? (
            <a
              href={`${dataset.base}/go/engy-home-table/`}
              rel="sponsored noopener"
              target="_blank"
              className="underline decoration-border underline-offset-2 hover:text-foreground hover:decoration-foreground"
            >
              Engy
            </a>
          ) : (
            r.bestRouteName
          )}
        </div>
      </TableCell>
    </TableRow>
  );

  return (
    <div className="space-y-6">
      <div className="flex flex-col gap-3 rounded-xl border border-border bg-card p-4">
        <div className="flex flex-col gap-3 xl:flex-row xl:items-center xl:justify-between">
          <Tabs
            value={mode}
            onValueChange={(v) => setMode(v as WorkloadMode)}
            className="w-full xl:w-auto"
          >
            <TabsList className="flex h-auto w-full flex-wrap justify-start gap-1 p-1 sm:inline-flex sm:w-fit">
              <TabsTrigger value="std" className="px-3 py-1.5 text-xs sm:text-sm max-sm:min-h-10">
                Standard (per 1M)
              </TabsTrigger>
              <TabsTrigger value="cache" className="px-3 py-1.5 text-xs sm:text-sm max-sm:min-h-10">
                Coding agent (85% cached)
              </TabsTrigger>
              <TabsTrigger value="batch" className="px-3 py-1.5 text-xs sm:text-sm max-sm:min-h-10">
                Batch API (50% off direct)
              </TabsTrigger>
            </TabsList>
          </Tabs>

          <div className="flex flex-col gap-2 sm:flex-row sm:items-center">
            <div className="relative flex-1 sm:w-56">
              <Search className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" />
              <Input
                type="search"
                value={query}
                onChange={(e) => setQuery(e.target.value)}
                placeholder="Filter models..."
                aria-label="Find a model"
                className="pl-8 pr-7"
              />
              {query ? (
                <button
                  type="button"
                  onClick={() => setQuery("")}
                  aria-label="Clear filter"
                  className="absolute top-1/2 right-2 -translate-y-1/2 text-muted-foreground hover:text-foreground"
                >
                  <X className="size-3.5" />
                </button>
              ) : null}
            </div>

            <Select
              value={sort}
              onValueChange={(v) => {
                if (v) setSort(v as SortMode);
              }}
            >
              <SelectTrigger className="w-full sm:w-52" aria-label="Sort models by">
                <span className="text-xs text-muted-foreground">Sort:</span>
                <SelectValue>{SORT_LABELS[sort]}</SelectValue>
              </SelectTrigger>
              <SelectContent>
                <SelectItem value="maker">Maker</SelectItem>
                <SelectItem value="save">Biggest spread vs list</SelectItem>
                <SelectItem value="cheap">Lowest cost</SelectItem>
              </SelectContent>
            </Select>
          </div>
        </div>
        <p className="m-0 max-w-none text-xs text-muted-foreground">
          {MODE_NOTES[mode]}
        </p>

        {(() => {
          const allRows = [...frontierRows, ...openRows];
          if (allRows.length === 0) return null;
          const buckets = new Map<string, number>();
          for (const r of allRows) {
            const label =
              r.bestCol === "list"
                ? mode === "batch"
                  ? "Direct Batch"
                  : "Direct list"
                : r.bestCol === "cloud"
                  ? "Big clouds"
                  : r.bestRouteName;
            buckets.set(label, (buckets.get(label) || 0) + 1);
          }
          const entries = [...buckets.entries()].sort((a, b) => b[1] - a[1]);
          const colorMap: Record<string, string> = {
            SayGM: "bg-[#2b5e40] dark:bg-[#6bb286]",
            OpenRouter: "bg-[#4f7296] dark:bg-[#7ba6cf]",
            Engy: "bg-[#c4822a] dark:bg-[#dfa04b]",
            "Direct Batch": "bg-[#a75d52] dark:bg-[#d1867a]",
            "Direct list": "bg-[#8d8a7b] dark:bg-[#9c998c]",
            "Big clouds": "bg-[#7c6e91] dark:bg-[#a698bd]",
          };
          return (
            <div className="space-y-2 border-t border-border/70 pt-3">
              <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                <span className="font-medium text-foreground">
                  Lowest-price route split ({allRows.length} models shown)
                </span>
                <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-muted-foreground">
                  {entries.map(([label, count]) => (
                    <span key={label} className="inline-flex items-center gap-1.5">
                      <span
                        className={`inline-block size-2 rounded-xs ${colorMap[label] || "bg-muted-foreground"}`}
                      />
                      <span>
                        {label}{" "}
                        <strong className="font-mono font-semibold text-foreground">
                          {count}
                        </strong>
                      </span>
                    </span>
                  ))}
                </div>
              </div>
              <div className="flex h-2 w-full overflow-hidden rounded-full bg-muted">
                {entries.map(([label, count]) => (
                  <div
                    key={label}
                    style={{ width: `${(count / allRows.length) * 100}%` }}
                    className={`h-full transition-[width] duration-300 ${colorMap[label] || "bg-muted-foreground"}`}
                    title={`${label}: ${count} of ${allRows.length} models`}
                  />
                ))}
              </div>
            </div>
          );
        })()}
      </div>

      <div>
        <h3
          id="frontier-prices"
          className="mb-3 text-base font-semibold tracking-tight text-foreground"
        >
          Frontier models: Claude, GPT and Gemini
        </h3>
        <div className="overflow-hidden rounded-xl border border-border bg-card">
          <Table>
            <TableHeader>
              <TableRow className="bg-muted/50 hover:bg-muted/50">
                <TableHead>
                  <Button
                    type="button"
                    variant="ghost"
                    size="xs"
                    className="-ml-2 font-medium text-muted-foreground hover:text-foreground"
                    onClick={() => setSort("maker")}
                  >
                    Model
                    <ArrowUpDown className="size-3 opacity-60" />
                  </Button>
                </TableHead>
                <TableHead className="text-right">List price</TableHead>
                <TableHead className="hidden text-right sm:table-cell">
                  Big clouds
                </TableHead>
                <TableHead className="text-right">OpenRouter</TableHead>
                <TableHead className="text-right">
                  <a
                    href={`${dataset.base}/go/home-table/`}
                    rel="sponsored noopener"
                    target="_blank"
                    className="inline-flex items-center justify-end gap-0.5 text-muted-foreground underline decoration-border underline-offset-4 hover:text-foreground"
                  >
                    SayGM
                    <ArrowUpRight className="size-3" />
                  </a>
                </TableHead>
                <TableHead className="text-right">
                  <Button
                    type="button"
                    variant="ghost"
                    size="xs"
                    className="-mr-2 font-medium text-muted-foreground hover:text-foreground"
                    onClick={() => setSort(sort === "save" ? "cheap" : "save")}
                  >
                    Vs list
                    <ArrowUpDown className="size-3 opacity-60" />
                  </Button>
                </TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {groupedFrontier ? (
                groupedFrontier.map((group) => (
                  <React.Fragment key={group.maker}>
                    <TableRow className="bg-muted/35 hover:bg-muted/35">
                      <TableCell
                        colSpan={6}
                        className="py-2 text-xs font-semibold tracking-wide text-muted-foreground"
                      >
                        {group.maker}
                      </TableCell>
                    </TableRow>
                    {group.rows.map(renderFrontierRow)}
                  </React.Fragment>
                ))
              ) : frontierRows.length > 0 ? (
                frontierRows.map(renderFrontierRow)
              ) : (
                <TableRow>
                  <TableCell
                    colSpan={6}
                    className="py-8 text-center text-sm text-muted-foreground"
                  >
                    No Claude, GPT or Gemini model matches "{query}".
                  </TableCell>
                </TableRow>
              )}
            </TableBody>
          </Table>
        </div>

        <div className="mt-2.5 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-muted-foreground">
          <span data-at={checkedAt}>Prices checked {checkedHuman}</span>
          <a
            href={`${dataset.base}/price-changes/`}
            className="underline underline-offset-4 hover:text-foreground"
          >
            What changed
          </a>
          <button
            type="button"
            onClick={openReportDialog}
            className="cursor-pointer bg-transparent p-0 text-xs text-muted-foreground underline underline-offset-4 hover:text-foreground"
          >
            Report a wrong price
          </button>
        </div>
      </div>

      <div className="pt-2">
        <h3
          id="open-prices"
          className="mb-3 text-base font-semibold tracking-tight text-foreground"
        >
          Open models: DeepSeek, GLM, Qwen and Kimi
        </h3>
        <div className="overflow-hidden rounded-xl border border-border bg-card">
          <Table>
            <TableHeader>
              <TableRow className="bg-muted/50 hover:bg-muted/50">
                <TableHead>Model</TableHead>
                <TableHead className="hidden text-right sm:table-cell">
                  List price
                </TableHead>
                <TableHead className="text-right">OpenRouter†</TableHead>
                <TableHead className="text-right">
                  <a
                    href={`${dataset.base}/go/home-table/`}
                    rel="sponsored noopener"
                    target="_blank"
                    className="inline-flex items-center justify-end gap-0.5 text-muted-foreground underline decoration-border underline-offset-4 hover:text-foreground"
                  >
                    SayGM
                    <ArrowUpRight className="size-3" />
                  </a>
                </TableHead>
                <TableHead className="text-right">
                  <a
                    href={`${dataset.base}/go/engy-home-table/`}
                    rel="sponsored noopener"
                    target="_blank"
                    className="inline-flex items-center justify-end gap-0.5 text-muted-foreground underline decoration-border underline-offset-4 hover:text-foreground"
                  >
                    Engy
                    <ArrowUpRight className="size-3" />
                  </a>
                </TableHead>
                <TableHead className="text-right">Vs list</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {openRows.length > 0 ? (
                openRows.map((r) => (
                  <TableRow key={r.model.slug} className="hover:bg-muted/40">
                    <TableCell className="font-medium text-foreground">
                      <a
                        href={`${dataset.base}/models/${r.model.slug}/`}
                        className="text-foreground underline-offset-4 hover:underline"
                      >
                        {r.model.n}
                      </a>
                      {r.model.nt ? "*" : ""}
                      {r.model.tag ? (
                        <span className="ml-1.5 inline-block rounded border border-emerald-500/25 bg-emerald-500/10 px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-emerald-700 dark:text-emerald-300">
                          {r.model.tag}
                        </span>
                      ) : null}
                    </TableCell>
                    <TableCell
                      className={`hidden text-right font-mono text-xs tabular-nums sm:table-cell ${
                        r.bestCol === "list" ? bestCellClass : "text-foreground"
                      }`}
                    >
                      <div>{r.listText}</div>
                      {r.listSub ? (
                        <div className="font-sans text-[11px] font-normal text-muted-foreground">
                          {r.listSub}
                        </div>
                      ) : null}
                    </TableCell>
                    <TableCell
                      className={`text-right font-mono text-xs tabular-nums ${
                        r.bestCol === "or" ? bestCellClass : "text-foreground"
                      }`}
                    >
                      <div>{r.orText}</div>
                      {r.orSub ? (
                        <div className="font-sans text-[11px] font-normal text-muted-foreground">
                          {r.orSub}
                        </div>
                      ) : null}
                    </TableCell>
                    <TableCell
                      className={`text-right font-mono text-xs tabular-nums ${
                        r.bestCol === "sg" ? bestCellClass : "text-foreground"
                      }`}
                    >
                      <div>{r.sgText}</div>
                      {r.sgSub ? (
                        <div className="font-sans text-[11px] font-normal text-muted-foreground">
                          {r.sgSub}
                        </div>
                      ) : null}
                    </TableCell>
                    <TableCell
                      className={`text-right font-mono text-xs tabular-nums ${
                        r.bestCol === "en" ? bestCellClass : "text-foreground"
                      }`}
                    >
                      {r.enText ? (
                        <>
                          <div>{r.enText}</div>
                          {r.enSub ? (
                            <div className="font-sans text-[11px] font-normal text-muted-foreground">
                              {r.enSub}
                            </div>
                          ) : null}
                        </>
                      ) : (
                        <span className="text-muted-foreground">—</span>
                      )}
                    </TableCell>
                    <TableCell className="text-right font-mono text-xs tabular-nums">
                      <div
                        className={
                          (r.pctVsList ?? 0) > 0
                            ? "font-semibold text-emerald-700 dark:text-emerald-300"
                            : "font-medium text-muted-foreground"
                        }
                        title={
                          r.pctVsList == null
                            ? "Maker cache price not published, so the cached view is not like-for-like"
                            : undefined
                        }
                      >
                        {r.pctVsList == null
                          ? "n/a"
                          : r.pctVsList > 0
                            ? `−${r.pctVsList}%`
                            : "list"}
                      </div>
                      <div className="font-sans text-[11px] font-normal text-muted-foreground">
                        {r.bestRouteName === "SayGM" ? (
                          <a
                            href={`${dataset.base}/go/home-table/`}
                            rel="sponsored noopener"
                            target="_blank"
                            className="underline decoration-border underline-offset-2 hover:text-foreground hover:decoration-foreground"
                          >
                            SayGM
                          </a>
                        ) : r.bestRouteName === "Engy" ? (
                          <a
                            href={`${dataset.base}/go/engy-home-table/`}
                            rel="sponsored noopener"
                            target="_blank"
                            className="underline decoration-border underline-offset-2 hover:text-foreground hover:decoration-foreground"
                          >
                            Engy
                          </a>
                        ) : (
                          r.bestRouteName
                        )}
                      </div>
                    </TableCell>
                  </TableRow>
                ))
              ) : (
                <TableRow>
                  <TableCell
                    colSpan={6}
                    className="py-8 text-center text-sm text-muted-foreground"
                  >
                    No open model matches "{query}".
                  </TableCell>
                </TableRow>
              )}
            </TableBody>
          </Table>
        </div>
      </div>
    </div>
  );
}