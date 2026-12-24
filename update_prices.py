#!/usr/bin/env python3
"""Refresh SayGM and OpenRouter prices in data/models.json.

  python update_prices.py --list      # show model IDs on both gateways that match ours
  python update_prices.py --inspect   # print one raw SayGM model entry (to check field names)
  python update_prices.py             # update prices, set today's date
  python update_prices.py --dry-run   # show changes without writing

Set SAYGM_API_KEY if SayGM's /v1/models asks for a key. OpenRouter's list is public.
Prices that move by more than 60% are held as a safety check: that model keeps its last
confirmed prices (labelled with their date on the site) and the rest still update.
Pass --force to accept every move.

Known list-price changes (an introductory price ending, say) go in a model's "list_schedule":
[{"from": "YYYY-MM-DD", "list": {...}, "note": "..."}]. On or after that date the run swaps in
the new list price, records {"repriced": {"on", "ratio"}}, and for the next 21 days accepts gateway
and cloud moves within 30% of that ratio without --force, so the expected jump isn't held.
"""
import argparse, datetime as dt, json, os, pathlib, re, sys, time, urllib.request

ROOT = pathlib.Path(__file__).parent
DATA = ROOT / "data/models.json"
HIST = ROOT / "data/price-history.json"
ALT = ROOT / "data/alternatives.json"
MIX_IN, MIX_OUT = 10, 2  # millions of tokens: the 5:1 workload used across the site
SAYGM_URL = "https://api.saygm.com/v1/models"
OPENROUTER_URL = "https://openrouter.ai/api/v1/models"
ENGY_URL = "https://api.engy.ai/v1/models"
CI_URL = "https://api.cheaperinference.com/public/models"

IN_KEYS = ("prompt", "input", "input_price", "prompt_price", "input_per_million")
OUT_KEYS = ("completion", "output", "output_price", "completion_price", "output_per_million")
CACHE_KEYS = ("input_cache_read", "cached_input", "cache_read", "input_cached", "cached_prompt")


def get_json(url, key=None, retries=3):
    """Fetch JSON with retries: GitHub runners sometimes hit transient SSL EOF/reset errors."""
    last = None
    for attempt in range(retries):
        req = urllib.request.Request(url, headers={"User-Agent": "lesspertoken/1.0", "Accept": "application/json"})
        if key:
            req.add_header("Authorization", f"Bearer {key}")
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except Exception as ex:
            last = ex
            if attempt < retries - 1:
                time.sleep(3 * (attempt + 1))
    raise last


def per_million(v):
    """Accept per-token or per-million numbers/strings and return USD per 1M tokens."""
    if v is None or v == "":
        return None
    v = float(v)
    if v < 0:
        return None
    return round(v * 1_000_000, 6) if v < 1e-4 else round(v, 6)


def find_prices(obj, depth=0):
    """Find the first dict (breadth-first) that has an input-like and an output-like key."""
    if depth > 4 or not isinstance(obj, dict):
        return None
    pick = lambda keys: next((obj[k] for k in keys if k in obj), None)
    i, o = pick(IN_KEYS), pick(OUT_KEYS)
    if i is not None and o is not None and not isinstance(i, (dict, list)):
        return {"in": per_million(i), "out": per_million(o), "cache": per_million(pick(CACHE_KEYS))}
    for k in ("pricing", "price", "prices", "effective", "saygm", "rates"):
        if isinstance(obj.get(k), dict):
            r = find_prices(obj[k], depth + 1)
            if r:
                return r
    for v in obj.values():
        if isinstance(v, dict):
            r = find_prices(v, depth + 1)
            if r:
                return r
    return None


def saygm_prices(e):
    """SayGM lists prices in nano-dollars per 1M tokens under pricing.dimensions."""
    dim = (e.get("pricing") or {}).get("dimensions") or {}
    if "input_per_mtok_ndollars" in dim and "output_per_mtok_ndollars" in dim:
        nd = lambda k: None if dim.get(k) is None else round(dim[k] / 1e9, 6)
        return {"in": nd("input_per_mtok_ndollars"), "out": nd("output_per_mtok_ndollars"),
                "cache": nd("cache_read_per_mtok_ndollars")}
    return find_prices(e)


