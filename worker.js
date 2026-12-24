// Serves the static site from dist/. When a request asks for Markdown
// (Accept: text/markdown), it returns the page's index.md copy instead, which md.py writes at build time.
//
// It also counts SayGM / Engy clicks: every /go/<page>-<spot>/ request is recorded in the ClickCounter
// Durable Object (time, button, source page, country, human/agent/bot; no IP, no cookies), and
// /stats/ shows the totals to whoever holds STATS_KEY (a Worker secret set in the Cloudflare dashboard).
// /mcp is a read-only MCP server for LLM prices (see mcp.js).
import { DurableObject } from "cloudflare:workers";
import { mcp } from "./mcp.js";
// LLM Cost Check Pro: GitHub App webhook (pro/github-app.js).
import { proWebhook } from "./pro/github-app.js";

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);

    // One canonical copy of the site: send plain-http requests to https with a permanent redirect.
    // (Local dev on localhost / workers.dev previews is left alone.)
    if (url.protocol === "http:" && !/^(localhost|127\.0\.0\.1)(:\d+)?$/.test(url.host)) {
      url.protocol = "https:";
      return Response.redirect(url.toString(), 301);
    }

    if (url.pathname === "/stats" || url.pathname.startsWith("/stats/")) return stats(request, env, url);
    if (url.pathname === "/api/pro/webhook") return proWebhook(request, env, ctx);
    if (url.pathname === "/api/seen") return seen(request, env, url, ctx);
    if (url.pathname === "/api/waitlist") return waitlist(request, env, url);
    if (url.pathname === "/api/report") return report(request, env, url);

    // Remote MCP server (mcp.js). Browsers opening /mcp get the setup page at /mcp/ instead.
    const accept = request.headers.get("Accept") || "";
    if (url.pathname === "/mcp" && request.method === "GET" && /text\/html/.test(accept)) return Response.redirect(url.origin + "/mcp/", 302);
    if (url.pathname === "/mcp" || (url.pathname === "/mcp/" && request.method !== "GET" && request.method !== "HEAD")) {
      return mcp(request, env, url, (tool) => {
        if (env.CLICKS) ctx.waitUntil(recordView(request, env, new URL("/mcp/" + tool, url.origin), "mcp").catch(() => {}));
      });
    }
    const countView = (format) => {
      if (env.CLICKS && request.method === "GET") ctx.waitUntil(recordView(request, env, url, format).catch(() => {}));
    };
    if (url.pathname.startsWith("/go/") && request.method === "GET" && env.CLICKS) {
      ctx.waitUntil(recordClick(request, env, url).catch(() => {}));
    }

    const wantsMd = /text\/markdown/i.test(request.headers.get("Accept") || "");
    const isPage = !/\.[a-z0-9]+$/i.test(url.pathname) && !url.pathname.startsWith("/go/");
    const mdPath = url.pathname.replace(/\/?$/, "/") + "index.md";

    if (wantsMd && isPage && (request.method === "GET" || request.method === "HEAD")) {
      const res = await env.ASSETS.fetch(new Request(new URL(mdPath, url.origin), { method: request.method }));
      if (res.ok) { countView("md"); return markdown(res); }
    }

    const res = await env.ASSETS.fetch(request);
    if (url.pathname.endsWith(".md")) { if (res.ok) countView("md"); return markdown(res); }
    if (isPage && (res.headers.get("Content-Type") || "").includes("text/html")) {
      if (res.ok) countView("html");
      const h = new Headers(res.headers);
      h.append("Vary", "Accept");
      h.append("Link", `<${mdPath}>; rel="alternate"; type="text/markdown"`);
      return new Response(res.body, { status: res.status, statusText: res.statusText, headers: h });
    }
    return res;
  },
};

function markdown(res) {
  const h = new Headers(res.headers);
  h.set("Content-Type", "text/markdown; charset=utf-8");
  h.append("Vary", "Accept");
  h.set("X-Robots-Tag", "noindex"); // keep Google on the HTML pages
  return new Response(res.body, { status: res.status, statusText: res.statusText, headers: h });
}

// ---------- click counting ----------

// Visitor types, from the User-Agent header (which anyone can fake, so treat them as approximate).
// AI agent: an assistant fetching a page because a user asked it to, right now.
const AI_AGENT_RE = /ChatGPT-User|Claude-User|Perplexity-User|MistralAI-User|DuckAssistBot|Google-Agent|GoogleAgent|Operator|YouBot/i;
// AI crawler: collecting pages for training or for an AI search index.
const AI_CRAWLER_RE = /GPTBot|OAI-SearchBot|ClaudeBot|Claude-SearchBot|anthropic-ai|Claude-Web|PerplexityBot|CCBot|Bytespider|Amazonbot|meta-externalagent|meta-externalfetcher|cohere-ai|cohere-training|Google-CloudVertexBot|Diffbot|ImagesiftBot|Timpibot|PetalBot|AI2Bot|Kangaroo Bot|PanguBot|Ai2Bot|omgili|webzio/i;
const SEARCH_RE = /Googlebot|Google-InspectionTool|GoogleOther|Storebot-Google|bingbot|BingPreview|DuckDuckBot|YandexBot|Baiduspider|Applebot|Qwantbot|SeznamBot|Yeti\/|Sogou|MojeekBot|Bravebot/i;
const BOT_RE = /bot\b|bot\/|crawl|spider|slurp|preview|facebookexternalhit|embedly|whatsapp|telegram|discord|curl\/|wget|python-requests|python-urllib|httpx|aiohttp|go-http-client|okhttp|java\/|headless|lighthouse|pingdom|uptime|monitor|scrapy|node-fetch|axios|undici/i;

