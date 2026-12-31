#!/usr/bin/env python3
"""Tell IndexNow (Bing, Yandex, Seznam, Naver) which pages changed since the last run.

Google does not consume IndexNow; its only bulk path is Search Console, which
needs the property owner's session.

The key lives at static/<key>.txt and is served from https://lesspertoken.com/<key>.txt,
which is what proves ownership to the API.

    python indexnow.py --dry-run   # show what would go out
    python indexnow.py             # submit changed pages, save state
    python indexnow.py --all       # re-submit every page
"""
import argparse
import hashlib
import json
import pathlib
import re
import sys
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).parent
DIST = ROOT / "dist"
HOST = "lesspertoken.com"
KEY_FILE = "6ce15975ebb19fd313b8ab10a41cd270.txt"
ENDPOINT = "https://api.indexnow.org/indexnow"
MAX_PER_REQUEST = 10_000  # IndexNow's documented ceiling


def page_urls():
    """Every page the sitemap lists, mapped to a hash of its built HTML.

    The sitemap is the authority: the build also writes ~190 affiliate redirect
    pages under /go/, which robots.txt disallows and which must never be
    submitted to a search engine.
    """
    sitemap = DIST / "sitemap.xml"
    if not sitemap.exists():
        sys.exit("dist/sitemap.xml is missing: run python build.py first")
    urls = {}
    for loc in re.findall(r"<loc>([^<]+)</loc>", sitemap.read_text()):
        path = loc.split(HOST, 1)[-1].strip("/")
        html = DIST / (f"{path}/index.html" if path else "index.html")
        if html.exists():
            urls[loc] = hashlib.sha256(html.read_bytes()).hexdigest()
    return urls


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", default="data/indexnow-state.json")
    ap.add_argument("--all", action="store_true", help="resubmit every page, changed or not")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    if not DIST.is_dir():
        sys.exit("dist/ is missing: run python build.py first")

    current = page_urls()
    state_path = ROOT / args.state
    previous = {}
    if state_path.exists():
        try:
            previous = json.loads(state_path.read_text()).get("urls") or {}
        except ValueError:
            previous = {}

    changed = [u for u, digest in current.items() if args.all or previous.get(u) != digest]
    if not changed:
        print(f"No page changed since the last submission ({len(current)} pages checked).")
        return

    submitted = changed[:MAX_PER_REQUEST]
    print(f"{len(changed)} changed of {len(current)} pages; submitting {len(submitted)}")
    for url in submitted[:10]:
        print("  ", url)
    if len(submitted) > 10:
        print(f"   … and {len(submitted) - 10} more")

    if args.dry_run:
        print("Dry run: nothing sent.")
        return

    payload = {
        "host": HOST,
        "key": pathlib.Path(KEY_FILE).stem,
        "keyLocation": f"https://{HOST}/{KEY_FILE}",
        "urlList": submitted,
    }
    request = urllib.request.Request(
        ENDPOINT,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            print(f"IndexNow accepted the submission: HTTP {response.status} {response.reason}")
    except urllib.error.HTTPError as error:
        body = error.read().decode(errors="replace")[:400]
        print(f"IndexNow rejected it: HTTP {error.code} {error.reason}: {body}", file=sys.stderr)
        if error.code in (403, 422):
            print("403/422 usually means the key file is not live at keyLocation.", file=sys.stderr)
        sys.exit(1)

    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(
        json.dumps(
            {
                "note": "Hash of every built page at the last successful IndexNow submission.",
                "key": pathlib.Path(KEY_FILE).stem,
                "urls": current,
            },
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )
    print(f"Saved {len(current)} page hashes to {args.state}")


if __name__ == "__main__":
    main()
