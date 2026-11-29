"""Write a Markdown copy of every built page, for AI agents.

worker.js serves dist/<path>/index.md when a request sends Accept: text/markdown.
Standard library only, so CI needs no extra packages.
"""
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
import re

SKIP = {"script", "style", "svg", "nav", "form", "button", "noscript", "template", "select", "textarea", "label"}
SKIP_CLASS = {"chart", "calc", "toc", "presets"}  # filled in by JavaScript, empty without it
VOID = {"br", "img", "input", "hr", "meta", "link", "source", "wbr", "col", "area"}
BLOCK = {"p", "div", "section", "article", "header", "footer", "aside", "figure", "figcaption", "details", "summary", "blockquote"}


class ToMarkdown(HTMLParser):
    def __init__(self, domain):
        super().__init__(convert_charrefs=True)
        self.domain = domain
        self.out = []          # finished text pieces
        self.skip = 0          # depth inside skipped tags
        self.in_main = False
        self.lists = []        # stack of "ul"/"ol" with counters
        self.links = []        # stack of hrefs
        self.table = None      # list of rows while inside a table
        self.cell = None       # list of text pieces while inside a cell
        self.pre = False

    # -- helpers
    def emit(self, s):
        if self.cell is not None:
            self.cell.append(s)
        else:
            self.out.append(s)

    def brk(self, n=2):
        if self.cell is not None:
            self.cell.append(" ")
        else:
            self.out.append("\n" * n)

    def url(self, href):
        if not href or href.startswith(("#", "mailto:", "javascript:")):
            return href or ""
        if href.startswith("/"):
            return self.domain + href
        return href

    # -- parser hooks
    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "main":
            self.in_main = True
            return
        if not self.in_main:
            return
        hidden = (set((a.get("class") or "").split()) & SKIP_CLASS
                  or "display:none" in (a.get("style") or "").replace(" ", "")
                  or "hidden" in a or a.get("aria-hidden") == "true")
        if self.skip or tag in SKIP or hidden:
            if tag not in VOID:
                self.skip += 1
            return
        if tag in ("h1", "h2", "h3", "h4"):
            self.brk()
            self.emit("#" * int(tag[1]) + " ")
        elif tag in BLOCK:
            self.brk()
        elif tag == "br":
            self.brk(1)
        elif tag in ("ul", "ol"):
            self.lists.append([tag, 0])
            self.brk(1)
        elif tag == "li":
            self.brk(1)
            kind = self.lists[-1] if self.lists else ["ul", 0]
            kind[1] += 1
            pad = "  " * (len(self.lists) - 1)
            self.emit(pad + (f"{kind[1]}. " if kind[0] == "ol" else "- "))
        elif tag in ("b", "strong"):
            self.emit("**")
        elif tag in ("i", "em"):
            self.emit("*")
        elif tag == "code" and not self.pre:
            self.emit("`")
        elif tag == "pre":
            self.pre = True
            self.brk()
            self.emit("```\n")
        elif tag == "a":
            self.links.append(self.url(a.get("href")))
            self.emit("[")
        elif tag == "img" and a.get("alt"):
            self.emit(f"![{a['alt']}]({self.url(a.get('src'))})")
        elif tag == "table":
            self.table = []
        elif tag == "tr" and self.table is not None:
            self.table.append([])
        elif tag in ("td", "th") and self.table is not None:
            self.cell = []

    def handle_endtag(self, tag):
        if tag == "main":
            self.in_main = False
            return
        if not self.in_main:
            return
        if self.skip:
            if tag not in VOID:
                self.skip -= 1
            return
        if tag in ("h1", "h2", "h3", "h4") or tag in BLOCK:
            self.brk()
        elif tag in ("ul", "ol"):
            if self.lists:
                self.lists.pop()
            self.brk()
        elif tag in ("b", "strong"):
            self.emit("**")
        elif tag in ("i", "em"):
            self.emit("*")
        elif tag == "code" and not self.pre:
            self.emit("`")
        elif tag == "pre":
            self.pre = False
            self.emit("\n```")
            self.brk()
        elif tag == "a":
            href = self.links.pop() if self.links else ""
            self.emit(f"]({href})" if href else "]")
        elif tag in ("td", "th") and self.cell is not None:
            text = re.sub(r"\s+", " ", "".join(self.cell)).strip().replace("|", "\\|")
            if self.table:
                self.table[-1].append(text)
            self.cell = None
        elif tag == "table" and self.table is not None:
            rows = [r for r in self.table if r]
            self.table = None
            if rows:
                width = max(len(r) for r in rows)
                rows = [r + [""] * (width - len(r)) for r in rows]
                lines = ["| " + " | ".join(rows[0]) + " |", "|" + "---|" * width]
                lines += ["| " + " | ".join(r) + " |" for r in rows[1:]]
                self.brk()
                self.out.append("\n".join(lines))
                self.brk()

    def handle_data(self, data):
        if not self.in_main or self.skip:
            return
        if self.pre:
            self.emit(data)
        else:
            self.emit(re.sub(r"\s+", " ", data))

    def markdown(self):
        text = "".join(self.out)
        text = re.sub(r"\[\s*\]\([^)]*\)", "", text)            # empty links
        text = re.sub(r"\*\*\s*\*\*", "", text)                 # empty bold
        parts = text.split("```")
        for i in range(0, len(parts), 2):                       # outside code blocks only
            t = re.sub(r"[ \t]+\n", "\n", parts[i])
            t = re.sub(r"\n +(?![ ]*- |[ ]*\d+\. )", "\n", t)      # stray indents, keeps nested list pads
            parts[i] = re.sub(r"\n{3,}", "\n\n", t)
        text = "```".join(parts)
        return text.strip() + "\n"


def page_markdown(html, domain, url):
    title = re.search(r"<title>(.*?)</title>", html, re.S)
    desc = re.search(r'<meta name="description" content="([^"]*)"', html)
    p = ToMarkdown(domain)
    p.feed(html)
    head = ["---", f"title: {title.group(1).strip() if title else ''}", f"url: {url}"]
    if desc:
        head.append(f"description: {desc.group(1)}")
    head += ["---", "",
             "> LessPerToken earns a reward if you sign up to SayGM through its links. Your price is the same.", ""]
    return unescape("\n".join(head)) + "\n" + p.markdown()


def build_all(out: Path, domain: str):
    n = 0
    for f in out.rglob("index.html"):
        rel = f.parent.relative_to(out)
        if rel.parts and rel.parts[0] == "go":
            continue
        url = domain + "/" + ("/".join(rel.parts) + "/" if rel.parts else "")
        (f.parent / "index.md").write_text(page_markdown(f.read_text(), domain, url))
        n += 1
    return n
