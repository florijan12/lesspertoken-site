// Serves the static site from dist/. When a request asks for Markdown
// (Accept: text/markdown), it returns the page's index.md copy instead, which md.py writes at build time.
//
// It also counts SayGM / Engy clicks: every /go/<page>-<spot>/ request is recorded in the ClickCounter
// Durable Object (time, button, source page, country, human/agent/bot; no IP, no cookies), and
// /stats/ shows the totals to whoever holds STATS_KEY (a Worker secret set in the Cloudflare dashboard).
// /mcp is a read-only MCP server for LLM prices (see mcp.js).
import { DurableObject } from "cloudflare:workers";
import { mcp } from "./mcp.js";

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
function kindOf(request) {
  if (isPrefetch(request)) return "bot";
  const v = visitorType(request);
  return v === "person" ? "human" : v === "ai_agent" ? "agent" : "bot";
}

// The owner's browser carries lpt_owner (set when /stats/ is opened with the key): its visits
// aren't counted and its clicks are stored as "owner", so they don't inflate the numbers.
async function isOwner(request, env) {
  const m = (request.headers.get("Cookie") || "").match(/(?:^|;\s*)lpt_owner=([a-f0-9]{64})/);
  return !!(m && env.STATS_KEY && m[1] === await sha256(env.STATS_KEY));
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
    kind: (await isOwner(request, env)) ? "owner" : kindOf(request),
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
          SUM(kind IN ('owner','burst') AND day>=?) AS skipped
        FROM clicks WHERE target='saygm'`, today, week, since, since, since, since)[0],
      engy: all("SELECT COUNT(*) AS n FROM clicks WHERE target='engy' AND kind IN ('human','agent') AND day>=?", since)[0],
      byDay: all("SELECT day, SUM(kind='human') AS human, SUM(kind='agent') AS agent FROM clicks WHERE day>=? AND target='saygm' GROUP BY day ORDER BY day", since),
      byButton: all("SELECT target, placement, spot, COUNT(*) AS n FROM clicks WHERE day>=? AND kind IN ('human','agent') GROUP BY target, placement, spot ORDER BY n DESC LIMIT 30", since),
      bySource: all("SELECT source, COUNT(*) AS n FROM clicks WHERE day>=? AND kind IN ('human','agent') GROUP BY source ORDER BY n DESC LIMIT 30", since),
      byCountry: all("SELECT country, COUNT(*) AS n FROM clicks WHERE day>=? AND kind IN ('human','agent') GROUP BY country ORDER BY n DESC LIMIT 15", since),
      byTarget: all("SELECT target, kind, COUNT(*) AS n FROM clicks WHERE day>=? GROUP BY target, kind ORDER BY target, kind", since),
      recent: all("SELECT ts, target, placement, spot, source, country, kind FROM clicks ORDER BY ts DESC LIMIT 25"),
      viewTypes: all("SELECT vtype, SUM(n) AS n, SUM(CASE WHEN format='md' THEN n ELSE 0 END) AS md FROM views WHERE day>=? GROUP BY vtype", since),
      viewDays: all("SELECT day, vtype, SUM(n) AS n FROM views WHERE day>=? GROUP BY day, vtype ORDER BY day", since),
      topPeople: all("SELECT path, SUM(n) AS n FROM views WHERE day>=? AND vtype='person' GROUP BY path ORDER BY n DESC LIMIT 15", since),
      topAI: all("SELECT path, SUM(n) AS n FROM views WHERE day>=? AND vtype IN ('ai_agent','ai_crawler') GROUP BY path ORDER BY n DESC LIMIT 15", since),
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
  if (!rows.length) return `<p class="muted">No clicks yet.</p>`;
  return `<table><tr>${cols.map(c => `<th${c[2] ? ' class="r"' : ""}>${c[0]}</th>`).join("")}</tr>${
    rows.map(r => `<tr>${cols.map(c => `<td${c[2] ? ' class="r"' : ""}>${esc(c[1](r))}</td>`).join("")}</tr>`).join("")}</table>`;
}

const VTYPES = [
  ["person", "People", "#0a7a52"], ["ai_agent", "AI agents (for a user)", "#7aa7ff"],
  ["ai_crawler", "AI crawlers", "#b48cf2"], ["search", "Search crawlers", "#f0a43a"], ["bot", "Other bots", "#c4c9d4"],
];

function visits(s, days) {
  const by = Object.fromEntries((s.viewTypes || []).map(r => [r.vtype, r]));
  const total = (s.viewTypes || []).reduce((a, r) => a + r.n, 0);
  if (!total) return `<p class="muted">No page visits recorded yet. Counting started when this was deployed.</p>`;
  const pct = v => total ? Math.round((v / total) * 100) + "%" : "";
  const tiles = VTYPES.map(([k, label, col]) => {
    const r = by[k] || { n: 0, md: 0 };
    return `<div class="tile" style="border-left:4px solid ${col}">${label}<b>${n(r.n)}</b><span class="muted">${pct(r.n)}${r.md ? ` · ${n(r.md)} as Markdown` : ""}</span></div>`;
  }).join("");
  const dayMap = {};
  for (const r of s.viewDays || []) (dayMap[r.day] ||= {})[r.vtype] = r.n;
  const daysList = Object.keys(dayMap).sort();
  const max = Math.max(1, ...daysList.map(d => Object.values(dayMap[d]).reduce((a, b) => a + b, 0)));
  const bars = daysList.map(d => `<div class="bar" title="${d}: ${VTYPES.map(([k, l]) => `${l} ${dayMap[d][k] || 0}`).join(", ")}">${
    VTYPES.map(([k, , col]) => `<span style="height:${((dayMap[d][k] || 0) / max) * 100}%;background:${col}"></span>`).join("")}<i>${d.slice(5)}</i></div>`).join("");
  return `<p class="muted">Every page request in the last ${days} days${s.viewsSince ? `, counted since ${s.viewsSince}` : ""}, HTML or Markdown. Assets and /go/ links aren't included.</p>
<div class="tiles">${tiles}</div>
<p class="key muted">${VTYPES.map(([, l, col]) => `<i style="background:${col}"></i>${l}`).join("")}</p>
<div class="chart">${bars}</div>
<div class="cols">
<div><h2>Top pages for people</h2>${table(s.topPeople || [], [["Page", r => r.path], ["Visits", r => n(r.n), 1]])}</div>
<div><h2>Top pages for AI</h2>${table(s.topAI || [], [["Page", r => r.path], ["Fetches", r => n(r.n), 1]])}</div>
</div>
<p class="muted">AI agents fetch a page because someone asked an assistant something just now; AI crawlers collect pages for training or AI search indexes. Visitor types come from the user agent, which can be faked, so treat them as approximate.</p>`;
}

function render(s, days) {
  const t = s.totals || {};
  const max = Math.max(1, ...s.byDay.map(d => d.human + d.agent));
  const bars = s.byDay.map(d => `<div class="bar" title="${d.day}: ${d.human} human, ${d.agent} agent">
      <span style="height:${(d.human / max) * 100}%"></span><span class="a" style="height:${(d.agent / max) * 100}%"></span>
      <i>${d.day.slice(5)}</i></div>`).join("");
  const range = [7, 30, 90, 365].map(d => d === days ? `<b>${d} days</b>` : `<a href="?days=${d}">${d} days</a>`).join(" · ");
  return `<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Clicks and visits · LessPerToken</title><style>
body{font:15px/1.5 system-ui,sans-serif;max-width:960px;margin:32px auto;padding:0 18px;color:#111}
h1{font-size:24px;margin:0 0 4px}h2{font-size:17px;margin:28px 0 8px}.muted{color:#667}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(130px,1fr));gap:10px;margin:18px 0}
.tile{border:1px solid #dde;border-radius:10px;padding:12px}.tile b{display:block;font-size:26px}
.chart{display:flex;align-items:flex-end;gap:3px;height:160px;border-bottom:1px solid #dde;padding-bottom:18px;overflow-x:auto}
.bar{flex:1;min-width:10px;height:100%;display:flex;flex-direction:column-reverse;position:relative}
.bar span{background:#0a7a52;display:block}.bar span.a{background:#7aa7ff}.bar i{position:absolute;bottom:-18px;font-size:10px;color:#889;font-style:normal;white-space:nowrap}
table{border-collapse:collapse;width:100%;font-size:14px}th,td{text-align:left;padding:6px 8px;border-bottom:1px solid #eef}.r{text-align:right}
.cols{display:grid;grid-template-columns:1fr 1fr;gap:24px}@media(max-width:700px){.cols{grid-template-columns:1fr}}
.key i{display:inline-block;width:10px;height:10px;margin:0 4px 0 12px;background:#0a7a52}.key i.a{background:#7aa7ff}
</style></head><body>
<h1>SayGM clicks</h1>
<p class="muted">Clicks on LessPerToken's /go/ buttons, counted by the site's Worker. ${range}</p>
<div class="tiles">
<div class="tile">Today<b>${n(t.today)}</b></div>
<div class="tile">Last 7 days<b>${n(t.week)}</b></div>
<div class="tile">Last ${days} days<b>${n(t.period)}</b></div>
<div class="tile">All time<b>${n(t.ever)}</b></div>
<div class="tile">AI agents, ${days} days<b>${n(t.agents)}</b></div>
<div class="tile">Bots ignored<b>${n(t.bots)}</b></div>
<div class="tile">Yours and bursts ignored<b>${n(t.skipped)}</b></div>
<div class="tile">Engy, ${days} days<b>${n((s.engy || {}).n)}</b></div>
</div>
<p class="muted">The first four tiles and the chart count people clicking through to SayGM. Your own clicks (this browser) and a third click from one country within a minute are left out. Your own page visits aren't counted. Times are UTC.</p>
<h2>Per day</h2><p class="key muted"><i></i>people<i class="a"></i>AI agents</p>
<div class="chart">${bars || '<p class="muted">No clicks yet.</p>'}</div>
<div class="cols">
<div><h2>Which button</h2>${table(s.byButton, [["Goes to", r => r.target], ["Page", r => r.placement], ["Spot", r => r.spot], ["Clicks", r => n(r.n), 1]])}</div>
<div><h2>Which page they clicked on</h2>${table(s.bySource, [["Page", r => r.source || "(no referrer)"], ["Clicks", r => n(r.n), 1]])}</div>
<div><h2>Country</h2>${table(s.byCountry, [["Country", r => r.country || "?"], ["Clicks", r => n(r.n), 1]])}</div>
<div><h2>SayGM vs Engy</h2>${table(s.byTarget, [["Goes to", r => r.target], ["Visitor", r => r.kind], ["Clicks", r => n(r.n), 1]])}</div>
</div>
<h2>All page visits by visitor type</h2>
${visits(s, days)}
<h2>Latest 25 clicks</h2>${table(s.recent, [["Time (UTC)", r => new Date(r.ts).toISOString().replace("T", " ").slice(0, 16)], ["Button", r => r.placement + "-" + r.spot], ["From", r => r.source], ["Country", r => r.country], ["Visitor", r => r.kind]])}
<p class="muted" style="margin-top:28px">Clicks only: whether someone signed up shows in your SayGM referral dashboard. "People", "AI agents" and "bots" are told apart by the browser's user agent, so treat the split as approximate.</p>
</body></html>`;
}
