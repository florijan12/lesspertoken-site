// LLM Cost Check Pro (Milestone 1): GitHub App webhook + PR check run.
//
// POST /api/pro/webhook receives GitHub App events. On pull_request (opened,
// synchronize, reopened) it scans the PR's changed code files with the same
// analysis core as the free browser check (pro/scan-core.js), splits findings
// into "introduced by this PR" vs "pre-existing in changed files", and posts
// a completed check run on the PR head SHA.
//
// Secrets (set with wrangler secret put, like STATS_KEY):
//   PRO_APP_ID         GitHub App ID (numeric, as a string)
//   PRO_PRIVATE_KEY    the app's PEM private key
//   PRO_WEBHOOK_SECRET the app's webhook secret
//
// The scan is pattern-based and only reads file contents to produce the
// report; nothing is stored. Prices come from the site's own /prices.json.

import { CODE, MINIFIED, SKIP, TEST, MAX_BYTES, analyze, merge, toMarkdown, esc } from "./scan-core.js";

const GH = "https://api.github.com";
const MAX_PR_FILES = 300; // 3 pages of 100; the PR files API caps at 3000
const MAX_ANNOTATIONS = 50; // GitHub's limit per check run

// ---------- small helpers ----------

function enc(s) { return new TextEncoder().encode(s); }

function b64url(buf) {
  const b = new Uint8Array(buf);
  let s = "";
  for (let i = 0; i < b.length; i++) s += String.fromCharCode(b[i]);
  return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function jsonB64url(obj) { return b64url(enc(JSON.stringify(obj))); }

function hmacKey(secret) { return crypto.subtle.importKey("raw", enc(secret), { name: "HMAC", hash: "SHA-256" }, false, ["verify"]); }

async function verifySignature(rawBody, header, secret) {
  if (!secret) return false;
  if (!header || header.indexOf("sha256=") !== 0) return false;
  const expected = header.slice(7);
  const key = await hmacKey(secret);
  const sig = new Uint8Array(expected.match(/.{2}/g).map(h => parseInt(h, 16)));
  return crypto.subtle.verify("HMAC", key, sig, enc(rawBody));
}

// RS256 JWT for the app's installation token, signed with Web Crypto.
async function appJwt(env) {
  const pem = (env.PRO_PRIVATE_KEY || "").replace(/\r/g, "");
  const body = pem.replace(/-----BEGIN PRIVATE KEY-----|-----END PRIVATE KEY-----|\s+$/g, "").replace(/\s+/g, "");
  const bin = atob(body);
  const bytes = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
  const key = await crypto.subtle.importKey("pkcs8", bytes, { name: "RSASSA-PKCS1-v1_5", hash: "SHA-256" }, false, ["sign"]);
  const now = Math.floor(Date.now() / 1000);
  const head = jsonB64url({ alg: "RS256", typ: "JWT" });
  const claims = jsonB64url({ iat: now - 60, exp: now + 300, iss: String(env.PRO_APP_ID) });
  const sig = b64url(await crypto.subtle.sign("RSASSA-PKCS1-v1_5", key, enc(head + "." + claims)));
  return head + "." + claims + "." + sig;
}

async function ghApi(token, path, opts) {
  const r = await fetch(GH + path, Object.assign({}, opts || {}, {
    headers: Object.assign({
      "Authorization": "Bearer " + token,
      "Accept": "application/vnd.github+json",
      "User-Agent": "lesspertoken-pro",
      "X-GitHub-Api-Version": "2022-11-28"
    }, (opts || {}).headers || {})
  }));
  return r;
}

async function installToken(env, installationId) {
  const jwt = await appJwt(env);
  const r = await fetch(GH + "/app/installations/" + installationId + "/access_tokens", {
    method: "POST",
    headers: { "Authorization": "Bearer " + jwt, "Accept": "application/vnd.github+json", "User-Agent": "lesspertoken-pro" }
  });
  if (!r.ok) throw new Error("install token " + r.status);
  const j = await r.json();
  return j.token;
}

// New-file line numbers touched by a diff hunk (the "+" side).
function changedLines(patch) {
  const out = new Set();
  let line = 0;
  for (const l of patch.split("\n")) {
    const h = l.match(/^@@ -\d+(?:,\d+)? \+(\d+)(?:,\d+)? @@/);
    if (h) { line = +h[1]; continue; }
    if (!line) continue;
    if (l.startsWith("+")) { out.add(line); line++; }
    else if (!l.startsWith("-")) { line++; }
  }
  return out;
}

// ---------- the PR scan ----------

async function handlePR(env, pr, repo) {
  const owner = repo.owner.login, name = repo.name;
  const token = await installToken(env, pr.installation && pr.installation.id);
  const head = pr.head && pr.head.sha;
  if (!head) return;

  // 1. List changed files (up to 3 pages).
  const changed = [];
  let patchMap = {}; // path -> Set of changed line numbers (empty set = no patch info)
  for (let page = 1; page <= 3 && changed.length < MAX_PR_FILES; page++) {
    const r = await ghApi(token, "/repos/" + owner + "/" + name + "/pulls/" + pr.number + "/files?per_page=100&page=" + page);
    if (!r.ok) break;
    const items = await r.json();
    if (!items.length) break;
    for (const it of items) {
      if (it.status === "removed") continue;
      if (!CODE.test(it.filename) || MINIFIED.test(it.filename) || SKIP.test("/" + it.filename + "/")) continue;
      changed.push({ path: it.filename, tests: TEST.test(it.filename) });
      patchMap[it.filename] = it.patch ? changedLines(it.patch) : new Set();
    }
    if (items.length < 100) break;
  }
  if (!changed.length) return;

  // 2. Fetch each changed file's full new content (PR-head version).
  const corpus = [];
  for (const f of changed.slice(0, MAX_PR_FILES)) {
    const p = f.path.split("/").map(encodeURIComponent).join("/");
    const r = await ghApi(token, "/repos/" + owner + "/" + name + "/contents/" + p + "?ref=" + encodeURIComponent(head),
      { headers: { "Accept": "application/vnd.github.raw+json" } });
    if (!r.ok) continue;
    let text = "";
    try { text = await r.text(); } catch (e) { continue; }
    if (text.length > MAX_BYTES) text = text.slice(0, MAX_BYTES);
    corpus.push({ path: f.path, text: text, lang: /\.py$/.test(f.path) ? "py" : "js" });
  }

  // 3. Prices from the site's own asset.
  let prices = null;
  try {
    const r = await env.ASSETS.fetch(new Request("https://site/prices.json"));
    if (r.ok) prices = await r.json();
  } catch (e) { /* findings still work without price labels */ }

  const res = analyze(corpus, prices, { owner: owner, name: name });
  const findings = merge(res.findings || []);

  // 4. Split findings into "new in this PR" vs "already there".
  const near = (path, line) => {
    const set = patchMap[path];
    if (!set) return true; // no patch info: assume new rather than hide it
    if (!set.size) return true;
    for (let d = -3; d <= 3; d++) if (set.has(line + d)) return true;
    return false;
  };
  const fresh = [], old = [];
  for (const f of findings) {
    const locs = f.locs || [];
    const newLocs = locs.filter(l => near(l.path, l.line));
    if (newLocs.length) fresh.push(Object.assign({}, f, { locs: newLocs }));
    const oldLocs = locs.filter(l => !near(l.path, l.line));
    if (oldLocs.length) old.push(Object.assign({}, f, { locs: oldLocs }));
  }

  // 5. Post the check run.
  const summary = fresh.length + " LLM cost finding" + (fresh.length === 1 ? "" : "s") + " introduced by this PR"
    + (old.length ? ", " + old.length + " pre-existing in the touched files" : "")
    + ". Scanned " + corpus.length + " changed code file" + (corpus.length === 1 ? "" : "s") + " ("
    + res.llmFiles.length + " calling an LLM SDK). Pattern-based: worth checking, not verdicts.";

  let text = "";
  if (fresh.length || old.length) {
    const ctx = { owner: owner, repo: name, ref: pr.head.ref || head };
    text = toMarkdown(ctx, { findings: fresh, llmFiles: res.llmFiles, good: res.good || [] }, "https://lesspertoken.com/check/");
    if (old.length) {
      text += "\n\n---\n\n### Pre-existing in the touched files (not introduced by this PR)\n";
      for (const f of old.slice(0, 10)) {
        text += "- **" + f.title + "**: " + f.locs.slice(0, 5).map(l => l.path + ":" + l.line).join(", ") + "\n";
      }
      if (old.length > 10) text += "- and " + (old.length - 10) + " more\n";
    }
  }
  if (text.length > 65000) text = text.slice(0, 65000);

  const annotations = [];
  for (const f of fresh) {
    for (const l of f.locs) {
      if (annotations.length >= MAX_ANNOTATIONS) break;
      annotations.push({
        path: l.path,
        start_line: l.line,
        end_line: l.line,
        annotation_level: "warning",
        message: (f.title || "LLM cost") + ". " + (f.why || "").slice(0, 300),
        title: "LLM cost check: " + (f.title || "worth checking")
      });
    }
    if (annotations.length >= MAX_ANNOTATIONS) break;
  }

  const body = {
    name: "LLM cost check (LessPerToken)",
    head_sha: head,
    status: "completed",
    conclusion: "success", // Milestone 2 adds failure when a cost limit is exceeded
    completed_at: new Date().toISOString(),
    output: {
      title: fresh.length ? fresh.length + " new LLM cost finding" + (fresh.length === 1 ? "" : "s") : "No new LLM cost findings",
      summary: summary.slice(0, 1000),
      text: text || "No LLM call sites in the changed files, or nothing the patterns flag. A hand audit can still find savings patterns cannot: https://lesspertoken.com/audit/",
      annotations: annotations
    }
  };
  await ghApi(token, "/repos/" + owner + "/" + name + "/check-runs", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body)
  });
}