function visitorType(request) {
  const ua = request.headers.get("User-Agent") || "";
  if (!ua) return "bot";
  if (AI_AGENT_RE.test(ua)) return "ai_agent";
  if (AI_CRAWLER_RE.test(ua)) return "ai_crawler";
  if (SEARCH_RE.test(ua)) return "search";
  if (BOT_RE.test(ua)) return "bot";
  return "person";
}

function isPrefetch(request) {
  const purpose = request.headers.get("Sec-Purpose") || request.headers.get("Purpose") || "";
  return /prefetch|prerender/i.test(purpose);
}

// Clicks keep their three groups: human, agent, bot. Link prefetches aren't clicks.
function kindOf(request, url) {
  if (isPrefetch(request)) return "bot";
  const v = visitorType(request);
  if (v === "ai_agent") return "agent";
  if (v !== "person") return "bot";
  // A browser-looking visit counts as a person's click only with proof of a real click:
  // Sec-Fetch-User: ?1 (sent on user-activated navigation) or a referrer from this site.
  // Scrapers that fetch /go/ links directly send neither and are kept apart as "suspect".
  if (request.headers.get("Sec-Fetch-User") === "?1") return "human";
  try { if (new URL(request.headers.get("Referer") || "").host === url.host) return "human"; } catch { /* no referer */ }
  return "suspect";
}

// The owner's browser carries lpt_owner (set when /stats/ is opened with the key): its visits
// aren't counted and its clicks are stored as "owner", so they don't inflate the numbers.
async function isOwner(request, env) {
  const m = (request.headers.get("Cookie") || "").match(/(?:^|;\s*)lpt_owner=([a-f0-9]{64})/);
  return !!(m && env.STATS_KEY && m[1] === await sha256(env.STATS_KEY));
}

// Pages send a beacon to /api/seen once their script has run for a moment. Only browsers that run
// JavaScript get here, so these "confirmed people" leave out most scrapers that fake a browser.
// Waitlist for the paid LLM Cost Check tier. Stores the email, the plan, the page and the country,
// nothing else; the owner sees the list on /stats/. Works with and without JavaScript.
async function waitlist(request, env, url) {
  const isForm = /application\/x-www-form-urlencoded|multipart\/form-data/i.test(request.headers.get("Content-Type") || "");
  const answer = (ok, msg, status = 200) => isForm
    ? Response.redirect(url.origin + "/check/?joined=" + (ok ? "1" : "0") + "#pro", 303)
    : new Response(JSON.stringify({ ok, message: msg }), { status, headers: { "Content-Type": "application/json", "Cache-Control": "no-store" } });
  if (request.method !== "POST" || !env.CLICKS) return answer(false, "Use POST.", 405);
  const site = request.headers.get("Sec-Fetch-Site");
  if (site && site !== "same-origin") return answer(false, "Not allowed.", 403);
  let d = {};
  try { d = isForm ? Object.fromEntries(await request.formData()) : await request.json(); } catch { return answer(false, "Couldn't read the form.", 400); }
  if (d.website) return answer(true, "Thanks."); // honeypot field that people never fill in
  const email = String(d.email || "").trim().toLowerCase().slice(0, 200);
  if (!/^[^\s@]+@[^\s@]+\.[a-z]{2,}$/i.test(email)) return answer(false, "That email address doesn't look right.", 400);
  const plan = /^[a-z0-9-]{1,40}$/.test(d.plan || "") ? d.plan : "action-pro";
  const source = /^\/[a-z0-9\-\/]{0,80}$/i.test(d.source || "") ? d.source : "";
  const stub = env.CLICKS.get(env.CLICKS.idFromName("all"));
  await stub.join(email, plan, source, (request.cf && request.cf.country) || "");
  return answer(true, "You're on the list. We'll email you once, when it launches.");
}

