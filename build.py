#!/usr/bin/env python3
"""Build the static site from data/ and templates/ into dist/.

Usage:  python build.py            # writes dist/
        python build.py --out DIR  # writes somewhere else
"""
import argparse, base64, datetime as dt, html, json, pathlib, shutil, re, statistics, subprocess, sys, tempfile, zipfile
from jinja2 import Environment, FileSystemLoader, select_autoescape
import md

ROOT = pathlib.Path(__file__).parent
GROUP_ORDER = ["Anthropic", "OpenAI", "Google", "Open models"]
MIX_IN, MIX_OUT = 10, 2  # millions of tokens, the 5:1 mix used for "You save"


FAMILY_PAGES = [
    ("gpt", "cheapest-gpt-api", "GPT"),
    ("gemini", "cheapest-gemini-api", "Gemini"),
    ("deepseek", "cheapest-deepseek-api", "DeepSeek"),
    ("kimi", "cheapest-kimi-api", "Kimi"),
    ("glm", "cheapest-glm-api", "GLM"),
    ("qwen", "cheapest-qwen-api", "Qwen"),
]


def money(x):
    """$2.11, $0.052, $0.001; 'Not published' for None."""
    if x is None:
        return "Not published"
    from decimal import Decimal, ROUND_HALF_UP
    q = lambda v, places: Decimal(repr(v)).quantize(Decimal(places), rounding=ROUND_HALF_UP)
    if x >= 0.1:
        return f"${q(x, '0.01'):,}"
    s = str(q(x, "0.001")).rstrip("0")
    if len(s.split(".")[1]) < 2:
        s = str(q(x, "0.01"))
    return "$" + s


def save_pct(new, old):
    """(1 - new/old) as a whole percentage, rounded half up.

    Python's round() is banker's rounding (48.5 -> 48) while the browser's
    Math.round gives 49, so one ratio showed 48% in the server-rendered table
    and 49% in the client-rendered chart. Rounding half up in one helper keeps
    every view of the same numbers identical.
    """
    if not old:
        return 0
    from decimal import Decimal, ROUND_HALF_UP
    return int(Decimal(repr((1 - new / old) * 100)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))


def human_date(iso):
    d = dt.date.fromisoformat(iso)
    return f"{d.day} {d.strftime('%B %Y')}"


# Hand-picked titles where the search people use differs from our default (SERP checked 2026-12-09).
SEO_TITLES = {
    "gemini-3-8-flash": "Gemini 3.8 Flash API Pricing: Price Doubles Jan 2027",
    "glm-5-3-flash": "GLM 5.3 Pricing: GLM 5.3 Flash vs GLM-5.3 API Costs",
    "ergo-1-0": "Amazon Ergo Pricing (2026): Bedrock, OpenRouter & Gateways",
    "kimi-k3-1-pro": "Kimi K3.1 Pro Pricing (2026): Direct, OpenRouter & Gateways",
    "gpt-6-3-astra": "GPT-6.3 Astra API Pricing (2026): Direct, Cloud & Gateways",
}

# Hand-written descriptions, still built from live prices.
SEO_DESC = {
    "gpt-6-3-astra": lambda m: (f"GPT-6.3 Astra costs $8 / $40 per 1M tokens on OpenAI ($0.40 cached). Lowest tracked route: {m['best_route']} at {m['best_in']} / {m['best_out']}. Checked daily."),
    "kimi-k3-1-pro": lambda m: (f"Kimi K3.1 Pro costs $2 / $10 per 1M at Moonshot's list price. Lowest tracked route: {m['best_route']} at {m['best_in']} / {m['best_out']}. Updated daily."),
    "ergo-1-0": lambda m: (f"Amazon Ergo 1.0 costs $1 / $3 per 1M on Bedrock. Compare Bedrock, OpenRouter, SayGM and Engy—lowest today: {m['best_route']} at {m['best_in']} / {m['best_out']}."),
}

# Extra FAQ per model page, from the makers' own pricing pages (checked 2026-12-09).
MODEL_FAQ = {
    "gemini-3-8-flash": [
        ("How much does Gemini 3.8 Flash cost?",
         "On Google's paid tier, $0.75 per million input tokens and $3.75 per million output tokens through 31 December 2026, then $1.50 and $7.50 from 1 January 2027. Output includes thinking tokens. Batch costs half."),
        ("Is Gemini 3.8 Flash free?",
         "In Google AI Studio's free tier, yes: input, output and context caching are free of charge, with rate limits, and Google may use free-tier data to improve its products. Grounding with Google Search isn't available on the free tier."),
        ("Does Gemini 3.8 Flash support context caching?",
         "Yes, both implicit and explicit caching. Cached input costs $0.075 per million tokens until the end of 2026 ($0.15 after), and an explicit cache adds a storage fee of $0.50 per million tokens per hour ($1.00 after)."),
    ],
    "glm-5-3-flash": [
        ("How much does GLM 5.3 cost?",
         "On Z.ai's API, GLM-5.3 costs $1.40 per million input tokens and $4.40 per million output tokens, and GLM-5.3-Flash $0.15 and $0.50. Cached input is $0.26 and $0.03, and cache storage is free for a limited time."),
        ("What is the difference between GLM-5.3 and GLM-5.3-Flash?",
         "GLM-5.3 is Z.ai's larger model, about nine times the price per token. GLM-5.3-Flash is the fast, cheap version for high-volume and agent work. GLM-5.3-FlashX sits between them at $0.37 / $1.25."),
        ("Is there a GLM coding plan?",
         "Yes. Z.ai's GLM Coding Plan starts at $18 a month and covers GLM-5.4, GLM-5.3 and the Flash models in tools such as Claude Code, Cline and OpenCode. For an app or an API workload, per-token pricing is the better fit."),
    ],
    "ergo-1-0": [
        ("How much does Amazon Ergo cost?",
         "On Amazon Bedrock's global endpoint, Ergo 1.0 costs $1.00 per million input tokens, $3.00 per million output tokens and $0.03 for cached input; a cache write is $1.25. US cross-region inference costs 10% more. Batch is priced the same as standard."),
        ("Is Amazon Ergo on SayGM?",
         "Yes, as ergo-1.0 on SayGM's OpenAI-compatible endpoint, below Bedrock's price, and as ergo-1.0-tee, a confidential version that stays sealed through inference, at Bedrock's price."),
        ("Is Amazon Ergo open source?",
         "Ergo 1.0 is an open-weight model, which is why many providers serve it on OpenRouter. It is a mixture-of-experts model with 1.1 trillion total and 55 billion active parameters, a 1M-token context window and up to 131K output tokens."),
    ],
    "gpt-6-3-astra": [
        ("How much does GPT-6.3 Astra cost?",
         "OpenAI's list price is $8 per million input tokens, $0.40 for cached input and $40 per million output tokens, unchanged from GPT-6.2 Astra. Gateways like SayGM sell it below that; see the table above."),
        ("What changed from GPT-6.2 Astra?",
         "Same per-token prices, released 11 December 2026, with audio input, a video understanding tool and a new Persistent mode that can reason for up to 24 hours. Prompt caching follows the same rules as 6.2."),
    ],
    "kimi-k3-1-pro": [
        ("How much does Kimi K3.1 Pro cost?",
         "Moonshot's list price is $2.00 per million input tokens, $10.00 per million output tokens and $0.20 for cached input. Gateways sell it for much less: see the table above for Engy, SayGM and OpenRouter's cheapest provider, checked daily."),
        ("What is the cheapest way to use Kimi K3.1 Pro?",
         "On a typical 5:1 input-to-output mix, Engy is the cheapest route we track today, well below Moonshot's own API. OpenRouter's cheapest providers have a lower input price but a higher output price, and several run fp4 or mxfp4 weights, so test quality first."),
        ("How is Kimi K3.1 Pro different from Kimi K3?",
         "Kimi K3.1 Pro is Moonshot AI's post-trained successor to Kimi K3, released in October 2026, with a 1M-token context window and a focus on long-horizon coding. Its list price is lower than Kimi K3's ($2.00 / $10.00 against $3.00 / $15.00)."),
    ],
}


def model_seo_title(m):
    """Model-page <title>: the model name, 'API Pricing', and neutral route coverage within 60 chars."""
    if m["slug"] in SEO_TITLES:
        return SEO_TITLES[m["slug"]]
    n = m["name"]
    variants = [
        f"{n} API Pricing (2026): Direct, Cloud & Gateways",
        f"{n} API Pricing: Direct, Cloud & Gateways",
        f"{n} API Pricing: All Routes Compared",
        f"{n} API Pricing Compared",
    ]
    return next((v for v in variants if len(v) <= 60), variants[-1])


def enrich(m, fee):
    o, s, l = m["openrouter"], m["saygm"], m["list"]
    eff = lambda v: None if v is None else v * (1 + fee)
    list_blend = MIX_IN * l["in"] + MIX_OUT * l["out"]
    or_blend = (MIX_IN * o["in"] + MIX_OUT * o["out"]) * (1 + fee)
    sg_blend = MIX_IN * s["in"] + MIX_OUT * s["out"]
    m["save"] = save_pct(sg_blend, or_blend)
    # Honest labels when OpenRouter's cheapest route beats SayGM
    m["cheaper"] = m["save"] > 0
    m["list_blend"] = round(list_blend, 4)
    m["or_blend"], m["sg_blend"] = round(or_blend, 4), round(sg_blend, 4)
    # Engy on open models: how it compares with SayGM and OpenRouter on the same 5:1 mix
    en0 = m.get("engy") or {}
    en_blend = None
    if en0.get("in") is not None and en0.get("out") is not None:
        en_blend = MIX_IN * en0["in"] + MIX_OUT * en0["out"]
        m["en_vs_sg"] = save_pct(en_blend, sg_blend)
        m["en_beats_sg"] = m["en_vs_sg"] > 0
        m["en_best"] = en_blend < sg_blend and en_blend < or_blend
        m["en_save"] = save_pct(en_blend, or_blend)
    else:
        m["en_vs_sg"], m["en_beats_sg"], m["en_best"], m["en_save"] = None, False, False, None
    # Legacy pick fields kept for internal scripts / prices.json compatibility
    m["feature_engy"] = m.get("tier") == "open" and m["en_save"] is not None
    m["pick_blend"] = round(en_blend, 4) if m["feature_engy"] else round(sg_blend, 4)
    m["pick_save"] = m["en_save"] if m["feature_engy"] else m["save"]
    m["f"] = {
        "list_in": money(l["in"]), "list_out": money(l["out"]), "list_cache": money(l.get("cache")),
        "or_in": money(eff(o["in"])), "or_out": money(eff(o["out"])), "or_cache": money(eff(o.get("cache"))),
        "en_in": money(en["in"]) if (en := m.get("engy")) and en.get("in") is not None else None,
        "en_out": money(en["out"]) if en and en.get("out") is not None else None,
        "en_cache": money(en.get("cache")) if en else None,
        "sg_in": money(s["in"]), "sg_out": money(s["out"]), "sg_cache": money(s.get("cache")),
    }
    # Big clouds: cheapest standard-tier price across AWS Bedrock, Google Vertex AI and Azure.
    # Billed on the cloud invoice, so no card fee.
    names = {"aws": "AWS Bedrock", "google": "Google Vertex AI", "azure": "Azure"}
    short = {"aws": "AWS", "google": "Google", "azure": "Azure"}
    cl = m.get("clouds") or {}
    rows = []
    for c in ("aws", "google", "azure"):
        if c in cl:
            r = cl[c]
            rows.append({"key": c, "name": names[c], "region": "global" if r["region"] == "global" else r["region"],
                         "blend": MIX_IN * r["in"] + MIX_OUT * r["out"],
                         "in_raw": r["in"], "out_raw": r["out"],
                         "in": money(r["in"]), "out": money(r["out"]), "cache": money(r.get("cache"))})
    m["cloud_rows"] = rows
    # Objective lowest route across maker list, clouds, OpenRouter, SayGM and Engy
    all_routes = [
        (m["maker"], list_blend, l["in"], l["out"]),
        ("OpenRouter", or_blend, eff(o["in"]), eff(o["out"])),
        ("SayGM", sg_blend, s["in"], s["out"]),
    ]
    if en_blend is not None:
        all_routes.append(("Engy", en_blend, en0["in"], en0["out"]))
    for r in rows:
        all_routes.append((r["name"], r["blend"], r["in_raw"], r["out_raw"]))
    all_routes.sort(key=lambda x: x[1])
    best_r = all_routes[0]
    m["best_route"] = best_r[0]
    m["best_blend"] = round(best_r[1], 4)
    m["best_in"] = money(best_r[2])
    m["best_out"] = money(best_r[3])
    m["best_vs_list"] = save_pct(best_r[1], list_blend)
    ru = next((x for x in all_routes[1:] if x[1] > best_r[1] * 1.001), all_routes[1] if len(all_routes) > 1 else None)
    m["best_runner_up"] = ({"name": ru[0], "pct": -save_pct(best_r[1], ru[1])}
                           if ru and best_r[1] > 0 else None)
    m["save_badge"] = f"−{m['best_vs_list']}% ({m['best_route']})" if m["best_vs_list"] > 0 else "list price"
    # Honest "when not to use our pick": kept for compatibility
    pick_name = "Engy" if m["feature_engy"] else "SayGM"
    pick_b = m["pick_blend"]
    alts = [("OpenRouter's cheapest provider" if m.get("tier") == "open" else "OpenRouter", or_blend)]
    if not m["feature_engy"] and m.get("en_vs_sg") is not None:
        alts.append(("Engy", en_blend))
    if m["feature_engy"]:
        alts.append(("SayGM", sg_blend))
    alts += [(r["name"], r["blend"]) for r in rows]
    beat = sorted([(n, b) for n, b in alts if b < pick_b * 0.97], key=lambda x: x[1])
    labs = {"deepseek": "DeepSeek", "qwen": "Alibaba's Qwen team", "kimi": "Moonshot AI", "glm": "Z.ai", "ergo": "Amazon"}
    m["lab"] = m["maker"] if m["maker"] != "Open models" else next((v for k, v in labs.items() if m["slug"].startswith(k)), "the model's maker")
    m["pick_name"] = pick_name
    m["beaten_by"] = [{"name": n, "pct": save_pct(b, pick_b), "cost": money(b), "pick_cost": money(pick_b)} for n, b in beat]
    m["runner_up"] = None
    if not beat:
        nb = min(alts, key=lambda x: x[1])
        m["runner_up"] = {"name": nb[0], "pct": round((nb[1] / pick_b - 1) * 100)}
    if rows:
        best = min(r["blend"] for r in rows)
        top = [r for r in rows if abs(r["blend"] - best) < 1e-9]
        first_cl = cl[top[0]["key"]]
        m["cloud"] = {"in": top[0]["in"], "out": top[0]["out"], "where": ", ".join(short[r["key"]] for r in top),
                      "sg_save": save_pct(sg_blend, best)}
        m["cloud_best_raw"] = {"i": first_cl["in"], "o": first_cl["out"], "c": first_cl.get("cache"), "w": m["cloud"]["where"]}
    else:
        m["cloud"] = None
        m["cloud_best_raw"] = None
    m.setdefault("id_verified", False)
    return m


def model_work(m, fee):
    """Worked monthly costs for one model, from live prices: an agent with caching, a chat app, a nightly batch job."""
    L, O, S = m["list"], m["openrouter"], m["saygm"]

    def cost(p, i, o, hit=0.0, f=1.0):
        c = p.get("cache")
        hit = hit if c is not None else 0.0
        return (i * (1 - hit) * p["in"] + i * hit * (c or 0) + o * p["out"]) * f

    pct = save_pct
    a = {"or_": cost(O, 50, 2, .85, 1 + fee), "sg": cost(S, 50, 2, .85), "sg_nocache": cost(S, 50, 2), "list": cost(L, 50, 2, .85)}
    c = {"list": cost(L, 5, 1), "or_": cost(O, 5, 1, 0, 1 + fee), "sg": cost(S, 5, 1)}
    b = {"batch": cost(L, 20, 5) / 2, "or_": cost(O, 20, 5, 0, 1 + fee), "sg": cost(S, 20, 5)}
    v = {"list": cost(L, 100, 10), "or_": cost(O, 100, 10, 0, 1 + fee), "sg": cost(S, 100, 10)}
    if (E := m.get("engy")) and E.get("in") is not None and E.get("out") is not None:
        a["en"], c["en"], v["en"] = cost(E, 50, 2, .85), cost(E, 5, 1), cost(E, 100, 10)
    fmt = lambda d: {k: money(x) for k, x in d.items()} | {"raw": d}
    tidy = lambda r: int(r) if r == int(r) else r
    cache_of = lambda p: None if p.get("cache") is None else tidy(round(p["cache"] / p["in"] * 100, 1))
    return {"agent": fmt(a), "chat": fmt(c), "batch": fmt(b), "volume": fmt(v),
            "agent_cache_pct": pct(a["sg"], a["sg_nocache"]), "agent_sg_vs_or": pct(a["sg"], a["or_"]),
            "agent_or_minus_sg": money(a["or_"] - a["sg"]), "batch_sg_cheaper": b["sg"] < b["batch"],
            "cache_ratio_list": cache_of(L), "cache_ratio_sg": cache_of(S), "cache_ratio_or": cache_of(O)}


def stale_notes(models, checked):
    """Label any gateway price that the daily check held back, with the date it was last confirmed."""
    names = {"saygm": "SayGM", "openrouter": "OpenRouter"}
    for m in models:
        old = [f"{names[s]} price last confirmed {human_date(m[s + '_checked'])}"
               for s in names if m.get(s + "_checked") and m[s + "_checked"] < checked]
        if old:
            m["note"] = " ".join(filter(None, [m.get("note"), "; ".join(old) + "."]))


SITE_NODES = []  # Organization + WebSite, filled in main()
# Model pages went live with the first build of this repo. A model added later can carry its own
# "published": "YYYY-MM-DD" in data/models.json.
MODEL_PAGES_LAUNCHED = "2026-11-24"
# Bump with each skill release, together with static/llm-cost-audit.skill (its date and prices are read from the file).
SKILL_VERSION = "1.5"
SKILL_REPO = "https://github.com/florijan12/llm-cost-audit"


CLAUDE_CACHE_FAQ = [
    ("Why is cache_read_input_tokens 0 on Claude?",
     "Usually nothing asked for caching (no cache_control or cachePoint), the prompt is below the model's minimum, something before the cache marker changes between calls, or the cache expired because calls were more than five minutes apart."),
    ("How long does Claude's prompt cache last?",
     "Five minutes by default, reset on every cache hit. You can ask for one hour with \"ttl\": \"1h\" in cache_control; writing that cache costs 2 times the input price instead of 1.25 times."),
    ("What does \"prompt cache expired\" mean?",
     "The cached prefix was deleted because no request used it within its lifetime. The next request writes it again at the cache-write price and reads nothing. There is no error; you see cache_creation_input_tokens above 0 and cache_read_input_tokens at 0."),
    ("Why is prompt caching not working in n8n, Cursor or Cline?",
     "Because the tool, not you, builds the request, and caching only happens if it adds cache_control. Look for a prompt caching setting, update the tool, and check the provider's usage for cache reads. If they stay at 0 on long repeated prompts, the tool isn't requesting caching."),
    ("Does Claude cache prompts automatically?",
     "Not unless the request asks for it. Add a top-level cache_control on the Anthropic API or OpenRouter, or a cachePoint on Bedrock Converse. OpenAI, DeepSeek and Gemini cache repeated prompts on their own."),
]
GEMINI_CACHE_FAQ = [
    ("Does Gemini 4 support context caching?",
     "Only implicit caching. Explicit caching (cachedContents, caches.create) isn't supported on Gemini 4 Argon and newer, including Neon, Carbon and Hydrogen. It still works on Gemini 3 and 2.5 models."),
    ("Why is cachedContentTokenCount 0 on Gemini 4 Neon?",
     "Usually the prompt is under 4,096 tokens, something at the start changes between calls, or the calls are too far apart. Implicit caching also isn't guaranteed."),
    ("Why does caches.create return 400 on Gemini 4?",
     "Gemini 4 models reject explicit caching with 400 INVALID_ARGUMENT. Remove the cache calls and rely on implicit caching, use the Batch API, or stay on Gemini 3.8 Flash for guaranteed caching."),
    ("How long does the Gemini 4 implicit cache last?",
     "Google publishes no fixed lifetime. Since 4 December 2026, prefixes evicted from memory can be kept on SSD for up to 12 hours at no extra fee, except on projects with an approved zero data retention exception."),
    ("How much is the Gemini 4 cache discount?",
     "Cache hits cost 5% of the normal input price: $0.15 instead of $3 per million tokens on Gemini 4 Neon."),
]
# One list per guide feeds both the visible FAQ and the FAQPage markup, so they can't drift apart.
FEEDBACK_FAQ = [
    ("Does Claude Code send my code to Anthropic in feedback drafts?",
     "Not unless you send a draft. Drafts stay in ~/.claude/feedback/drafts/. A sent report includes your text, environment info and request IDs, and the conversation only if you choose to send it with the transcript from the review screen."),
    ("How many tokens does a Claude Code feedback draft use?",
     "Anthropic doesn't say. On our estimate, a short draft plus the extra turn after it costs a few cents at most on Opus 5.5 with a 100k-token conversation and a warm cache."),
    ("Does feedbackDrafts \"quiet\" stop the token use?",
     "No. quiet only hides the cards; Claude still writes drafts. Use off to stop Claude drafting."),
    ("Why doesn't my feedbackDrafts setting work?",
     "It's probably in a project or local settings file, where Claude Code ignores it, or your organisation sets it in managed settings, which override yours. Put it in ~/.claude/settings.json and check /status."),
]
CC_1M_FAQ = [
    ("What does \"Usage credits required for 1M context\" mean in Claude Code?",
     "You selected a [1m] model variant, such as sonnet[1m] or opus[1m], and your plan only includes that 1M-token context window through paid usage credits. It is an entitlement check, not a usage limit, so it appears even when your session and weekly allowance have room left."),
    ("How do I fix it without paying?",
     "Run /model and choose the model without the [1m] suffix, or a current model such as Sonnet 5.5 or Opus 5.5, which run with a 1M window by default and don't need the [1m] variant. If the error persists, a [1m] model ID is set in --model, ANTHROPIC_MODEL or your settings."),
    ("Which plans include 1M context on Opus 4.6 and Sonnet 4.6?",
     "On Max, Ultra, Team and Enterprise, Opus 4.6 with 1M is included and Sonnet 4.6 with 1M needs usage credits. On Pro, both need usage credits. With an API key, both are fully available."),
    ("Does the 1M context window cost more per token?",
     "Not on the Anthropic API: 1M-context requests use the model's standard per-token price, except Haiku 5.5, which costs more on prompts over 100K tokens. The cost comes from volume, because Claude Code resends the whole conversation with every request."),
]

CC_400K_FAQ = [
    ("What does \"autocompacts near 400k tokens instead of 1m\" mean?",
     "On models with a 1M-token window, Claude Code's default auto setting now summarises older conversation history at about 367K tokens instead of about 967K. Smaller conversations make every later request cheaper, because Claude Code resends the whole conversation each time."),
    ("How do I opt out and keep the full 1M context?",
     "Run /autocompact 1m to save a 1M window for the current model, or start Claude Code with claude --autocompact 1m for one launch. To go back, run /autocompact auto."),
    ("Should I opt out?",
     "For normal coding work, no. Keep auto unless one task needs more than about 370K tokens of live context, such as a large refactor you want Claude to keep in view at once."),
    ("Why is my session still running past 400K tokens?",
     "Claude Code uses a larger window when you send more than about 180K tokens of system prompt, tools and instructions per request, when you resume a conversation already past 400K, in scheduled tasks and self-hosted environments, and on versions before v2.1.334."),
]

