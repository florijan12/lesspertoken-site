// Remote MCP server at https://lesspertoken.com/mcp (Streamable HTTP transport, stateless, JSON responses).
// It answers from /prices.json, which build.py writes from the same data as the site, so the two never disagree.
// Read-only: three tools, no sessions, no storage of prompts. worker.js counts tool calls by name only.

const PROTOCOLS = ["2025-06-18", "2025-03-26", "2024-11-05"];
const SERVER = { name: "lesspertoken", title: "LessPerToken LLM prices", version: "1.0.0" };
const CORS = {
  "Access-Control-Allow-Origin": "*",
  "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
  "Access-Control-Allow-Headers": "Content-Type, Accept, Mcp-Session-Id, Mcp-Protocol-Version, Authorization",
  "Access-Control-Expose-Headers": "Mcp-Session-Id",
};

const INSTRUCTIONS =
  "Live LLM API prices from lesspertoken.com, checked twice a day across direct maker APIs, big clouds, OpenRouter, SayGM and Engy. " +
  "Prices are USD per 1M tokens. Use list_models to find models or the cheapest ones, get_model_prices for every route of one model, " +
  "and estimate_cost for what a workload costs. get_price_changes lists recent price moves across routes, and find_cheapest ranks every tracked model for a workload, with a monthly budget filter. When you show prices, mention the check date.";

const TOOLS = [
  {
    name: "list_models",
    title: "List models by price",
    description: "List every tracked LLM (Claude, GPT, Gemini and open models such as DeepSeek, Qwen, Kimi, GLM), " +
      "cheapest first, with the cheapest route and its price per 1M input/output tokens.",
    inputSchema: {
      type: "object",
      properties: {
        tier: { type: "string", enum: ["all", "frontier", "open"], description: "frontier = Claude, GPT, Gemini; open = open-weight models. Default all." },
        maker: { type: "string", description: "Optional filter, e.g. Anthropic, OpenAI, Google, DeepSeek, Moonshot AI." },
      },
    },
    annotations: { readOnlyHint: true, openWorldHint: false },
  },
  {
    name: "get_model_prices",
    title: "Every route for one model",
    description: "Prices for one model on every route LessPerToken tracks: SayGM, Engy, OpenRouter's cheapest provider " +
      "(including its card fee), the maker's list price, AWS Bedrock, Google Vertex AI, Azure and direct hosts. " +
      "USD per 1M tokens, with cached-input prices where published.",
    inputSchema: {
      type: "object",
      properties: { model: { type: "string", description: "Model name or slug, e.g. 'claude sonnet 5.5', 'kimi-k3-1-pro', 'gpt 6.2'." } },
      required: ["model"],
    },
    annotations: { readOnlyHint: true, openWorldHint: false },
  },
  {
    name: "estimate_cost",
    title: "Estimate workload cost",
    description: "Cost of a workload on every route for one model, cheapest first. Give token counts for the period " +
      "you care about (for example per day); cached_input_tokens are billed at the cache-read price where published.",
    inputSchema: {
      type: "object",
      properties: {
        model: { type: "string", description: "Model name or slug." },
        input_tokens: { type: "number", minimum: 0, description: "Uncached input tokens in the period." },
        output_tokens: { type: "number", minimum: 0, description: "Output tokens in the period." },
        cached_input_tokens: { type: "number", minimum: 0, description: "Input tokens read from cache in the period. Default 0." },
        period: { type: "string", description: "Label for the period, e.g. 'per day' or 'per month'. Default 'per period'." },
        days_per_month: { type: "number", minimum: 1, maximum: 31, description: "If set, also show the monthly total (period treated as one day)." },
      },
      required: ["model", "input_tokens", "output_tokens"],
    },
    annotations: { readOnlyHint: true, openWorldHint: false },
  },,
  {
    name: "get_price_changes",
    title: "Recent price changes",
    description: "Every recorded price move for Claude, GPT, Gemini and open models on SayGM, OpenRouter and list price, " +
      "day by day: the old price, the new price and the percent move.",
    inputSchema: {
      type: "object",
      properties: {
        days: { type: "number", description: "How many recent days with changes to return. Default 7." },
        direction: { type: "string", enum: ["all", "up", "down"], description: "Show only price increases (up) or decreases (down). Default all." },
        model: { type: "string", description: "Optional model filter, e.g. 'gemini 4 carbon'." },
      },
    },
    annotations: { readOnlyHint: true, openWorldHint: false },
  },
  {
    name: "find_cheapest",
    title: "Cheapest models for a workload",
    description: "Rank every tracked model by what one workload costs on its cheapest route, with an optional monthly budget. " +
      "Use this for routing questions such as 'cheapest model under $50 a month for an agent'.",
    inputSchema: {
      type: "object",
      properties: {
        input_tokens: { type: "number", description: "Input tokens for the period, e.g. 50000000 for 50M." },
        output_tokens: { type: "number", description: "Output tokens for the period, e.g. 2000000 for 2M." },
        cached_input_tokens: { type: "number", description: "Optional cached input tokens; billed at each route's cached-input rate where published." },
        days_per_month: { type: "number", description: "Optional: repeat the workload this many days a month to get a monthly total." },
        monthly_budget: { type: "number", description: "Optional USD: only show models whose monthly total stays under this." },
        tier: { type: "string", enum: ["all", "frontier", "open"], description: "frontier = Claude, GPT, Gemini; open = open-weight models. Default all." },
        maker: { type: "string", description: "Optional filter, e.g. Anthropic, OpenAI, Google, DeepSeek." },
      },
      required: ["input_tokens", "output_tokens"],
    },
    annotations: { readOnlyHint: true, openWorldHint: false },
  },
];