// "Report a wrong price" form. Stores the message, an optional source link and email, the page and
// the country; the owner reads them on /stats/. Works with and without JavaScript.
async function report(request, env, url) {
  const isForm = /application\/x-www-form-urlencoded|multipart\/form-data/i.test(request.headers.get("Content-Type") || "");
  const answer = (ok, msg, status = 200) => isForm
    ? Response.redirect(url.origin + "/corrections/?reported=" + (ok ? "1" : "0"), 303)
    : new Response(JSON.stringify({ ok, message: msg }), { status, headers: { "Content-Type": "application/json", "Cache-Control": "no-store" } });
  if (request.method !== "POST" || !env.CLICKS) return answer(false, "Use POST.", 405);
  const site = request.headers.get("Sec-Fetch-Site");
  if (site && site !== "same-origin") return answer(false, "Not allowed.", 403);
  let d = {};
  try { d = isForm ? Object.fromEntries(await request.formData()) : await request.json(); } catch { return answer(false, "Couldn't read the form.", 400); }
  if (d.website) return answer(true, "Thanks, we got it."); // honeypot
  const message = String(d.message || "").trim().slice(0, 1500);
  if (message.length < 5) return answer(false, "Please say what's wrong.", 400);
  const source = /^https?:\/\/\S{3,300}$/i.test(String(d.source || "").trim()) ? String(d.source).trim() : "";
  const email = /^[^\s@]{1,100}@[^\s@]+\.[a-z]{2,}$/i.test(String(d.email || "").trim()) ? String(d.email).trim().toLowerCase().slice(0, 200) : "";
  const page = /^\/[a-z0-9\-\/]{0,120}$/i.test(d.page || "") ? d.page : "";
  const stub = env.CLICKS.get(env.CLICKS.idFromName("all"));
  const ok = await stub.report(message, source, email, page, (request.cf && request.cf.country) || "");
  if (!ok) return answer(false, "We've had a lot of reports today. Please message us on X (@lesspertoken) instead.", 429);
  return answer(true, "Thanks, we got it. We check every report against the source.");
}

async function seen(request, env, url, ctx) {
  const ok = new Response(null, { status: 204 });
  if (request.method !== "POST" || !env.CLICKS) return ok;
  const site = request.headers.get("Sec-Fetch-Site");
  if (site && site !== "same-origin") return ok;
  if (visitorType(request) !== "person" || isPrefetch(request) || await isOwner(request, env)) return ok;
  const path = (await request.text()).trim().slice(0, 200);
  if (!/^\/[a-z0-9\-\/.]*$/i.test(path) || path.startsWith("/go/") || path.startsWith("/stats")) return ok;
  const stub = env.CLICKS.get(env.CLICKS.idFromName("all"));
  ctx.waitUntil(stub.view(new Date().toISOString().slice(0, 10), path, "person", "js").catch(() => {}));
  return ok;
}

async function recordView(request, env, url, format) {
  if (isPrefetch(request) || await isOwner(request, env)) return;
  const path = url.pathname.replace(/index\.md$/, "").slice(0, 200) || "/";
  const stub = env.CLICKS.get(env.CLICKS.idFromName("all"));
  await stub.view(new Date().toISOString().slice(0, 10), path, visitorType(request), format);
}