def or_cheapest(model_id):
    """Cheapest OpenRouter provider for an open model, from the per-provider endpoints list.

    The summary price in /models is not always the cheapest provider, so for open models we
    read every endpoint and pick the one with the lowest cost for a 10M in + 2M out month.
    Listed endpoint prices already include any provider discount."""
    d = get_json(f"https://openrouter.ai/api/v1/models/{model_id}/endpoints").get("data") or {}
    best = None
    for ep in d.get("endpoints") or []:
        pr = ep.get("pricing") or {}
        if ep.get("status") is not None and ep["status"] < 0:
            print(f"  skipped {ep.get('provider_name')}: status {ep['status']}")
            continue  # provider currently down
        disc = float(pr.get("discount") or 0)  # informational only
        f = lambda k: None if pr.get(k) in (None, "") else round(float(pr[k]) * 1e6, 6)
        i, o = f("prompt"), f("completion")
        if not i or not o:
            continue
        cost = 10 * i + 2 * o
        if best is None or cost < best[0]:
            best = (cost, {"in": i, "out": o, "cache": f("input_cache_read"),
                           "provider": f"{ep.get('provider_name') or ep.get('name')}" + (f" ({disc:.0%} off)" if disc else "")})
    return best[1] if best else None


# Big clouds, read from the same OpenRouter endpoints list. OpenRouter passes each cloud's own
# list price through, so this is what you pay buying direct from that cloud (spot-checked against
# the AWS Bedrock and Google Vertex AI pricing pages). Standard tier only: flex, priority, fast and
# batch endpoints are skipped. Status is ignored on purpose: it is OpenRouter's connection to the
# cloud, not the cloud's price.
CLOUDS = {"aws": ("amazon-bedrock",), "google": ("google-vertex",), "azure": ("azure",)}
# Inference hosts that also sell direct, read from the same list for the OpenRouter-alternatives
# page. Like the clouds, OpenRouter passes their own price through (spot-checked 2 Dec 2026:
# DeepInfra and Together on Kimi K3 match their pricing pages).
HOSTS = {"deepinfra": ("deepinfra",), "together": ("together",)}
NOT_STANDARD = ("flex", "priority", "fast", "ultrafast", "batch", "spot")


def endpoint_prices(model_id):
    """Cheapest standard-tier endpoint per big cloud and per tracked host: (clouds, hosts)."""
    d = get_json(f"https://openrouter.ai/api/v1/models/{model_id}/endpoints").get("data") or {}
    clouds, hosts = {}, {}
    for ep in d.get("endpoints") or []:
        tag = (ep.get("tag") or "").lower()
        parts = tag.split("/")
        if any(p in NOT_STANDARD for p in parts[1:]):
            continue
        cloud = next((c for c, pre in CLOUDS.items() if parts[0] in pre), None)
        host = next((h for h, pre in HOSTS.items() if parts[0] in pre), None)
        if not cloud and not host:
            continue
        pr = ep.get("pricing") or {}
        f = lambda k: None if pr.get(k) in (None, "") else round(float(pr[k]) * 1e6, 6)
        i, o = f("prompt"), f("completion")
        if not i or not o:
            continue
        if cloud:
            region = parts[1] if len(parts) > 1 else "global"
            target, key, row = clouds, cloud, {"in": i, "out": o, "cache": f("input_cache_read"), "region": region}
        else:
            target, key, row = hosts, host, {"in": i, "out": o, "cache": f("input_cache_read")}
        cur = target.get(key)
        if cur is None or 5 * i + o < 5 * cur["in"] + cur["out"]:
            target[key] = row
    return clouds, hosts


def items(payload):
    return payload.get("data", payload if isinstance(payload, list) else [])


