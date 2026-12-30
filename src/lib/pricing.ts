export interface CloudBestRaw {
  i: number;
  o: number;
  c: number | null;
  w: string;
}

export interface FormattedPrices {
  list_in: string;
  list_out: string;
  list_cache: string;
  or_in: string;
  or_out: string;
  or_cache: string;
  sg_in: string;
  sg_out: string;
  sg_cache: string;
  en_in?: string;
  en_out?: string;
  en_cache?: string;
}

export interface LptModel {
  slug: string;
  n: string;
  c: boolean;
  mk: string;
  bt: boolean;
  cl: CloudBestRaw | null;
  li: number;
  lo: number;
  lc: number | null;
  si: number;
  so: number;
  sc: number | null;
  oi: number;
  oo: number;
  oc: number | null;
  ei: number | null;
  eo: number | null;
  ec: number | null;
  tag?: string;
  nt?: boolean;
  br?: string;
  bvl?: number;
  bb?: number;
  f?: FormattedPrices;
}

export interface LptDataset {
  fee: number;
  base: string;
  start: string;
  models: LptModel[];
}

export interface RouteCandidate {
  name: string;
  v: number;
  c: boolean;
}

export interface ModelCostBreakdown {
  list: number;
  or: number;
  sg: number;
  en: number | null;
  best: RouteCandidate;
  hasC: boolean;
  p: number;
  /** False when the saving compares a cached route with an uncached maker price, so the percentage would overstate it. */
  pFair: boolean;
}

const usdFormatter = new Intl.NumberFormat("en-US", {
  style: "currency",
  currency: "USD",
  maximumFractionDigits: 2,
});

export function formatUsd(value: number): string {
  return usdFormatter.format(value);
}

export function formatPerM(value: number): string {
  if (value >= 10) return `$${value.toFixed(2)}`;
  if (value >= 1) return `$${value.toFixed(2)}`;
  if (value >= 0.1) return `$${value.toFixed(2)}`;
  return `$${Number(value.toFixed(3))}`;
}

export function routeCost(
  inp: number,
  out: number,
  cache: number | null | undefined,
  inM: number,
  outM: number,
  cacheShare: number,
  mult = 1
): number {
  const hasCache = cache != null;
  const c = hasCache ? cacheShare : 0;
  return (inM * (1 - c) * inp + inM * c * (hasCache ? cache : 0) + outM * out) * mult;
}

export function computeModelCost(
  m: LptModel,
  fee: number,
  inM: number,
  outM: number,
  cacheShare: number
): ModelCostBreakdown {
  const list = routeCost(m.li, m.lo, m.lc, inM, outM, cacheShare, 1);
  const or = routeCost(m.oi, m.oo, m.oc, inM, outM, cacheShare, 1 + fee);
  const sg = routeCost(m.si, m.so, m.sc, inM, outM, cacheShare, 1);
  const en =
    m.ei != null && m.eo != null
      ? routeCost(m.ei, m.eo, m.ec, inM, outM, cacheShare, 1)
      : null;

  const routes: RouteCandidate[] = [
    { name: "Maker list", v: list, c: m.lc != null },
    { name: "OpenRouter", v: or, c: m.oc != null },
    { name: "SayGM", v: sg, c: m.sc != null },
  ];
  if (en != null) {
    routes.push({ name: "Engy", v: en, c: m.ec != null });
  }
  const best = routes.reduce((a, b) => (b.v < a.v ? b : a));
  const hasC = m.lc != null || m.oc != null || m.sc != null || m.ec != null;
  const p = list > 0 ? Math.round((1 - best.v / list) * 100) : 0;
  // A cached workload priced against an uncached maker rate is not a like-for-like spread.
  const pFair = !(cacheShare > 0 && m.lc == null);
  return { list, or, sg, en, best, hasC, p, pFair };
}

export function readLptDataset(): LptDataset | null {
  const el = document.getElementById("lpt-data");
  if (!el || !el.textContent) return null;
  try {
    return JSON.parse(el.textContent) as LptDataset;
  } catch {
    return null;
  }
}