async function recordClick(request, env, url) {
  const slug = url.pathname.replace(/^\/go\//, "").replace(/\/.*$/, "");
  if (!/^[a-z0-9-]{1,60}$/.test(slug)) return;
  const dash = slug.lastIndexOf("-");
  const placement = dash > 0 ? slug.slice(0, dash) : slug;
  const spot = dash > 0 ? slug.slice(dash + 1) : "";
  let source = "";
  try {
    const ref = new URL(request.headers.get("Referer") || "");
    source = ref.host === url.host ? ref.pathname : ref.host ? "external: " + ref.host : "";
  } catch { /* no referer */ }
  const stub = env.CLICKS.get(env.CLICKS.idFromName("all"));
  await stub.record({
    ts: Date.now(),
    target: placement.startsWith("engy") ? "engy" : "saygm",
    placement, spot,
    source: source.slice(0, 200),
    country: (request.cf && request.cf.country) || "",
    kind: (await isOwner(request, env)) ? "owner" : kindOf(request, url),
  });
}

export class ClickCounter extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    this.sql = ctx.storage.sql;
    this.sql.exec(`CREATE TABLE IF NOT EXISTS clicks (
      ts INTEGER NOT NULL, day TEXT NOT NULL, target TEXT, placement TEXT, spot TEXT,
      source TEXT, country TEXT, kind TEXT)`);
    this.sql.exec("CREATE INDEX IF NOT EXISTS clicks_day ON clicks(day)");
    // Page views: one counter per day, page, visitor type and format, so storage stays small.
    this.sql.exec(`CREATE TABLE IF NOT EXISTS views (
      day TEXT NOT NULL, path TEXT NOT NULL, vtype TEXT NOT NULL, format TEXT NOT NULL, n INTEGER NOT NULL,
      PRIMARY KEY (day, path, vtype, format))`);
    this.sql.exec(`CREATE TABLE IF NOT EXISTS waitlist (
      email TEXT NOT NULL, plan TEXT NOT NULL, ts INTEGER NOT NULL, source TEXT, country TEXT,
      PRIMARY KEY (email, plan))`);
    this.sql.exec(`CREATE TABLE IF NOT EXISTS reports (
      ts INTEGER NOT NULL, day TEXT NOT NULL, page TEXT, message TEXT, source TEXT, email TEXT, country TEXT)`);
  }

  report(message, source, email, page, country) {
    const day = new Date().toISOString().slice(0, 10);
    const n = this.sql.exec("SELECT COUNT(*) AS n FROM reports WHERE day=?", day).one().n;
    if (n >= 200) return false; // daily cap, so a flood can't fill storage
    this.sql.exec("INSERT INTO reports VALUES (?,?,?,?,?,?,?)", Date.now(), day, page, message, source, email, country);
    return true;
  }

  join(email, plan, source, country) {
    this.sql.exec(`INSERT INTO waitlist VALUES (?,?,?,?,?) ON CONFLICT(email, plan) DO NOTHING`,
      email, plan, Date.now(), source, country);
  }

  view(day, path, vtype, format) {
    this.sql.exec(`INSERT INTO views VALUES (?,?,?,?,1)
      ON CONFLICT(day, path, vtype, format) DO UPDATE SET n = n + 1`, day, path, vtype, format);
  }

  record(c) {
    const day = new Date(c.ts).toISOString().slice(0, 10);
    // A third "human" click from the same country within a minute is almost always automated.
    if (c.kind === "human" && c.country) {
      const recent = this.sql.exec("SELECT COUNT(*) AS n FROM clicks WHERE kind='human' AND country=? AND ts>?",
        c.country, c.ts - 60000).toArray()[0].n;
      if (recent >= 2) c.kind = "burst";
    }
    this.sql.exec("INSERT INTO clicks VALUES (?,?,?,?,?,?,?,?)",
      c.ts, day, c.target, c.placement, c.spot, c.source, c.country, c.kind);
  }

  summary(days) {
    const since = new Date(Date.now() - (days - 1) * 86400000).toISOString().slice(0, 10);
    const all = (q, ...a) => this.sql.exec(q, ...a).toArray();
    const today = new Date().toISOString().slice(0, 10);
    const week = new Date(Date.now() - 6 * 86400000).toISOString().slice(0, 10);
    return {
      since,
      totals: all(`SELECT
          SUM(kind='human' AND day=?) AS today, SUM(kind='human' AND day>=?) AS week,
          SUM(kind='human' AND day>=?) AS period, SUM(kind='human') AS ever,
          SUM(kind='agent' AND day>=?) AS agents, SUM(kind='bot' AND day>=?) AS bots,
          SUM(kind IN ('owner','burst') AND day>=?) AS skipped, SUM(kind='suspect' AND day>=?) AS suspect
        FROM clicks WHERE target='saygm'`, today, week, since, since, since, since, since)[0],
      engy: all("SELECT COUNT(*) AS n FROM clicks WHERE target='engy' AND kind IN ('human','agent') AND day>=?", since)[0],
      byDay: all("SELECT day, SUM(kind='human') AS human, SUM(kind='agent') AS agent FROM clicks WHERE day>=? AND target='saygm' GROUP BY day ORDER BY day", since),
      byButton: all("SELECT target, placement, spot, COUNT(*) AS n FROM clicks WHERE day>=? AND kind IN ('human','agent') GROUP BY target, placement, spot ORDER BY n DESC LIMIT 30", since),
      bySource: all("SELECT source, COUNT(*) AS n FROM clicks WHERE day>=? AND kind IN ('human','agent') GROUP BY source ORDER BY n DESC LIMIT 30", since),
      byCountry: all("SELECT country, COUNT(*) AS n FROM clicks WHERE day>=? AND kind IN ('human','agent') GROUP BY country ORDER BY n DESC LIMIT 15", since),
      byTarget: all("SELECT target, kind, COUNT(*) AS n FROM clicks WHERE day>=? GROUP BY target, kind ORDER BY target, kind", since),
      recent: all("SELECT ts, target, placement, spot, source, country, kind FROM clicks ORDER BY ts DESC LIMIT 25"),
      viewTypes: all("SELECT vtype, SUM(n) AS n, SUM(CASE WHEN format='md' THEN n ELSE 0 END) AS md FROM views WHERE day>=? AND format NOT IN ('mcp','js') GROUP BY vtype", since),
      viewDays: all("SELECT day, vtype, SUM(n) AS n FROM views WHERE day>=? AND format NOT IN ('mcp','js') GROUP BY day, vtype ORDER BY day", since),
      topPeople: all("SELECT path, SUM(n) AS n FROM views WHERE day>=? AND vtype='person' AND format NOT IN ('mcp','js') GROUP BY path ORDER BY n DESC LIMIT 15", since),
      topAI: all("SELECT path, SUM(n) AS n FROM views WHERE day>=? AND vtype IN ('ai_agent','ai_crawler') AND format NOT IN ('mcp','js') GROUP BY path ORDER BY n DESC LIMIT 15", since),
      clickDays: all("SELECT day, target, kind, COUNT(*) AS n FROM clicks WHERE day>=? GROUP BY day, target, kind ORDER BY day", since),
      mcpTools: all("SELECT path, SUM(n) AS n FROM views WHERE day>=? AND format='mcp' GROUP BY path ORDER BY n DESC", since),
      jsDays: all("SELECT day, SUM(n) AS n FROM views WHERE day>=? AND format='js' GROUP BY day", since),
      topConfirmed: all("SELECT path, SUM(n) AS n FROM views WHERE day>=? AND format='js' GROUP BY path ORDER BY n DESC LIMIT 15", since),
      jsSince: (all("SELECT MIN(day) AS d FROM views WHERE format='js'")[0] || {}).d,
      mcpDays: all("SELECT day, SUM(n) AS n FROM views WHERE day>=? AND format='mcp' GROUP BY day", since),
      waitlist: all("SELECT email, plan, ts, source, country FROM waitlist ORDER BY ts DESC LIMIT 200"),
      reports: all("SELECT ts, page, message, source, email, country FROM reports ORDER BY ts DESC LIMIT 100"),
      viewsSince: (all("SELECT MIN(day) AS d FROM views")[0] || {}).d,
    };
  }
}