def norm(s):
    return re.sub(r"[^a-z0-9]", "", s.lower())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--inspect", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--force", action="store_true")
    a = ap.parse_args()

    data = json.loads(DATA.read_text())
    sg = items(get_json(SAYGM_URL, os.environ.get("SAYGM_API_KEY")))
    orr = items(get_json(OPENROUTER_URL))
    sg_by = {m.get("id"): m for m in sg}
    or_by = {m.get("id"): m for m in orr}
    eng = items(get_json(ENGY_URL))
    en_by = {m.get("id"): m for m in eng}

    if a.inspect:
        print(json.dumps(sg[0] if sg else {}, indent=2))
        return
    if a.list:
        for m in data["models"]:
            key = norm(m["name"])
            sgm = [i for i in sg_by if i and key in norm(i)]
            orm = [i for i in or_by if i and key in norm(i.split("/")[-1])]
            print(f"{m['name']}\n  ours:       saygm={m['saygm_id']}  openrouter={m['openrouter_id']}\n  SayGM has:  {sgm or '-'}\n  OpenRouter: {orm or '-'}")
        return

    changed, warnings, problems = [], [], []
    today = dt.date.today().isoformat()

    # Scheduled list-price changes, applied first so the gateway checks below know about them.
    for m in data["models"]:
        due = [e for e in m.get("list_schedule", []) if e["from"] <= today]
        for e in sorted(due, key=lambda e: e["from"]):
            old_list = m["list"]
            ratio = e["list"]["in"] / old_list["in"] if old_list.get("in") else 1.0
            changed.append(f"{m['name']} list: {old_list} -> {e['list']} (scheduled from {e['from']})")
            m["list"] = e["list"]
            if e.get("note"):
                m["note"] = e["note"]
            m["repriced"] = {"on": e["from"], "ratio": round(ratio, 4)}
        if due:
            m["list_schedule"] = [e for e in m["list_schedule"] if e["from"] > today]
            if not m["list_schedule"]:
                del m["list_schedule"]

    def expected(m, ov, nv):
        """True when a big move matches a list-price change made in the last 21 days."""
        r = m.get("repriced")
        if not r or not ov:
            return False
        age = (dt.date.fromisoformat(today) - dt.date.fromisoformat(r["on"])).days
        return 0 <= age <= 21 and 0.7 * r["ratio"] <= nv / ov <= 1.3 * r["ratio"]

    def apply(m, side, new):
        """Apply one gateway's prices for a model, all or nothing.

        If any price on this side moved more than 60%, none of them change: the model keeps its
        last confirmed prices, labelled with that date on the site, and every other model still updates."""
        if not new or new["in"] is None or new["out"] is None:
            problems.append(f"{m['name']}: no {side} price found in API entry")
            return
        old, held, diffs = m[side], [], []
        for k in ("in", "out", "cache"):
            nv, ov = new.get(k), old.get(k)
            if nv is None or ov == nv:
                continue
            if ov and not a.force and abs(nv - ov) / ov > 0.6 and not expected(m, ov, nv):
                held.append(f"{k} {ov} -> {nv}")
            diffs.append((k, ov, nv))
        conf = f"{side}_checked"
        if held:
            m.setdefault(conf, data["checked"])
            warnings.append(f"{m['name']} {side} held at prices from {m[conf]} ({'; '.join(held)}); check it, then run with --force")
            return
        for k, ov, nv in diffs:
            changed.append(f"{m['name']} {side}.{k}: {ov} -> {nv}")
            old[k] = nv
        if new.get("provider"):
            old["provider"] = new["provider"]
        m[conf] = today

    for m in data["models"]:
        e = sg_by.get(m["saygm_id"])
        if e:
            m["id_verified"] = True
            if e.get("tier"):
                m["tier"] = e["tier"]
            apply(m, "saygm", saygm_prices(e))
        else:
            m["id_verified"] = False
            m.setdefault("saygm_checked", data["checked"])
            warnings.append(f"{m['name']}: SayGM ID '{m['saygm_id']}' not currently listed; kept prices from {m['saygm_checked']}")
        e = or_by.get(m["openrouter_id"])
        if e:
            new = find_prices(e)
            if m["maker"] == "Open models":
                try:
                    cheap = or_cheapest(m["openrouter_id"])
                except Exception as ex:
                    cheap = None
                    problems.append(f"{m['name']}: OpenRouter provider list failed ({ex})")
                if cheap:
                    print(f"{m['name']}: cheapest OpenRouter provider {cheap['provider']} {cheap['in']}/{cheap['out']}")
                    new = cheap
            apply(m, "openrouter", new)
            m["or_estimate"] = False if m["maker"] != "Open models" else m.get("or_estimate", True)
        else:
            problems.append(f"{m['name']}: OpenRouter ID '{m['openrouter_id']}' not found (run --list)")
            continue
        # Engy is an optional third route: a model without an engy_id simply has no row,
        # and a lookup that fails keeps the last known prices (shown with their date).
        # It never blocks the SayGM/OpenRouter refresh above.
        if m.get("engy_id"):
            e = en_by.get(m["engy_id"])
            if e:
                apply(m, "engy", find_prices(e))
            else:
                warnings.append(f"{m['name']}: engy ID '{m['engy_id']}' not found; kept prices from {m.get('engy_checked', 'never')}")

        # Cloud prices are extra information: a failure here keeps the last known cloud prices
        # (shown with their own date) and never blocks the gateway prices above.
        try:
            cl, hs = endpoint_prices(m["openrouter_id"])
        except Exception as ex:
            warnings.append(f"{m['name']}: cloud prices not refreshed ({ex}); kept those from {m.get('clouds_checked', 'never')}")
            continue
        for field, new in (("clouds", cl), ("hosts", hs)):
            old = m.get(field) or {}
            jumps = [f"{c} {old[c]['in']} -> {v['in']}" for c, v in new.items()
                     if c in old and old[c]["in"] and abs(v["in"] - old[c]["in"]) / old[c]["in"] > 0.6
                     and not expected(m, old[c]["in"], v["in"])]
            if jumps and not a.force:
                warnings.append(f"{m['name']} {field} held ({'; '.join(jumps)}); check it, then run with --force")
                continue
            for c in sorted(set(new) | set(old)):
                if new.get(c) != old.get(c):
                    changed.append(f"{m['name']} {field}.{c}: {old.get(c)} -> {new.get(c)}")
            m[field] = new
            m[f"{field}_checked"] = today

    # Cheaper Inference row on the OpenRouter-alternatives page: their public pricing feed is
    # the source for their own rates (they mark them estimated, and they move with capacity).
    # Like the clouds: a feed failure, a missing model or a >60% jump keeps the last confirmed
    # prices (labelled with their date on the site) and never blocks the refresh above.
    alt_out = None
    if ALT.exists():
        try:
            ci_feed = {m.get("id"): m for m in (get_json(CI_URL).get("models") or [])}
        except Exception as ex:
            ci_feed = {}
            warnings.append(f"Cheaper Inference feed not refreshed ({ex}); kept the last confirmed prices")
        if ci_feed:
            alt_raw = json.loads(ALT.read_text())
            gw = next((g for g in alt_raw.get("gateways") or [] if g["name"] == "Cheaper Inference"), None)
            if gw:
                wanted = (("claude-sonnet-5-5", "claude-sonnet-5.5"),
                          ("claude-sonnet-5-6", "claude-sonnet-5.6"),
                          ("claude-opus-5-5", "claude-opus-5.5"),
                          ("claude-opus-5-6", "claude-opus-5.6"),
                          ("claude-haiku-5-5", "claude-haiku-5.5"),
                          ("claude-fable-5-2", "claude-fable-5.2"),
                          ("gpt-6-3-astra", "gpt-6.3-astra"),
                          ("gpt-6-2-astra", "gpt-6.2-astra"),
                          ("gpt-6-2-sol", "gpt-6.2-sol"),
                          ("gemini-helium", "gemini-helium"),
                          ("gemini-4-neon", "gemini-4-neon"),
                          ("gemini-4-hydrogen", "gemini-4-hydrogen"),
                          ("gemini-4-carbon", "gemini-4-carbon"),
                          ("gemini-3-8-flash", "gemini-3.8-flash"),
                          ("deepseek-v4-1-flash", "deepseek-v4.1-flash"),
                          ("deepseek-v4-1-flash-1017", "deepseek-v4.1-flash-1017"),
                          ("glm-5-3-flash", "glm-5.3-flash"),
                          ("qwen3-8-27b", "qwen3.8-27b"),
                          ("kimi-k3", "kimi-k3"),
                          ("kimi-k3-1-pro", "kimi-k3.1-pro"),
                          ("ergo-1-0", "ergo-1.0"))
                updates, held, missing = {}, [], []
                for slug, cid in wanted:
                    e = ci_feed.get(cid)
                    if not e or e.get("input_per_million") in (None, "") or e.get("output_per_million") in (None, ""):
                        missing.append(cid)
                        continue
                    new = [float(e["input_per_million"]), float(e["output_per_million"])]
                    old = gw["prices"].get(slug)
                    if isinstance(old, list) and old[0] and not a.force and abs(new[0] - old[0]) / old[0] > 0.6:
                        held.append(f"{slug} {old} -> {new}")
                    else:
                        updates[slug] = new
                if held or missing:
                    if held:
                        warnings.append(f"Cheaper Inference held ({'; '.join(held)}); check it, then run with --force")
                    for cid in missing:
                        warnings.append(f"Cheaper Inference: '{cid}' not in the feed; kept the last confirmed prices")
                else:
                    for slug, new in updates.items():
                        if gw["prices"].get(slug) != new:
                            changed.append(f"Cheaper Inference {slug}: {gw['prices'].get(slug)} -> {new}")
                        gw["prices"][slug] = new
                    gw.setdefault("own_source", {})["checked"] = today
                    alt_out = alt_raw

    print("\n".join(changed) or "No price changes.")
    if warnings:
        print("\nHELD (kept last confirmed prices, labelled on the site):\n  " + "\n  ".join(warnings))
    if problems:
        # Never stamp today's date on prices we couldn't confirm. Nothing is saved, the run fails,
        # and the live site keeps its previous (honest) date until someone looks.
        print("\nNOT SAVED. These prices could not be confirmed:\n  " + "\n  ".join(problems), file=sys.stderr)
        sys.exit(1)
    if not a.dry_run:
        data["checked"] = today
        data["checked_at"] = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        DATA.write_text(json.dumps(data, indent=2) + "\n")
        print(f"\nSaved {DATA.name}, checked = {data['checked']}")
        # Price-index history: one snapshot per day of the basket's blended costs
        # (10M input + 2M output tokens per model, the site's standard workload).
        # Keyed by date, so the second run of a day simply refines the same entry.
        try:
            hist = json.loads(HIST.read_text()) if HIST.exists() else {}
        except Exception:
            hist = {}
        fee = data.get("openrouter_card_fee") or 0.055
        blend = lambda p: round(MIX_IN * (p.get("in") or 0) + MIX_OUT * (p.get("out") or 0), 4)
        hist[today] = {
            m["slug"]: {"list": blend(m["list"]),
                        "or": round(blend(m["openrouter"]) * (1 + fee), 4),
                        "sg": blend(m["saygm"])}
            for m in data["models"]
            if all(m.get(k) for k in ("list", "openrouter", "saygm"))
        }
        HIST.write_text(json.dumps(hist, indent=1, sort_keys=True) + "\n")
        print(f"Recorded basket snapshot for {today} into {HIST.name}")
        if alt_out is not None:
            ALT.write_text(json.dumps(alt_out, indent=2) + "\n")
            print(f"Updated Cheaper Inference prices in {ALT.name} (checked = {today})")


if __name__ == "__main__":
    main()