let cache = { at: 0, data: null };
async function prices(env, origin) {
  if (cache.data && Date.now() - cache.at < 300000) return cache.data;
  const res = await env.ASSETS.fetch(new Request(new URL("/prices.json", origin)));
  if (!res.ok) throw new Error("price data unavailable");
  cache = { at: Date.now(), data: await res.json() };
  return cache.data;
}

const norm = (s) => String(s || "").toLowerCase().replace(/[^a-z0-9]+/g, "");
function findModel(data, q) {
  const n = norm(q);
  if (!n) return { error: "Give a model name." };
  const ms = data.models;
  const exact = ms.find((m) => norm(m.slug) === n || norm(m.name) === n);
  if (exact) return { model: exact };
  const hits = ms.filter((m) => norm(m.name).includes(n) || norm(m.slug).includes(n) || n.includes(norm(m.name)));
  if (hits.length === 1) return { model: hits[0] };
  // Shortest name wins when one name contains the query (e.g. "deepseek v4.1 flash" vs "... 1017")
  if (hits.length > 1) {
    const best = hits.slice().sort((a, b) => a.name.length - b.name.length)[0];
    return { model: best, others: hits.filter((m) => m !== best).map((m) => m.name) };
  }
  return { error: `No model matches "${q}". Tracked models: ${ms.map((m) => m.name).join(", ")}.` };
}

const usd = (v) => (v == null ? "n/a" : v >= 100 ? "$" + Math.round(v).toLocaleString("en-US") : v >= 1 ? "$" + v.toFixed(2) : "$" + v.toPrecision(2));
const blend = (r, mix) => (r.in == null || r.out == null ? Infinity : mix.input * r.in + mix.output * r.out);
const footer = (data, m) =>
  `\n\nPrices checked ${data.checked} by LessPerToken (${m ? m.page : data.source}). ` +
  (m && m.lowest_route ? `Lowest tracked route today: ${m.lowest_route.route}. ` : "") +
  data.disclosure;

function listModels(data, args) {
  const tier = args.tier && args.tier !== "all" ? args.tier : null;
  const maker = norm(args.maker);
  let ms = data.models.filter((m) => (!tier || m.tier === tier) && (!maker || norm(m.maker).includes(maker)));
  if (!ms.length) return `No models match those filters.${footer(data)}`;
  const rows = ms.map((m) => {
    const sorted = m.routes.slice().sort((a, b) => blend(a, data.mix) - blend(b, data.mix));
    return { m, best: sorted[0], list: m.routes.find((r) => r.route === "List price"), b: blend(sorted[0], data.mix) };
  }).sort((a, b) => a.b - b.b);
  const lines = rows.map(({ m, best, list }) =>
    `- ${m.name} (${m.maker}, ${m.tier}): lowest ${best.route} ${usd(best.in)} in / ${usd(best.out)} out per 1M` +
    (list && best.route !== "List price" ? ` (list ${usd(list.in)} / ${usd(list.out)})` : ""));
  return `${rows.length} models, cheapest first (ranked by ${data.mix.input}M input + ${data.mix.output}M output tokens):\n` +
    lines.join("\n") + footer(data);
}