// ---------- private stats page ----------

async function sha256(s) {
  const d = await crypto.subtle.digest("SHA-256", new TextEncoder().encode(s));
  return [...new Uint8Array(d)].map(b => b.toString(16).padStart(2, "0")).join("");
}

function noStore(body, status = 200, extra = {}) {
  return new Response(body, { status, headers: {
    "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store",
    "X-Robots-Tag": "noindex, nofollow", "Referrer-Policy": "no-referrer", ...extra } });
}

async function stats(request, env, url) {
  if (!env.STATS_KEY || !env.CLICKS) return new Response("Not found", { status: 404 });
  const want = await sha256(env.STATS_KEY);
  const cookie = (request.headers.get("Cookie") || "").match(/(?:^|;\s*)lpt_stats=([a-f0-9]{64})/);
  const given = url.searchParams.get("key");
  // Machine access for the private lesspertoken-stats repo: the key goes in a header, never the URL.
  const bearer = (request.headers.get("Authorization") || "").match(/^Bearer (.+)$/);
  if (bearer) {
    if ((await sha256(bearer[1])) !== want) return new Response("Forbidden", { status: 403 });
    const d = Math.min(Math.max(parseInt(url.searchParams.get("days") || "30", 10) || 30, 1), 365);
    const s = await env.CLICKS.get(env.CLICKS.idFromName("all")).summary(d);
    return new Response(JSON.stringify({ days: d, generated: new Date().toISOString(), ...s }), { headers: {
      "Content-Type": "application/json", "Cache-Control": "no-store", "X-Robots-Tag": "noindex" } });
  }
  if (given) {
    if ((await sha256(given)) !== want) return noStore("Wrong key.", 403);
    // Swap the key in the address bar for a cookie, so it doesn't sit in browser history.
    const h = new Headers({ "Cache-Control": "no-store" });
    h.append("Set-Cookie", `lpt_stats=${want}; Path=/stats; Max-Age=31536000; HttpOnly; Secure; SameSite=Strict`);
    h.append("Set-Cookie", `lpt_owner=${want}; Path=/; Max-Age=31536000; HttpOnly; Secure; SameSite=Lax`);
    h.set("Location", "/stats/" + (url.searchParams.get("days") ? "?days=" + url.searchParams.get("days") : ""));
    return new Response(null, { status: 303, headers: h });
  }
  if (!cookie || cookie[1] !== want) {
    return noStore(`<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1">
      <title>Stats</title><form style="font:16px system-ui;margin:20vh auto;max-width:320px">
      <p>Click stats are private.</p><input name="key" type="password" placeholder="Stats key" autofocus
      style="width:100%;padding:10px;font:inherit"><button style="margin-top:8px;padding:8px 14px;font:inherit">Open</button></form>`, 401);
  }
  const days = Math.min(Math.max(parseInt(url.searchParams.get("days") || "30", 10) || 30, 1), 365);
  const s = await env.CLICKS.get(env.CLICKS.idFromName("all")).summary(days);
  const owner = (request.headers.get("Cookie") || "").includes("lpt_owner=" + want);
  return noStore(render(s, days), 200, owner ? {} :
    { "Set-Cookie": `lpt_owner=${want}; Path=/; Max-Age=31536000; HttpOnly; Secure; SameSite=Lax` });
}

const esc = v => String(v ?? "").replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
const n = v => Number(v || 0).toLocaleString("en-US");

function table(rows, cols) {
  if (!rows.length) return `<p class="muted">Nothing yet.</p>`;
  return `<table><tr>${cols.map(c => `<th${c[2] ? ' class="r"' : ""}>${c[0]}</th>`).join("")}</tr>${
    rows.map(r => `<tr>${cols.map(c => `<td${c[2] ? ' class="r"' : ""}>${esc(c[1](r))}</td>`).join("")}</tr>`).join("")}</table>`;
}

const VTYPES = [
  ["person", "People", "#0a7a52"], ["ai_agent", "AI agents (for a user)", "#7aa7ff"],
  ["ai_crawler", "AI crawlers", "#b48cf2"], ["search", "Search crawlers", "#f0a43a"], ["bot", "Other bots", "#c4c9d4"],
];

