// LessPerToken LLM cost check: scans a public GitHub repo's LLM calls in the visitor's browser.
// Files come straight from GitHub (api.github.com for the file list, raw.githubusercontent.com for contents);
// nothing about the repo is sent to lesspertoken.com. Prices come from /prices.json.
// The checks are pattern-based, so the report says "worth checking", never "definitely wrong".
(function () {
  "use strict";
  var form = document.getElementById("check-form");
  if (!form) return;
  var input = document.getElementById("c-repo"), statusEl = document.getElementById("c-status"),
      out = document.getElementById("c-report"), btn = document.getElementById("c-go");

  var CODE = /\.(py|ts|tsx|js|jsx|mjs|cjs)$/i;
  var SKIP = /(^|\/)(node_modules|vendor|dist|build|out|\.venv|venv|env|site-packages|\.next|\.nuxt|coverage|__pycache__|third_party|migrations|static|public|assets|docs?)\//i;
  var MINIFIED = /\.min\.(js|mjs)$|[-.]bundle\.js$|\.d\.ts$/i;
  var TEST = /(^|\/)(tests?|__tests__|spec|e2e|fixtures?|mocks?|examples?|cookbook|notebooks?)\/|\.(test|spec)\.[jt]sx?$|(^|\/)test_[^/]*\.py$|_test\.py$/i;
  var HOT = /llm|agent|prompt|chat|ai|model|client|openai|anthropic|claude|gemini|completion|provider|inference|rag|summar|bot|assistant/i;
  var MAX_FILES = 400, MAX_BYTES = 300000, CONC = 8;

  var esc = function (s) { return String(s).replace(/[&<>"']/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]; }); };
  var norm = function (s) { return String(s || "").toLowerCase().replace(/[^a-z0-9]+/g, ""); };
  var usd = function (v) { return v == null ? "n/a" : v >= 0.1 ? "$" + v.toFixed(2) : "$" + Number(v.toPrecision(2)); };
  var setStatus = function (t) { statusEl.textContent = t; };

  function parseRepo(s) {
    s = s.trim().replace(/\.git$/, "").replace(/\/+$/, "");
    var m = s.match(/^(?:https?:\/\/)?(?:www\.)?github\.com\/([\w.-]+)\/([\w.-]+)(?:\/tree\/([^/]+)(?:\/(.+))?)?/i) ||
            s.match(/^([\w.-]+)\/([\w.-]+)$/);
    if (!m) return null;
    return { owner: m[1], repo: m[2], ref: m[3] || "", sub: m[4] ? m[4].replace(/\/?$/, "/") : "" };
  }

  async function gh(path) {
    var r = await fetch("https://api.github.com" + path, { headers: { Accept: "application/vnd.github+json" } });
    if (r.status === 404) throw new Error("Repo not found. It may be private: this check only reads public repos.");
    if (r.status === 403 || r.status === 429) throw new Error("GitHub's limit for anonymous requests from your network is used up (60 an hour). Try again later.");
    if (!r.ok) throw new Error("GitHub answered " + r.status + ". Try again in a minute.");
    return r.json();
  }

  async function pool(items, n, fn) {
    var i = 0, res = new Array(items.length);
    async function worker() { while (i < items.length) { var k = i++; res[k] = await fn(items[k], k); } }
    await Promise.all(Array.from({ length: Math.min(n, items.length) }, worker));
    return res;
  }

  // ---------- detection ----------
  var SDK = {
    anthropic: /from anthropic|import anthropic|@anthropic-ai\/(sdk|bedrock-sdk|vertex-sdk)|AnthropicBedrock|AnthropicVertex|ChatAnthropic|langchain_anthropic|@langchain\/anthropic/,
    openai: /from openai|import openai|require\(\s*['"]openai['"]|from\s+['"]openai['"]|ChatOpenAI|AzureOpenAI|langchain_openai|@langchain\/openai/,
    gemini: /google\.genai|from google import genai|google-genai|@google\/genai|google\.generativeai|@google\/generative-ai|ChatGoogleGenerativeAI|langchain_google/,
    litellm: /\blitellm\b/,
    aisdk: /from\s+['"]ai['"]|require\(\s*['"]ai['"]\s*\)|@ai-sdk\//
  };
  var CALL = {
    anthropic: /\.messages\.(create|stream)\s*\(|ChatAnthropic\s*\(/,
    openai: /\.chat\.completions\.(create|parse|stream)\s*\(|\.responses\.(create|parse|stream)\s*\(|ChatOpenAI\s*\(/,
    gemini: /\.generate_content(_stream)?\s*\(|\.generateContent(Stream)?\s*\(|ChatGoogleGenerativeAI\s*\(/,
    litellm: /\b(litellm\.)?a?completion\s*\(/,
    aisdk: /\b(generateText|generateObject|streamText|streamObject)\s*\(/
  };
  var LIMIT = /max_tokens|max_completion_tokens|max_output_tokens|maxOutputTokens|max_new_tokens|maxTokens|max_tokens_to_sample/;
  var VOLATILE = /datetime\.(now|utcnow)\s*\(|time\.time\s*\(|uuid\.?uuid4\s*\(|uuid4\s*\(|randomUUID\s*\(|uuidv4\s*\(|Date\.now\s*\(|new Date\s*\(\s*\)|Math\.random\s*\(|random\.(random|randint|choice)\s*\(|nanoid\s*\(/;
  // A value that only changes once a day still lets the cache work within the day.
  var DAILY = /\.slice\(\s*0\s*,\s*10\s*\)|\.date\s*\(\s*\)|toDateString|toLocaleDateString|%Y-%m-%d(?![^"']*%H)|%B %d|%A/;
  var SYSTEMISH = /system_prompt|SYSTEM_PROMPT|systemPrompt|system_instruction|systemInstruction|system_message|systemMessage|["']system["']|\bsystem\s*[:=]|role\W{0,4}system|\binstructions\s*[:=]/;
  var HISTORY_GROW = /\b(messages|history|conversation|chat_history|chatHistory|turns)\s*(\.append\s*\(|\.push\s*\(|\+=|\.extend\s*\(|=\s*\[\s*\.\.\.\s*\1)/;
  var HISTORY_TRIM = /\[\s*-\s*\w+\s*:\s*\]|\.slice\s*\(\s*-|truncat|trim_|trimMessages|trim_messages|summar|compact|max_history|MAX_HISTORY|maxHistory|context_window|prune|\.pop\s*\(\s*0\s*\)|\.shift\s*\(\s*\)/i;
  var BATCH_USED = /messages\.batches|\.batches\.create|batch_create|\/v1\/batches|BatchPredictionJob|batches\.create|create_batch|createBatch/;
  var BATCHY_PATH = /cron|schedul|nightly|daily|backfill|batch|bulk|offline|etl|pipeline|ingest|index(er|ing)|eval|dataset|jobs?\//i;
  var LOOP = /^\s*(for|while)\b|\.map\s*\(|\.forEach\s*\(|asyncio\.gather|Promise\.all/;
  var SIMPLE_TASK = /classif|categori[sz]|sentiment|extract|label(l)?ing|yes or no|true or false|intent|routing|router|tag(ging)?\b|keywords?|title for|moderat/i;
  var MODEL_LIT = /["'`]((?:[\w.-]+\/)?(?:claude|gpt|gemini|deepseek|qwen|kimi|glm|moonshot|ergo)[\w.:\-@]*)["'`]/gi;
  var GEMINI_EXPLICIT = /caches\.create\s*\(|cached_content\s*=|cachedContent\s*:/;
  var CACHE_MARK = /cache_control|cacheControl|cachePoint|cache_point/;

  function callBlock(text, idx) { // text from idx up to the matching ')', max ~4000 chars
    var open = text.indexOf("(", idx), depth = 0, i;
    if (open < 0) return "";
    for (i = open; i < text.length && i < open + 4000; i++) {
      var c = text[i];
      if (c === "(") depth++;
      else if (c === ")") { depth--; if (depth === 0) break; }
    }
    return text.slice(open, i + 1);
  }
  function lineOf(text, idx) { return text.slice(0, idx).split("\n").length; }

  function matchModel(lit, models) {
    var n = norm(lit.split("/").pop());
    var best = null;
    models.forEach(function (m) {
      var s = norm(m.slug);
      if (n.indexOf(s) === 0 && (!best || s.length > norm(best.slug).length)) best = m;
    });
    return best;
  }

  function analyze(files, prices, meta) {
    var findings = [], good = [], used = {}, unknownModels = {};
    var models = prices ? prices.models : [];
    var llmAll = files.filter(function (f) { f.sdk = Object.keys(SDK).filter(function (k) { return SDK[k].test(f.text); }); return f.sdk.length; });
    var llmFiles = llmAll.filter(function (f) { return !TEST.test(f.path); });
    var onlyTests = !llmFiles.length && llmAll.length > 0;
    if (onlyTests) llmFiles = llmAll;
    var repoHasBatch = files.some(function (f) { return BATCH_USED.test(f.text); });
    var claudeFiles = llmFiles.filter(function (f) { return isClaudeFile(f); });
    var repoCaches = claudeFiles.some(function (f) { return CACHE_MARK.test(f.text); });
    var allText = llmFiles.map(function (f) { return f.text; }).join("\n");

    // models named in the code
    llmFiles.forEach(function (f) {
      var m; MODEL_LIT.lastIndex = 0;
      while ((m = MODEL_LIT.exec(f.text))) {
        var mm = matchModel(m[1], models);
        if (mm) { (used[mm.slug] = used[mm.slug] || { model: mm, where: [] }).where.push({ path: f.path, line: lineOf(f.text, m.index) }); }
        else if (/\d/.test(m[1]) && m[1].length < 60) unknownModels[m[1]] = true;
      }
    });

    llmFiles.forEach(function (f) {
      var lines = f.text.split("\n");
      var calls = [];
      Object.keys(CALL).forEach(function (k) {
        if (f.sdk.indexOf(k) < 0) return;
        var re = new RegExp(CALL[k].source, "g"), m;
        while ((m = re.exec(f.text))) {
          var ln0 = lineOf(f.text, m.index), src = lines[ln0 - 1] || "";
          if (/^\s*(\/\/|\*|#|\/\*)/.test(src)) continue; // commented-out or docs example
          var before = src.slice(0, m.index - f.text.lastIndexOf("\n", m.index - 1) - 1);
          if ((before.split("'").length - 1) % 2 || (before.split('"').length - 1) % 2 || (before.split("`").length - 1) % 2) continue; // inside a string
          calls.push({ kind: k, idx: m.index, line: ln0, wrapper: /^Chat/.test(m[0]), block: callBlock(f.text, m.index) });
        }
      });
      f.calls = calls;

      // 1. Claude without cache_control
      var claudeCalls = calls.filter(function (c) { return !c.wrapper; }).filter(function (c) { return c.kind === "anthropic" || ((c.kind === "litellm" || c.kind === "aisdk") && isClaudeFile(f)); });
      if (claudeCalls.length && !CACHE_MARK.test(f.text)) {
        findings.push({ sev: repoCaches ? 2 : 3, key: "claude-cache", locs: toLocs(f.path, claudeCalls.map(function (c) { return c.line; })),
          title: repoCaches ? "These Claude calls don't ask for caching (other files do)" : "Claude prompt caching isn't requested",
          why: "Claude only caches a prompt when the request carries a cache_control marker; OpenAI and Gemini cache on their own. Without it, the system prompt, tools and history are billed at the full input price on every call.",
          fix: f.lang === "py" ? 'client.messages.create(\n    ...,\n    cache_control={"type": "ephemeral"},  # caches the prompt up to the last block\n)'
                               : 'client.messages.create({\n  ...,\n  cache_control: { type: "ephemeral" }, // caches the prompt up to the last block\n});',
          note: "Prompts under 512 tokens aren't cached on Claude 5.5 models, so short one-off calls won't change.",
          guide: "/guides/claude-prompt-caching-not-working/", saving: "claude" });
      }

      // 2. Something that changes every call sits in the system prompt / instructions
      lines.forEach(function (ln, i) {
        if (!VOLATILE.test(ln) || DAILY.test(ln) || /telemetry|logger\.|log\(|print\(|console\./i.test(ln)) return;
        var hit = [i + 1], win = lines.slice(Math.max(0, i - 3), i + 4).join("\n");
        if (!SYSTEMISH.test(win)) {
          var v = ln.match(/(?:const|let|var)?\s*([A-Za-z_$][\w$]*)\s*=[^=]/);
          if (!v || /^(const|let|var|if|for|while|return)$/.test(v[1])) return;
          var re = new RegExp("\\b" + v[1].replace(/\$/g, "\\$") + "\\b"), j;
          for (j = i + 1; j < Math.min(lines.length, i + 80); j++) if (re.test(lines[j]) && SYSTEMISH.test(lines[j])) break;
          if (j >= Math.min(lines.length, i + 80)) return;
          hit.push(j + 1);
        }
        findings.push({ sev: 3, key: "volatile", locs: toLocs(f.path, hit), snippet: ln.trim().slice(0, 160),
          title: "A value that changes every call is near the system prompt",
          why: "Every provider caches by matching the start of the prompt exactly. A timestamp, ID or random value early in the prompt makes each request look new, so nothing after it is ever read from cache.",
          fix: "Keep the system prompt identical on every call. Put the date, request ID or other changing values at the end of the last user message instead.",
          guide: "/blog/firecrawl-cost-audit/", guideText: "We found the same bug in Firecrawl" });
      });

      // 3. Gemini explicit caching on Gemini 4
      if (f.sdk.indexOf("gemini") >= 0 && GEMINI_EXPLICIT.test(f.text)) {
        var g4 = /gemini-4/i.test(allText);
        var gi = f.text.search(GEMINI_EXPLICIT);
        findings.push({ sev: g4 ? 3 : 1, key: "gemini-explicit", locs: toLocs(f.path, [lineOf(f.text, gi)]),
          title: g4 ? "Explicit context caching fails on Gemini 4" : "Explicit Gemini context caching",
          why: g4 ? "Gemini 4 models don't support explicit caches: caches.create returns 400. Only implicit caching is left, which needs an identical prompt start of at least 4,096 tokens."
                  : "Fine on Gemini 3.8 Flash and older, but Gemini 4 models reject explicit caches. Plan for implicit caching before you upgrade.",
          fix: "Drop the cache calls for Gemini 4 and keep the shared part of the prompt identical and first, so implicit caching can hit.",
          guide: "/guides/gemini-4-context-caching-not-working/" });
      }

      // 4. No output limit (OpenAI, Gemini, LiteLLM; Anthropic requires one)
      var unlimited = calls.filter(function (c) {
        return c.kind !== "anthropic" && !c.wrapper && c.block && !LIMIT.test(f.text);
      });
      if (unlimited.length) findings.push({ sev: 2, key: "no-limit", locs: toLocs(f.path, unlimited.map(function (c) { return c.line; })),
        title: "No output token limit",
        why: "Output tokens are the expensive ones, often 4 to 8 times the input price. Without a limit, a model that rambles or loops is billed for every token it writes.",
        note: "If the limit is set in a shared config elsewhere, you can ignore this one.",
        fix: f.lang === "py" ? "max_tokens=1024,  # or max_completion_tokens / max_output_tokens, sized to the longest answer you need"
                             : "max_tokens: 1024, // or max_completion_tokens / maxOutputTokens, sized to the longest answer you need" });

      // 5. History that only grows
      if (calls.length && HISTORY_GROW.test(f.text) && !HISTORY_TRIM.test(f.text)) {
        var hi = f.text.search(HISTORY_GROW);
        findings.push({ sev: 2, key: "history", locs: toLocs(f.path, [lineOf(f.text, hi)]),
          title: "Conversation history only grows",
          why: "Each call resends the whole history, so a long session costs roughly the square of its length. Caching softens this but doesn't stop it.",
          fix: "Keep the last N turns, or summarise older turns once the history passes a size you choose. Keep the system prompt and tools first so they stay cached." });
      }

      // 6. Batch candidates
      if (!repoHasBatch && calls.length && BATCHY_PATH.test(f.path)) {
        var loopCall = calls.find(function (c) { return lines.slice(Math.max(0, c.line - 16), c.line).some(function (l) { return LOOP.test(l); }); });
        if (loopCall) findings.push({ sev: 1, key: "batch", locs: toLocs(f.path, [loopCall.line]),
          title: "Looks like a background job that could use a batch API",
          why: "Anthropic, OpenAI and Google all run batch requests at half the normal price, with results within 24 hours. Jobs nobody waits on, like nightly runs, evals and backfills, rarely need real-time answers.",
          fix: "Send the loop's requests as one batch (Message Batches on Anthropic, the Batch API on OpenAI, batch prediction on Gemini) and collect the results later." });
      }

      // 7. Top model doing simple work
      calls.forEach(function (c) {
        var m; var lit = null; MODEL_LIT.lastIndex = 0;
        while ((m = MODEL_LIT.exec(c.block))) { lit = matchModel(m[1], models); if (lit) break; }
        if (!lit || !SIMPLE_TASK.test(c.block + lines.slice(Math.max(0, c.line - 25), c.line).join("\n"))) return;
        var sib = cheaperSibling(lit, models);
        if (!sib) return;
        findings.push({ sev: 2, key: "model", locs: toLocs(f.path, [c.line]),
          title: lit.name + " on what looks like a simple task",
          why: "Classification, extraction and routing rarely need the top model. " + sib.name + " costs " + usd(listOf(sib).in) + " / " + usd(listOf(sib).out) + " per 1M tokens against " + usd(listOf(lit).in) + " / " + usd(listOf(lit).out) + " for " + lit.name + " at list price.",
          fix: "Test the same prompt on " + sib.name + " with 20 to 50 real examples. If the answers match, switch this call.",
          guide: "/models/" + sib.slug + "/", guideText: sib.name + " prices" });
      });
    });

    if (repoCaches) good.push("Claude prompt caching is requested (cache_control) in at least one place.");
    if (repoHasBatch) good.push("A batch API is already used somewhere.");
    if (llmFiles.length && !findings.some(function (x) { return x.key === "volatile"; })) good.push("No timestamps or random IDs spotted near system prompts.");
    var limited = llmFiles.reduce(function (n, f) { return n + f.calls.filter(function (c) { return c.kind !== "anthropic" && LIMIT.test(c.block); }).length; }, 0);
    if (limited) good.push(limited + " call" + (limited > 1 ? "s set" : " sets") + " an output limit.");

    findings = merge(findings);
    findings.sort(function (a, b) { return b.sev - a.sev || b.locs.length - a.locs.length; });
    return { onlyTests: onlyTests, skippedTests: llmAll.length - llmFiles.length, llmFiles: llmFiles, findings: findings, good: good, used: used, unknown: Object.keys(unknownModels).slice(0, 8), claudeFiles: claudeFiles };
  }

  function isClaudeFile(f) {
    return f.sdk.indexOf("anthropic") >= 0 || (f.sdk.indexOf("litellm") >= 0 && /claude/i.test(f.text)) || /@ai-sdk\/anthropic|@ai-sdk\/amazon-bedrock/.test(f.text);
  }
  function toLocs(path, ls) { return ls.map(function (l) { return { path: path, line: l }; }); }
  function merge(fs) { // one finding per problem, with every place it occurs
    var by = {}, outl = [];
    fs.forEach(function (x) {
      var k = x.key + "|" + x.title, y = by[k];
      if (y) { y.locs = y.locs.concat(x.locs); if (!y.snippet) y.snippet = x.snippet; if (x.fix && y.fix.indexOf(x.fix) < 0) y.fix += "\n\n" + x.fix; }
      else { by[k] = x; outl.push(x); }
    });
    outl.forEach(function (x) { var seen = {}; x.locs = x.locs.filter(function (l) { var t = l.path + ":" + l.line; return seen[t] ? false : (seen[t] = true); }); });
    return outl;
  }
  function listOf(m) { return m.routes.find(function (r) { return r.route === "List price"; }) || m.routes[0]; }
  function blend(r) { return r && r.in != null && r.out != null ? 10 * r.in + 2 * r.out : Infinity; }
  function cheaperSibling(m, models) {
    var mine = blend(listOf(m));
    var sibs = models.filter(function (x) { return x.maker === m.maker && x.slug !== m.slug && blend(listOf(x)) <= mine / 1.8; });
    sibs.sort(function (a, b) { return blend(listOf(b)) - blend(listOf(a)); }); // most capable of the much cheaper ones
    return sibs[0] || null;
  }
  function cheapest(m) { return m.routes.slice().sort(function (a, b) { return blend(a) - blend(b); })[0]; }

  // ---------- report ----------
  var SEV = { 3: ["High", "sev-high"], 2: ["Medium", "sev-med"], 1: ["Low", "sev-low"] };

  function render(ctx, res, prices) {
    var o = ctx.owner, r = ctx.repo, ref = ctx.ref;
    var blob = function (p, l) { return "https://github.com/" + o + "/" + r + "/blob/" + encodeURIComponent(ref) + "/" + p.split("/").map(encodeURIComponent).join("/") + (l ? "#L" + l : ""); };
    var h = [];
    h.push('<div class="chart"><h2 style="margin-top:0">' + esc(o + "/" + r) + "</h2>");
    h.push('<p class="small">Branch ' + esc(ref) + " · read " + ctx.scanned + " code files" + (ctx.partial ? " (large repo: the first " + ctx.scanned + " most likely files)" : "") +
      " · " + res.llmFiles.length + " call an LLM SDK" + (res.skippedTests ? " (plus " + res.skippedTests + " in tests or examples, not checked)" : "") + (res.onlyTests ? " (only in tests or examples)" : "") + " · " + res.findings.length + " thing" + (res.findings.length === 1 ? "" : "s") + " worth checking</p>");

    if (!res.llmFiles.length) {
      h.push("<p>We didn't find calls to the Anthropic, OpenAI, Google Gen AI, Vercel AI or LiteLLM SDKs. If this repo calls models over plain HTTP or through another framework, this quick check can't see it; " +
        'a <a href="/audit/">hand audit</a> can.</p></div>');
      return h.join("");
    }

    var claude = res.findings.some(function (x) { return x.saving === "claude"; });
    var usedList = Object.keys(res.used).map(function (k) { return res.used[k]; });
    if (claude) {
      var cm = usedList.map(function (u) { return u.model; }).find(function (m) { return /^claude/.test(m.slug); }) || (prices && prices.models.find(function (m) { return m.slug === "claude-sonnet-5-5"; }));
      if (cm) { var lp = listOf(cm); if (lp.cache != null) h.push('<p class="quickfix"><b>Biggest likely saving:</b> cached input on ' + esc(cm.name) + " is billed at " + usd(lp.cache) + " instead of " + usd(lp.in) + " per 1M tokens (" + Math.round((1 - lp.cache / lp.in) * 100) + "% less) once caching is on.</p>"); }
    }

    res.findings.forEach(function (x) {
      var s = SEV[x.sev];
      h.push('<div class="finding"><p><span class="sev ' + s[1] + '">' + s[0] + "</span> <b>" + esc(x.title) + "</b></p>");
      h.push('<p class="small">' + x.locs.slice(0, 8).map(function (l) { return '<a href="' + esc(blob(l.path, l.line)) + '" rel="nofollow noopener" target="_blank">' + esc(l.path) + ":" + l.line + "</a>"; }).join(", ") + (x.locs.length > 8 ? " and " + (x.locs.length - 8) + " more" : "") + "</p>");
      if (x.snippet) h.push("<pre><code>" + esc(x.snippet) + "</code></pre>");
      h.push("<p>" + esc(x.why) + "</p>");
      h.push("<p><b>Fix:</b></p><pre><code>" + esc(x.fix) + "</code></pre>");
      if (x.note) h.push('<p class="small">' + esc(x.note) + "</p>");
      if (x.guide) h.push('<p class="small"><a href="' + esc(x.guide) + '">' + esc(x.guideText || "How to fix it, step by step") + " →</a></p>");
      h.push("</div>");
    });
    if (!res.findings.length) h.push("<p><b>Nothing obvious.</b> The quick check found none of the common problems. A hand audit looks at prompt sizes, model choice per step and your real volumes, which patterns can't.</p>");

    if (res.good.length) h.push("<h3>Already done well</h3><ul>" + res.good.map(function (g) { return "<li>" + esc(g) + "</li>"; }).join("") + "</ul>");

    if (usedList.length) {
      h.push('<h3>Models this repo names</h3><div class="scroll"><table><thead><tr><th>Model</th><th>List price (in / out per 1M)</th><th>Cheapest route we track</th></tr></thead><tbody>');
      usedList.forEach(function (u) {
        var m = u.model, lp = listOf(m), c = cheapest(m);
        h.push('<tr><td><a href="/models/' + esc(m.slug) + '/">' + esc(m.name) + "</a></td><td>" + usd(lp.in) + " / " + usd(lp.out) + "</td><td>" + esc(c.route) + " " + usd(c.in) + " / " + usd(c.out) + "</td></tr>");
      });
      h.push("</tbody></table></div>");
      h.push('<p class="small">Prices checked ' + esc(prices.checked) + ". We earn a referral reward from SayGM and Engy; the table shows the cheapest route whoever it is.</p>");
    }
    if (res.unknown.length) h.push('<p class="small">Also named, not in our price list: ' + res.unknown.map(esc).join(", ") + ".</p>");
    h.push("</div>");
    return h.join("");
  }

  // ---------- export: Markdown for issues, PRs and notes ----------
  var last = null;
  function toMarkdown(ctx, res, reportUrl) {
    var o = ctx.owner, r = ctx.repo, ref = ctx.ref;
    var blob = function (p, l) { return "https://github.com/" + o + "/" + r + "/blob/" + encodeURIComponent(ref) + "/" + p.split("/").map(encodeURIComponent).join("/") + (l ? "#L" + l : ""); };
    var fence = function (t) { var f = "```"; while (t.indexOf(f) >= 0) f += "`"; return f + "\n" + t + "\n" + f; };
    var m = ["## LLM cost check: " + res.findings.length + " thing" + (res.findings.length === 1 ? "" : "s") + " worth checking", "",
      "Pattern-based scan of `" + o + "/" + r + "` (branch `" + ref + "`, " + res.llmFiles.length + (res.llmFiles.length === 1 ? " file that calls" : " files that call") + " an LLM SDK). It can miss things or flag code that's fine in context.", ""];
    res.findings.forEach(function (x) {
      m.push("### " + SEV[x.sev][0] + ": " + x.title, "");
      m.push(x.locs.slice(0, 8).map(function (l) { return "[" + l.path + ":" + l.line + "](" + blob(l.path, l.line) + ")"; }).join(", ") + (x.locs.length > 8 ? " and " + (x.locs.length - 8) + " more" : ""), "");
      m.push(x.why, "", "**Fix:**", "", fence(x.fix), "");
    });
    if (!res.findings.length) m.push("Nothing obvious found.", "");
    m.push("---", "Found with the [LessPerToken LLM cost check](" + reportUrl + ").");
    return m.join("\n");
  }
  function issueUrl(ctx, md) {
    var title = "Possible LLM cost savings: " + last.res.findings.length + " finding" + (last.res.findings.length === 1 ? "" : "s") + " from a cost check";
    var body = md;
    if (body.length > 6000) body = body.slice(0, 6000).replace(/\n[^\n]*$/, "") + "\n\n…(shortened; full report: " + location.href + ")";
    return "https://github.com/" + ctx.owner + "/" + ctx.repo + "/issues/new?title=" + encodeURIComponent(title) + "&body=" + encodeURIComponent(body);
  }
  function copyText(t, msg) {
    var ok = function () { if (window.toast) window.toast(msg); else setStatus(msg); };
    if (navigator.clipboard) navigator.clipboard.writeText(t).then(ok, function () { window.prompt("Copy this", t); });
    else window.prompt("Copy this", t);
  }

  // ---------- run ----------
  async function run(raw) {
    var ctx = parseRepo(raw);
    if (!ctx) { setStatus("Enter a GitHub repo, like https://github.com/owner/repo or owner/repo."); input.focus(); return; }
    btn.disabled = true; out.innerHTML = "";
    try {
      setStatus("Looking up " + ctx.owner + "/" + ctx.repo + "…");
      var pricesP = fetch("/prices.json").then(function (r) { return r.ok ? r.json() : null; }).catch(function () { return null; });
      var meta = await gh("/repos/" + ctx.owner + "/" + ctx.repo);
      ctx.owner = meta.owner.login; ctx.repo = meta.name; ctx.ref = ctx.ref || meta.default_branch;
      var tree = await gh("/repos/" + ctx.owner + "/" + ctx.repo + "/git/trees/" + encodeURIComponent(ctx.ref) + "?recursive=1");
      var files = (tree.tree || []).filter(function (t) {
        return t.type === "blob" && CODE.test(t.path) && !SKIP.test(t.path) && !MINIFIED.test(t.path) && t.size <= MAX_BYTES && (!ctx.sub || t.path.indexOf(ctx.sub) === 0);
      });
      files.sort(function (a, b) {
        var sa = (TEST.test(a.path) ? 2 : 0) - (HOT.test(a.path) ? 1 : 0), sb = (TEST.test(b.path) ? 2 : 0) - (HOT.test(b.path) ? 1 : 0);
        return sa - sb || a.size - b.size;
      });
      ctx.partial = !!tree.truncated || files.length > MAX_FILES;
      files = files.slice(0, MAX_FILES);
      if (!files.length) throw new Error("No Python, JavaScript or TypeScript files found" + (ctx.sub ? " in that folder." : "."));
      var done = 0;
      var texts = await pool(files, CONC, async function (f) {
        var url = "https://raw.githubusercontent.com/" + ctx.owner + "/" + ctx.repo + "/" + encodeURIComponent(ctx.ref) + "/" + f.path.split("/").map(encodeURIComponent).join("/");
        var t = "";
        try { var rr = await fetch(url); if (rr.ok) t = await rr.text(); } catch (e) { /* skip unreadable files */ }
        done++; if (done % 10 === 0 || done === files.length) setStatus("Reading files: " + done + " of " + files.length + "…");
        return t;
      });
      var corpus = files.map(function (f, i) { return { path: f.path, text: texts[i], lang: /\.py$/.test(f.path) ? "py" : "js" }; }).filter(function (f) { return f.text; });
      ctx.scanned = corpus.length;
      var prices = await pricesP;
      var res = analyze(corpus, prices, meta);
      out.innerHTML = render(ctx, res, prices);
      setStatus("");
      var u = new URL(location.href); u.searchParams.set("repo", ctx.owner + "/" + ctx.repo + (ctx.sub ? "/tree/" + ctx.ref + "/" + ctx.sub.replace(/\/$/, "") : ""));
      history.replaceState(null, "", u.toString());
      last = { ctx: ctx, res: res };
      var iss = document.getElementById("c-issue"), mdb = document.getElementById("c-md");
      if (mdb) mdb.hidden = !res.llmFiles.length;
      if (iss) { iss.hidden = !res.findings.length; iss.href = issueUrl(ctx, toMarkdown(ctx, res, location.href)); }
      document.getElementById("c-after").hidden = false;
      out.scrollIntoView({ behavior: "smooth", block: "start" });
    } catch (e) {
      setStatus(e.message || String(e));
    } finally { btn.disabled = false; }
  }

  form.addEventListener("submit", function (e) { e.preventDefault(); run(input.value); });
  document.getElementById("c-copy").addEventListener("click", function () { copyText(location.href, "Link to this report copied"); });
  var mdBtn = document.getElementById("c-md");
  if (mdBtn) mdBtn.addEventListener("click", function () { if (last) copyText(toMarkdown(last.ctx, last.res, location.href), "Report copied as Markdown"); });
  var q = new URLSearchParams(location.search).get("repo");
  if (q) {
    input.value = /^https?:/.test(q) ? q : "https://github.com/" + q.replace(/\/tree\/.*$/, "") + (q.indexOf("/tree/") > 0 ? q.slice(q.indexOf("/tree/")) : "");
    run(input.value);
  }
})();