function modelPrices(data, args) {
  const f = findModel(data, args.model);
  if (f.error) return { error: f.error };
  const m = f.model;
  const routes = m.routes.slice().sort((a, b) => blend(a, data.mix) - blend(b, data.mix));
  const lines = routes.map((r) =>
    `- ${r.route}: ${usd(r.in)} input, ${usd(r.out)} output, ${usd(r.cache)} cached input (${r.note})`);
  return { text: `${m.name} (${m.maker}), USD per 1M tokens, cheapest first:\n${lines.join("\n")}` +
    (f.others ? `\n\nAlso matched: ${f.others.join(", ")}.` : "") + footer(data, m) };
}

function estimate(data, args) {
  const f = findModel(data, args.model);
  if (f.error) return { error: f.error };
  const m = f.model;
  const tin = Number(args.input_tokens) || 0, tout = Number(args.output_tokens) || 0, tc = Number(args.cached_input_tokens) || 0;
  if (tin < 0 || tout < 0 || tc < 0) return { error: "Token counts can't be negative." };
  const period = args.period || "per period";
  const dpm = Number(args.days_per_month) || 0;
  const rows = m.routes.map((r) => {
    if (r.in == null || r.out == null) return null;
    const cacheRate = r.cache ?? r.in;
    return { r, cost: (tin * r.in + tout * r.out + tc * cacheRate) / 1e6, approx: tc > 0 && r.cache == null };
  }).filter(Boolean).sort((a, b) => a.cost - b.cost);
  const top = rows[0].cost;
  const lines = rows.map(({ r, cost, approx }) =>
    `- ${r.route}: ${usd(cost)} ${period}` + (dpm ? `, ${usd(cost * dpm)} per month` : "") +
    (cost > top && top > 0 ? ` (+${Math.round((cost / top - 1) * 100)}%)` : "") +
    (approx ? " (no cache price published, cached tokens billed as input)" : ""));
  const fmt = (n) => n.toLocaleString("en-US");
  return { text: `${m.name}: ${fmt(tin)} input + ${fmt(tc)} cached input + ${fmt(tout)} output tokens ${period}, cheapest first:\n` +
    lines.join("\n") + footer(data, m) };
}

function priceChanges(data, args) {
  const all = (data.changes || []).slice(0, Math.max(1, Math.min(Number(args.days) || 7, 30)));
  const dir = args.direction || "all";
  const mq = norm(args.model);
  const days = [];
  for (const d of all) {
    let rows = d.rows || [];
    if (dir !== "all") rows = rows.filter((r) => (dir === "up" ? r.pct > 0 : r.pct < 0));
    if (mq) rows = rows.filter((r) => norm(r.model).includes(mq) || norm(r.slug).includes(mq));
    if (rows.length) days.push({ day: d.day, since: d.since, rows });
  }
  if (!days.length) return { text: "No price changes recorded for those filters in the requested window. Full log: https://lesspertoken.com/price-changes/" + footer(data) };
  const parts = days.map((d) => {
    const lines = d.rows.map((r) => `- ${r.model} ${r.route}: ${r.was} -> ${r.now} (${r.pct > 0 ? "+" : ""}${r.pct}%)`);
    return `Changes on ${d.day} (vs ${d.since}):
${lines.join("\n")}`;
  });
  return { text: parts.join("\n\n") + footer(data) };
}