// Every day in the period, newest first, so days with nothing still show as a row of zeros.
function dayList(days) {
  const out = [];
  for (let i = 0; i < days; i++) out.push(new Date(Date.now() - i * 86400000).toISOString().slice(0, 10));
  return out;
}

function stacked(rows, series, maxDays) { // rows: [{day, values:{key:n}}] oldest first
  const max = Math.max(1, ...rows.map(r => series.reduce((a, [k]) => a + (r.values[k] || 0), 0)));
  const bars = rows.slice(-maxDays).map(r => `<div class="bar" title="${r.day}: ${series.map(([k, l]) => `${l} ${r.values[k] || 0}`).join(", ")}">${
    series.map(([k, , col]) => `<span style="height:${((r.values[k] || 0) / max) * 100}%;background:${col}"></span>`).join("")}<i>${r.day.slice(5)}</i></div>`).join("");
  return `<p class="key muted">${series.map(([, l, col]) => `<i style="background:${col}"></i>${l}`).join("")}</p><div class="chart">${bars}</div>`;
}

function render(s, days) {
  const t = s.totals || {};
  const today = new Date().toISOString().slice(0, 10);
  const range = [7, 30, 90, 365].map(d => d === days ? `<b>${d} days</b>` : `<a href="?days=${d}">${d} days</a>`).join(" · ");

  // ---- daily numbers: visits by type, clicks by partner, MCP calls ----
  const D = {};
  const get = d => (D[d] ||= { people: 0, confirmed: 0, ai: 0, other: 0, saygm: 0, engy: 0, agentClicks: 0, suspect: 0, mcp: 0 });
  for (const r of s.viewDays || []) {
    const x = get(r.day);
    if (r.vtype === "person") x.people += r.n; else if (r.vtype === "ai_agent" || r.vtype === "ai_crawler") x.ai += r.n; else x.other += r.n;
  }
  for (const r of s.clickDays || []) {
    const x = get(r.day);
    if (r.kind === "human") { if (r.target === "engy") x.engy += r.n; else x.saygm += r.n; }
    else if (r.kind === "agent") x.agentClicks += r.n;
    else if (r.kind === "suspect") x.suspect += r.n;
  }
  for (const r of s.mcpDays || []) get(r.day).mcp += r.n;
  for (const r of s.jsDays || []) get(r.day).confirmed += r.n;
  const list = dayList(days);
  const sum = k => list.reduce((a, d) => a + (D[d] ? D[d][k] : 0), 0);
  const people = sum("people"), confirmed = sum("confirmed"), sg = sum("saygm"), en = sum("engy"), mcpN = sum("mcp"), sus = sum("suspect");
  // Click rate: per confirmed person, using only days that have confirmed data; raw visits otherwise.
  const cDays = list.filter(d => D[d] && D[d].confirmed);
  const cClicks = cDays.reduce((a, d) => a + D[d].saygm + D[d].engy, 0);
  const rate = confirmed ? (cClicks / confirmed * 100).toFixed(1) + "%" : people ? ((sg + en) / people * 100).toFixed(1) + "%" : "–";
  const td = D[today] || get(today);

  const dailyRows = list.map(d => D[d] || { people: 0, confirmed: 0, ai: 0, other: 0, saygm: 0, engy: 0, agentClicks: 0, suspect: 0, mcp: 0 });
  const zero = r => !(r.people || r.confirmed || r.suspect || r.ai || r.other || r.saygm || r.engy || r.agentClicks || r.mcp);
  const dailyTable = `<table><tr><th>Day (UTC)</th><th class="r">Confirmed people</th><th class="r">People (raw)</th><th class="r">AI fetches</th><th class="r">Bots</th><th class="r">SayGM clicks</th><th class="r">Engy clicks</th><th class="r">Click rate</th><th class="r">Suspect clicks</th><th class="r">AI-agent clicks</th><th class="r">MCP calls</th></tr>${
    list.map((d, i) => { const r = dailyRows[i]; if (zero(r) && i > 0) return "";
      const b = r.confirmed || r.people, cr = b ? ((r.saygm + r.engy) / b * 100).toFixed(1) + "%" : "–";
      return `<tr${d === today ? ' class="today"' : ""}><td>${d}${d === today ? " (today)" : ""}</td><td class="r"><b>${n(r.confirmed)}</b></td><td class="r muted">${n(r.people)}</td><td class="r">${n(r.ai)}</td><td class="r muted">${n(r.other)}</td><td class="r"><b>${n(r.saygm)}</b></td><td class="r"><b>${n(r.engy)}</b></td><td class="r">${cr}</td><td class="r muted">${n(r.suspect)}</td><td class="r">${n(r.agentClicks)}</td><td class="r">${n(r.mcp)}</td></tr>`; }).join("")
  }<tr class="total"><td>Total</td><td class="r">${n(confirmed)}</td><td class="r muted">${n(people)}</td><td class="r">${n(sum("ai"))}</td><td class="r muted">${n(sum("other"))}</td><td class="r">${n(sg)}</td><td class="r">${n(en)}</td><td class="r">${rate}</td><td class="r muted">${n(sus)}</td><td class="r">${n(sum("agentClicks"))}</td><td class="r">${n(mcpN)}</td></tr></table>
  <p class="muted">Days with no activity are hidden. Clicks count people only; AI-agent clicks are shown separately, bots, your own clicks and bursts are left out.</p>`;

  const chronological = list.slice().reverse();
  const clickChart = stacked(chronological.map(d => ({ day: d, values: { saygm: D[d] ? D[d].saygm : 0, engy: D[d] ? D[d].engy : 0 } })),
    [["saygm", "SayGM", "#0a7a52"], ["engy", "Engy", "#2563eb"]], 90);

  // ---- visits ----
  const by = Object.fromEntries((s.viewTypes || []).map(r => [r.vtype, r]));
  const vtotal = (s.viewTypes || []).reduce((a, r) => a + r.n, 0);
  const pct = v => vtotal ? Math.round((v / vtotal) * 100) + "%" : "";
  const vtiles = VTYPES.map(([k, label, col]) => {
    const r = by[k] || { n: 0, md: 0 };
    return `<div class="tile" style="border-left:4px solid ${col}">${label}<b>${n(r.n)}</b><span class="muted">${pct(r.n)}${r.md ? ` · ${n(r.md)} as Markdown` : ""}</span></div>`;
  }).join("");
  const vmap = {};
  for (const r of s.viewDays || []) (vmap[r.day] ||= {})[r.vtype] = r.n;
  const visitChart = stacked(chronological.map(d => ({ day: d, values: vmap[d] || {} })), VTYPES, 90);

  const mcpTable = table((s.mcpTools || []).map(r => ({ tool: r.path.replace(/^\/mcp\//, ""), n: r.n })), [["Tool", r => r.tool], ["Calls", r => n(r.n), 1]]);

  return `<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Stats · LessPerToken</title><style>
body{font:15px/1.5 system-ui,sans-serif;max-width:1000px;margin:24px auto;padding:0 18px;color:#111}
h1{font-size:24px;margin:0 0 4px}h2{font-size:19px;margin:0 0 10px}h3{font-size:15px;margin:18px 0 6px}.muted{color:#667}
section{border-top:1px solid #e4e6ef;padding:22px 0 6px;margin-top:22px}
nav.jump{position:sticky;top:0;background:#fff;padding:8px 0;border-bottom:1px solid #eef;z-index:2;font-size:14px}
nav.jump a{margin-right:14px;color:#2563eb;text-decoration:none}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;margin:14px 0}
.tile{border:1px solid #dde;border-radius:10px;padding:10px 12px;font-size:13.5px}.tile b{display:block;font-size:26px;line-height:1.2}
.tile.main{background:#f3faf6;border-color:#bfe3cf}
.chart{display:flex;align-items:flex-end;gap:3px;height:150px;border-bottom:1px solid #dde;padding-bottom:18px;overflow-x:auto;margin-bottom:8px}
.bar{flex:1;min-width:9px;height:100%;display:flex;flex-direction:column-reverse;position:relative}
.bar span{display:block}.bar i{position:absolute;bottom:-18px;font-size:10px;color:#889;font-style:normal;white-space:nowrap}
table{border-collapse:collapse;width:100%;font-size:14px}th,td{text-align:left;padding:6px 8px;border-bottom:1px solid #eef}th{font-weight:600;color:#445;background:#fafbfd}
.r{text-align:right;font-variant-numeric:tabular-nums}tr.today td{background:#fffbea}tr.total td{font-weight:700;border-top:2px solid #dde}
.scroll{overflow-x:auto}
.cols{display:grid;grid-template-columns:1fr 1fr;gap:24px}@media(max-width:700px){.cols{grid-template-columns:1fr}}
.key i{display:inline-block;width:10px;height:10px;margin:0 4px 0 12px}
</style></head><body>
<h1>LessPerToken stats</h1>
<p class="muted">Period: ${range}. Times are UTC. Your own visits and clicks aren't counted.</p>
<nav class="jump"><a href="#overview">Overview</a><a href="#daily">Day by day</a><a href="#clicks">Clicks</a><a href="#visits">Visits</a><a href="#mcp">MCP server</a><a href="#waitlist">Waitlist</a><a href="#reports">Reports</a><a href="#latest">Latest clicks</a></nav>

<section id="overview"><h2>Overview, last ${days} days</h2>
<div class="tiles">
<div class="tile main">Confirmed people<b>${n(confirmed)}</b><span class="muted">today ${n(td.confirmed)} · raw ${n(people)}${s.jsSince ? "" : " · counting starts after deploy"}</span></div>
<div class="tile main">SayGM clicks<b>${n(sg)}</b><span class="muted">today ${n(td.saygm)}</span></div>
<div class="tile main">Engy clicks<b>${n(en)}</b><span class="muted">today ${n(td.engy)}</span></div>
<div class="tile main">Click rate<b>${rate}</b><span class="muted">clicks per ${confirmed ? "confirmed person" : "visit (raw)"}</span></div>
<div class="tile">MCP tool calls<b>${n(mcpN)}</b><span class="muted">today ${n(td.mcp)}</span></div>
<div class="tile">All-time SayGM clicks<b>${n(t.ever)}</b><span class="muted">people only</span></div>
</div>
<p class="muted">Left out: ${n(t.suspect)} suspect clicks (a browser-looking visitor with no sign of a real click: no Sec-Fetch-User and no referrer from this site), ${n(t.agents)} AI-agent clicks, ${n(t.bots)} bot clicks and ${n(t.skipped)} of your own or burst clicks.${s.jsSince ? ` Confirmed people are counted since ${s.jsSince}.` : ""}</p>
<p class="muted">Confirmed people: page views where the page's script ran in a browser. Raw people: every request with a browser user agent, which includes scrapers that fake one. Clicks before the confirmed-click check went live may still include scraper clicks.</p>
</section>

<section id="daily"><h2>Day by day</h2>
${clickChart}
<div class="scroll">${dailyTable}</div>
</section>

<section id="clicks"><h2>Clicks</h2>
<div class="cols">
<div><h3>Which button</h3>${table(s.byButton, [["Goes to", r => r.target], ["Page", r => r.placement], ["Spot", r => r.spot], ["Clicks", r => n(r.n), 1]])}</div>
<div><h3>Which page they clicked on</h3>${table(s.bySource, [["Page", r => r.source || "(no referrer)"], ["Clicks", r => n(r.n), 1]])}</div>
<div><h3>Country</h3>${table(s.byCountry, [["Country", r => r.country || "?"], ["Clicks", r => n(r.n), 1]])}</div>
<div><h3>Partner and visitor type</h3>${table(s.byTarget, [["Goes to", r => r.target], ["Visitor", r => r.kind], ["Clicks", r => n(r.n), 1]])}</div>
</div>
<p class="muted">Button and page tables include people and AI agents. Whether someone signed up shows in the SayGM and Engy referral dashboards.</p>
</section>

<section id="visits"><h2>Visits</h2>
${vtotal ? `<p class="muted">Every page request, HTML or Markdown${s.viewsSince ? `, counted since ${s.viewsSince}` : ""}. Assets, /go/ links and MCP calls aren't included.</p>
<div class="tiles">${vtiles}</div>
${visitChart}
<div class="cols">
<div><h3>Top pages, confirmed people</h3>${table(s.topConfirmed || [], [["Page", r => r.path], ["Views", r => n(r.n), 1]])}</div>
<div><h3>Top pages, raw people</h3>${table(s.topPeople || [], [["Page", r => r.path], ["Visits", r => n(r.n), 1]])}</div>
<div><h3>Top pages for AI</h3>${table(s.topAI || [], [["Page", r => r.path], ["Fetches", r => n(r.n), 1]])}</div>
</div>
<p class="muted">AI agents fetch a page because someone asked an assistant just now; AI crawlers collect pages for training or AI search. Visitor types come from the user agent, which can be faked, so treat them as approximate.</p>`
  : `<p class="muted">No page visits recorded yet.</p>`}
</section>

<section id="mcp"><h2>MCP server</h2>
<p class="muted">Tool calls to lesspertoken.com/mcp, by tool. Arguments aren't stored.</p>
${mcpTable}
</section>

<section id="waitlist"><h2>Waitlist: LLM Cost Check Pro (${n((s.waitlist || []).length)})</h2>
<p class="muted">People who asked to hear when the paid tier launches. Email them once, then delete anyone who asks.</p>
<div class="scroll">${table(s.waitlist || [], [["Joined (UTC)", r => new Date(r.ts).toISOString().replace("T", " ").slice(0, 16)], ["Email", r => r.email], ["Plan", r => r.plan], ["From page", r => r.source], ["Country", r => r.country]])}</div>
</section>

<section id="reports"><h2>Mistake reports (${n((s.reports || []).length)})</h2>
<p class="muted">From the "Report a wrong price" form. Check each against its source, fix the page, add a line to /corrections/ when it changed a figure people relied on, then delete the report.</p>
<div class="scroll">${table(s.reports || [], [["Sent (UTC)", r => new Date(r.ts).toISOString().replace("T", " ").slice(0, 16)], ["Page", r => r.page], ["What's wrong", r => r.message], ["Source", r => r.source], ["Email", r => r.email], ["Country", r => r.country]])}</div>
</section>

<section id="latest"><h2>Latest 25 clicks</h2>
<div class="scroll">${table(s.recent, [["Time (UTC)", r => new Date(r.ts).toISOString().replace("T", " ").slice(0, 16)], ["Goes to", r => r.target], ["Button", r => r.placement + "-" + r.spot], ["From", r => r.source], ["Country", r => r.country], ["Visitor", r => r.kind]])}</div>
</section>
</body></html>`;
}