// ---------- webhook entry ----------

export async function proWebhook(request, env, ctx) {
  if (request.method === "GET") {
    const configured = !!(env.PRO_APP_ID && env.PRO_PRIVATE_KEY && env.PRO_WEBHOOK_SECRET);
    return Response.json({ ok: true, app: configured ? "configured" : "not-configured" });
  }
  if (request.method !== "POST") return new Response("method not allowed", { status: 405 });
  if (!(env.PRO_APP_ID && env.PRO_PRIVATE_KEY && env.PRO_WEBHOOK_SECRET)) {
    return Response.json({ error: "GitHub App secrets not set (PRO_APP_ID, PRO_PRIVATE_KEY, PRO_WEBHOOK_SECRET)" }, { status: 503 });
  }
  const raw = await request.text();
  const ok = await verifySignature(raw, request.headers.get("X-Hub-Signature-256"), env.PRO_WEBHOOK_SECRET);
  if (!ok) return new Response("bad signature", { status: 401 });

  let event = {};
  try { event = JSON.parse(raw); } catch (e) { return new Response("bad json", { status: 400 }); }
  const type = request.headers.get("X-GitHub-Event");

  if (type === "ping") return Response.json({ ok: true, pong: true });
  if (type === "pull_request" && ["opened", "synchronize", "reopened"].includes(event.action) && event.pull_request) {
    ctx.waitUntil(handlePR(env, event.pull_request, event.repository).catch(e => console.error("pro-scan", e && e.message)));
  }
  return Response.json({ ok: true });
}