CC_SPEND_FAQ = [
    ("What does \"You've hit your org's monthly spend limit\" mean in Claude Code?",
     "Your plan's included usage couldn't cover the request, and the usage credits that would pay for it have reached the spend limit your organization set. The words after the dot say who can raise it; if the message names a reset time, access returns then on its own."),
    ("How do I raise my Claude Code spend limit?",
     "On Pro, Max or Ultra, run /usage-credits or open Settings > Usage on claude.ai and raise or remove the monthly spend limit. On Team or Enterprise, /usage-credits sends a request to your admins, who change it in Organization settings > Usage."),
    ("What is \"spend limit reached\" in lowercase?",
     "That message comes from a Claude apps gateway, not claude.ai: your gateway operator's spend cap. With a date it resets at 00:00 UTC that day; without one, ask the operator to raise it."),
]

CC_429_FAQ = [
    ("What does \"API Error: Request rejected (429)\" mean in Claude Code?",
     "Claude Code hit the rate limit of the credential it is using: your Anthropic API key, Amazon Bedrock project or Google Cloud project. It is not your Claude plan's usage limit, and Claude Code has already retried short throttles before showing it."),
    ("Why do I get 429 errors on a Claude subscription?",
     "Often because an ANTHROPIC_API_KEY environment variable is set, so Claude Code uses that API key instead of your subscription. Run /status to see the active credential, unset the variable and restart."),
    ("What is \"Server is temporarily limiting requests\"?",
     "A short-lived throttle on Anthropic's side, unrelated to your usage limit. Since v2.1.199 Claude Code retries it automatically; if it persists, check status.claude.com."),
]

GPT63_FAQ = [
    ("How much does GPT-6.3 Astra cost?",
     "OpenAI's API price is $8 per million input tokens, $0.40 per million cached input tokens and $40 per million output tokens, the same as GPT-6.2 Astra. Requests over 272,000 input tokens are billed at OpenAI's long-context rates."),
    ("Is GPT-6.3 Astra more expensive than GPT-6.2 Astra?",
     "Not per token: OpenAI kept the rates unchanged. A task can still cost more if 6.3 writes more output or runs in Persistent mode, so compare cost per task on your own workload before switching."),
    ("Does prompt caching work the same on GPT-6.3 Astra?",
     "Yes. It caches automatically from 1,024 tokens, reads cost 5% of the input price, writes cost 1.25x for 30 minutes or 2.5x for 12 hours, and the Responses API instructions field is still billed at the full price on every call."),
    ("Is there a GPT-6.3 Sol?",
     "No. GPT-6.3 Astra is the only GPT-6.3 model so far. GPT-6.2 Sol is still OpenAI's mid-tier model at $2 / $10 per million tokens, with $0.10 cached input."),
    ("Does Persistent mode cost extra?",
     "There is no separate fee: it is billed by the tokens it uses. OpenAI notes that persistent reasoning can increase token usage and cost, and a run can last up to 24 hours."),
]

CC_EXPIRED_FAQ = [
    ("What does \"the prompt cache has likely expired\" mean in Claude Code?",
     "Your session was idle longer than the prompt cache lasts, so your next message will process the whole conversation again instead of reading it from cache. Nothing is lost; that one turn is just slower and costs more."),
    ("Does \"prompt cache has likely expired\" mean I lost my conversation?",
     "No. The history is saved locally and is sent again with your next message. Only the server's cached copy is gone, so that turn is processed from scratch."),
    ("Why does it say \"re-cache\" so many tokens?",
     "Because the whole conversation is resent on every turn. The number is the size of your last request, which grows as the session gets longer."),
    ("How long does Claude Code's prompt cache last?",
     "One hour for the main conversation on a Claude subscription within plan usage. Five minutes on an API key, a cloud provider, or after you pass your plan limit, unless you set promptCacheTtl to 1h."),
    ("How do I make Claude Code's cache last an hour?",
     "Set \"promptCacheTtl\": \"1h\" in settings.json or CLAUDE_CODE_PROMPT_CACHE_TTL=1h (Claude Code v2.1.242 or later). Writing the one-hour cache costs 2 times the input price instead of 1.25 times."),
    ("Is it cheaper to /compact or just send after the cache expires?",
     "After a break, /compact reads the history once at the normal input price, while sending rewrites it to cache at 1.25 or 2 times that price. Compact if you'll keep working in that session; just send if you only have a question or two left."),
]


def price_ld(m, url, fee):
    """Product + per-route Offers with per-million-token UnitPriceSpecification, built from the same prices the page shows."""
    def spec(v, kind):
        return {"@type": "UnitPriceSpecification", "price": round(v, 4), "priceCurrency": "USD",
                "unitText": f"per 1M {kind} tokens",
                "referenceQuantity": {"@type": "QuantitativeValue", "value": 1000000, "unitText": f"{kind} tokens"}}
    routes = [(m["maker"], "list price", m["list"], 1), ("OpenRouter", "cheapest provider incl. card fee", m["openrouter"], 1 + fee),
              ("SayGM", "SayGM price", m["saygm"], 1)]
    if (en := m.get("engy")) and en.get("in") is not None and en.get("out") is not None:
        routes.append(("Engy", "Engy price", en, 1))
    offers = [{"@type": "Offer", "name": f"{m['name']} on {n}: {label}", "seller": {"@type": "Organization", "name": n}, "price": round(r["in"] * k, 4),
               "priceCurrency": "USD", "availability": "https://schema.org/InStock", "url": url,
               "priceSpecification": [spec(r["in"] * k, "input"), spec(r["out"] * k, "output")]}
              for n, label, r, k in routes]
    ins = [o["price"] for o in offers]
    return {"@type": "Product", "@id": url + "#product", "name": f"{m['name']} API", "url": url, "sku": m["slug"],
            "brand": {"@type": "Brand", "name": m.get("brand", m["maker"])},
            "description": f"{m['name']} API prices per million input and output tokens, compared across routes and checked daily.",
            "offers": {"@type": "AggregateOffer", "priceCurrency": "USD", "lowPrice": min(ins), "highPrice": max(ins),
                       "offerCount": len(offers), "offers": offers}}


def jsonld(graph):
    org_id = SITE_NODES[0]["@id"] if SITE_NODES else None
    site_url = SITE_NODES[0]["url"].rstrip("/") if SITE_NODES else ""
    brand = SITE_NODES[0]["name"] if SITE_NODES else "Home"
    has_bc = any(isinstance(n, dict) and n.get("@type") == "BreadcrumbList" for n in graph)
    primary_url, primary_name = None, None
    for node in graph:
        if not isinstance(node, dict):
            continue
        if org_id:
            if isinstance(node.get("publisher"), dict) and node["publisher"].get("@type") == "Organization":
                node["publisher"] = {"@id": org_id}
            if isinstance(node.get("author"), dict) and node["author"].get("@type") == "Organization":
                node["author"] = {"@id": org_id}
        ntype = node.get("@type")
        nurl = node.get("url") or (node.get("mainEntityOfPage") if isinstance(node.get("mainEntityOfPage"), str) else None)
        if not primary_url and nurl and site_url and nurl.startswith(site_url):
            primary_url = nurl
            primary_name = node.get("name") or node.get("headline")
        if ntype in ("Article", "TechArticle", "BlogPosting"):
            if site_url and not node.get("image"):
                node["image"] = site_url + "/og.png"
            if nurl and not isinstance(node.get("mainEntityOfPage"), dict):
                node["mainEntityOfPage"] = {"@type": "WebPage", "@id": nurl}
            node.setdefault("inLanguage", "en")
            if org_id and not node.get("publisher"):
                node["publisher"] = {"@id": org_id}
    extra = []
    if not has_bc and primary_url and site_url:
        rel = primary_url[len(site_url):]
        if rel and rel != "/":
            items = [{"@type": "ListItem", "position": 1, "name": brand, "item": site_url + "/"}]
            if rel.startswith("/guides/") and rel != "/guides/":
                items.append({"@type": "ListItem", "position": 2, "name": "Guides", "item": site_url + "/guides/"})
            elif rel.startswith("/alternatives/") and rel != "/alternatives/":
                items.append({"@type": "ListItem", "position": 2, "name": "Alternatives", "item": site_url + "/alternatives/"})
            elif rel.startswith("/blog/") and rel != "/blog/":
                items.append({"@type": "ListItem", "position": 2, "name": "Blog", "item": site_url + "/blog/"})
            elif rel.startswith("/models/") and rel != "/models/":
                items.append({"@type": "ListItem", "position": 2, "name": "Models", "item": site_url + "/#prices"})
            label = primary_name or rel.strip("/").rsplit("/", 1)[-1].replace("-", " ").title()
            items.append({"@type": "ListItem", "position": len(items) + 1, "name": label})
            extra.append({"@type": "BreadcrumbList", "itemListElement": items})
    return json.dumps({"@context": "https://schema.org", "@graph": SITE_NODES + graph + extra}, ensure_ascii=False).replace("</", "<\\/")


def faq_ld(faq):
    return {"@type": "FAQPage", "mainEntity": [
        {"@type": "Question", "name": q["q"], "acceptedAnswer": {"@type": "Answer", "text": q["a"]}} for q in faq]}


def faq_item(q, a, a_html=None):
    return {"q": q, "a": a, "a_html": a_html or html.escape(a)}


def author_ld(site):
    a = site["author"]
    if a.get("name"):
        p = {"@type": "Person", "name": a["name"]}
        if a.get("url"):
            p["url"] = a["url"]
        return p
    return {"@type": "Organization", "name": site["brand"]}


def bench_rows(bench, models):
    if not bench:
        return None, []
    by = bench.get("results", {})
    rows = []
    fmt = lambda g: {
        "ttft": "–" if g.get("ttft_median_s") is None else f"{g['ttft_median_s']:.2f} s",
        "success": "–" if g.get("success_rate") is None else f"{round(g['success_rate'] * 100)}%",
        "cost100": "–" if g.get("cost_per_request_usd") is None else money(g["cost_per_request_usd"] * 100),
    }
    for m in models:
        r = by.get(m["slug"])
        if r and "saygm" in r and "openrouter" in r:
            rows.append({"slug": m["slug"], "name": m["name"], "saygm": fmt(r["saygm"]), "openrouter": fmt(r["openrouter"])})
    info = {"n": bench.get("n"), "date_human": human_date(bench["date"]), "location": bench.get("location", "")}
    return (info if rows else None), rows


def alternatives(alt, by_slug, fee, models=None):
    """Gateway price comparison: cost of a fixed workload on each gateway, for every tracked model.

    alt["models"] are the headline models (gateway cards, picks); every other tracked model gets
    its own tab in the table too, so the page covers the whole catalogue."""
    if not alt:
        return None
    tm, share = alt["workload"]["tokens_m"], alt["workload"]["input_share"]
    head = [by_slug[s] for s in alt["models"] if s in by_slug]
    # Every tracked model, in the site's usual order (Claude, GPT, Gemini, open models);
    # the first headline model is the tab shown by default.
    allc = [m for m in (models or head) if m["slug"] in by_slug] or head
    for m in head:
        if m not in allc:
            allc.append(m)
    rows, notes = [], []
    auto, manual_any, derived = [], False, []

    def price(g, m):
        """(price tuple or text, hand-entered?, region note)"""
        if g.get("source") == "saygm":
            return (m["saygm"]["in"], m["saygm"]["out"]), False, ""
        if g.get("source") == "openrouter":
            return (m["openrouter"]["in"] * (1 + fee), m["openrouter"]["out"] * (1 + fee)), False, ""
        if g.get("source") == "engy":
            e = m.get("engy")
            return ((e["in"], e["out"]), False, "") if e else ("—", False, "")
        if g.get("cloud"):
            # Same daily feed as the cloud prices on the model pages.
            c = (m.get("clouds") or {}).get(g["cloud"])
            if c:
                return (c["in"], c["out"]), False, ("" if c.get("region") in (None, "global") else c["region"])
            return "—", False, ""
        h = (m.get("hosts") or {}).get(g.get("host") or "")
        if h:
            return (h["in"], h["out"]), False, ""
        lm = g.get("list_markup")
        if lm and m["maker"] in lm["makers"] and m["slug"] not in lm.get("skip", []):
            # Published rule: the maker's list price plus the gateway's fee, so it follows list changes.
            return (m["list"]["in"] * (1 + lm["fee"]), m["list"]["out"] * (1 + lm["fee"])), False, ""
        p = (g.get("prices") or {}).get(m["slug"])
        if p is None:
            return "—", False, ""
        return p, not isinstance(p, str), ""

    for g in alt["gateways"]:
        cells = []
        for m in allc:
            p, hand, where = price(g, m)
            if isinstance(p, str):
                cells.append({"text": p, "cost": None})
                continue
            cost = tm * (share * p[0] + (1 - share) * p[1])
            # Notes on hand-entered prices (promotions etc.) only apply while we show that price.
            note = g.get("notes", {}).get(m["slug"]) if hand else None
            mark = ""
            if note:
                mark = "*" * (len(notes) + 1)
                notes.append(f"{mark}{g['name']}, {m['name']}: {note}.")
            manual_any |= hand
            cells.append({"cost": cost, "cost_f": f"${round(cost):,}", "price_f": f"{money(p[0])} / {money(p[1])}",
                          "mark": mark, "hand": hand, "where": where})
        if g.get("source") or g.get("cloud") or g.get("host"):
            auto.append(g["name"])
        if g.get("list_markup"):
            derived.append({"name": g["name"], "pct": round(g["list_markup"]["fee"] * 100)})
        rows.append({"name": g["name"], "url": g.get("url"), "cells": cells, "pricing": g["pricing"], "catalog": g["catalog"], "privacy": g["privacy"], "best": g["best"]})
    or_i = next(i for i, g in enumerate(alt["gateways"]) if g.get("source") == "openrouter")
    tabs = []
    for j, m in enumerate(allc):
        vals = [r["cells"][j]["cost"] for r in rows if r["cells"][j]["cost"] is not None]
        orc = rows[or_i]["cells"][j]["cost"]
        for r in rows:
            c = r["cells"][j]
            c["best"] = c["cost"] is not None and c["cost"] == min(vals)
            if c["cost"] is not None and orc and r is not rows[or_i]:
                d = save_pct(c["cost"], orc)
                c["vs"] = "same" if d == 0 else (f"{d}% less" if d > 0 else f"{-d}% more")
        tabs.append({"m": m, "id": "m-" + m["slug"], "default": m is head[0], "rows": [{"name": r["name"], "c": r["cells"][j], "is_or": i == or_i}
                                                             for i, r in enumerate(rows)]})
    via = [g["name"] for g in alt["gateways"] if g.get("via_source")]
    own = [{"name": g["name"], **g["own_source"], "date": human_date(g["own_source"]["checked"])} for g in alt["gateways"] if g.get("own_source")]
    return {"cols": head, "all": allc, "tabs": tabs, "rows": rows, "notes": notes, "source": alt["source"], "via": via, "own": own,
            "auto": (", ".join(auto[:-1]) + " and " + auto[-1]) if len(auto) > 1 else "".join(auto), "manual_any": manual_any,
            "derived": derived,
            "source_date": human_date(alt["source"]["checked"]),
            "workload": f"{tm}M tokens, {round(share * 100)}% input and {round((1 - share) * 100)}% output"}


def token_examples(by_slug, fee):
    """Worked examples for the token-saving post, computed from live prices so they never go stale."""
    s, h = by_slug["claude-sonnet-5-5"], by_slug["claude-haiku-5-5"]
    L, G, O = s["list"], s["saygm"], s["openrouter"]
    pct = save_pct

    # 1. Coding agent: 50M input, 2M output a month, 85% of input served from cache
    ti, to, hit = 50, 2, 0.85
    no_cache = ti * L["in"] + to * L["out"]
    cached = ti * (1 - hit) * L["in"] + ti * hit * L["cache"] + to * L["out"]
    cached_or = (ti * (1 - hit) * O["in"] + ti * hit * O["cache"] + to * O["out"]) * (1 + fee)
    cached_sg = ti * (1 - hit) * G["in"] + ti * hit * G["cache"] + to * G["out"]
    agent = {"no_cache": money(no_cache), "cached": money(cached), "cached_or": money(cached_or),
             "cached_sg": money(cached_sg), "cache_pct": pct(cached, no_cache), "total_pct": pct(cached_sg, no_cache),
             "cache_ratio": round(L["cache"] / L["in"] * 100), "sg_vs_or": pct(cached_sg, cached_or)}

    # 2. Routing: support bot, 5M input + 1M output a month
    ri, ro = 5, 1
    son_cost, hai_cost = ri * L["in"] + ro * L["out"], ri * h["list"]["in"] + ro * h["list"]["out"]
    mixed = 0.8 * hai_cost + 0.2 * son_cost
    route = {"sonnet": money(son_cost), "haiku": money(hai_cost), "mixed": money(mixed), "mixed_pct": pct(mixed, son_cost),
             "ratio": round(L["in"] / h["list"]["in"])}

    # 3. Output length: 1,000 requests a day for 30 days, 800 vs 300 output tokens each
    out_long, out_short = 30_000 * 800 / 1e6, 30_000 * 300 / 1e6
    output = {"long_m": f"{out_long:g}", "short_m": f"{out_short:g}", "long": money(out_long * L["out"]),
              "short": money(out_short * L["out"]), "ratio": round(L["out"] / L["in"])}

    # 4. Batch: nightly job, 20M input + 5M output a month, 50% batch discount
    bi, bo = 20, 5
    live = bi * L["in"] + bo * L["out"]
    batch = {"live": money(live), "batch": money(live / 2)}

    # 5. Context: 20-turn chat, 500 tokens per turn. Full history vs last 4 turns + 300-token summary
    turn, n = 500, 20
    full = sum(turn * k for k in range(1, n + 1))
    trimmed = sum(turn * min(k, 4) + (300 if k > 4 else 0) for k in range(1, n + 1))
    context = {"full": f"{full:,}", "trimmed": f"{trimmed:,}", "pct": pct(trimmed, full), "last": f"{turn * n:,}"}

    return {"model": s["name"], "haiku": h["name"], "L": s["f"], "H": h["f"], "agent": agent, "route": route,
            "output": output, "batch": batch, "context": context, "save": s["save"]}


POSTS = [
    {"slug": "token-saving-basics", "template": "posts/token-saving-basics.html", "part": 1,
     "date": "2026-11-23",
     "title": "How to cut your LLM API bill: 6 token-saving techniques with examples",
     "short": "6 ways to cut your LLM API bill",
     "seo_title": "How to Cut Your LLM API Bill: 6 Token-Saving Techniques",
     "description": "Prompt caching, model routing, shorter outputs, batch jobs, trimmed context and the right gateway: six ways to cut your LLM API bill, with examples.",
     "og_head": "6 ways to cut your LLM API bill", "og_stat": "Caching, routing, shorter outputs, batching"},
    {"slug": "gpt-researcher-cost-audit", "template": "posts/gpt-researcher-audit.html", "part": 2,
     "date": "2026-11-25",
     "title": "We audited GPT Researcher's LLM calls: a caching miss from two quote marks, and 4 other leaks",
     "short": "Auditing GPT Researcher's token use",
     "seo_title": "GPT Researcher LLM Cost Audit: 5 Token Leaks Found",
     "description": "We audited the open-source GPT Researcher agent's LLM calls: a broken prompt cache, high reasoning effort on small jobs and paid retries, with fixes.",
     "og_head": "We audited GPT Researcher's LLM calls", "og_stat": "5 token leaks, one from two quote marks"},
    {"slug": "browser-use-cost-audit", "template": "posts/browser-use-audit.html", "part": 3,
     "date": "2026-11-26",
     "title": "We audited browser-use: Claude on OpenRouter or Bedrock pays full price for every step",
     "short": "Auditing browser-use's token use",
     "seo_title": "browser-use Cost Audit: No Caching on OpenRouter & Bedrock",
     "description": "browser-use only caches Claude prompts on the direct Anthropic API. On OpenRouter or Bedrock every step pays full price. The fix and what it saves.",
     "og_head": "We audited browser-use's LLM calls", "og_stat": "Claude on OpenRouter or Bedrock: no prompt cache"},
    {"slug": "mem0-cost-audit", "template": "posts/mem0-audit.html", "part": 4,
     "date": "2026-11-28",
     "title": "We audited mem0: Claude users pay full price for an 8,400-token prompt on every save",
     "short": "Auditing mem0's token use",
     "seo_title": "mem0 Cost Audit: Uncached 8,400-Token Prompt on Claude",
     "description": "mem0 sends the same 8,400-token prompt on every memory save. OpenAI and Gemini cache it; Claude never does. The one-line fix, and what it saves.",
     "og_head": "We audited mem0's LLM calls", "og_stat": "8,400 tokens per save, never cached on Claude"},
    {"slug": "nanobot-cost-audit", "template": "posts/nanobot-audit.html", "part": 5,
     "date": "2026-11-30",
     "title": "We audited nanobot: Claude on Bedrock is never cached, and the default is a legacy Opus",
     "short": "Auditing nanobot's token use",
     "seo_title": "nanobot Cost Audit: No Claude Caching on Bedrock",
     "description": "nanobot caches Claude well on Anthropic and OpenRouter, but never on AWS Bedrock, and defaults to legacy Opus 4.5. The fixes, and what they save.",
     "og_head": "We audited nanobot's LLM calls", "og_stat": "Claude on Bedrock: every agent step at full price"},
    {"slug": "atomic-chat-cost-audit", "template": "posts/atomic-chat-audit.html", "part": 6,
     "date": "2026-12-02",
     "title": "We audited Atomic Chat: Claude chats are never cached, and the agent can't be",
     "short": "Auditing Atomic Chat's token use",
     "seo_title": "Atomic Chat Cost Audit: Claude Prompts Never Cached",
     "description": "Atomic Chat never asks Claude to cache, so every message resends the whole chat at full price, and agent mode uses an endpoint that can't cache. The fixes.",
     "og_head": "We audited Atomic Chat's LLM calls", "og_stat": "Claude chats: every message at full price"},
    {"slug": "firecrawl-cost-audit", "template": "posts/firecrawl-audit.html", "part": 8,
     "date": "2026-12-06",
     "title": "We audited Firecrawl: a security UUID quietly defeats prompt caching",
     "short": "Auditing Firecrawl's token use",
     "seo_title": "Firecrawl Cost Audit: A UUID That Breaks Prompt Caching",
     "description": "Firecrawl puts a fresh UUID in every chunk's system prompt, so OpenAI's automatic caching never hits. Plus uncapped outputs and a stale price table.",
     "og_head": "We audited Firecrawl's LLM calls", "og_stat": "A UUID per call: the prompt cache never hits"},
    {"slug": "open-source-llm-cost-audits", "template": "posts/roundup-audits.html", "part": 7,
     "date": "2026-12-02",
     "title": "We audited 5 open-source AI apps for wasted tokens: all 5 had a caching leak",
     "short": "5 open-source AI apps, 5 caching leaks",
     "seo_title": "We Audited 5 Open-Source AI Apps for Wasted LLM Tokens",
     "description": "GPT Researcher, browser-use, mem0, nanobot and Atomic Chat: every one had a prompt-caching leak, usually on Claude. What we found and what got fixed.",
     "og_head": "We audited 5 open-source AI apps", "og_stat": "All 5 had a prompt-caching leak"},
    {"slug": "why-saygm-is-cheaper-bittensor", "template": "posts/bittensor-cheaper.html", "part": 9,
     "date": "2026-12-08",
     "title": "Why SayGM can sell Claude, GPT and Gemini at half price: Bittensor, explained",
     "short": "Why SayGM is cheaper: Bittensor",
     "seo_title": "Why SayGM Is Cheaper: How Bittensor Cuts LLM API Prices",
     "description": "SayGM sells Claude, GPT and Gemini about half below list. How Bittensor miners bid for requests, what network emissions subsidise, and what to check.",
     "og_head": "Why SayGM is half price", "og_stat": "Miners bid for your request on Bittensor"},
    {"slug": "gemini-neon-vs-argon", "template": "posts/gemini-neon-vs-argon.html", "part": 10,
     "date": "2026-12-21",
     "title": "Argon doubled, then retired. Gemini 4 Neon vs Carbon: which to pick",
     "short": "Neon vs Carbon after Argon retired",
     "seo_title": "Gemini 4 Neon vs Carbon: Which to Pick After Argon Retired",
     "description": "Argon doubled to $4/$20 on 30 November and retired on 15 December, rerouting to Carbon. Neon at $3/$15 is 25% cheaper on every mix. The math, the routes, and when Carbon is worth it.",
     "og_head": "Neon vs Carbon after Argon retired", "og_stat": "Carbon costs 25% more than Neon on every route"},
    {"slug": "gemini-helium-prices", "template": "posts/gemini-helium-prices.html", "part": 11,
     "date": "2026-12-21",
     "title": "Gemini Helium API prices: same $1.50/$7.50 as Hydrogen, but caching changed",
     "short": "Helium prices on every route",
     "seo_title": "Gemini Helium API Pricing: Every Route, Checked Daily",
     "description": "Gemini Helium launched 18 December at the Hydrogen rate card, $1.50/$7.50. Explicit caching is gone and implicit caching is 95% off. The routes, the math and the migration catches.",
     "og_head": "Gemini Helium, priced", "og_stat": "Same list as Hydrogen; explicit caching is gone"},
    {"slug": "claude-sonnet-5-6-prices", "template": "posts/claude-sonnet-5-6-prices.html", "part": 12,
     "date": "2026-12-24",
     "title": "Claude Sonnet 5.6 API prices: $2/$10 again, and the caching requirements to check before migrating",
     "short": "Sonnet 5.6 prices on every route",
     "seo_title": "Claude Sonnet 5.6 API Pricing: Routes, Cache Costs, Daily Checks",
     "description": "Claude Sonnet 5.6 launched 21 December at the Sonnet 5.5 rate card, $2/$10 with cached input at $0.10. The routes, the caching requirements and the migration catches.",
     "og_head": "Claude Sonnet 5.6, priced", "og_stat": "Same list as Sonnet 5.5; SayGM already 48.5% off"},
    {"slug": "langchain-embedding-cache-audit", "template": "posts/langchain-embedding-cache-audit.html", "part": 13,
     "date": "2026-12-30",
     "title": "We audited LangChain’s embedding cache: why the same text gets embedded twice",
     "short": "LangChain’s embedding cache",
     "seo_title": "LangChain Embedding Cache: Duplicate Inputs and a Python Fix",
     "description": "We tested LangChain Classic on 1,321 Python files. Removing duplicates saved 14.9% of embedding tokens with one split and 1.31% with another. Run the test yourself.",
     "og_head": "Why LangChain embeds duplicates", "og_stat": "One cold cache, 4,309 repeated chunks"},
]