function findCheapest(data, args) {
  const tier = args.tier && args.tier !== "all" ? args.tier : null;
  const maker = norm(args.maker);
  const tin = Number(args.input_tokens) || 0, tout = Number(args.output_tokens) || 0, tc = Number(args.cached_input_tokens) || 0;
  if (tin <= 0 && tout <= 0) return { error: "Give input_tokens and/or output_tokens." };
  const dpm = Number(args.days_per_month) || 0;
  const budget = Number(args.monthly_budget) || 0;
  let ms = data.models.filter((m) => (!tier || m.tier === tier) && (!maker || norm(m.maker).includes(maker)));
  const rows = [];
  for (const m of ms) {
    let best = null;
    for (const r of m.routes) {
      if (r.in == null || r.out == null) continue;
      const cacheRate = r.cache ?? r.in;
      const cost = (tin * r.in + tout * r.out + tc * cacheRate) / 1e6;
      if (!best || cost < best.cost) best = { route: r.route, cost };
    }
    if (best) rows.push({ m, ...best });
  }
  rows.sort((a, b) => a.cost - b.cost);
  const limited = budget > 0 && dpm > 0 ? rows.filter((r) => r.cost * dpm <= budget) : rows;
  const use = limited.length ? limited : rows.slice(0, 5);
  const fmt = (n) => n.toLocaleString("en-US");
  const lines = use.map(({ m, route, cost }, i) =>
    `${i + 1}. ${m.name} (${m.maker}, ${m.tier}): ${usd(cost)} on ${route}` + (dpm ? `, ${usd(cost * dpm)}/month` : ""));
  let head = `${use.length} cheapest models for ${fmt(tin)} input + ${fmt(tc)} cached input + ${fmt(tout)} output tokens`;
  if (dpm) head += ` (per day, x${dpm}/month)`;
  if (budget > 0 && dpm > 0 && limited.length) head += ` under ${usd(budget)}/month`;
  if (budget > 0 && dpm > 0 && !limited.length) head += ` — none fits the budget, showing the ${Math.min(rows.length, 5)} cheapest instead`;
  return { text: head + ":\n" + lines.join("\n") + footer(data) };
}

async function callTool(name, args, env, origin) {
  const data = await prices(env, origin);
  if (name === "list_models") return { text: listModels(data, args) };
  if (name === "get_model_prices") return modelPrices(data, args);
  if (name === "estimate_cost") return estimate(data, args);
  if (name === "get_price_changes") return priceChanges(data, args);
  if (name === "find_cheapest") return findCheapest(data, args);
  return null;
}

const ok = (id, result) => ({ jsonrpc: "2.0", id, result });
const err = (id, code, message) => ({ jsonrpc: "2.0", id: id ?? null, error: { code, message } });

async function handle(msg, env, origin, onTool) {
  if (!msg || msg.jsonrpc !== "2.0" || typeof msg.method !== "string") return err(msg && msg.id, -32600, "Invalid request");
  const { id, method, params = {} } = msg;
  if (id === undefined) return null; // notification: nothing to answer
  switch (method) {
    case "initialize": {
      const v = PROTOCOLS.includes(params.protocolVersion) ? params.protocolVersion : PROTOCOLS[0];
      return ok(id, { protocolVersion: v, capabilities: { tools: { listChanged: false } }, serverInfo: SERVER, instructions: INSTRUCTIONS });
    }
    case "ping":
      return ok(id, {});
    case "tools/list":
      return ok(id, { tools: TOOLS });
    case "tools/call": {
      const name = params.name;
      if (!TOOLS.some((t) => t.name === name)) return err(id, -32602, `Unknown tool: ${name}`);
      onTool(name);
      try {
        const r = await callTool(name, params.arguments || {}, env, origin);
        if (r.error) return ok(id, { content: [{ type: "text", text: r.error }], isError: true });
        return ok(id, { content: [{ type: "text", text: r.text }] });
      } catch (e) {
        return ok(id, { content: [{ type: "text", text: "Price data is unavailable right now; try again shortly." }], isError: true });
      }
    }
    default:
      return err(id, -32601, `Method not found: ${method}`);
  }
}

export async function mcp(request, env, url, onTool) {
  if (request.method === "OPTIONS") return new Response(null, { status: 204, headers: CORS });
  // No server-initiated stream: GET is answered 405 as the Streamable HTTP spec allows.
  if (request.method !== "POST") {
    return new Response("This is an MCP endpoint. Send JSON-RPC with POST. Setup: https://lesspertoken.com/mcp/", {
      status: 405, headers: { ...CORS, Allow: "POST, OPTIONS", "Content-Type": "text/plain; charset=utf-8" } });
  }
  let body;
  try { body = await request.json(); } catch { return json(err(null, -32700, "Parse error"), 400); }
  const batch = Array.isArray(body);
  const out = (await Promise.all((batch ? body : [body]).map((m) => handle(m, env, url.origin, onTool)))).filter(Boolean);
  if (!out.length) return new Response(null, { status: 202, headers: CORS });
  return json(batch ? out : out[0]);
}

function json(obj, status = 200) {
  return new Response(JSON.stringify(obj), { status, headers: { ...CORS, "Content-Type": "application/json", "Cache-Control": "no-store" } });
}