# Interactive pages and news guides that also belong in the blog list and its RSS feed.
BLOG_EXTRAS = [
    {"path": "/ai-prompt-cost-in-history/", "date": "2026-12-14", "label": "Interactive",
     "title": "What would an AI prompt cost in ancient Rome?",
     "description": "Price any prompt as a Roman scribe's fee under Diocletian's price edict, days of a medieval copyist's work or an 1866 telegram, next to today's AI price."},
    {"path": "/guides/gpt-6-3-astra-cost-caching/", "date": "2026-12-14", "label": "Guide",
     "title": "GPT-6.3 Astra API cost and prompt caching: what changed from GPT-6.2",
     "description": "Same price per token as GPT-6.2 Astra and the same caching, but up to three times the output in one test. What that does to your bill, and how to keep it down."},
]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "dist"))
    args = ap.parse_args()
    out = pathlib.Path(args.out)

    data = json.loads((ROOT / "data/models.json").read_text())
    site = json.loads((ROOT / "data/site.json").read_text())
    bench_path = ROOT / "data/bench.json"
    bench_raw = json.loads(bench_path.read_text()) if bench_path.exists() else None
    alt_path = ROOT / "data/alternatives.json"
    alt_raw = json.loads(alt_path.read_text()) if alt_path.exists() else None
    if bench_raw and not site.get("test_location"):
        site["test_location"] = bench_raw.get("location", "")

    fee = data["openrouter_card_fee"]
    models = [enrich(m, fee) for m in data["models"]]
    stale_notes(models, data["checked"])
    by_slug = {m["slug"]: m for m in models}
    for m in models:
        m["work"] = model_work(m, fee)
    groups = [{"name": g, "models": [m for m in models if m["maker"] == g]} for g in GROUP_ORDER]
    groups = [g for g in groups if g["models"]]
    max_save = max(m["save"] for m in models)
    domain = site["domain"].rstrip("/")
    for p in POSTS:  # the homepage lists posts too
        p["url"] = f"{domain}/blog/{p['slug']}/"
        p["date_human"] = human_date(p["date"])
    SITE_NODES[:] = [
        {"@type": "Organization", "@id": domain + "/#org", "name": site["brand"], "url": domain + "/",
         "logo": {"@type": "ImageObject", "url": domain + "/logo-512.png", "width": 512, "height": 512},
         "description": "Daily-checked price comparison of LLM API gateways.",
         "sameAs": site.get("same_as", [])},
        {"@type": "WebSite", "@id": domain + "/#website", "name": site["brand"], "url": domain + "/",
         "publisher": {"@id": domain + "/#org"}, "inLanguage": "en"}]
    base = ""
    checked_human = human_date(data["checked"])
    cdates = [m["clouds_checked"] for m in data["models"] if m.get("clouds_checked")]
    clouds_checked_human = human_date(min(cdates)) if cdates else None
    bench, brows = bench_rows(bench_raw, models)
    alt = alternatives(alt_raw, by_slug, fee, models)

    fav = (ROOT / "static/favicon.svg").read_text().strip()
    common = dict(
        site=site, data=data, base=base, checked_human=checked_human, checked_at=data.get("checked_at", ""), clouds_checked_human=clouds_checked_human, year=data["checked"][:4],
        favicon_data="data:image/svg+xml;base64," + base64.b64encode(fav.encode()).decode(),
        mark_svg=fav.replace("<svg ", '<svg class="mark" aria-hidden="true" ', 1),
        models=models, bench=bench, calc=True,
    )
    refs = site.get("referral_urls", {})
    go_ref = {"home": "site", "model": "site", "about": "site", "audit": "site", "cheapest": "site", "llm": "site", "pricing": "site", "alt": "site", "guide": "blog", "blog": "blog", "skill": "skill", "gpt": "site", "gemini": "site", "deepseek": "site", "glm": "site", "qwen": "site", "kimi": "site"}
    tagged = lambda gop: dict(site, gop=gop, referral_url=refs.get(go_ref[gop], site["referral_url"]))
    common["site"] = tagged("home")

    def js_data(start):
        return json.dumps({"fee": fee, "base": base, "start": start, "models": [
            {"slug": m["slug"], "n": m["name"], "c": bool(m.get("featured")),
             "mk": m["maker"], "bt": m["maker"] in ("Anthropic", "OpenAI", "Google"),
             "cl": m.get("cloud_best_raw"),
             "tag": m.get("tag", ""), "nt": bool(m.get("note")),
             "br": m["best_route"], "bvl": m["best_vs_list"], "bb": m["best_blend"], "f": m["f"],
             "li": m["list"]["in"], "lo": m["list"]["out"], "lc": m["list"].get("cache"),
             "si": m["saygm"]["in"], "so": m["saygm"]["out"], "sc": m["saygm"].get("cache"),
             "oi": m["openrouter"]["in"], "oo": m["openrouter"]["out"], "oc": m["openrouter"].get("cache"),
             "ei": (m.get("engy") or {}).get("in"), "eo": (m.get("engy") or {}).get("out"), "ec": (m.get("engy") or {}).get("cache")}
            for m in models]}).replace("</", "<\\/")

    env = Environment(loader=FileSystemLoader(str(ROOT / "templates")), autoescape=select_autoescape(["html"]))
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)

    # ---- main comparison page ----
    son = by_slug.get("claude-sonnet-5-5")
    en_wins = [{"name": m["name"], "slug": m["slug"], "pct": m["en_vs_sg"], "best": m["en_best"]}
               for m in models if m.get("en_beats_sg")]
    pick_or_wins = [{"name": m["name"], "slug": m["slug"]} for m in models if m["or_blend"] < m["pick_blend"]]
    or_wins = [{"name": m["name"], "slug": m["slug"], "pct": save_pct(m["or_blend"], m["sg_blend"])}
               for m in models if not m["cheaper"] and m["sg_blend"]]
    sg_best_n = sum(1 for m in models if m["best_route"] == "SayGM")
    or_best_n = sum(1 for m in models if m["best_route"] == "OpenRouter")
    en_best_n = sum(1 for m in models if m["best_route"] == "Engy")
    gw_compare = (
        f"Direct APIs (Anthropic, OpenAI, Google) and major clouds (AWS Bedrock, Google Vertex AI, Azure) generally bill standard list prices, "
        f"with direct Batch APIs offering 50% off asynchronous jobs. OpenRouter adds a 5.5% credit fee for unified access to 600+ models. "
        f"Among the {len(models)} models we track today, SayGM is lowest on {sg_best_n}, OpenRouter's cheapest provider is lowest on {or_best_n}, "
        f"and Engy is lowest on {en_best_n}."
    )
    faq = [
        faq_item("How do LLM API gateways compare to buying direct?", gw_compare),
        faq_item("What's the cheapest way to use the Claude API?",
                 f"Turn on prompt caching first, since Claude only caches when asked, and use Anthropic's Batch API (50% off) for jobs that can wait. For live requests, Anthropic, AWS Bedrock, Google Vertex AI and Azure charge list price, OpenRouter adds a 5.5% credit fee, and discount gateways like SayGM currently list Claude below list price ({son['best_vs_list'] if son else 50}% below list on {son['name'] if son else 'Claude Sonnet'}). Compare every route daily on our cheapest Claude API page.",
                 f"Turn on prompt caching first, since Claude only caches when asked (<a href=\"{base}/guides/claude-prompt-caching-not-working/\">how to fix it</a>), and use Anthropic's Batch API (50% off) for jobs that can wait. For live requests, Anthropic, AWS Bedrock, Google Vertex AI and Azure charge list price, OpenRouter adds a 5.5% credit fee, and discount gateways like SayGM currently list Claude below list price. <a href=\"{base}/cheapest-claude-api/\">Every Claude route, compared daily</a>."),
        faq_item("Where should I buy open models like DeepSeek, Qwen and Kimi?",
                 "It depends on the model and whether you want quantized or full-precision weights. Specialized hosts like DeepInfra, Together AI, Fireworks, Groq and Cerebras serve open models directly; OpenRouter routes to the cheapest active provider (often fp4 or fp8 quantized); and gateways such as Engy and SayGM publish flat per-token rates. Check each model's page before choosing, since open-model prices move frequently."),
        faq_item("Which LLM route is the most private?",
                 "For closed models (Claude, GPT, Gemini), the model maker or cloud host processes your prompt regardless of gateway. For formal DPAs and guaranteed EU/US data residency, use direct APIs or cloud regions (AWS Bedrock, Google Vertex AI, Azure, OpenAI EU projects). For gateways, OpenRouter offers zero-data-retention provider filters, Requesty offers EU routing, Venice offers anonymized and encrypted open-model routes, and SayGM seals traffic in an Intel TDX enclave with optional -tee open-model routes.",
                 "For closed models (Claude, GPT, Gemini), the model maker or cloud host processes your prompt regardless of gateway. For formal DPAs and guaranteed EU/US data residency, use direct APIs or cloud regions (AWS Bedrock, Google Vertex AI, Azure, OpenAI EU projects). For gateways, OpenRouter offers zero-data-retention provider filters, Requesty offers EU routing, Venice offers anonymized and encrypted open-model routes, and SayGM seals traffic in an Intel TDX enclave with optional <code>-tee</code> open-model routes."),
        faq_item("What are the best OpenRouter alternatives?",
                 "It depends on your priority: LiteLLM, Cloudflare AI Gateway or Vercel AI Gateway to use your own keys with zero token markup; AWS Bedrock, Vertex AI or Azure for cloud billing and regional residency; Requesty for EU routing; DeepInfra, Together AI, Fireworks or Groq for open models; and SayGM or Engy when lowest per-token live pricing matters most.",
                 f"It depends on your priority: LiteLLM, Cloudflare AI Gateway or Vercel AI Gateway to use your own keys with zero token markup; AWS Bedrock, Vertex AI or Azure for cloud billing and regional residency; Requesty for EU routing; DeepInfra, Together AI, Fireworks or Groq for open models; and SayGM or Engy when lowest per-token live pricing matters most. <a href=\"{base}/alternatives/openrouter/\">Full 18-gateway comparison</a>."),
        faq_item("Can I keep multiple routes configured as fallbacks?", "Yes. Most gateways and open-model hosts speak the OpenAI or Anthropic API format with pay-as-you-go billing, so keeping a direct provider or secondary gateway configured as a fallback costs nothing while idle."),
        faq_item("Do you earn money from this site?", "Yes. Some gateway links (currently SayGM and Engy) are affiliate links and earn us a commission at no extra cost to you. Rankings and highlighted lowest prices always follow the raw daily numbers."),
    ]
    url = domain + "/"
    claude_save = min(m["save"] for m in models if m["maker"] == "Anthropic")
    title_h = "LLM API pricing compared across direct, cloud and gateways"
    page = {
        "title": "LLM API Pricing Compared (2026): Direct, Cloud & Gateways",
        "description": "Daily-checked LLM API prices for Claude, GPT, Gemini and open models across direct APIs, Bedrock, Vertex AI, Azure, OpenRouter, SayGM and Engy.",
        "og_title": title_h, "og_type": "website", "url": url,
        "jsonld": jsonld([
            {"@type": "Article", "headline": title_h, "dateModified": data["checked"], "datePublished": "2026-11-22",
             "author": author_ld(site), "publisher": {"@type": "Organization", "name": site["brand"]},
             "image": domain + "/og.png", "mainEntityOfPage": url},
            {"@type": "ItemList", "name": "LLM API prices per million tokens", "numberOfItems": len(models),
             "itemListElement": [{"@type": "ListItem", "position": i + 1,
                                  "item": price_ld(m, f"{domain}/models/{m['slug']}/", fee)} for i, m in enumerate(models)]},
            faq_ld(faq)]),
    }
    noted = [m for m in models if m.get("note")]
    (out / "index.html").write_text(env.get_template("compare.html").render(
        **common, page=page, groups=groups, max_save=max_save, claude_save=claude_save, faq=faq, noted=noted, or_wins=or_wins, en_wins=en_wins, pick_or_wins=pick_or_wins,
        bench_rows=brows, alt=alt, js_data=js_data("claude-sonnet-5-5"), families=FAMILY_PAGES, posts=sorted(POSTS, key=lambda p: p["date"], reverse=True)))

    # ---- one page per model ----
    for m in models:
        lb, bb = m["list_blend"], m["best_blend"]
        privacy_txt = (
            f"Direct APIs and major clouds offer formal DPAs and regional endpoints for {m['name']}. "
            f"Through a gateway, your prompt passes through the gateway before reaching the serving host; "
            f"OpenRouter supports zero-data-retention provider filters, while enclave gateways such as SayGM seal traffic in transit"
            + (" and offer a confidential -tee variant sealed through inference at a higher rate." if m.get("tee") else " with optional PII guardrails.")
        )
        if m["best_vs_list"] > 0:
            q1 = (f"Among the routes we track daily, {m['best_route']} is currently the lowest at {m['best_in']} input and {m['best_out']} output per million tokens—"
                  f"{m['best_vs_list']}% below {m['maker']}'s list price ({m['f']['list_in']} / {m['f']['list_out']}) on a 5:1 input-to-output mix.")
            q2 = (f"What does {m['name']} cost at 10M input and 2M output tokens a month?",
                  f"About {money(lb)} at list price, {money(m['or_blend'])} on OpenRouter (incl. 5.5% fee), and {money(bb)} on {m['best_route']} (the lowest tracked route today), before prompt caching or batch discounts.")
        else:
            q1 = (f"Among the routes we track daily, {m['best_route']} is currently the lowest at {m['best_in']} input and {m['best_out']} output per million tokens. "
                  f"Prices change daily, so check the table above before committing a workload.")
            q2 = (f"What does {m['name']} cost at 10M input and 2M output tokens a month?",
                  f"About {money(bb)} on {m['best_route']} (lowest tracked today) and {money(m['or_blend'])} on OpenRouter (incl. 5.5% fee), before prompt caching or batch discounts.")
        mfaq = [
            faq_item(f"What is the lowest tracked API price for {m['name']}?", q1),
            faq_item(*q2),
            faq_item(f"How do different routes handle data privacy for {m['name']}?", privacy_txt),
            *[faq_item(q, a) for q, a in MODEL_FAQ.get(m["slug"], [])],
            faq_item("Do you earn money from this page?", "Some gateway links (currently SayGM and Engy) are affiliate links and earn us a commission at no extra cost to you. Rankings always follow the live daily prices."),
        ]
        murl = f"{domain}/models/{m['slug']}/"
        mtitle = f"{m['name']} API pricing: direct, cloud and gateways"
        default_mdesc = (f"{m['name']} costs {m['f']['list_in']} / {m['f']['list_out']} per 1M at list; lowest tracked route is {m['best_route']} at {m['best_in']} / {m['best_out']}.")
        if len(default_mdesc) < 120:
            default_mdesc += " Cached rates and cost calculator inside."
        if len(default_mdesc) > 160:
            default_mdesc = (f"{m['name']} API pricing across direct, clouds and gateways. Lowest tracked today: {m['best_route']} at {m['best_in']} / {m['best_out']} per 1M tokens.")
        mpage = {
            "title": model_seo_title(m),
            "description": SEO_DESC[m["slug"]](m) if m["slug"] in SEO_DESC else default_mdesc,
            "og_title": mtitle, "url": murl,
            "jsonld": jsonld([
                {"@type": "Article", "headline": mtitle, "datePublished": m.get("published", MODEL_PAGES_LAUNCHED),
                 "dateModified": data["checked"], "author": author_ld(site),
                 "publisher": {"@type": "Organization", "name": site["brand"]}, "image": domain + "/og.png", "mainEntityOfPage": murl},
                {"@type": "BreadcrumbList", "itemListElement": [
                    {"@type": "ListItem", "position": 1, "name": site["brand"], "item": domain + "/"},
                    {"@type": "ListItem", "position": 2, "name": m["name"]}]},
                price_ld(m, murl, fee),
                faq_ld(mfaq)]),
        }
        brow = next((r for r in brows if r["slug"] == m["slug"]), None)
        d = out / "models" / m["slug"]
        d.mkdir(parents=True)
        (d / "index.html").write_text(env.get_template("model.html").render(
            **{**common, "site": tagged("model")}, page=mpage, m=m, faq=mfaq, bench_row=brow, js_data=js_data(m["slug"]), bs=by_slug,
            family=next((f for f in FAMILY_PAGES if f[2].lower() in m["name"].lower()), None)))

    # ---- blog ----
    ex = token_examples(by_slug, fee)
    sol = by_slug.get("gpt-6-2-sol")
    sol_below = save_pct(MIX_IN * sol["saygm"]["in"] + MIX_OUT * sol["saygm"]["out"], MIX_IN * sol["list"]["in"] + MIX_OUT * sol["list"]["out"]) if sol else None
    blog_common = {k: v for k, v in common.items() if k != "calc"}
    blog_common["site"] = tagged("blog")
    for p in POSTS:
        p["url"] = f"{domain}/blog/{p['slug']}/"
        p["date_human"] = human_date(p["date"])
    for p in POSTS:
        post_image = f"{domain}/og-{p['slug']}.png" if (ROOT / "static" / f"og-{p['slug']}.png").exists() else None
        ppage = {
            "title": p.get("seo_title", p["title"]), "description": p["description"], "og_title": p["title"], "url": p["url"],
            "image": post_image,
            "jsonld": jsonld([
                {"@type": "BlogPosting", "headline": p["title"], "datePublished": p["date"], "dateModified": data["checked"],
                 "author": author_ld(site), "publisher": {"@type": "Organization", "name": site["brand"]},
                 "image": post_image or domain + "/og.png", "mainEntityOfPage": p["url"]},
                {"@type": "BreadcrumbList", "itemListElement": [
                    {"@type": "ListItem", "position": 1, "name": site["brand"], "item": domain + "/"},
                    {"@type": "ListItem", "position": 2, "name": "Blog", "item": domain + "/blog/"},
                    {"@type": "ListItem", "position": 3, "name": p["short"]}]}]),
        }
        d = out / "blog" / p["slug"]
        d.mkdir(parents=True)
        (d / "index.html").write_text(env.get_template(p["template"]).render(
            **blog_common, calc=False, page=ppage, post=p, posts=POSTS, ex=ex, sol=sol, sol_below=sol_below, bs=by_slug))
    bpage = {"title": f"Token-saving blog | {site['brand']}",
             "description": "Practical ways to cut LLM API costs: prompt caching, model routing, batching, real open-source cost audits and gateway pricing, with worked examples.",
             "og_title": f"{site['brand']} blog: spend less per token", "url": domain + "/blog/",
             "jsonld": jsonld([{"@type": "Blog", "name": f"{site['brand']} blog", "url": domain + "/blog/"}])}
    # Newest first; posts that share a date keep their series order (higher part first).
    entries = [{"url": p["url"], "date": p["date"], "label": "Post", "title": p["title"], "description": p["description"], "order": p["part"]}
               for p in POSTS]
    entries += [{"url": domain + e["path"], "date": e["date"], "label": e["label"], "title": e["title"],
                 "description": e["description"], "order": 100} for e in BLOG_EXTRAS]
    entries.sort(key=lambda e: (e["date"], e["order"]), reverse=True)
    for e in entries:
        e["date_human"] = human_date(e["date"])
        e["href"] = base + e["url"][len(domain):]
    (out / "blog" / "index.html").write_text(env.get_template("blog.html").render(
        **blog_common, calc=False, page=bpage, entries=entries))
    # RSS 2.0 feed of the same list, for feed readers and aggregators.
    def rfc822(iso):
        return dt.datetime.strptime(iso, "%Y-%m-%d").strftime("%a, %d %b %Y 12:00:00 +0000")
    items = "".join(
        f"<item><title>{html.escape(e['title'])}</title><link>{e['url']}</link><guid isPermaLink=\"true\">{e['url']}</guid>"
        f"<pubDate>{rfc822(e['date'])}</pubDate><description>{html.escape(e['description'])}</description></item>\n"
        for e in entries)
    (out / "blog" / "feed.xml").write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n<rss version="2.0" xmlns:atom="http://www.w3.org/2005/Atom"><channel>\n'
        f"<title>{html.escape(site['brand'])} blog</title><link>{domain}/blog/</link>"
        f'<atom:link href="{domain}/blog/feed.xml" rel="self" type="application/rss+xml"/>'
        "<description>Practical ways to cut LLM API costs: audits of open-source AI apps, caching guides and real prices.</description>"
        f"<language>en</language><lastBuildDate>{rfc822(entries[0]['date'])}</lastBuildDate>\n{items}</channel></rss>\n")

    # ---- free skill page ----
    # Everything the page says about the skill's prices comes from the .skill file it offers for download:
    # the snapshot date from references/prices.json and the example from the skill's own estimator.
    skill_zip = ROOT / "static" / "llm-cost-audit.skill"
    with tempfile.TemporaryDirectory() as td:
        zipfile.ZipFile(skill_zip).extractall(td)
        sk = pathlib.Path(td) / "llm-cost-audit"
        skill_checked = json.loads((sk / "references" / "prices.json").read_text())["checked"]
        def est(*args):
            r = subprocess.run([sys.executable, "-I", str(sk / "scripts" / "estimate.py"), "--model", "claude-sonnet-5-5",
                                "--input", "50", "--output", "2", "--json", *args], capture_output=True, text=True, check=True)
            return json.loads(r.stdout)
        e_cache = est("--to", "list", "--cache", "0.85")
        e_short = est("--to", "list", "--cache", "0.85", "--shorter", "0.3")
        e_gw = est("--to", "saygm", "--cache", "0.85", "--shorter", "0.3")
    assert e_cache["prices_checked"] == skill_checked
    skill_ex = {"now": e_cache["monthly_now"], "cache": e_cache["monthly_new"], "cache_pct": e_cache["saving_pct"],
                "short": e_short["monthly_new"], "short_pct": e_short["saving_pct"], "short_save": round(e_short["monthly_new"] - e_cache["monthly_new"], 2),
                "gw": e_gw["monthly_new"], "gw_pct": e_gw["saving_pct"], "cache_save": e_cache["monthly_saving"],
                "total_save": e_short["monthly_saving"], "total_year": round(e_short["monthly_saving"] * 12, 2)}
    surl = domain + "/skill/"
    stitle = "LLM cost audit: free AI skill that finds wasted tokens"
    spage = {"title": f"Free LLM Cost Audit Skill for Claude | {site['brand']}",
             "description": "Free Agent Skill that scans your code's LLM API calls for wasted tokens (caching, routing, batching) and estimates each fix's monthly saving.",
             "og_title": stitle, "url": surl,
             "jsonld": jsonld([{"@type": "SoftwareApplication", "name": "llm-cost-audit", "applicationCategory": "DeveloperApplication",
                                "operatingSystem": "Any", "softwareVersion": SKILL_VERSION, "downloadUrl": domain + "/llm-cost-audit.skill",
                                "codeRepository": SKILL_REPO, "dateModified": skill_checked, "license": "https://opensource.org/licenses/MIT",
                                "offers": {"@type": "Offer", "price": "0", "priceCurrency": "USD"},
                                "author": {"@type": "Organization", "name": site["brand"]}, "url": surl}])}
    (out / "skill").mkdir()
    (out / "skill" / "index.html").write_text(env.get_template("skill.html").render(
        **{**blog_common, "site": tagged("skill")}, calc=False, page=spage, skill_prices_human=human_date(skill_checked), skill_version=SKILL_VERSION, skill_repo=SKILL_REPO, ex=skill_ex))

    # ---- about page ----
    aurl = domain + "/about/"
    apage = {"title": f"About {site['brand']}: how we check prices and earn money",
             "description": "Who runs LessPerToken, how the daily price checks work, how the site earns money, and how to reach us or report a wrong price.",
             "og_title": f"About {site['brand']}", "url": aurl,
             "jsonld": jsonld([{"@type": "AboutPage", "name": f"About {site['brand']}", "url": aurl,
                                "about": {"@id": domain + "/#org"}, "dateModified": data["checked"]}])}
    # ---- price change log, from the daily price-index snapshots ----
    hist = json.loads((ROOT / "data" / "price-history.json").read_text())
    names = {m["slug"]: m["name"] for m in models}
    route_names = {"list": "list price", "or": "OpenRouter (incl. fee)", "sg": "SayGM"}
    days_sorted = sorted(hist)
    change_days = []
    for prev, day in zip(days_sorted, days_sorted[1:]):
        rows = []
        for slug, now in hist[day].items():
            was = hist[prev].get(slug)
            if not was or slug not in names:
                continue
            for k, label in route_names.items():
                a0, a1 = was.get(k), now.get(k)
                if a0 and a1 and abs(a1 / a0 - 1) >= 0.01:
                    rows.append({"model": names[slug], "slug": slug, "route": label, "was": money(a0), "now": money(a1),
                                 "pct": round((a1 / a0 - 1) * 100, 1)})
        rows.sort(key=lambda r: r["pct"])
        change_days.append({"day": human_date(day), "since": human_date(prev), "rows": rows})
    change_days.reverse()
    pchurl = domain + "/price-changes/"
    pchpage = {"title": "LLM API Price Changes: Daily Log of Every Change We Track",
               "description": "Every price change we've recorded for Claude, GPT, Gemini and open models on SayGM, OpenRouter and list price, day by day, with the old and new cost.",
               "og_title": "LLM API price change log", "url": pchurl,
               "jsonld": jsonld([{"@type": "WebPage", "name": "LLM API price change log", "url": pchurl, "dateModified": data["checked"]}])}
    (out / "price-changes").mkdir()
    (out / "price-changes" / "index.html").write_text(env.get_template("price-changes.html").render(
        **{**common, "site": tagged("about"), "calc": False}, page=pchpage, change_days=change_days, first_day=human_date(days_sorted[0]),
        n_changes=sum(len(d["rows"]) for d in change_days)))
    curl_ = domain + "/corrections/"
    cpage = {"title": "Corrections and How to Report a Wrong Price | LessPerToken",
             "description": "How LessPerToken checks prices, how to report a mistake, and every correction we've made to prices, comparisons and the cost check.",
             "og_title": "Corrections", "url": curl_,
             "jsonld": jsonld([{"@type": "WebPage", "name": "Corrections", "url": curl_, "dateModified": "2026-12-15"}])}
    (out / "corrections").mkdir()
    (out / "corrections" / "index.html").write_text(env.get_template("corrections.html").render(
        **{**common, "site": tagged("about"), "calc": False}, page=cpage))
    (out / "about").mkdir()
    (out / "about" / "index.html").write_text(env.get_template("about.html").render(
        **{**common, "site": tagged("about"), "calc": False}, page=apage, posts=POSTS, n_models=len(models)))

    # ---- public price data (/prices.json) and the MCP server page (/mcp/) ----
    # worker.js answers MCP requests at /mcp from prices.json, so the server always matches the site.
    host_names = {"deepinfra": "DeepInfra", "together": "Together AI", "fireworks": "Fireworks AI", "groq": "Groq"}
    cloud_names = {"aws": "AWS Bedrock", "google": "Google Vertex AI", "azure": "Azure"}
    def api_routes(m):
        r, o = [], m["openrouter"]
        r.append({"route": "SayGM", "in": m["saygm"]["in"], "out": m["saygm"]["out"], "cache": m["saygm"].get("cache"),
                  "note": "SayGM gateway, one API key for every model"})
        if (en := m.get("engy")) and en.get("in") is not None:
            r.append({"route": "Engy", "in": en["in"], "out": en["out"], "cache": en.get("cache"),
                      "note": "Engy gateway, prices from engy.ai/pricing"})
        eff = lambda v: None if v is None else round(v * (1 + fee), 6)
        r.append({"route": "OpenRouter", "in": eff(o["in"]), "out": eff(o["out"]), "cache": eff(o.get("cache")),
                  "note": (f"cheapest provider {o['provider']}, " if o.get("provider") else "") + f"including OpenRouter's {fee * 100:g}% card fee"})
        l = m["list"]
        if l.get("in") is not None:
            r.append({"route": "List price", "in": l["in"], "out": l["out"], "cache": l.get("cache"),
                      "note": f"{m.get('brand') or m['maker']} list price"})
        for k, c in (m.get("clouds") or {}).items():
            if c.get("in") is not None:
                r.append({"route": cloud_names.get(k, k), "in": c["in"], "out": c["out"], "cache": c.get("cache"),
                          "note": f"standard tier, region {c.get('region', 'n/a')}"})
        for k, h in (m.get("hosts") or {}).items():
            if h.get("in") is not None:
                r.append({"route": host_names.get(k, k.title()), "in": h["in"], "out": h["out"], "cache": h.get("cache"), "note": "direct host"})
        return r
    api = {"checked": data["checked"], "units": "USD per 1M tokens", "source": domain + "/",
           "mix": {"input": MIX_IN, "output": MIX_OUT, "note": "blend = cost of 10M input + 2M output tokens"},
           "disclosure": "LessPerToken earns an affiliate commission on SayGM and Engy links; rankings follow daily published prices.",
            "changes": change_days[:14],
           "models": [{"slug": m["slug"], "name": m["name"], "maker": m.get("brand") or m["maker"], "tier": m.get("tier"),
                       "page": f"{domain}/models/{m['slug']}/",
                       "lowest_route": {"route": m["best_route"], "blend": m["best_blend"], "vs_list_pct": m["best_vs_list"]},
                       "featured": {"gateway": "Engy" if m["feature_engy"] else "SayGM",
                                    "link": domain + ("/go/engy-mcp-tool/" if m["feature_engy"] else "/go/mcp-tool/"),
                                    "blend": m["pick_blend"], "save_vs_openrouter_pct": m["pick_save"]},
                       "openrouter_blend": m["or_blend"], "routes": api_routes(m)} for m in models]}
    (out / "prices.json").write_text(json.dumps(api, indent=1))

    mcp_url = domain + "/mcp/"
    mcp_title = "LLM Price MCP Server: Live API Prices in Claude & Cursor"
    mcp_page = {"title": mcp_title,
             "description": "Free remote MCP server: ask Claude, Cursor or any MCP client for live LLM API prices, the cheapest route for a model and the monthly cost of a workload.",
             "og_title": mcp_title, "url": mcp_url,
             "jsonld": jsonld([{"@type": "SoftwareApplication", "name": "LessPerToken MCP server", "applicationCategory": "DeveloperApplication",
                                "operatingSystem": "Any", "url": mcp_url, "offers": {"@type": "Offer", "price": "0", "priceCurrency": "USD"},
                                "author": {"@type": "Organization", "name": site["brand"]}}])}
    (out / "mcp").mkdir()
    (out / "mcp" / "index.html").write_text(env.get_template("mcp.html").render(
        **{**common, "site": tagged("about"), "calc": False}, page=mcp_page, n_models=len(models), fee=fee,
        ex=next(m for m in models if m["slug"] == "kimi-k3-1-pro")))

    # ---- quick LLM cost check (/check/): scans a public repo in the visitor's browser (static/llm-check.js) ----
    check_url = domain + "/check/"
    check_title = "LLM Cost Check: Scan a GitHub Repo for Wasted Tokens"
    check_page = {"title": check_title,
                  "description": "Free instant scan of any public GitHub repo's Claude, OpenAI and Gemini calls: missing prompt caching, broken caches, uncapped outputs and exact fixes.",
                  "og_title": check_title, "url": check_url,
                  "jsonld": jsonld([{"@type": "WebApplication", "name": "LLM cost check", "applicationCategory": "DeveloperApplication",
                                     "operatingSystem": "Any", "browserRequirements": "Requires JavaScript", "url": check_url,
                                     "offers": {"@type": "Offer", "price": "0", "priceCurrency": "USD"},
                                     "author": {"@type": "Organization", "name": site["brand"]}}])}
    (out / "check").mkdir()
    (out / "check" / "index.html").write_text(env.get_template("check.html").render(
        **{**common, "site": tagged("audit"), "calc": False}, page=check_page, max_files=400))

    # ---- history page: a prompt priced in ancient Rome, a monastery and the 1866 telegraph (link-bait) ----
    hist_url = domain + "/ai-prompt-cost-in-history/"
    hist_title = "What Would an AI Prompt Cost in Ancient Rome? (Calculator)"
    hist_page = {"title": hist_title,
                 "description": "Price any prompt through history: a Roman scribe under Diocletian's edict, a medieval copyist, the 1866 transatlantic telegraph, and today's AI models.",
                 "og_title": "What would an AI prompt cost in ancient Rome?", "url": hist_url,
                 "image": domain + "/price-of-a-prompt-og.jpg",
                 "jsonld": jsonld([{"@type": "Article", "headline": "What would an AI prompt cost in ancient Rome?",
                                    "datePublished": "2026-12-14", "dateModified": "2026-12-14", "author": author_ld(site),
                                    "mainEntityOfPage": hist_url, "image": domain + "/price-of-a-prompt-og.jpg"}])}
    (out / "ai-prompt-cost-in-history").mkdir()
    (out / "ai-prompt-cost-in-history" / "index.html").write_text(env.get_template("history.html").render(
        **{**common, "site": tagged("guide"), "calc": False}, page=hist_page))

    # ---- trust pages: contact, privacy, terms (linked from every footer) ----
    legal_urls = []
    for slug, tpl, title, desc in [
        ("contact", "contact.html", f"Contact {site['brand']} — Report a Price or Ask Questions", "How to reach LessPerToken about a wrong price, an unfair comparison, the cost-audit skill or a privacy request."),
        ("privacy", "privacy.html", f"Privacy Policy | {site['brand']}", "What LessPerToken collects (page and click counts without IP addresses or cookies), why, and your rights under the GDPR."),
        ("terms", "terms.html", f"Terms of Use | {site['brand']}", "Terms for using LessPerToken: information, not advice; referral links; third-party sites; our content; liability."),
    ]:
        u = domain + f"/{slug}/"
        legal_urls.append(u)
        lp = {"title": title, "description": desc, "og_title": title, "url": u,
              "jsonld": jsonld([{"@type": "ContactPage" if slug == "contact" else "WebPage", "name": title, "url": u}])}
        (out / slug).mkdir()
        (out / slug / "index.html").write_text(env.get_template(tpl).render(
            **{**common, "site": tagged("about"), "calc": False}, page=lp))

    # ---- cheapest Claude API: every route for every Claude model, from the daily price data ----
    def claude_routes(m):
        rows = []
        def add(name, note, p):
            if not p or p.get("in") is None or p.get("out") is None:
                return
            rows.append({"name": name, "note": note, "cost_raw": MIX_IN * p["in"] + MIX_OUT * p["out"],
                         "in": money(p["in"]), "out": money(p["out"]), "cache": money(p.get("cache"))})
        add("SayGM", "Gateway, prepaid", m["saygm"])
        add("Anthropic API", "List price, direct", m["list"])
        cl_names = {"aws": "AWS Bedrock", "google": "Google Vertex AI", "azure": "Azure"}
        for c in ("aws", "google", "azure"):
            r = (m.get("clouds") or {}).get(c)
            if r:
                add(cl_names[c], "Cloud, " + ("global endpoint" if r["region"] == "global" else r["region"]), r)
        o = m["openrouter"]
        add("OpenRouter", "Gateway, incl. 5.5% card fee",
            {k: (None if o.get(k) is None else o[k] * (1 + fee)) for k in ("in", "out", "cache")})
        rows.sort(key=lambda r: r["cost_raw"])
        top = rows[-1]["cost_raw"]
        for r in rows:
            r["cost"] = money(r["cost_raw"])
            r["vs_top"] = round((1 - r["cost_raw"] / top) * 100) if top else 0
        rows[0]["best"] = True
        return rows
    claude = [m for m in models if m["maker"] == "Anthropic"]
    for m in claude:
        m["routes"] = claude_routes(m)
    curl = domain + "/cheapest-claude-api/"
    cpage = {"title": "Cheapest Claude API Provider: Every Route Compared",
             "description": "Claude Fable, Opus, Sonnet and Haiku prices on SayGM, Anthropic, AWS Bedrock, Google Vertex AI, Azure and OpenRouter, checked daily.",
             "og_title": "Cheapest Claude API provider, checked daily", "url": curl,
             "jsonld": jsonld([{"@type": "WebPage", "name": "Cheapest Claude API provider", "url": curl,
                                "dateModified": data["checked"], "publisher": {"@id": domain + "/#org"}}])}
    (out / "cheapest-claude-api").mkdir()
    (out / "cheapest-claude-api" / "index.html").write_text(env.get_template("cheapest-claude.html").render(
        **{**common, "site": tagged("cheapest"), "calc": False}, page=cpage, claude=claude))

    # ---- /cheapest-<family>-api/: the Claude doorway page, cloned per model family ----
    cl_names = {"aws": "AWS Bedrock", "google": "Google Vertex AI", "azure": "Azure"}
    host_names = {"deepinfra": "DeepInfra", "together": "Together AI"}
    def family_routes(m, list_label):
        rows = []
        def add(name, note, p):
            if not p or p.get("in") is None or p.get("out") is None:
                return
            rows.append({"name": name, "note": note,
                         "cost_raw": MIX_IN * p["in"] + MIX_OUT * p["out"],
                         "in": money(p["in"]), "out": money(p["out"]), "cache": money(p.get("cache"))})
        add("SayGM", "Gateway, prepaid", m["saygm"])
        add("Engy", "Gateway, prepaid", m.get("engy"))
        add(list_label, "List price, direct", m["list"])
        for c in ("aws", "google", "azure"):
            r = (m.get("clouds") or {}).get(c)
            if r:
                add(cl_names[c], "Cloud, " + ("global endpoint" if r["region"] == "global" else r["region"]), r)
        for h in sorted(m.get("hosts") or {}):
            add(host_names.get(h, h), "Host, list price", (m.get("hosts") or {})[h])
        o = m["openrouter"]
        add("OpenRouter" + ((" (" + o["provider"].split(" (")[0] + ")") if o.get("provider") else ""),
            ("Gateway, cheapest provider incl. card fee" if m.get("tier") == "open" else "Gateway, incl. 5.5% card fee"),
            {k: (None if o.get(k) is None else o[k] * (1 + fee)) for k in ("in", "out", "cache")})
        rows.sort(key=lambda r: r["cost_raw"])
        top = rows[-1]["cost_raw"]
        for r in rows:
            r["cost"] = money(r["cost_raw"])
            r["vs_top"] = round((1 - r["cost_raw"] / top) * 100) if top else 0
        rows[0]["best"] = True
        return rows
    FEE_LINK = f"card top-up fee (5.5% PayGo Standard, $0.80 minimum per top-up)"
    OPEN_WHY = ("Open weights are why these prices vary so much: the list price is the maker's own API, while hosts, "
                "clouds and gateways resell the same weights at whatever margin they like. SayGM and Engy publish below "
                "list; OpenRouter's cheapest provider sometimes undercuts everyone. Read the fine print before you "
                "celebrate: the bargain routes often run quantized weights. If a price here looks too good, check it "
                "against the model's own page before you switch; all of them update twice a day.")
    FAMILIES = [
        {"gop": "gpt", "dir": "cheapest-gpt-api", "word": "GPT", "strip": "GPT-",
         "slugs": ["gpt-6-3-astra", "gpt-6-2-astra", "gpt-6-2-sol"], "list_label": "OpenAI API", "engy": False,
         "h1": "Cheapest GPT API provider today",
         "title": "Cheapest GPT API Provider: Every Route Compared",
         "og_title": "Cheapest GPT API provider, checked daily",
         "description": "GPT-6.3 Astra, GPT-6.2 Astra and GPT-6.2 Sol prices on SayGM, OpenAI, AWS Bedrock, Google Vertex AI, Azure and OpenRouter, checked daily.",
         "lede": "The same GPT models are sold by OpenAI, three big clouds and several gateways, at different prices. Here is every route we track for each GPT model, cheapest first, priced per million tokens.",
         "why": ("The model is identical on every route: OpenAI still runs it. What differs is the seller's margin and fees. "
                 f"SayGM publishes GPT below OpenAI's list price with no fee on top; OpenRouter adds its <a href='{base}/guides/openrouter-fees-explained/'>{FEE_LINK}</a> "
                 "to list; the clouds bill list, usually 10% more on regional endpoints. That is the whole mechanism, and it cuts both ways: "
                 "on open models the same gateway can be dearer than OpenRouter's cheapest provider, which our "
                 f"<a href='{base}/alternatives/openrouter/'>gateway comparison</a> shows per model. If a price here looks too good, "
                 "check it against the model's own page before you switch; all of them update twice a day."),
         "notes": [
             ("The model is the same everywhere.", "Every route here runs OpenAI's weights, so answers do not get worse on a cheaper route. Clouds and gateways can pin different snapshots; check the exact model version on the route if you need reproducibility."),
             ("Big clouds bill through your cloud account.", f"If your company has committed spend or credits with AWS, Google or Microsoft, that can matter more than the list price. Their regional endpoints usually cost 10% more than the global ones shown here, and they are the only way to keep GPT in the EU: <a href='{base}/guides/eu-data-residency-llm-api/'>EU data residency routes</a>."),
             ("Caching saves more than switching.", "GPT models cache repeated prompt prefixes automatically and discount the cached input, so a stable system prompt is cheaper on every route. No cache markers needed."),
             ("Jobs that can wait cost half.", "OpenAI's Batch API halves the price for requests that can take up to a day. Gateways usually do not offer it.")]},
        {"gop": "gemini", "dir": "cheapest-gemini-api", "word": "Gemini", "strip": "Gemini ",
         "slugs": ["gemini-helium", "gemini-4-neon", "gemini-4-hydrogen", "gemini-4-carbon", "gemini-3-8-flash"], "list_label": "Google AI Studio", "engy": False,
         "h1": "Cheapest Gemini API provider today",
         "title": "Cheapest Gemini API Provider: Every Route Compared",
         "og_title": "Cheapest Gemini API provider, checked daily",
         "description": "Gemini Helium, 4 Neon, 4 Hydrogen, 4 Carbon and 3.8 Flash prices on SayGM, Google AI Studio, Vertex AI and OpenRouter, checked daily.",
         "lede": "The same Gemini models are sold by Google on AI Studio and Vertex AI, and by several gateways, at different prices. Here is every route we track for each Gemini model, cheapest first, priced per million tokens.",
         "why": ("The model is identical on every route: Google still runs it. What differs is the seller's margin and fees. "
                 f"SayGM publishes Gemini below Google's list price with no fee on top; OpenRouter adds its <a href='{base}/guides/openrouter-fees-explained/'>{FEE_LINK}</a> "
                 "to list; Vertex bills list on the global endpoint, usually 10% more on regional ones. That is the whole mechanism, and it cuts both ways: "
                 "on open models the same gateway can be dearer than OpenRouter's cheapest provider, which our "
                 f"<a href='{base}/alternatives/openrouter/'>gateway comparison</a> shows per model. If a price here looks too good, "
                 "check it against the model's own page before you switch; all of them update twice a day."),
         "notes": [
             ("The model is the same everywhere.", "Google runs every route here, whether you pay AI Studio, Vertex AI or a gateway, so answers do not get worse on a cheaper route."),
             ("Vertex AI bills through your Google Cloud account.", "The Vertex rows are the global endpoint. Regional endpoints usually cost 10% more, and committed-use discounts can flip the ranking for companies with existing Google Cloud spend."),
             ("Caching depends on the model.", f"On Gemini Helium, caching is implicit: prompts of 4,096 tokens and up are cached automatically and the cached input is 95% off. Older Gemini models use explicit context caching you create and pin yourself. See <a href='{base}/blog/gemini-helium-prices/'>our Helium pricing post</a> for the details."),
             ("Jobs that can wait cost half.", "Google's Batch API halves the price for requests that can wait up to a day. Gateways usually do not offer it.")]},
        {"gop": "deepseek", "dir": "cheapest-deepseek-api", "word": "DeepSeek", "strip": "DeepSeek ",
         "slugs": ["deepseek-v4-1-flash-1017", "deepseek-v4-1-flash"], "list_label": "DeepSeek API", "engy": True,
         "h1": "Cheapest DeepSeek API provider today",
         "title": "Cheapest DeepSeek API Provider: Every Route Compared",
         "og_title": "Cheapest DeepSeek API provider, checked daily",
         "description": "DeepSeek V4.1 Flash prices on SayGM, Engy, DeepSeek, DeepInfra, Together AI, Google Vertex AI and OpenRouter, checked daily.",
         "lede": "DeepSeek publishes open weights, so the same model is sold by DeepSeek itself, hosts like DeepInfra and Together AI, clouds and several gateways, at very different prices. Here is every route we track, cheapest first, priced per million tokens.",
         "why": OPEN_WHY,
         "notes": [
             ("Weights can differ by host.", "The official API and the big clouds run the official weights, but bargain routes are often quantized (fp4 or mxfp4). Benchmark the exact route you plan to buy before you commit volume."),
             ("The maker's own API is rarely the cheapest.", "DeepSeek's list price is the reference, not the bargain: hosts and gateways undercut it on both input and output, and the cached-input column matters even more at these rates."),
             ("Caching still pays.", "Even at open-model prices, cached input is a fraction of the list input on most routes. If you resend a long system prompt, the cached-input column is the one to compare.")]},
        {"gop": "kimi", "dir": "cheapest-kimi-api", "word": "Kimi", "strip": "Kimi ",
         "slugs": ["kimi-k3-1-pro", "kimi-k3"], "list_label": "Moonshot API", "engy": True,
         "h1": "Cheapest Kimi API provider today",
         "title": "Cheapest Kimi API Provider: Every Route Compared",
         "og_title": "Cheapest Kimi API provider, checked daily",
         "description": "Kimi K3.1 Pro and K3 prices on SayGM, Engy, Moonshot, AWS Bedrock, Azure, DeepInfra, Together AI and OpenRouter, checked daily.",
         "lede": "Moonshot publishes Kimi weights openly, so the same model is sold by Moonshot itself, big clouds, hosts like DeepInfra and Together AI and several gateways, at very different prices. Here is every route we track for each Kimi model, cheapest first, priced per million tokens.",
         "why": OPEN_WHY,
         "notes": [
             ("Weights can differ by host.", "The official API and the big clouds run the official weights, but several bargain routes run fp4 or mxfp4 quantizations. Test quality on the exact route before you commit volume."),
             ("Moonshot's own API is rarely the cheapest.", "On a typical input-output mix the gateways undercut Moonshot's list price today; OpenRouter's cheapest providers sometimes have a lower input price but a higher output price, so rank routes on your own mix, not on input price alone."),
             ("Caching still pays.", "Even at open-model prices, cached input is a fraction of the list input on most routes. If you resend a long system prompt, the cached-input column is the one to compare.")]},
        {"gop": "glm", "dir": "cheapest-glm-api", "word": "GLM", "strip": "GLM ",
         "slugs": ["glm-5-3-flash"], "list_label": "Z.ai API", "engy": True,
         "h1": "Cheapest GLM API provider today",
         "title": "Cheapest GLM API Provider: Every Route Compared",
         "og_title": "Cheapest GLM API provider, checked daily",
         "description": "GLM 5.3 Flash prices on SayGM, Engy, Z.ai, DeepInfra, Together AI and OpenRouter, checked daily.",
         "lede": "Z.ai publishes GLM weights openly, so the same model is sold by Z.ai itself, hosts like DeepInfra and Together AI and several gateways, at very different prices. Here is every route we track, cheapest first, priced per million tokens.",
         "why": OPEN_WHY,
         "notes": [
             ("Weights can differ by host.", "The official API runs the official weights, but bargain routes are often quantized. Benchmark the exact route you plan to buy before you commit volume."),
             ("Z.ai's own API is rarely the cheapest.", "The list price is the reference, not the bargain: hosts and gateways undercut it on both input and output, and the cached-input column matters even more at these rates."),
             ("Caching still pays.", "Even at open-model prices, cached input is a fraction of the list input on most routes. If you resend a long system prompt, the cached-input column is the one to compare.")]},
        {"gop": "qwen", "dir": "cheapest-qwen-api", "word": "Qwen", "strip": "Qwen",
         "slugs": ["qwen3-8-27b"], "list_label": "Alibaba Cloud API", "engy": True,
         "h1": "Cheapest Qwen API provider today",
         "title": "Cheapest Qwen API Provider: Every Route Compared",
         "og_title": "Cheapest Qwen API provider, checked daily",
         "description": "Qwen3.8 27B prices on SayGM, Engy, Alibaba Cloud, DeepInfra and OpenRouter, checked daily.",
         "lede": "Alibaba publishes Qwen weights openly, so the same model is sold by Alibaba Cloud itself, hosts like DeepInfra and several gateways, at very different prices. Here is every route we track, cheapest first, priced per million tokens.",
         "why": OPEN_WHY,
         "notes": [
             ("Weights can differ by host.", "The official API runs the official weights, but bargain routes are often quantized. Benchmark the exact route you plan to buy before you commit volume."),
             ("Alibaba Cloud is rarely the cheapest.", "The list price is the reference, not the bargain: hosts and gateways undercut it on both input and output, and the cached-input column matters even more at these rates."),
             ("Caching still pays.", "Even at open-model prices, cached input is a fraction of the list input on most routes. If you resend a long system prompt, the cached-input column is the one to compare.")]},
    ]
    fam_urls = []
    for f in FAMILIES:
        fm = [next(m for m in models if m["slug"] == sl) for sl in f["slugs"]]
        for m in fm:
            m["routes"] = family_routes(m, f["list_label"])
        furl = domain + "/" + f["dir"] + "/"
        fpage = {"title": f["title"], "description": f["description"],
                 "og_title": f["og_title"], "url": furl,
                 "jsonld": jsonld([{"@type": "WebPage", "name": f["og_title"], "url": furl,
                                   "dateModified": data["checked"], "publisher": {"@id": domain + "/#org"}}])}
        (out / f["dir"]).mkdir()
        (out / f["dir"] / "index.html").write_text(env.get_template("cheapest-family.html").render(
            **{**common, "site": tagged(f["gop"]), "calc": False}, page=fpage, fam={**f, "models": fm}))
        fam_urls.append(furl)

    # ---- Claude API pricing (owns "claude api pricing" / "claude api cost") ----
    # Anthropic's published prices, checked 2026-12-08 against platform.claude.com/docs/en/about-claude/pricing.
    # Current models take input/output/cache-read from the daily price check (models.json "list");
    # the snapshot below is the fallback and a drift check.
    CLAUDE_DOC = {
        "claude-fable-5-2": {"in": 8.0, "out": 40.0, "cache": 0.20, "fast": (16.0, 80.0)},
        "claude-opus-5-5": {"in": 4.0, "out": 20.0, "cache": 0.20, "fast": (8.0, 40.0)},
        "claude-sonnet-5-5": {"in": 2.0, "out": 10.0, "cache": 0.10, "fast": None},
        "claude-haiku-5-5": {"in": 0.10, "out": 0.50, "cache": 0.01, "fast": None},
    }
    CLAUDE_OLDER = [  # name, input, cache read, output (per MTok), checked 2026-12-08
        ("Claude Fable 5.1", 10, 0.25, 50), ("Claude Fable 5", 10, 1.00, 50),
        ("Claude Opus 5", 5, 0.50, 25), ("Claude Opus 4.8 / 4.7 / 4.6 / 4.5", 5, 0.50, 25),
        ("Claude Sonnet 5", 2, 0.20, 10), ("Claude Sonnet 4.6", 3, 0.30, 15),
        ("Claude Haiku 4.5", 1, 0.10, 5),
    ]
    def pricing_row(m):
        doc = CLAUDE_DOC.get(m["slug"], {})
        L = m.get("list") or {}
        i = L.get("in") or doc.get("in"); o = L.get("out") or doc.get("out")
        c = L.get("cache") if L.get("cache") is not None else doc.get("cache")
        for k, v in (("in", i), ("out", o), ("cache", c)):
            if doc and doc.get(k) is not None and v is not None and abs(v - doc[k]) > 1e-9:
                print(f"WARNING: {m['slug']} list {k} {v} differs from Anthropic doc snapshot {doc[k]}; recheck /claude-api-pricing/")
        sg = m.get("saygm") or {}
        or_ = m.get("openrouter") or {}
        eff = lambda v: None if v is None else round(v * (1 + fee), 6)
        return {"slug": m["slug"], "name": m["name"], "in": i, "out": o, "cache": c,
                "w5": i * 1.25, "w1h": i * 2, "bin": i / 2, "bout": o / 2,
                "cmult": round(c / i, 3) if i and c is not None else None,
                "fast": doc.get("fast"), "sg_in": sg.get("in"), "sg_out": sg.get("out"), "sg_cache": sg.get("cache"),
                "or_in": eff(or_.get("in")), "or_out": eff(or_.get("out")), "or_cache": eff(or_.get("cache"))}
    order = ["claude-fable-5-2", "claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"]
    prows = [pricing_row(m) for sl in order for m in models if m["slug"] == sl]
    pmonth = dt.date.fromisoformat(data["checked"]).strftime("%B %Y")
    def usd(x):
        if abs(x - round(x)) < 1e-9:
            return f"${round(x):,}"
        two = f"{x:,.2f}"
        return "$" + (two if abs(float(two.replace(",", "")) - x) < 1e-9 else f"{x:,.3f}".rstrip("0"))
    op5 = next(r for r in prows if r["slug"] == "claude-opus-5-5")
    sn5 = next(r for r in prows if r["slug"] == "claude-sonnet-5-5")
    hk5 = next(r for r in prows if r["slug"] == "claude-haiku-5-5")
    fb5 = next(r for r in prows if r["slug"] == "claude-fable-5-2")
    PRICING_FAQ = [
        ("How much does the Claude API cost?",
         f"Per million tokens at Anthropic's list price: Claude Haiku 5.5 {usd(hk5['in'])} input / {usd(hk5['out'])} output, Sonnet 5.5 {usd(sn5['in'])} / {usd(sn5['out'])}, Opus 5.5 {usd(op5['in'])} / {usd(op5['out'])}, and Fable 5.2 {usd(fb5['in'])} / {usd(fb5['out'])}. Cache reads, the Batch API and cheaper resellers bring the real cost down."),
        ("Is there a free tier for the Claude API?",
         "No. The Claude API has no free tier or free trial credits. The minimum credit purchase is $5. Claude Max, Ultra and Team plans include monthly API credits."),
        ("Do prompt caching and the Batch API discounts stack?",
         "Yes. The Batch API halves input and output prices, and cache multipliers apply on top, so cached batch input on Opus 5.5 costs half of the cache read price."),
        ("What is the cheapest Claude model?",
         f"Claude Haiku 5.5, at {usd(hk5['in'])} per million input tokens and {usd(hk5['out'])} per million output tokens for prompts up to 100,000 tokens. Longer prompts cost 5 times as much."),
        ("Is the Claude API cheaper than a Claude subscription?",
         "For light use, the API is usually cheaper. For heavy daily use of Claude Code or the Claude apps, a subscription (Pro $20, Max $100, Ultra $200 a month) is usually cheaper, and Max and Ultra include API credits. A subscription can't be used as an API key in your own apps."),
    ]
    purl = domain + "/claude-api-pricing/"
    ppage = {"title": f"Claude API Pricing ({pmonth}): Every Model, Live Rates",
             "description": f"Claude API prices per 1M tokens for Fable 5.2, Opus 5.5, Sonnet 5.5 and Haiku 5.5: input, output, caching, batch and fast mode. Checked {checked_human}.",
             "og_title": f"Claude API pricing, {pmonth}", "url": purl,
             "jsonld": jsonld([{"@type": "WebPage", "name": "Claude API pricing", "url": purl,
                                "dateModified": data["checked"], "publisher": {"@id": domain + "/#org"}},
                               faq_ld([{"q": q, "a": a} for q, a in PRICING_FAQ])])}
    (out / "claude-api-pricing").mkdir()
    (out / "claude-api-pricing" / "index.html").write_text(env.get_template("claude-api-pricing.html").render(
        **{**common, "site": tagged("pricing"), "calc": False}, page=ppage, prows=prows, older=CLAUDE_OLDER,
        pmonth=pmonth, usd=usd, faq=PRICING_FAQ, op5=op5, sn5=sn5, hk5=hk5, fb5=fb5,
        pjs=json.dumps([{k: r[k] for k in ("slug", "name", "in", "out", "cache", "sg_in", "sg_out", "sg_cache", "or_in", "or_out", "or_cache")} for r in prows])))

    # ---- Claude Code pricing (owns "claude code pricing" and "claude code cost") ----
    # Plan prices from claude.com/pricing and the $13/day average from code.claude.com/docs/en/costs, checked 2026-12-08.
    CC_COST_FAQ = [
        ("What is Claude Code's pricing?",
         "Claude Code is priced two ways: included in a paid Claude plan (Pro $20 a month or $17 billed yearly, Max $100, Ultra $200, Team from $25 a seat), or pay per token with an API key, where Anthropic's average is about $13 per developer per active day."),
        ("Is Claude Code free?",
         "No. Claude Code isn't included in the Free plan. It comes with every paid plan (Pro at $20 a month, Max at $100, Ultra at $200, Team and Enterprise), or you can pay per token with an API key."),
        ("How much does Claude Code cost per day?",
         "On the API, Anthropic puts the average at about $13 per developer per active day, $150 to $250 a month, with 90% of users under $30 a day. It depends mostly on the model, how long your sessions run and how much of the input is read from cache."),
        ("Does Claude Pro include Claude Code?",
         "Yes. Pro ($20 a month, or $17 billed yearly) includes Claude Code with usage limits that reset every five hours and weekly, shared with the Claude apps. Max gives 5 times Pro's usage and Ultra 10 times per week."),
        ("Is Claude Max worth it for Claude Code?",
         "If you use Claude Code most working days, usually yes: Anthropic's average API cost of $150 to $250 a month is above Max's $100, and Max also includes $100 a month in API credits for your own apps (they can't be spent in Claude Code). For occasional use, Pro or the API is cheaper."),
        ("Is it cheaper to use Claude Code with an API key or a subscription?",
         "For daily use, a subscription is usually cheaper. For occasional use or automation in scripts and CI, an API key is cheaper and has no fixed fee. You can also buy API tokens below list price through gateways such as SayGM."),
    ]
    ccc_url = domain + "/claude-code-cost/"
    cccpage = {"title": f"Claude Code Pricing ({pmonth}): Plans vs API Cost",
               "description": f"Claude Code costs $20 to $200 a month on a plan, or about $13 per active day on the API. Plans, costs by model and a calculator. Checked {checked_human}.",
               "og_title": "Claude Code pricing: plans vs API", "url": ccc_url,
               "jsonld": jsonld([{"@type": "WebPage", "name": "Claude Code pricing: plans vs API", "url": ccc_url,
                                  "dateModified": data["checked"], "publisher": {"@id": domain + "/#org"}},
                                 faq_ld([{"q": q, "a": a} for q, a in CC_COST_FAQ])])}
    (out / "claude-code-cost").mkdir()
    (out / "claude-code-cost" / "index.html").write_text(env.get_template("claude-code-cost.html").render(
        **{**common, "site": tagged("pricing"), "calc": False}, page=cccpage, prows=prows, pmonth=pmonth,
        usd=usd, faq=CC_COST_FAQ, sn5=sn5,
        pjs=json.dumps([{k: r[k] for k in ("slug", "name", "in", "out", "cache", "sg_in", "sg_out", "sg_cache", "or_in", "or_out", "or_cache")} for r in prows])))

    # ---- guide: Claude prompt caching not working ----
    gurl = domain + "/guides/claude-prompt-caching-not-working/"
    gpage = {"title": "Claude Prompt Caching Not Working? 5 Causes and Fixes",
             "description": "cache_read_input_tokens stuck at 0 or the cache keeps expiring? Why Claude caching fails on the Anthropic API, OpenRouter and Bedrock, and each fix.",
             "og_title": "Claude prompt caching not working? 5 causes and fixes", "url": gurl,
             "jsonld": jsonld([{"@type": "TechArticle", "headline": "Claude prompt caching not working? 5 causes and how to fix them",
                                "url": gurl, "datePublished": "2026-11-29", "dateModified": "2026-12-09",
                                "author": author_ld(site), "publisher": {"@id": domain + "/#org"}},
                               faq_ld([{"q": q, "a": a} for q, a in CLAUDE_CACHE_FAQ])])}
    (out / "guides" / "claude-prompt-caching-not-working").mkdir(parents=True)
    (out / "guides" / "claude-prompt-caching-not-working" / "index.html").write_text(
        env.get_template("guide-claude-caching.html").render(
            **{**common, "site": tagged("guide"), "calc": False}, page=gpage, posts=POSTS,
            bs={m["slug"]: m for m in models}))

    # ---- guide: Gemini 4 context caching not working ----
    g4url = domain + "/guides/gemini-4-context-caching-not-working/"
    g4page = {"title": "Gemini 4 Context Caching Broken? Explicit Cache Is Gone",
              "description": "Gemini 4 doesn't support explicit caching: caches.create returns 400 and cachedContentTokenCount stays at 0. Why, and how to get the 95% cache discount back.",
              "og_title": "Gemini 4 context caching not working? Explicit caching is gone", "url": g4url,
              "jsonld": jsonld([{"@type": "TechArticle", "headline": "Gemini 4 context caching not working? Explicit caching is gone: how to fix it",
                                 "url": g4url, "datePublished": "2026-11-30", "dateModified": "2026-12-09",
                                 "author": author_ld(site), "publisher": {"@id": domain + "/#org"}},
                                faq_ld([{"q": q, "a": a} for q, a in GEMINI_CACHE_FAQ])])}
    (out / "guides" / "gemini-4-context-caching-not-working").mkdir(parents=True)
    (out / "guides" / "gemini-4-context-caching-not-working" / "index.html").write_text(
        env.get_template("guide-gemini-caching.html").render(
            **{**common, "site": tagged("guide"), "calc": False}, page=g4page, posts=POSTS,
            bs={m["slug"]: m for m in models}))

    # ---- guide: Claude Code subagents using too many tokens ----
    ccurl = domain + "/guides/claude-code-using-too-many-tokens/"
    ccpage = {"title": "Claude Code Using Too Many Tokens? Check Your Subagents",
              "description": "Why installed subagents cost tokens on every request, why they run on Opus by default, and how to cut the bill with model, tools and omitClaudeMd.",
              "og_title": "Claude Code using too many tokens? Check your subagents", "url": ccurl,
              "jsonld": jsonld([{"@type": "TechArticle", "headline": "Claude Code using too many tokens? Check your subagents",
                                 "url": ccurl, "datePublished": "2026-11-30", "dateModified": "2026-11-30",
                                 "author": author_ld(site), "publisher": {"@id": domain + "/#org"}}])}
    (out / "guides" / "claude-code-using-too-many-tokens").mkdir(parents=True)
    (out / "guides" / "claude-code-using-too-many-tokens" / "index.html").write_text(
        env.get_template("guide-claude-code-subagents.html").render(
            **{**common, "site": tagged("guide"), "calc": False}, page=ccpage, posts=POSTS,
            bs={m["slug"]: m for m in models}))

    # ---- guide: how to save tokens in Claude Code (hub; owns "how to save tokens in claude code") ----
    sturl = domain + "/guides/save-tokens-claude-code/"
    SAVE_FAQ = [
        ("Does Claude Code use more tokens than chat?",
         "Yes, usually far more. Every Claude Code request carries the system prompt, tool definitions, CLAUDE.md, files it read and command output, and each tool call is another request with all of that. Anthropic notes one debugging session can use more than a day of chat."),
        ("What uses the most tokens in Claude Code?",
         "Usually the model (Opus costs twice Sonnet), long sessions that are never cleared, cache misses after breaks, thinking tokens and subagents running on the main model. Run /usage to see the breakdown for your own sessions."),
        ("Do skills reduce token usage in Claude Code?",
         "Moving workflow instructions from CLAUDE.md into skills does, because skills load only when used while CLAUDE.md is loaded into every request. Third-party 'token saving' skills vary; check their effect in /usage before and after."),
        ("Is /compact or /clear better for saving tokens?",
         "/clear costs nothing and is best between unrelated tasks. /compact reads the whole conversation to summarise it, so it's a large request itself; use it when you need to keep working on the same task, ideally before a break while the cache is warm."),
    ]
    stpage = {"title": "How to Save Tokens in Claude Code: 12 Fixes Ranked",
              "description": "12 ways to cut Claude Code token usage, biggest savings first: Sonnet vs Opus, /clear, warm caches, effort, subagents, CLAUDE.md and MCP, with dollar figures.",
              "og_title": "How to save tokens in Claude Code", "url": sturl,
              "jsonld": jsonld([{"@type": "TechArticle", "headline": "How to save tokens in Claude Code: 12 fixes, biggest savings first",
                                 "url": sturl, "datePublished": "2026-12-08", "dateModified": "2026-12-08",
                                 "author": author_ld(site), "publisher": {"@id": domain + "/#org"}},
                                faq_ld([{"q": q, "a": a} for q, a in SAVE_FAQ])])}
    (out / "guides" / "save-tokens-claude-code").mkdir(parents=True)
    (out / "guides" / "save-tokens-claude-code" / "index.html").write_text(
        env.get_template("guide-save-tokens-claude-code.html").render(
            **{**common, "site": tagged("guide"), "calc": False}, page=stpage, posts=POSTS, faq=SAVE_FAQ,
            bs={m["slug"]: m for m in models}))

    # ---- guide: how to get a Claude API key (owns "claude api key", 22k/mo) ----
    # Steps from platform.claude.com/docs/en/get-api-key, billing from support.claude.com/en/articles/8977456,
    # tiers from platform.claude.com/docs/en/api/rate-limits; all checked 2026-12-09.
    akurl = domain + "/guides/claude-api-key/"
    KEY_FAQ = [
        ("Is a Claude API key free?",
         "Creating the key is free, but it only works once you add prepaid credits in the Claude Console under Settings, Billing. Anthropic's billing docs list no free credits for new accounts. Claude Max, Ultra and Team plans include monthly API credits you can claim by linking a Console organization."),
        ("Does Claude Pro include API access?",
         "No. Pro is for the Claude apps and Claude Code. The API is billed separately through prepaid Console credits. Max, Ultra and Team plans include monthly API credits, but those can't be used for Claude Code."),
        ("What is the minimum to start using the Claude API?",
         "Buy credits in the Console's Billing page; the purchase dialog offers preset amounts starting at $5. Credits expire one year after purchase and are non-refundable, so a small first top-up is enough to test."),
        ("Does Claude Code use an API key?",
         "It can. Claude Code works with a Claude Pro, Max, Ultra or Team plan, or with a Console API key: set ANTHROPIC_API_KEY before starting it, or sign in with your Console account through /login. With a key, usage is billed per token from your prepaid credits."),
        ("Where do I find my Claude API key again?",
         "You can't: the Console shows the full key only once, when you create it. If you lost it, create a new key on the API keys page and delete the old one."),
        ("What does sk-ant- mean?",
         "It's the prefix of Anthropic API keys. If a key starting with sk-ant- shows up in a public repo or a chat, delete it in the Console right away and create a new one."),
        ("Is there a cheaper way to use Claude through an API?",
         "Yes. Anthropic-compatible gateways such as SayGM sell the same Claude models below list price and work with the Anthropic SDK and Claude Code by changing the base URL. Cloud providers (Bedrock, Vertex AI, Foundry) bill Claude through your cloud account."),
    ]
    akpage = {"title": "How to Get a Claude API Key (and What It Costs, 2026)",
              "description": "Create a Claude API key in the Claude Console, add the prepaid credits it needs, keep it safe, and see what requests cost. Checked " + checked_human + ".",
              "og_title": "How to get a Claude API key", "url": akurl,
              "jsonld": jsonld([{"@type": "TechArticle", "headline": "How to get a Claude API key (and what it costs)",
                                 "url": akurl, "datePublished": "2026-12-09", "dateModified": "2026-12-09",
                                 "author": author_ld(site), "publisher": {"@id": domain + "/#org"}},
                                {"@type": "HowTo", "name": "How to get a Claude API key",
                                 "step": [{"@type": "HowToStep", "name": n, "text": t} for n, t in [
                                     ("Sign in to the Claude Console", "Go to platform.claude.com and sign in or create an account."),
                                     ("Open API keys", "Open the API keys page in Settings."),
                                     ("Create the key", "Click Create key, then set its name, expiry, linked account and workspace scope."),
                                     ("Copy the key", "Copy the key, which starts with sk-ant-, and store it safely. It is shown only once."),
                                     ("Buy credits", "Open Settings, Billing, click Buy credits and choose an amount. The API is prepaid.")]]},
                                faq_ld([{"q": q, "a": a} for q, a in KEY_FAQ])])}
    (out / "guides" / "claude-api-key").mkdir(parents=True)
    (out / "guides" / "claude-api-key" / "index.html").write_text(
        env.get_template("guide-claude-api-key.html").render(
            **{**common, "site": tagged("guide"), "calc": False}, page=akpage, faq=KEY_FAQ, prows=prows, usd=usd, sn5=sn5))

    # ---- /cheapest-llm-api/: every tracked model on its cheapest route (owns "cheapest llm api",
    # "cheap inference api/providers"). Same daily prices as everywhere else; a typical request is
    # 2,000 input + 500 output tokens, no caching.
    clurl = domain + "/cheapest-llm-api/"
    REQ_IN, REQ_OUT = 2000, 500
    def per_k(p_in, p_out):
        return (REQ_IN * p_in + REQ_OUT * p_out) / 1e6 * 1000
    cheap_rows = []
    for m in models:
        routes = [("SayGM", m["saygm"]["in"], m["saygm"]["out"])]
        o = m["openrouter"]
        orname = "OpenRouter" + (f" ({o['provider'].split(' (')[0]})" if o.get("provider") else "")
        routes.append((orname, o["in"] * (1 + fee), o["out"] * (1 + fee)))
        en = m.get("engy")
        if en and en.get("in") is not None and en.get("out") is not None:
            routes.append(("Engy", en["in"], en["out"]))
        maker = {"Anthropic": "Anthropic", "OpenAI": "OpenAI", "Google": "Google"}.get(m["maker"], "Maker's API")
        routes.append((maker + " (list)", m["list"]["in"], m["list"]["out"]))
        for c in m.get("cloud_rows") or []:
            routes.append((c["name"], float(c["in"].strip("$")), float(c["out"].strip("$"))))
        best = min(routes, key=lambda r: per_k(r[1], r[2]))
        list_k = per_k(m["list"]["in"], m["list"]["out"])
        bk = per_k(best[1], best[2])
        cheap_rows.append({"name": m["name"], "slug": m["slug"], "maker": m["maker"],
                           "open": m["maker"] == "Open models", "route": best[0],
                           "is_sg": best[0] == "SayGM", "k": bk, "k_f": f"${bk:,.2f}",
                           "list_k_f": f"${list_k:,.2f}", "below": round((1 - bk / list_k) * 100) if list_k else 0,
                           "p_in": money(best[1]), "p_out": money(best[2]),
                           "sg_k_f": f"${per_k(m['saygm']['in'], m['saygm']['out']):,.2f}"})
    cheap_rows.sort(key=lambda r: r["k"])
    frontier = [r for r in cheap_rows if not r["open"]]
    openm = [r for r in cheap_rows if r["open"]]
    cpick = {"overall": cheap_rows[0], "frontier": frontier[0], "open": openm[0],
             "open2": openm[1] if len(openm) > 1 else openm[0],
             "claude": next(r for r in cheap_rows if r["maker"] == "Anthropic"),
             "sonnet": next(r for r in cheap_rows if r["slug"] == "claude-sonnet-5-5"),
             "gpt": next(r for r in cheap_rows if r["maker"] == "OpenAI"),
             "gemini": next(r for r in cheap_rows if r["maker"] == "Google")}
    sg_wins = sum(1 for r in cheap_rows if r["is_sg"])
    CL_FAQ = [
        ("What is the cheapest LLM API?",
         f"Per request, {cpick['overall']['name']} via {cpick['overall']['route']} is the cheapest model we track today: about {cpick['overall']['k_f']} per 1,000 typical requests (2,000 input and 500 output tokens). The cheapest of the Claude, GPT and Gemini models is {cpick['frontier']['name']} via {cpick['frontier']['route']}, at {cpick['frontier']['k_f']} per 1,000 requests."),
        ("What is the cheapest inference provider?",
         "It depends on the model. For Claude, GPT and Gemini, gateways such as SayGM sell below the makers' list prices, while the makers and the big clouds charge list. For open models such as DeepSeek, GLM and Qwen, the cheapest providers on OpenRouter are often far below the maker's own API, but some run quantized weights, so test quality first."),
        ("What is the cheapest LLM API for coding?",
         f"For coding agents like Claude Code, the cheapest Claude route today is {cpick['sonnet']['route']} for Sonnet 5.5 ({cpick['sonnet']['p_in']} / {cpick['sonnet']['p_out']} per million tokens) and {cpick['claude']['route']} for {cpick['claude']['name']}. Open models such as GLM 5.3 Flash and DeepSeek V4.1 Flash cost far less per token; whether they're good enough depends on your codebase."),
        ("Are cheap inference providers worse?",
         "For Claude, GPT and Gemini, no: every route runs the maker's model, so the answers are the same. For open models, cheap providers can run fp8 or fp4 weights, a shorter context or tighter rate limits. Run your own prompts on two or three providers and pin the one you choose."),
        ("How do I pay less on any model?",
         "Turn on prompt caching for repeated prompts, use batch APIs (half price) for work that can wait, cap output length, and send easy requests to a smaller model. These often save more than switching providers."),
    ]
    clpage = {"title": f"Cheapest LLM API ({pmonth}): Every Model's Best Route",
              "description": f"Claude, GPT, Gemini, DeepSeek, GLM, Qwen and Kimi ranked by cost per request on their cheapest route: SayGM, OpenRouter, makers or clouds. Checked daily.",
              "og_title": "Cheapest LLM API, updated daily", "url": clurl,
              "jsonld": jsonld([{"@type": "WebPage", "name": "Cheapest LLM API and inference providers", "url": clurl,
                                 "dateModified": data["checked"][:10]},
                                faq_ld([{"q": q, "a": a} for q, a in CL_FAQ])])}
    (out / "cheapest-llm-api").mkdir()
    (out / "cheapest-llm-api" / "index.html").write_text(
        env.get_template("cheapest-llm.html").render(
            **{**common, "site": tagged("llm"), "calc": False}, page=clpage, rows=cheap_rows, pick=cpick,
            sg_wins=sg_wins, n_models=len(cheap_rows), faq=CL_FAQ))

    # ---- guide: EU data residency for LLM APIs (EU / GDPR angle) ----
    # Facts from provider docs checked 2026-12-09: Claude data-residency + Vertex docs, Bedrock regional
    # availability, OpenAI data residency, OpenRouter in-region routing, Requesty EU routing, SayGM privacy.
    euurl = domain + "/guides/eu-data-residency-llm-api/"
    bym = {m["slug"]: m for m in models}
    eu_rows = []
    for slug, via in [("claude-sonnet-5-5", "Bedrock EU or Vertex EU"), ("claude-opus-5-5", "Bedrock EU or Vertex EU"),
                      ("claude-haiku-5-5", "Bedrock EU or Vertex EU"), ("gpt-6-2-sol", "OpenAI EU project")]:
        mm = bym.get(slug)
        if not mm:
            continue
        base_cost = 10 * mm["list"]["in"] + 2 * mm["list"]["out"]
        eu_rows.append({"name": mm["name"], "via": via, "base": f"${base_cost:,.2f}",
                        "eu": f"${base_cost * 1.1:,.2f}", "extra": f"+${base_cost * 0.1:,.2f}"})
    snm = bym["claude-sonnet-5-5"]
    sn_sg = f"${10 * snm['saygm']['in'] + 2 * snm['saygm']['out']:,.2f}"
    EU_FAQ = [
        ("Does Anthropic offer EU data residency for the Claude API?",
         "Not on its own API today. The inference_geo setting accepts only global and us, and workspaces store data in the US. To keep Claude in Europe, use AWS Bedrock's EU inference profile or Google Vertex AI's EU endpoints, directly or through an EU gateway."),
        ("Is Claude GDPR compliant?",
         "Claude can be used under GDPR: Anthropic, AWS and Google offer data processing agreements, and transfers to the US can rely on recognised mechanisms such as standard contractual clauses. Whether your use is compliant depends on your lawful basis, contracts and data, so check with your data protection officer."),
        ("Does OpenAI offer EU data residency?",
         "Yes. Create a new API project with Europe as its region and call eu.api.openai.com with that project's key. Requests are processed in the EU with zero data retention; models released since March 2026 cost 10% more there. Existing projects can't be switched."),
        ("What is the cheapest way to run Claude in the EU?",
         "Bedrock's EU profile or Vertex AI's EU endpoint, both about 10% above the global price. Add prompt caching and the Batch API, which work on both and usually save far more than the 10% premium."),
        ("Do I need EU data residency to comply with GDPR?",
         "Usually not. GDPR allows transfers outside the EU with safeguards such as the EU-US Data Privacy Framework or standard contractual clauses. Residency becomes necessary when a contract, tender, regulator or internal policy demands it."),
        ("Does SayGM keep data in the EU?",
         "SayGM doesn't publish a processing location. It keeps prompts and completions out of all its records and runs requests in Intel TDX enclaves, but if you need a guaranteed EU region, use Bedrock, Vertex AI, an OpenAI EU project or an EU gateway instead."),
    ]
    eupage = {"title": "EU Data Residency for Claude, GPT & Gemini APIs (GDPR)",
              "description": "Which LLM APIs keep prompts in the EU (Anthropic, Bedrock, Vertex AI, OpenAI, Azure, OpenRouter and more), what it costs, and when GDPR needs it.",
              "og_title": "EU data residency for LLM APIs", "url": euurl,
              "jsonld": jsonld([{"@type": "TechArticle", "headline": "EU data residency for Claude, GPT and Gemini APIs: every route and what it costs",
                                 "url": euurl, "datePublished": "2026-12-09", "dateModified": "2026-12-09",
                                 "author": author_ld(site), "publisher": {"@id": domain + "/#org"}},
                                faq_ld([{"q": q, "a": a} for q, a in EU_FAQ])])}
    (out / "guides" / "eu-data-residency-llm-api").mkdir(parents=True)
    (out / "guides" / "eu-data-residency-llm-api" / "index.html").write_text(
        env.get_template("guide-eu-data-residency.html").render(
            **{**common, "site": tagged("guide"), "calc": False}, page=eupage, faq=EU_FAQ, eu_rows=eu_rows, sn_sg=sn_sg))

    # ---- guide: Claude Code subagents (how-to; owns "claude code subagents") ----
    saurl = domain + "/guides/claude-code-subagents/"
    SUBAGENT_FAQ = [
        ("Where are Claude Code subagents stored?",
         "As Markdown files in .claude/agents/ in your project, or ~/.claude/agents/ for every project. Plugins and your organisation's managed settings can add more. If two share a name, the higher-priority location wins, with the project before your user folder."),
        ("What model do Claude Code subagents use?",
         "The model in their definition file. Without one, most use your main conversation's model, often Opus. claude-code-guide and web-fetch use Haiku, and statusline-setup uses Sonnet. CLAUDE_CODE_SUBAGENT_MODEL sets a default for all of them."),
        ("Can a subagent start other subagents?",
         "Yes, up to three levels below your main conversation by default. Set CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH to 1 to turn nesting off."),
        ("Do subagents share my conversation's context?",
         "No. A subagent starts fresh with its own instructions, the task Claude writes for it, your CLAUDE.md files and a git status snapshot. A fork, started with /subtask, is the exception: it starts with your whole conversation."),
        ("Do subagents cost extra tokens?",
         "Each subagent spends its own tokens and has its own prompt cache, so a subagent for a tiny task costs more than doing it in the main conversation. For large searches or long logs, they usually save tokens by keeping that output out of your main conversation."),
    ]
    sapage = {"title": "Claude Code Subagents: How They Work, Setup and Cost",
              "description": "Claude Code subagents explained: the built-in ones (Explore, Plan, general-purpose), how to make your own in .claude/agents/, and what they cost in tokens.",
              "og_title": "Claude Code subagents: how they work and what they cost", "url": saurl,
              "jsonld": jsonld([{"@type": "TechArticle", "headline": "Claude Code subagents: how they work, how to make one, and what they cost",
                                 "url": saurl, "datePublished": "2026-12-08", "dateModified": "2026-12-08",
                                 "author": author_ld(site), "publisher": {"@id": domain + "/#org"}},
                                faq_ld([{"q": q, "a": a} for q, a in SUBAGENT_FAQ])])}
    (out / "guides" / "claude-code-subagents").mkdir(parents=True)
    (out / "guides" / "claude-code-subagents" / "index.html").write_text(
        env.get_template("guide-claude-code-subagents-howto.html").render(
            **{**common, "site": tagged("guide"), "calc": False}, page=sapage, posts=POSTS, faq=SUBAGENT_FAQ,
            bs={m["slug"]: m for m in models}))

    # ---- guide: Claude Code feedback drafts ----
    fdurl = domain + "/guides/claude-code-feedback-drafts/"
    fdpage = {"title": "Claude Code Feedback Drafts: What They Cost, How to Turn Off",
              "description": "Turn them off with \"feedbackDrafts\": \"off\" in settings.json. Since v2.1.238 Claude Code drafts bug reports with your tokens; each costs a few cents.",
              "og_title": "Claude Code writing bug reports with your tokens?", "url": fdurl,
              "jsonld": jsonld([{"@type": "TechArticle", "headline": "Claude Code writing bug reports with your tokens? What feedback drafts cost and how to turn them off",
                                 "url": fdurl, "datePublished": "2026-12-08", "dateModified": "2026-12-08",
                                 "author": author_ld(site), "publisher": {"@id": domain + "/#org"}},
                                faq_ld([{"q": q, "a": a} for q, a in FEEDBACK_FAQ])])}
    (out / "guides" / "claude-code-feedback-drafts").mkdir(parents=True)
    (out / "guides" / "claude-code-feedback-drafts" / "index.html").write_text(
        env.get_template("guide-claude-code-feedback-drafts.html").render(
            **{**common, "site": tagged("guide"), "calc": False}, page=fdpage, posts=POSTS, faq=FEEDBACK_FAQ,
            bs={m["slug"]: m for m in models}))

    # ---- guide: Claude Code "prompt cache has likely expired" ----
    new_guide_urls = []
    GUIDE_DAYS = {"claude-code-spend-limit": "2026-12-13", "claude-code-429-request-rejected": "2026-12-13",
                  "gpt-6-3-astra-cost-caching": "2026-12-14"}
    ceurl = domain + "/guides/claude-code-prompt-cache-expired/"
    cepage = {"title": "\"Prompt Cache Has Likely Expired\": Claude Code Fix",
              "description": "Claude Code shows it after 5 idle minutes (1 hour on a plan): your next message re-reads the chat at full price. When to send, /compact or /clear.",
              "og_title": "Claude Code: \"prompt cache has likely expired\" explained", "url": ceurl,
              "jsonld": jsonld([{"@type": "TechArticle", "headline": "Claude Code \"prompt cache has likely expired\": what it means and what to do",
                                 "url": ceurl, "datePublished": "2026-12-07", "dateModified": "2026-12-07",
                                 "author": author_ld(site), "publisher": {"@id": domain + "/#org"}},
                                faq_ld([{"q": q, "a": a} for q, a in CC_EXPIRED_FAQ])])}
    (out / "guides" / "claude-code-prompt-cache-expired").mkdir(parents=True)
    (out / "guides" / "claude-code-prompt-cache-expired" / "index.html").write_text(
        env.get_template("guide-claude-code-cache-expired.html").render(
            **{**common, "site": tagged("guide"), "calc": False}, page=cepage, posts=POSTS, faq=CC_EXPIRED_FAQ,
            bs={m["slug"]: m for m in models}))

    # ---- guides: Claude Code 1M usage credits, and autocompact near 400K ----
    for slug, tpl, title, desc, og, head, faqlist in [
        ("claude-code-1m-usage-credits", "guide-claude-code-1m-usage-credits.html",
         "\"Usage Credits Required for 1M Context\": Claude Code Fix",
         "It means you picked a [1m] model your plan only covers with paid usage credits. Fix it free with /model, or turn credits on with /usage-credits.",
         "Claude Code: \"Usage credits required for 1M context\" explained",
         "Claude Code \"Usage credits required for 1M context\": what it means and how to fix it", CC_1M_FAQ),
        ("claude-code-autocompact-400k", "guide-claude-code-autocompact-400k.html",
         "Claude Code Autocompact Near 400K Instead of 1M: Opt Out?",
         "Claude Code now compacts 1M-context sessions at about 367K tokens to cut costs. What it saves, when to keep it, and how /autocompact 1m opts out.",
         "Claude Code now autocompacts near 400K tokens: should you opt out?",
         "Claude Code \"autocompacts near 400k tokens instead of 1m\": should you opt out?", CC_400K_FAQ),
        ("claude-code-spend-limit", "guide-claude-code-spend-limit.html",
         "\"You've Hit Your Org's Monthly Spend Limit\": Claude Code Fix",
         "Your usage credits hit a spend limit. Which limit it is (yours, your org's, your team's), who can raise it, when waiting is enough, and /usage-credits.",
         "Claude Code: \"You've hit your org's monthly spend limit\" explained",
         "Claude Code \"You've hit your org's monthly spend limit\": what it means and how to fix it", CC_SPEND_FAQ),
        ("gpt-6-3-astra-cost-caching", "guide-gpt-6-3-astra.html",
         "GPT-6.3 Astra API Cost and Prompt Caching: What Changed",
         "GPT-6.3 Astra keeps GPT-6.2 Astra's $8 / $40 prices and caching rules. Why bills can still grow: more output, Persistent mode. How to check your cache.",
         "GPT-6.3 Astra cost and prompt caching: what changed from 6.2",
         "GPT-6.3 Astra API cost and prompt caching: what changed from GPT-6.2", GPT63_FAQ),
        ("claude-code-429-request-rejected", "guide-claude-code-429.html",
         "Claude Code \"Request rejected (429)\": Causes and Fix",
         "Claude Code hit your API key's or cloud project's rate limit, often via a stray ANTHROPIC_API_KEY. Check /status, raise the tier, lower concurrency.",
         "Claude Code: \"API Error: Request rejected (429)\" explained",
         "Claude Code \"API Error: Request rejected (429)\": what it means and how to fix it", CC_429_FAQ),
    ]:
        u = domain + f"/guides/{slug}/"
        new_guide_urls.append(u)
        gday = GUIDE_DAYS.get(slug, "2026-12-12")
        pg = {"title": title, "description": desc, "og_title": og, "url": u,
              "jsonld": jsonld([{"@type": "TechArticle", "headline": head, "url": u,
                                 "datePublished": gday, "dateModified": gday,
                                 "author": author_ld(site), "publisher": {"@id": domain + "/#org"}},
                                faq_ld([{"q": q, "a": a} for q, a in faqlist])])}
        (out / "guides" / slug).mkdir(parents=True)
        (out / "guides" / slug / "index.html").write_text(env.get_template(tpl).render(
            **{**common, "site": tagged("guide"), "calc": False}, page=pg, posts=POSTS, faq=faqlist,
            bs={m["slug"]: m for m in models}))

    # ---- guide: Bedrock prompt caching ----
    brurl = domain + "/guides/bedrock-prompt-caching-not-working/"
    brpage = {"title": "Bedrock Prompt Caching Not Working? How to Fix It",
              "description": "Why Claude on Amazon Bedrock isn't caching: cachePoint vs cache_control, uncached history, minimums, TTL and cross-region misses. Plus Ergo and Nova.",
              "og_title": "Bedrock prompt caching not working? How to fix it", "url": brurl,
              "jsonld": jsonld([{"@type": "TechArticle", "headline": "Bedrock prompt caching not working? How to fix it for Claude, Ergo and Nova",
                                 "url": brurl, "datePublished": "2026-12-04", "dateModified": "2026-12-04",
                                 "author": author_ld(site), "publisher": {"@id": domain + "/#org"}}])}
    (out / "guides" / "bedrock-prompt-caching-not-working").mkdir(parents=True)
    (out / "guides" / "bedrock-prompt-caching-not-working" / "index.html").write_text(
        env.get_template("guide-bedrock-caching.html").render(
            **{**common, "site": tagged("guide"), "calc": False}, page=brpage, posts=POSTS))

    # ---- guide: GPT-6.2 prompt caching (instructions field) ----
    gpurl = domain + "/guides/gpt-6-2-prompt-caching-not-working/"
    gppage = {"title": "GPT-6.2 Prompt Caching Not Working? Move Your Instructions",
              "description": "GPT-6.2 bills the Responses API instructions field at full price on every call. How to check, the fix (a developer message), and other cache misses.",
              "og_title": "GPT-6.2 prompt caching not working? Move your instructions", "url": gpurl,
              "jsonld": jsonld([{"@type": "TechArticle", "headline": "GPT-6.2 prompt caching not working? Move your system prompt out of instructions",
                                 "url": gpurl, "datePublished": "2026-12-03", "dateModified": "2026-12-03",
                                 "author": author_ld(site), "publisher": {"@id": domain + "/#org"}}])}
    (out / "guides" / "gpt-6-2-prompt-caching-not-working").mkdir(parents=True)
    (out / "guides" / "gpt-6-2-prompt-caching-not-working" / "index.html").write_text(
        env.get_template("guide-gpt-caching.html").render(
            **{**common, "site": tagged("guide"), "calc": False}, page=gppage, posts=POSTS))

    # ---- guide: Claude API 429 (rate limit or spend cap) ----
    c429url = domain + "/guides/claude-api-429-rate-limit-or-spend-cap/"
    c429page = {"title": "Claude API 429 Error: Rate Limit or Spend Cap? How to Fix It",
                "description": "A Claude API 429 can be a rate limit or your monthly spend cap. How to tell them apart from the error body, which one a retry fixes, and the fix for each.",
                "og_title": "Claude API 429: rate limit or spend cap?", "url": c429url,
                "jsonld": jsonld([{"@type": "TechArticle", "headline": "Claude API 429 error: rate limit or spend cap? How to tell and fix it",
                                   "url": c429url, "datePublished": "2026-12-06", "dateModified": "2026-12-06",
                                   "author": author_ld(site), "publisher": {"@id": domain + "/#org"}}])}
    (out / "guides" / "claude-api-429-rate-limit-or-spend-cap").mkdir(parents=True)
    (out / "guides" / "claude-api-429-rate-limit-or-spend-cap" / "index.html").write_text(
        env.get_template("guide-claude-429.html").render(
            **{**common, "site": tagged("guide"), "calc": False}, page=c429page))

    # ---- guide: why is my Claude API bill so high (worked example from live list prices) ----
    cburl = domain + "/guides/why-is-my-claude-api-bill-so-high/"
    def bill_cost(p, calls, fresh_m, prefix_m, out_m, cached, miss=0.05):
        # per-call tokens in millions; cached: shared prefix read from cache, `miss` share of calls rewrite it
        i = (fresh_m + prefix_m) * calls
        if not cached:
            return i * p["in"] + out_m * calls * p["out"]
        reads = prefix_m * calls * (1 - miss)
        writes = prefix_m * calls * miss
        return (fresh_m * calls * p["in"] + reads * p["cache"] + writes * p["in"] * 1.25 + out_m * calls * p["out"])
    sn, hk, op = by_slug["claude-sonnet-5-5"]["list"], by_slug["claude-haiku-5-5"]["list"], by_slug["claude-opus-5-5"]["list"]
    n_calls, fresh_m, prefix_m, out_m = 10000, 0.002, 0.028, 0.0005
    sp = bill_cost(sn, n_calls, fresh_m, prefix_m, out_m, False)
    sc = bill_cost(sn, n_calls, fresh_m, prefix_m, out_m, True)
    bill = {"n": f"{n_calls:,}", "inp": "30,000", "prefix": "28,000", "out": "500", "miss": "5%",
            "sonnet_plain": money(sp), "sonnet_cached": money(sc),
            "haiku_plain": money(bill_cost(hk, n_calls, fresh_m, prefix_m, out_m, False)),
            "opus_plain": money(bill_cost(op, n_calls, fresh_m, prefix_m, out_m, False)),
            "cache_pct": f"{round((1 - sc / sp) * 100)}%"}
    cbpage = {"title": "Why Is My Claude API Bill So High? 6 Causes and Fixes",
              "description": "Find out why your Claude API bill is high: resent history, no prompt caching, an oversized model, long outputs, retry loops. Fixes and a worked cost example.",
              "og_title": "Why is my Claude API bill so high?", "url": cburl,
              "jsonld": jsonld([{"@type": "TechArticle", "headline": "Why is my Claude API bill so high? Six causes and how to fix each",
                                 "url": cburl, "datePublished": "2026-12-06", "dateModified": data["checked"],
                                 "author": author_ld(site), "publisher": {"@id": domain + "/#org"}}])}
    (out / "guides" / "why-is-my-claude-api-bill-so-high").mkdir(parents=True)
    (out / "guides" / "why-is-my-claude-api-bill-so-high" / "index.html").write_text(
        env.get_template("guide-claude-bill.html").render(
            **{**common, "site": tagged("guide"), "calc": False}, page=cbpage, bs=by_slug, bill=bill))

    # ---- guide: OpenRouter fees explained ----
    orurl = domain + "/guides/openrouter-fees-explained/"
    tops = []
    for amt in (5, 10, 20, 50, 100, 500):
        fee_usd = max(amt * fee, 0.80)
        tops.append({"amount": f"{amt:,}", "fee": f"{fee_usd:.2f}", "rate": f"{fee_usd / amt * 100:.1f}".rstrip("0").rstrip(".")})
    orpage = {"title": "OpenRouter Fees Explained: 5.5%, $0.80 Minimum, BYOK",
              "description": "What OpenRouter charges: 5.5% on credit purchases with a $0.80 minimum, 5% for crypto, 8% on Business, and BYOK. Real examples and how to pay less.",
              "og_title": "OpenRouter fees explained", "url": orurl,
              "jsonld": jsonld([{"@type": "TechArticle", "headline": "OpenRouter fees explained: 5.5%, the $0.80 minimum and what BYOK changes",
                                 "url": orurl, "datePublished": "2026-12-06", "dateModified": "2026-12-06",
                                 "author": author_ld(site), "publisher": {"@id": domain + "/#org"}}])}
    (out / "guides" / "openrouter-fees-explained").mkdir(parents=True)
    (out / "guides" / "openrouter-fees-explained" / "index.html").write_text(
        env.get_template("guide-openrouter-fees.html").render(
            **{**common, "site": tagged("guide"), "calc": False}, page=orpage, tops=tops, sonnet=by_slug["claude-sonnet-5-5"]))

    # ---- guide: prompt caching by model (minimums, prices, lifetimes) ----
    pcurl = domain + "/guides/prompt-caching-by-model/"
    pcpage = {"title": "Prompt Caching by Model: Minimum Tokens, Prices, TTL",
              "description": "Minimum prompt length, cache read and write prices and cache lifetime for Claude, GPT-6.2, Gemini 4, DeepSeek, Kimi, Qwen and GLM, in one table.",
              "og_title": "Prompt caching by model: minimums, prices and lifetimes", "url": pcurl,
              "jsonld": jsonld([{"@type": "TechArticle", "headline": "Prompt caching by model: minimum tokens, cache prices and how long the cache lasts",
                                 "url": pcurl, "datePublished": "2026-12-03", "dateModified": "2026-12-03",
                                 "author": author_ld(site), "publisher": {"@id": domain + "/#org"}}])}
    (out / "guides" / "prompt-caching-by-model").mkdir(parents=True)
    (out / "guides" / "prompt-caching-by-model" / "index.html").write_text(
        env.get_template("guide-caching-table.html").render(
            **{**common, "site": tagged("guide"), "calc": False}, page=pcpage, posts=POSTS,
            bs={m["slug"]: m for m in models}))

    # ---- guide: SayGM with Hermes Agent (screenshots live in data/guide_images.json as base64) ----
    hurl = domain + "/guides/saygm-hermes-agent/"
    hpage = {"title": "How to Use SayGM with Hermes Agent (Setup + Screenshots)",
             "description": "Add SayGM as a custom endpoint in Hermes Agent: the exact settings, a working test and real screenshots. Claude at about half OpenRouter's price.",
             "og_title": "How to use SayGM with Hermes Agent", "url": hurl,
             "jsonld": jsonld([{"@type": "Article", "headline": "How to use SayGM with Hermes Agent", "url": hurl,
                                "mainEntityOfPage": hurl, "image": domain + "/og.png",
                                "datePublished": "2026-11-29", "dateModified": "2026-11-29",
                                "author": author_ld(site), "publisher": {"@id": domain + "/#org"}},
                               {"@type": "HowTo", "name": "How to use SayGM with Hermes Agent", "url": hurl,
                                "datePublished": "2026-11-29", "dateModified": "2026-11-29",
                                "author": author_ld(site), "publisher": {"@id": domain + "/#org"}}])}
    hdir = out / "guides" / "saygm-hermes-agent"
    (hdir / "img").mkdir(parents=True)
    for name, b64 in json.loads((ROOT / "data" / "guide_images.json").read_text()).items():
        (hdir / "img" / name).write_bytes(base64.b64decode(b64))
    (hdir / "index.html").write_text(env.get_template("guide-hermes.html").render(
        **{**common, "site": tagged("guide"), "calc": False}, page=hpage, bs={m["slug"]: m for m in models}))

    # ---- guides index ----

    # ---- price index: daily basket snapshots recorded by update_prices.py ----
    pxurl = domain + "/price-index/"
    hist = {}
    hist_path = ROOT / "data" / "price-history.json"
    if hist_path.exists():
        try:
            hist = json.loads(hist_path.read_text())
        except Exception:
            hist = {}
    if hist:
        dates = sorted(hist)
        # The basket is the models in the first snapshot. Models added to the site later are recorded
        # but left out, so a new model never moves the index.
        basket = set(hist[dates[0]])
        hist = {d: {k: v for k, v in hist[d].items() if k in basket} for d in dates}
        routes = ("list", "or", "sg")
        totals = {r: [round(sum(v[r] for v in hist[d].values()), 2) for d in dates] for r in routes}
        first, last = hist[dates[0]], hist[dates[-1]]
        def pct(new, old):
            return f"{(new / old - 1) * 100:+.1f}%" if old else ""
        def svg_chart(dates, totals):
            if len(dates) < 2:
                return ""
            all_v = [v for r in routes for v in totals[r]]
            lo, hi = min(all_v) * 0.97, max(all_v) * 1.03
            W, H, P = 860, 260, 34
            x = lambda i: P + i * (W - 2 * P) / (len(dates) - 1)
            y = lambda v: H - P - (v - lo) * (H - 2 * P) / (hi - lo)
            colors = {"list": "var(--mute)", "or": "var(--or)", "sg": "var(--acc)"}
            lines = ""
            for r in routes:
                pts = " ".join(f"{x(i):.1f},{y(v):.1f}" for i, v in enumerate(totals[r]))
                lines += (f'<polyline fill="none" stroke="{colors[r]}" stroke-width="2.5" '
                          f'stroke-linejoin="round" stroke-linecap="round" points="{pts}"/>')
                for i, v in enumerate(totals[r]):
                    lines += f'<circle cx="{x(i):.1f}" cy="{y(v):.1f}" r="3" fill="{colors[r]}"><title>{dates[i]}: ${v:,.2f}</title></circle>'
            grid = ""
            for g in range(5):
                gv = lo + (hi - lo) * g / 4
                gy = y(gv)
                grid += (f'<line x1="{P}" y1="{gy:.1f}" x2="{W-P}" y2="{gy:.1f}" stroke="var(--rule)" stroke-dasharray="2 4"/>'
                         f'<text x="{P-6}" y="{gy+4:.1f}" text-anchor="end" font-size="11" fill="var(--mute)">${gv:,.0f}</text>')
            labels = (f'<text x="{P}" y="{H-8}" font-size="11" fill="var(--mute)">{dates[0]}</text>'
                      f'<text x="{W-P}" y="{H-8}" text-anchor="end" font-size="11" fill="var(--mute)">{dates[-1]}</text>')
            return (f'<svg viewBox="0 0 {W} {H}" width="100%" role="img" aria-label="Basket cost per route per day" '
                    f'style="max-width:{W}px">{grid}{labels}{lines}</svg>')
        idx = {
            "n_models": len(last), "n_days": len(dates), "start": dates[0],
            "today": {"list": money(totals["list"][-1]), "or": money(totals["or"][-1]), "sg": money(totals["sg"][-1]),
                      "list_d": "" if len(dates) < 2 else pct(totals["list"][-1], totals["list"][0]),
                      "or_d": "" if len(dates) < 2 else pct(totals["or"][-1], totals["or"][0]),
                      "sg_d": "" if len(dates) < 2 else pct(totals["sg"][-1], totals["sg"][0])},
            "rows": [{"slug": slug, "name": by_slug[slug]["name"],
                      "list": money(last[slug]["list"]), "or": money(last[slug]["or"]), "sg": money(last[slug]["sg"]),
                      "move": (None if len(dates) < 2 else round((last[slug]["sg"] / first[slug]["sg"] - 1) * 100))}
                     for slug in sorted(last, key=lambda k: by_slug.get(k, {}).get("name", k)) if slug in by_slug],
            "svg": svg_chart(dates, totals),
        }
        for r in idx["rows"]:
            r["down"] = r["move"] is not None and r["move"] < 0
            r["move"] = "" if r["move"] is None else f"{r['move']:+.1f}%"
        pxpage = {"title": "AI API Price Index: Same LLM Workload, Tracked Daily",
                  "description": f"A fixed basket of {len(idx['rows'])} models and a fixed 10M+2M token workload, priced daily at list, on OpenRouter and on SayGM. One snapshot a day, no backfill.",
                  "og_title": "The AI API price index", "url": pxurl,
                  "jsonld": jsonld([{"@type": "WebPage", "name": "AI API price index", "url": pxurl,
                                     "dateModified": data["checked"], "publisher": {"@id": domain + "/#org"}},
                                    {"@type": "Dataset", "name": "LessPerToken AI API Price Index",
                                     "description": f"Daily USD cost of a fixed 10M input + 2M output token workload across {len(last)} LLM APIs at maker list price, OpenRouter and SayGM.",
                                     "url": pxurl, "creator": {"@id": domain + "/#org"},
                                     "temporalCoverage": f"{dates[0]}/{dates[-1]}",
                                     "license": domain + "/terms/",
                                     "isAccessibleForFree": True,
                                     "distribution": [
                                         {"@type": "DataDownload", "encodingFormat": "application/json", "contentUrl": domain + "/price-history.json"},
                                         {"@type": "DataDownload", "encodingFormat": "application/json", "contentUrl": domain + "/prices.json"}]}])}
        (out / "price-index").mkdir(parents=True)
        (out / "price-index" / "index.html").write_text(env.get_template("price-index.html").render(
            **{**common, "site": tagged("home"), "calc": False}, page=pxpage, idx=idx))
        (out / "price-history.json").write_text(hist_path.read_text())
    else:
        pxurl = None

    giurl = domain + "/guides/"
    guides = [
        {"url": base + "/ai-prompt-cost-in-history/", "title": "What would an AI prompt cost in ancient Rome?",
         "blurb": "Price any prompt as a Roman scribe's fee, days of a medieval copyist's work or an 1866 telegram, next to today's AI price."},
        {"url": base + "/guides/eu-data-residency-llm-api/", "title": "EU data residency for Claude, GPT and Gemini APIs",
         "blurb": "Which routes keep prompts in the EU (Bedrock, Vertex AI, OpenAI EU projects, gateways), what it costs, and when GDPR needs it."},
        {"url": base + "/guides/claude-api-key/", "title": "How to get a Claude API key (and what it costs)",
         "blurb": "Create the key in the Claude Console, add the prepaid credits it needs, use it, keep it safe, and what each request costs."},
        {"url": base + "/guides/save-tokens-claude-code/", "title": "How to save tokens in Claude Code: 12 fixes, biggest savings first",
         "blurb": "Sonnet vs Opus, /clear, warm caches, effort, subagent models, CLAUDE.md, MCP servers and background usage, ranked by how much each saves."},
        {"url": base + "/guides/claude-code-subagents/", "title": "Claude Code subagents: how they work, setup and cost",
         "blurb": "The built-in subagents, how to create your own in .claude/agents/, the settings that matter, forks, and what subagents cost."},
        {"url": base + "/guides/claude-code-feedback-drafts/", "title": "Claude Code writing bug reports with your tokens? Feedback drafts explained",
         "blurb": "Claude Code writes bug reports for Anthropic with your tokens. What the viral posts get right and wrong, the real cost, and the off switch."},
        {"url": base + "/guides/claude-code-spend-limit/", "title": "Claude Code \"You've hit your org's monthly spend limit\": how to fix it",
         "blurb": "Which spend limit you hit, who can raise it, when waiting is enough, and the gateway's lowercase version."},
        {"url": base + "/guides/claude-code-429-request-rejected/", "title": "Claude Code \"API Error: Request rejected (429)\": causes and fix",
         "blurb": "Your API key's or cloud project's rate limit, the stray ANTHROPIC_API_KEY trap, and the server-side throttle."},
        {"url": base + "/guides/claude-code-autocompact-400k/", "title": "Claude Code \"autocompacts near 400k tokens instead of 1m\": should you opt out?",
         "blurb": "What the new 400K default saves on 1M-context models, when to keep it, and how /autocompact 1m opts out."},
        {"url": base + "/guides/claude-code-1m-usage-credits/", "title": "Claude Code \"Usage credits required for 1M context\": how to fix it",
         "blurb": "Why [1m] models trigger it, the free fix with /model, which plans include 1M, and what usage credits cost."},
        {"url": base + "/guides/claude-code-prompt-cache-expired/", "title": "Claude Code \"prompt cache has likely expired\": what to do",
         "blurb": "What the notice means, what the next message costs, when to send, /compact or /clear, and how to get a one-hour cache."},
        {"url": base + "/guides/saygm-hermes-agent/", "title": "How to use SayGM with Hermes Agent",
         "blurb": "Add SayGM as a custom endpoint in Hermes, with the exact settings and real screenshots."},
        {"url": base + "/guides/bedrock-prompt-caching-not-working/", "title": "Bedrock prompt caching not working? How to fix it",
         "blurb": "cachePoint vs cache_control, the uncached-history bug, minimums and TTLs for Claude, Ergo and Nova on Bedrock."},
        {"url": base + "/guides/gpt-6-3-astra-cost-caching/", "title": "GPT-6.3 Astra API cost and prompt caching: what changed",
         "blurb": "Same $8 / $40 prices and caching rules as 6.2 Astra. Why bills can still grow, and what Persistent mode costs."},
        {"url": base + "/guides/gpt-6-2-prompt-caching-not-working/", "title": "GPT-6.2 prompt caching not working? Move your instructions",
         "blurb": "Why GPT-6.2 bills the Responses instructions field at full price every call, and the one-line fix."},
        {"url": base + "/guides/prompt-caching-by-model/", "title": "Prompt caching by model: minimums, prices and lifetimes",
         "blurb": "Minimum prompt length, cache read and write prices and cache lifetime for every model we track, in one table."},
        {"url": base + "/guides/claude-prompt-caching-not-working/", "title": "Claude prompt caching not working? 5 causes and fixes",
         "blurb": "Why cache reads stay at zero on OpenRouter, Bedrock or the Anthropic API, how to ask the API why it missed, and the fix for each."},
        {"url": base + "/guides/gemini-4-context-caching-not-working/", "title": "Gemini 4 context caching not working? Explicit caching is gone",
         "blurb": "Why Gemini 4 rejects explicit caches, what the new 12-hour implicit cache changes, and what to do instead."},
        {"url": base + "/guides/claude-code-using-too-many-tokens/", "title": "Claude Code using too many tokens? Check your subagents",
         "blurb": "Why installed agents cost tokens on every request, run on Opus by default, and how to fix both."},
        {"url": base + "/guides/claude-api-429-rate-limit-or-spend-cap/", "title": "Claude API 429 error: rate limit or spend cap?",
         "blurb": "How to tell the two apart from the response, which one a retry fixes, and what to do about each."},
        {"url": base + "/guides/why-is-my-claude-api-bill-so-high/", "title": "Why is my Claude API bill so high?",
         "blurb": "Six usual causes, from resent history to the wrong model, with a worked monthly cost example."},
        {"url": base + "/guides/openrouter-fees-explained/", "title": "OpenRouter fees explained",
         "blurb": "The 5.5% fee, the $0.80 minimum, crypto and Business rates, BYOK, and how to pay less."},
        {"url": base + "/cheapest-claude-api/", "title": "Cheapest Claude API provider, checked daily",
         "blurb": "Every way to buy Claude, from SayGM to AWS Bedrock, priced side by side."},
        {"url": base + "/alternatives/openrouter/", "title": "OpenRouter alternatives compared",
         "blurb": "Six gateways on price, privacy and models, and when to stay on OpenRouter."},
    ]
    gipage = {"title": "Guides: Lower LLM API & Claude Costs | " + site["brand"],
              "description": "Step-by-step guides to cutting LLM API bills: prompt caching on Claude, GPT and Gemini, EU data residency, Claude Code token optimization and gateway setup.",
              "og_title": "LessPerToken guides", "url": giurl,
              "jsonld": jsonld([{"@type": "CollectionPage", "name": "Guides", "url": giurl, "publisher": {"@id": domain + "/#org"}},
                                {"@type": "ItemList", "name": "LessPerToken LLM API cost guides", "numberOfItems": len(guides),
                                 "itemListElement": [{"@type": "ListItem", "position": i + 1, "name": g["title"],
                                                      "url": domain + g["url"][len(base):]} for i, g in enumerate(guides)]}])}
    (out / "guides" / "index.html").write_text(env.get_template("guides.html").render(
        **{**common, "site": tagged("guide"), "calc": False}, page=gipage, guides=guides))

    # ---- free audit request page ----
    qurl = domain + "/audit/"
    qpage = {"title": "Free LLM Cost Audit of Your GitHub Repo | " + site["brand"],
             "description": "Send a public GitHub repo that calls Claude, GPT or Gemini. We read its LLM calls by hand and reply with fixes and what each saves per month. Free.",
             "og_title": "Free LLM cost audit of your repo", "url": qurl,
             "jsonld": jsonld([{"@type": "WebPage", "name": "Free LLM cost audit", "url": qurl,
                                "publisher": {"@id": domain + "/#org"}}])}
    (out / "audit").mkdir()
    (out / "audit" / "index.html").write_text(env.get_template("audit.html").render(
        **{**common, "site": tagged("audit"), "calc": False}, page=qpage, posts=POSTS))

    # ---- alternatives directory: OpenRouter alternatives (example) ----
    if alt:
        or_row = next(r for r in alt["rows"] if r["name"] == "OpenRouter")
        def vs_or(r):
            parts = []
            for m in alt["cols"]:
                j = alt["all"].index(m)
                c, o = r["cells"][j], or_row["cells"][j]
                if c["cost"] is None or o["cost"] is None:
                    continue
                d = round((1 - c["cost"] / o["cost"]) * 100)
                parts.append(f"{m['name']}: " + ("same price" if d == 0 else f"{abs(d)}% {'cheaper' if d > 0 else 'pricier'}"))
            return "; ".join(parts)
        raw = {g["name"]: g for g in alt_raw["gateways"]}
        gws = []
        for r in alt["rows"]:
            if r["name"] == "OpenRouter":
                continue
            src = raw[r["name"]].get("source")
            aff = src in ("saygm", "engy")
            link = {"saygm": "/go/alt-hero/", "engy": "/go/engy-hero/"}.get(src, r["url"])
            gws.append({**r, "id": r["name"].lower().replace(" ", "-"), "affiliate": aff,
                        "url": link, "vs": vs_or(r)})
        gws.sort(key=lambda g: g["name"].lower())
        sg = next(r for r in alt["rows"] if r["name"] == "SayGM")
        j0 = alt["all"].index(alt["cols"][0])
        sg_claude = round((1 - sg["cells"][j0]["cost"] / or_row["cells"][j0]["cost"]) * 100)
        picks = [
            {"need": "Cheapest Claude and GPT", "pick": f"SayGM, {sg_claude}% below OpenRouter on {alt['cols'][0]['name']}"},
            {"need": "Already on AWS", "pick": "Amazon Bedrock, billed to your AWS account"},
            {"need": "EU data residency", "pick": "Requesty, on every plan"},
            {"need": "Open models at high volume", "pick": "DeepInfra, or Engy on Qwen3.8 27B where it is currently cheapest"},
            {"need": "Fine-tuning or dedicated capacity", "pick": "Together AI"},
            {"need": "Image, video and audio too", "pick": "Cheaper Inference or Venice"},
            {"need": "Encrypted open models", "pick": "Venice or SayGM's -tee routes"},
            {"need": "Self-hosted, no gateway fee", "pick": "LiteLLM, open source, with your own provider keys"},
            {"need": "Already deploying on Vercel or Cloudflare", "pick": "Vercel AI Gateway or Cloudflare AI Gateway"},
        ]
        # Pass-through gateways: they don't resell at their own price, so they aren't in the price table.
        # Facts checked 8 Dec 2026 on each provider's pricing page.
        tools = [
            {"id": "cloudflare-ai-gateway", "name": "Cloudflare AI Gateway", "url": "https://developers.cloudflare.com/ai-gateway/reference/pricing/",
             "best": "Teams already on Cloudflare who want logging, caching and rate limits in front of their own keys",
             "pricing": "Core gateway free on every Cloudflare plan with your own provider keys; Unified Billing (Cloudflare's keys, one bill) adds a 5% fee on credits bought. Log storage is billed separately.",
             "how": "Hosted by Cloudflare. Use your own keys, or Unified Billing for OpenAI, Anthropic, Google and Workers AI models.",
             "vs": "Same token price as buying direct. With your own keys, no fee at all; with Unified Billing, 5% versus OpenRouter's 5.5%."},
            {"id": "helicone", "name": "Helicone", "url": "https://www.helicone.ai/pricing",
             "best": "Logging and cost tracking first, routing second",
             "pricing": "Open source and free to self-host. Hosted plans: Hobby, Pro at $79 / month and Team at $799 / month, the paid ones with usage-based overage. The hosted gateway passes model prices through with no markup.",
             "how": "Hosted or self-hosted; one OpenAI-compatible endpoint for 100+ models, with failover and caching.",
             "vs": "No token markup, but a monthly plan once you outgrow Hobby."},
            {"id": "litellm", "name": "LiteLLM", "url": "https://www.litellm.ai/pricing",
             "best": "Self-hosting: one OpenAI-style API over 100+ providers, run on your own servers",
             "pricing": "Open source (MIT) and free; you pay your providers directly and run the server yourself. Enterprise licence for SSO and audit logs, priced by gateway capacity, never per token.",
             "how": "Self-hosted proxy or Python SDK, with virtual keys, budgets and spend tracking.",
             "vs": "No fee on tokens, and prompts never leave your infrastructure. The cost is the server and the upkeep."},
            {"id": "portkey", "name": "Portkey (now Prisma AIRS AI Gateway)", "url": "https://portkey.ai/pricing",
             "best": "Production teams that want fallbacks, guardrails and observability across 250+ models",
             "pricing": "Open-source gateway free to self-host. Hosted: free Developer tier (10K logged requests a month), Production $49 / month for 100K requests, then $9 per extra 100K; Enterprise on quote. You pay providers with your own keys.",
             "how": "Hosted or self-hosted. Portkey is now part of Palo Alto Networks as Prisma AIRS AI Gateway.",
             "vs": "No token markup; a flat monthly fee instead of a percentage."},
            {"id": "vercel-ai-gateway", "name": "Vercel AI Gateway", "url": "https://vercel.com/docs/ai-gateway/pricing",
             "best": "Apps built with the AI SDK or deployed on Vercel",
             "pricing": "Provider list price with no token markup or platform fee, paid from prepaid credits (card processing fees may apply). Free monthly credits on a subset of models. Bring-your-own-key is free with fallback on; optional add-ons cost extra.",
             "how": "Hosted by Vercel; works from any app, not only ones deployed on Vercel.",
             "vs": "Same token price as buying direct, without OpenRouter's 5.5% credit fee."},
        ]
        # Also compared in the top results for "openrouter alternatives" (SERP checked 2026-12-09); facts from each vendor's pages.
        more_gws = [
            {"id": "braintrust-gateway", "best": "Teams that evaluate prompts in Braintrust", "name": "Braintrust Gateway", "url": "https://www.braintrust.dev/pricing",
             "kind": "Gateway on your keys",
             "text": "One endpoint for OpenAI, Anthropic, Google, Bedrock, Vertex AI, Azure and Mistral with your own keys, and every call logged as a trace for Braintrust's evaluations. The gateway is free during beta; the platform has a free Starter plan and Pro at $249 a month. Best if you already evaluate prompts in Braintrust."},
            {"id": "digitalocean", "best": "Apps already on DigitalOcean", "name": "DigitalOcean Serverless Inference", "url": "https://docs.digitalocean.com/products/inference/details/pricing/",
             "kind": "Sells tokens",
             "text": "One OpenAI-compatible API for 70+ models, Claude, GPT and open models included, billed by DigitalOcean at prices that match each provider's published rates. Prepaid. Best if your app already runs on DigitalOcean and you want one bill."},
            {"id": "kong-ai-gateway", "best": "Teams already running Kong", "name": "Kong AI Gateway", "url": "https://developer.konghq.com/ai-gateway/",
             "kind": "Gateway on your keys, self-host",
             "text": "AI plugins for Kong Gateway (open source, Apache 2.0) that route to OpenAI, Anthropic, Gemini, Bedrock, Azure and more, with access control and quotas; managed through Kong Konnect on paid plans. Best for teams already running Kong for their APIs."},
            {"id": "nanogpt", "best": "Light, occasional use without an account", "name": "NanoGPT", "url": "https://nano-gpt.com/pricing",
             "kind": "Sells tokens",
             "text": "Pay-per-prompt access to 600+ text models through one OpenAI-compatible API, with text models at the provider's price, no deposit fee (payment methods can add conversion costs) and no account required. Its optional subscription doesn't cover Claude or GPT. Best for light, occasional use."},
            {"id": "truefoundry", "best": "Enterprise governance and private deployment", "name": "TrueFoundry AI Gateway", "url": "https://www.truefoundry.com/pricing",
             "kind": "Gateway on your keys, self-host",
             "text": "Enterprise gateway with budgets, access control, audit logs and deployment in your own cloud. Developer plan free, Pro $25 per user a month, Enterprise on quote; model costs pass through. Best for companies that need governance before anything else."},
        ]
        open_hosts = [
            ("Groq", "https://groq.com/pricing", "custom chips built for speed; the fastest option on the open models it carries, with a smaller catalogue."),
            ("Fireworks AI", "https://fireworks.ai/pricing", "a broad open-model catalogue on GPUs, with fine-tuning and dedicated deployments."),
            ("Baseten", "https://www.baseten.co/pricing/", "per-token Model APIs plus per-minute dedicated GPUs for your own or fine-tuned models."),
            ("Cerebras", "https://www.cerebras.ai/pricing", "very high tokens per second on a short list of open models."),
        ]
        sg_pct = sg_claude
        ALT_FAQ = [
            ("What is the best OpenRouter alternative?",
             f"It depends on why you're leaving. For the lowest price on Claude and GPT, SayGM is {sg_pct}% below OpenRouter today. To self-host with no fee, LiteLLM. If you're on AWS, Amazon Bedrock. For logging and fallbacks with your own keys, Portkey, Helicone, Vercel AI Gateway or Cloudflare AI Gateway."),
            ("What's cheaper than OpenRouter?",
             f"OpenRouter charges the provider's price plus a 5.5% fee on credit. SayGM sells Claude and GPT below list, {sg_pct}% under OpenRouter on {alt['cols'][0]['name']} today. Gateways that pass prices through with your own keys (LiteLLM, Vercel AI Gateway, Cloudflare AI Gateway) save the 5.5%. On some open models, OpenRouter's cheapest provider is still the lowest price."),
            ("Is there a free OpenRouter alternative?",
             "LiteLLM is open source and free to self-host, and Cloudflare AI Gateway's core features are free with your own provider keys. You still pay the model providers for tokens. Vercel AI Gateway gives free monthly credits on a subset of models."),
            ("How do I switch from OpenRouter to another gateway?",
             "Most alternatives are OpenAI-compatible, so you change the base URL and the API key, then map model IDs (OpenRouter uses names like anthropic/claude-sonnet-5.5; other gateways often use bare names). Before switching production traffic, check that prompt caching, structured outputs, tool calls and usage reporting behave the same on a few real requests."),
            ("What is the best OpenRouter alternative for open models?",
             "For the lowest price, DeepInfra or Together AI; for speed, Groq or Cerebras; for fine-tuning and dedicated deployments, Fireworks AI or Baseten. OpenRouter itself often has the cheapest provider for a given open model, so compare per model."),
            ("Is OpenRouter actually cheaper than going direct?",
             "No. OpenRouter passes through each provider's price and adds a 5.5% fee when you buy credit, so going direct is slightly cheaper. OpenRouter's value is one key for 600+ models, fallbacks and free models for testing."),
        ]
        aourl = domain + "/alternatives/openrouter/"
        aopage = {"title": f"Best OpenRouter Alternatives ({data['checked'][:4]}): {len(gws) + len(tools) + len(more_gws)} Gateways Compared",
                  "description": "OpenRouter alternatives compared on price, privacy and fees: SayGM, LiteLLM, Portkey, Vercel, Cloudflare, Bedrock, Requesty and more. Prices updated daily.",
                  "og_title": "OpenRouter alternatives compared", "url": aourl,
                  "jsonld": jsonld([{"@type": "WebPage", "name": "OpenRouter alternatives", "url": aourl,
                                     "dateModified": data["checked"], "publisher": {"@id": domain + "/#org"}},
                                    faq_ld([{"q": q, "a": a} for q, a in ALT_FAQ])])}
        (out / "alternatives" / "openrouter").mkdir(parents=True)
        (out / "alternatives" / "openrouter" / "index.html").write_text(env.get_template("alt-openrouter.html").render(
            **{**common, "site": tagged("alt"), "calc": False}, page=aopage, alt=alt, gws=gws, picks=picks, or_wins=or_wins, tools=tools, more_gws=more_gws, open_hosts=open_hosts, faq=ALT_FAQ))
        aiurl = domain + "/alternatives/"
        aipage = {"title": "AI API & Gateway Alternatives: Live Prices Updated Daily",
                  "description": "Compare LLM API gateways, big clouds and direct providers on identical workloads. Live per-token prices, privacy trade-offs and fees, updated twice daily.",
                  "og_title": "Alternatives to AI APIs and gateways", "url": aiurl,
                  "jsonld": jsonld([{"@type": "CollectionPage", "name": "Alternatives to AI APIs and tools", "url": aiurl,
                                     "publisher": {"@id": domain + "/#org"}}])}
        (out / "alternatives" / "index.html").write_text(env.get_template("alternatives.html").render(
            **{**common, "site": tagged("alt"), "calc": False}, page=aipage, alt=alt, n_or=len(gws), save_pct=sg_claude, save_model=alt["cols"][0]["name"]))

    # ---- balanced head-to-head page: /saygm-vs-openrouter/ ----
    svo_url = domain + "/saygm-vs-openrouter/"
    sg_wins_svo = sum(1 for m in models if m["cheaper"])
    or_wins_svo = sum(1 for m in models if not m["cheaper"] and m["save"] != 0)
    svo_faq = [
        faq_item("Is SayGM cheaper than OpenRouter?",
                 f"Across the {len(models)} models we track daily, SayGM is currently cheaper on {sg_wins_svo} models (primarily Claude, GPT and Gemini) and OpenRouter's cheapest active provider is cheaper on {or_wins_svo} open models after its 5.5% credit fee."),
        faq_item("When is OpenRouter better than SayGM?",
                 "OpenRouter is the stronger fit when you want 600+ models under one key, free models for prototyping, automatic host fallbacks, zero-data-retention provider filters, or lower prices on open models where its cheapest hosts beat SayGM."),
        faq_item("When is buying direct or via a big cloud better than either gateway?",
                 "Direct APIs (Anthropic, OpenAI, Google) and clouds (AWS Bedrock, Google Vertex AI, Azure) are better when you need guaranteed EU data residency, enterprise DPAs/SLAs, committed cloud-spend drawdown, or 50%-off Batch APIs for async jobs."),
        faq_item("Do you earn money from SayGM or OpenRouter?",
                 "SayGM links on this site are affiliate links and earn us a commission at no extra cost to you. We have no commercial relationship with OpenRouter. Rankings and table highlights always follow the live published prices."),
    ]
    svo_page = {
        "title": f"SayGM vs OpenRouter ({data['checked'][:4]}): Live Prices, Fees & Trade-offs",
        "description": f"Side-by-side comparison of SayGM vs OpenRouter across {len(models)} models: live prices, OpenRouter's 5.5% fee, caching, privacy and when to pick each.",
        "og_title": "SayGM vs OpenRouter: live prices, fees and trade-offs",
        "url": svo_url,
        "jsonld": jsonld([
            {"@type": "Article", "headline": "SayGM vs OpenRouter: live prices, fees and trade-offs",
             "url": svo_url, "datePublished": "2026-12-18", "dateModified": data["checked"],
             "author": author_ld(site), "publisher": {"@id": domain + "/#org"},
             "image": domain + "/og.png", "mainEntityOfPage": svo_url},
            {"@type": "BreadcrumbList", "itemListElement": [
                {"@type": "ListItem", "position": 1, "name": site["brand"], "item": domain + "/"},
                {"@type": "ListItem", "position": 2, "name": "Alternatives", "item": domain + "/alternatives/"},
                {"@type": "ListItem", "position": 3, "name": "SayGM vs OpenRouter"}]},
            faq_ld(svo_faq)]),
    }
    (out / "saygm-vs-openrouter").mkdir()
    (out / "saygm-vs-openrouter" / "index.html").write_text(env.get_template("saygm-vs-openrouter.html").render(
        **{**common, "site": tagged("alt"), "calc": False}, page=svo_page, sg_wins=sg_wins_svo, or_wins_n=or_wins_svo,
        or_wins=or_wins, bench_rows=brows, faq=svo_faq))

    # ---- /go/ links: one tiny page per button, so analytics counts clicks per placement ----
    spots = ["hero", "switch", "calc", "footer", "toc", "table", "menu"]
    go_tpl = ('<!DOCTYPE html><html lang="en"><head><meta charset="utf-8"><meta name="robots" content="noindex,nofollow">'
              '<meta name="viewport" content="width=device-width,initial-scale=1"><title>Opening {name}</title>'
              '<meta http-equiv="refresh" content="3;url={u}"></head>'
              '<body style="font:18px/1.5 system-ui,sans-serif;padding:48px 24px;text-align:center">'
              '<p>Opening {name}…</p><p><a href="{u}" rel="sponsored nofollow">Continue to {name}</a></p>'
              '<script>addEventListener("load",function(){{setTimeout(function(){{location.replace("{u}")}},400)}})</script>'
              '</body></html>')
    for gop, key in {**go_ref, "engy": "engy", "engy-model": "engy", "engy-home": "engy", "engy-llm": "engy", "engy-gpt": "engy", "engy-gemini": "engy", "engy-deepseek": "engy", "engy-kimi": "engy", "engy-glm": "engy", "engy-qwen": "engy"}.items():
        u = html.escape(refs.get(key, site["referral_url"]), quote=True)
        name = "Engy" if key == "engy" else "SayGM"
        for spot in spots:
            d = out / "go" / f"{gop}-{spot}"
            d.mkdir(parents=True)
            (d / "index.html").write_text(go_tpl.format(u=u, name=name))

    for gop, name, key in (("mcp", "SayGM", "site"), ("engy-mcp", "Engy", "engy"), ("action", "SayGM", "site"), ("skill", "SayGM", "skill")):
        d = out / "go" / f"{gop}-tool"
        d.mkdir(parents=True)
        (d / "index.html").write_text(go_tpl.format(u=html.escape(refs.get(key, site["referral_url"]), quote=True), name=name))

    # ---- sitemap, robots, static files ----
    urls = ([domain + "/"] + [f"{domain}/models/{m['slug']}/" for m in models]
            + [domain + "/blog/"] + [p["url"] for p in POSTS] + legal_urls + new_guide_urls + [surl, aurl, qurl, curl, clurl, purl, ccc_url, gurl, g4url, ccurl, pcurl, gpurl, brurl, ceurl, fdurl, saurl, sturl, akurl, euurl] + fam_urls
            + ([domain + "/alternatives/", domain + "/alternatives/openrouter/"] if alt else []) + [svo_url, hurl, giurl, c429url, cburl, orurl, mcp_url, check_url, hist_url, pchurl, curl_] + ([pxurl] if pxurl else []))
    # lastmod: price-driven pages (home, models, comparisons) follow the daily price check.
    # Static pages carry the date they last changed; bump it here when you edit one
    # (CI checkouts are shallow, so git dates aren't available at build time).
    lastmod = {**{u: "2026-12-10" for u in legal_urls}, **{u: GUIDE_DAYS.get(u.rstrip("/").rsplit("/", 1)[-1], "2026-12-12") for u in new_guide_urls}, surl: "2026-12-10", aurl: "2026-11-26", qurl: "2026-11-28",
               gurl: "2026-12-12", g4url: "2026-12-12", ceurl: "2026-12-12", fdurl: "2026-12-12", saurl: "2026-12-08", sturl: "2026-12-08", akurl: "2026-12-09", euurl: "2026-12-09", ccurl: "2026-11-30", brurl: "2026-12-04",
               gpurl: "2026-12-14", hurl: "2026-11-29", mcp_url: "2026-12-13", check_url: "2026-12-14", hist_url: "2026-12-14", pcurl: "2026-12-03", pchurl: data["checked"], curl_: "2026-12-15",
               c429url: "2026-12-06", cburl: "2026-12-06", orurl: "2026-12-06",
               domain + "/blog/": max(x["date"] for x in POSTS)}
    lastmod.update({x["url"]: x["date"] for x in POSTS})
    lastmod[giurl] = max(lastmod[u] for u in (*new_guide_urls, gurl, g4url, ccurl, brurl, ceurl, fdurl, saurl, sturl, akurl, euurl, gpurl, hurl, c429url, cburl, orurl))
    (out / "sitemap.xml").write_text('<?xml version="1.0" encoding="UTF-8"?>\n<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">\n' +
        "".join(f"  <url><loc>{u}</loc><lastmod>{lastmod.get(u, data['checked'])}</lastmod></url>\n" for u in urls) + "</urlset>\n")
    # One modified date per page: the sitemap's lastmod also goes into article:modified_time and every
    # JSON-LD dateModified on that page, so search engines and assistants never see two different dates.
    for u in urls:
        when = lastmod.get(u, data["checked"])
        f = out / u[len(domain):].lstrip("/") / "index.html"
        if not f.exists():
            continue
        h = f.read_text()
        h2 = re.sub(r'(<meta property="article:modified_time" content=")[^"]*', lambda x: x.group(1) + when, h)
        h2 = re.sub(r'("dateModified": ")[^"]*', lambda x: x.group(1) + when, h2)
        if h2 != h:
            f.write_text(h2)

    # ---- llms.txt: a plain map of the site for AI agents (llmstxt.org format) ----
    def absu(u):
        return u if u.startswith("http") else domain + u[len(base):]
    L = [f"# {site['brand']}", "",
         "> Daily-checked prices for Claude, GPT, Gemini and open models on list price, OpenRouter, the big clouds, "
         "SayGM and Engy, plus guides to cutting LLM API costs. Every page also has a Markdown copy at "
         "<page>/index.md, or send Accept: text/markdown.", "",
         f"Prices last checked {checked_human}. LessPerToken independently compares direct APIs, big clouds and gateways using daily published prices, "
         "and earns an affiliate commission on SayGM and Engy links without altering rankings.", "",
         "## Data and tools",
         f"- [MCP server]({mcp_url}): remote MCP endpoint at {domain}/mcp with tools list_models, get_model_prices, estimate_cost, get_price_changes and find_cheapest",
         f"- [prices.json]({domain}/prices.json): every model and route as JSON, USD per 1M tokens",
         f"- [LLM cost check]({check_url}): instant scan of a public GitHub repo for wasted LLM tokens",
         f"- [AI prompt cost in history]({hist_url}): any prompt priced as a Roman scribe's fee, a monk's days of work and an 1866 telegram",
         "- [LLM Cost Check GitHub Action](https://github.com/florijan12/llm-cost-check): the same checks on every pull request, in your own CI", "",
         "## Prices",
         f"- [LLM API price comparison]({domain}/): every tracked model on every route, per million tokens",
         f"- [Claude API pricing]({domain}/claude-api-pricing/): Anthropic list prices, caching, batch, fast mode",
         f"- [Claude Code pricing]({ccc_url}): plans vs API, cost per day, calculator",
         f"- [Cheapest LLM API]({domain}/cheapest-llm-api/): every model ranked by cost per request on its cheapest route",
         f"- [Cheapest Claude API]({domain}/cheapest-claude-api/): every Claude route compared daily",
         f"- [AI API price index]({domain}/price-index/): one fixed workload priced daily",
         f"- [LLM API price changes]({pchurl}): daily log of every price change we track",
         f"- [SayGM vs OpenRouter]({svo_url}): balanced side-by-side comparison across all tracked models",
         f"- [OpenRouter alternatives]({domain}/alternatives/openrouter/)", "",
         "## Models"]
    L += [f"- [{m['name']} API pricing]({domain}/models/{m['slug']}/)" for m in models]
    L += ["", "## Guides"] + [f"- [{g['title']}]({absu(g['url'])}): {g['blurb']}" for g in guides]
    L += ["", "## Blog"] + [f"- [{p['title']}]({p['url']})" for p in POSTS]
    L += ["", "## Optional",
          f"- [Free LLM cost audit skill]({domain}/skill/)",
          f"- [Free cost audit of your repo]({domain}/audit/)",
          f"- [About]({domain}/about/)",
          f"- [Contact]({domain}/contact/)",
          f"- [Privacy policy]({domain}/privacy/)",
          f"- [Terms of use]({domain}/terms/)", ""]
    (out / "llms.txt").write_text("\n".join(L))

    (out / "robots.txt").write_text(f"User-agent: *\nContent-Signal: search=yes, ai-input=yes, ai-train=yes\nAllow: /\nDisallow: /go/\nDisallow: /stats/\nSitemap: {domain}/sitemap.xml\n")
    # Search index for the header command menu (⌘K): every page's title and kind, fetched on first open.
    def kind_of(path):
        for pre, k in (("/models/", "Model"), ("/guides/", "Guide"), ("/blog/", "Post"), ("/alternatives/", "Compare")):
            if path.startswith(pre) and path != pre:
                return k
        return "Page"
    index = []
    mnames = {m["slug"]: m["name"] for m in models}
    for u in urls:
        path = u[len(domain):] or "/"
        f = out / path.strip("/") / "index.html" if path != "/" else out / "index.html"
        if not f.exists() or path.startswith(("/stats", "/go/")):
            continue
        h = f.read_text()
        t = re.search(r"<title>(.*?)</title>", h, re.S)
        t = html.unescape(t.group(1)).split(" | ")[0].strip() if t else path
        mslug = path.strip("/").split("/")[-1]
        if path.startswith("/models/") and mslug in mnames:
            t = mnames[mslug]
        index.append({"t": t, "u": base + path, "k": kind_of(path)})
    order = {"Page": 0, "Model": 1, "Guide": 2, "Compare": 3, "Post": 4}
    index.sort(key=lambda e: (order[e["k"]], e["t"].lower()))
    (out / "search.json").write_text(json.dumps(index, ensure_ascii=False, separators=(",", ":")))
    md_pages = md.build_all(out, domain)  # Markdown copies for AI agents, served by worker.js
    for f in (ROOT / "static").iterdir():
        if f.is_dir():
            shutil.copytree(f, out / f.name, dirs_exist_ok=True)
        else:
            shutil.copy(f, out / f.name)
    print(f"Built {len(urls)} pages into {out}, {md_pages} Markdown copies")


if __name__ == "__main__":
    main()
