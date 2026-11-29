#!/usr/bin/env python3
"""fetch — download the free sources a lesson names, cut the assigned range, and
cache the excerpt so the Today page can show the text itself.

    python3 tools/fetch.py check  [--ahead 8] [--date D]   the next N weekday lessons + today: fetch, cut, record
    python3 tools/fetch.py lesson LESSON_ID [--force]       one lesson
    python3 tools/fetch.py today  [--date D]                what la.py would serve today
    python3 tools/fetch.py show   LESSON_ID                 print the cached excerpt text (to check the cut)

Where things go:
    cache/raw/        downloaded files, not committed (re-fetched when missing)
    cache/excerpts/   <lesson>-<n>.html per source, committed so mornings don't depend on the network
    state/availability.yaml   what was checked, when, and whether the cut worked

How a source says what to cut (`extract` in the curriculum YAML):
    all                         the whole document (capped)
    {pages: "12-18"}            PDF pages, 1-based physical page numbers
    {start: REGEX, end: REGEX}  anchors in the extracted text; end is exclusive and optional.
                                `start` and `end` override every other key when present.
    {stephanus: "514a-517a"}    Plato: anchors derived from the Stephanus numbers
    {chapters: "1-2"}           anchors derived from chapter headings
    {section: "...", paragraphs: "1-5"}   anchors from a heading, then the first N paragraphs
    {section: "..."}            from that heading to the next heading of the same shape
    {chapter: "1"}              same as chapters
    Any spec may add label: "Chapters 1–2" for what the page shows as the range.
A source with `expand: children` is an index page (a LibreTexts chapter): its child pages are
fetched in order and joined before the cut; `children: ["1.01", "1.02"]` keeps only those pages.
Only `kind: free-online` sources are fetched. Books are never fetched.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import html
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
import la  # noqa: E402

CA_BUNDLE = "/root/.ccr/ca-bundle.crt"
MAX_EXCERPT_CHARS = 90_000
USER_AGENT = "Mozilla/5.0 (compatible; personal-reading-fetcher/1.0)"


# ──────────────────────────────────────────────────────────────────────────────
# Download and text extraction
# ──────────────────────────────────────────────────────────────────────────────

def child_links(path: Path, base_url: str) -> list[str]:
    """Links on the page that live directly under base_url, in page order, deduplicated."""
    from bs4 import BeautifulSoup
    from urllib.parse import unquote, urljoin

    soup = BeautifulSoup(path.read_bytes(), "html.parser")
    base = base_url.rstrip("/")
    seen, out = set(), []
    for a in soup.find_all("a", href=True):
        href = urljoin(base_url, a["href"]).split("#")[0].rstrip("/")
        if href.startswith(base + "/") and "/" not in href[len(base) + 1:] and href not in seen:
            seen.add(href); out.append(href)
    return out


def download(url: str, raw_dir: Path, force: bool = False) -> tuple[Path, dict]:
    import requests  # local import so `la.py` users never need it

    raw_dir.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha1(url.encode()).hexdigest()[:16]
    meta_path = raw_dir / f"{key}.json"
    if meta_path.exists() and not force:
        meta = json.loads(meta_path.read_text())
        p = raw_dir / meta["file"]
        if p.exists():
            return p, meta
    verify = CA_BUNDLE if os.path.exists(CA_BUNDLE) else True
    if url.startswith("http://"):
        url = "https://" + url[len("http://"):]
    r = requests.get(url, headers={"User-Agent": USER_AGENT}, timeout=90, verify=verify, allow_redirects=True)
    r.raise_for_status()
    ctype = r.headers.get("content-type", "").lower()
    is_pdf = "pdf" in ctype or r.content[:5] == b"%PDF-" or url.lower().endswith(".pdf")
    ext = "pdf" if is_pdf else "html"
    p = raw_dir / f"{key}.{ext}"
    p.write_bytes(r.content)
    meta = {"url": url, "final_url": r.url, "status": r.status_code, "bytes": len(r.content),
            "content_type": ctype, "file": p.name, "fetched": dt.datetime.now(dt.UTC).isoformat(timespec="seconds")}
    meta_path.write_text(json.dumps(meta))
    return p, meta


def pdf_pages(path: Path) -> list[str]:
    """Text per page. pdftotext -raw first (keeps reading order on two-column
    pages, which the default mode scrambles), pypdf as fallback."""
    try:
        out = subprocess.run(["pdftotext", "-raw", "-enc", "UTF-8", str(path), "-"], capture_output=True, text=True, timeout=120)
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.split("\f")
    except (OSError, subprocess.TimeoutExpired):
        pass
    from pypdf import PdfReader
    return [(pg.extract_text() or "") for pg in PdfReader(str(path)).pages]


def html_text(path: Path) -> str:
    """Visible text of an HTML page as paragraphs, each text node emitted exactly
    once: text is grouped by its nearest block-level ancestor, so badly nested or
    unclosed tags (common on older hand-written pages) never duplicate content."""
    from bs4 import BeautifulSoup, Comment, NavigableString

    soup = BeautifulSoup(path.read_bytes(), "html.parser")
    for t in soup(["script", "style", "nav", "header", "footer", "aside", "form", "noscript", "svg", "button"]):
        t.decompose()
    main = soup.find("main") or soup.find("article") or soup.body or soup
    block_tags = {"h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "blockquote", "pre", "dt", "dd", "div", "section",
                  "article", "td", "th", "tr", "table", "ul", "ol", "main", "body", "html", "figure", "figcaption", "summary", "details"}
    blocks: list[str] = []
    cur: list[str] = []
    cur_block = None

    def flush():
        if cur:
            txt = " ".join(" ".join(cur).split())
            if txt:
                if cur_block is not None and cur_block.name in {"h1", "h2", "h3", "h4", "h5", "h6"}:
                    txt = "\n" + txt + "\n"
                blocks.append(txt)
            cur.clear()

    for node in main.descendants:
        if isinstance(node, Comment):
            continue
        if isinstance(node, NavigableString):
            t = str(node)
            if not t.strip():
                continue
            anc = node.parent
            while anc is not None and anc.name not in block_tags:
                anc = anc.parent
            if anc is not cur_block:
                flush()
                cur_block = anc
            cur.append(t)
        elif getattr(node, "name", None) == "br":
            cur.append("\n")
    flush()
    text = "\n\n".join(blocks)
    return text


def strip_running_lines(text: str) -> str:
    """Drop page numbers and running headers/footers: short lines that repeat
    three or more times across the document, and lines that are only a number."""
    lines = text.split("\n")
    counts: dict[str, int] = {}
    for ln in lines:
        k = ln.strip()
        if 0 < len(k) <= 60:
            counts[k] = counts.get(k, 0) + 1
    out = []
    for ln in lines:
        k = ln.strip()
        is_heading = re.match(r"(?i)^(part|chapter|section|book|meditation)\s+\w+$", k) is not None
        if k and not is_heading and (re.fullmatch(r"\d{1,4}", k) or (counts.get(k, 0) >= 3 and not k.endswith((".", ",", ";", ":", "?", "!")))):
            continue
        out.append(ln)
    return "\n".join(out)


def normalize(text: str) -> str:
    text = text.replace("\r", "")
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


# ──────────────────────────────────────────────────────────────────────────────
# Cutting
# ──────────────────────────────────────────────────────────────────────────────

def _rng(s: str) -> tuple[str, str]:
    parts = re.split(r"\s*[-–—]\s*", str(s).strip(), maxsplit=1)
    return (parts[0], parts[1] if len(parts) > 1 else "")


def anchors_for(extract) -> tuple[str | None, str | None, dict]:
    """Translate an extract spec into (start_regex, end_regex, options)."""
    if extract in (None, "all", "ALL"):
        return None, None, {}
    if not isinstance(extract, dict):
        return None, None, {}
    if extract.get("start") or extract.get("end"):
        return extract.get("start"), extract.get("end"), {}
    if "pages" in extract:
        return None, None, {"pages": extract["pages"]}
    if "stephanus" in extract:
        a, b = _rng(extract["stephanus"])
        num = lambda s: re.match(r"(\d+)\s*([a-e]?)", s)  # noqa: E731
        ma, mb = num(a), num(b)
        start = rf"(?<![\d.])\[?{ma.group(1)}\s*{ma.group(2)}\]?" if ma else None
        end = rf"(?<![\d.])\[?{mb.group(1)}\s*{mb.group(2)}\]?" if mb and mb.group(0) else None
        return start, end, {"end_inclusive_block": True}
    key = "chapters" if "chapters" in extract else ("chapter" if "chapter" in extract else None)
    if key:
        a, b = _rng(extract[key])
        b = b or a
        try:
            nxt = str(int(b) + 1)
        except ValueError:
            nxt = None
        start = rf"(?im)^\s*(chapter\s+)?{re.escape(a)}\b[^\n]{{0,80}}$"
        end = rf"(?im)^\s*(chapter\s+)?{nxt}\b[^\n]{{0,80}}$" if nxt else None
        return start, end, {}
    if "section" in extract:
        sec = extract["section"]
        start = rf"(?im)^[^\n]*{re.escape(str(sec))}[^\n]*$"
        opts = {}
        if "paragraphs" in extract:
            a, b = _rng(extract["paragraphs"])
            opts["paragraphs"] = int(b or a)
        return start, None, opts
    return None, None, {}


def best_start(pattern: str, body: str):
    """The match most likely to be the real heading, not a contents-page entry or
    a running header: penalise a hit followed by a bare page number, reward a hit
    whose line carries more than the bare pattern (a subtitle or colon)."""
    best, best_score = None, None
    for m in re.finditer(pattern, body):
        score = 0
        after = body[m.end(): m.end() + 160].lstrip("\n ")
        first_after = after.split("\n", 1)[0]
        if re.match(r"\d{1,4}\s*$", first_after) or re.search(r"(\. ){3,}|\.{4,}", first_after) or re.search(r"\s\d{1,4}\s*$", first_after):
            score -= 5  # a contents-page entry: followed by a page number or dotted leaders
        line_end = body.find("\n", m.start())
        line = body[m.start(): line_end if line_end != -1 else None]
        if len(line.strip()) > len(m.group(0).strip()) + 2 or line.rstrip().endswith(":"):
            score += 2
        if best_score is None or score > best_score:
            best, best_score = m, score
        if score >= 2:
            break
    return best


def cut(text: str, extract, pages: list[str] | None = None) -> tuple[str, dict]:
    """Return (excerpt_text, info). info says what was found."""
    start, end, opts = anchors_for(extract)
    info = {"start_regex": start, "end_regex": end, "start_found": None, "end_found": None, "truncated": False}

    if "pages" in opts and pages is not None:
        a, b = _rng(opts["pages"])
        a_i, b_i = int(a), int(b or a)
        chunk = "\n\n".join(pages[a_i - 1:b_i])
        info.update({"start_found": True, "end_found": True, "pages": f"{a_i}-{b_i}"})
        return normalize(chunk), info

    body = text
    if start:
        m = best_start(start, body)
        info["start_found"] = bool(m)
        if m:
            body = body[m.start():]
    if "paragraphs" in opts:
        paras = [p for p in re.split(r"\n\s*\n", body) if p.strip()]
        n = opts["paragraphs"]
        body = "\n\n".join(paras[: n + 1])  # heading + n paragraphs
        info["end_found"] = True
    elif end:
        m = re.search(end, body[1:])
        info["end_found"] = bool(m)
        if m:
            cut_at = m.start() + 1
            if opts.get("end_inclusive_block"):
                nxt = body.find("\n\n", cut_at)
                cut_at = nxt if nxt != -1 else len(body)
            body = body[:cut_at]
    if len(body) > MAX_EXCERPT_CHARS:
        body = body[:MAX_EXCERPT_CHARS]
        info["truncated"] = True
    return normalize(body), info


def to_html(text: str, title: str, url: str, range_label: str, truncated: bool) -> str:
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    out = [f"<div class='excerpt-head'><span class='excerpt-title'>{html.escape(title)}</span>"
           f"<span class='excerpt-range'>{html.escape(range_label)}</span>"
           f"<a class='excerpt-src' href='{html.escape(url)}' target='_blank' rel='noopener'>Open the original</a></div>"]
    for p in paras:
        lines = p.split("\n")
        if len(p) < 90 and len(lines) == 1 and not p.endswith((".", ",", ";", ":")):
            out.append(f"<h5>{html.escape(p)}</h5>")
        else:
            out.append("<p>" + "<br>".join(html.escape(l) for l in lines) + "</p>")
    if truncated:
        out.append("<p class='excerpt-note'>Excerpt shortened; the rest is at the original link.</p>")
    return "\n".join(out)


def range_label(extract) -> str:
    if extract in (None, "all"):
        return "whole text"
    if isinstance(extract, dict):
        if extract.get("label"):
            return str(extract["label"])
        for k in ("stephanus", "pages", "chapters", "chapter", "section"):
            if k in extract:
                lab = f"{k.capitalize()} {extract[k]}"
                if "paragraphs" in extract:
                    lab += f", paragraphs {extract['paragraphs']}"
                return lab
        if "start" in extract:
            return "selected passage"
    return str(extract)


# ──────────────────────────────────────────────────────────────────────────────
# Orchestration
# ──────────────────────────────────────────────────────────────────────────────

class Fetcher:
    def __init__(self, repo: la.Repo):
        self.repo = repo
        self.raw_dir = repo.root / "cache" / "raw"
        self.exc_dir = repo.root / "cache" / "excerpts"
        self.avail_path = repo.root / "state" / "availability.yaml"
        self.avail = yaml.safe_load(self.avail_path.read_text()) if self.avail_path.exists() else {}
        self.avail = self.avail or {}
        self.avail.setdefault("sources", {})
        self.avail.setdefault("lessons", {})

    def save(self):
        self.avail_path.write_text(
            "# Written by tools/fetch.py: what was fetched, when, and whether the cut worked.\n"
            + yaml.safe_dump(self.avail, sort_keys=False, allow_unicode=True, width=120), encoding="utf-8")

    def fetch_lesson(self, lesson: dict, force: bool = False) -> dict:
        lid = lesson["id"]
        results = []
        problems = []
        self.exc_dir.mkdir(parents=True, exist_ok=True)
        for n, src in enumerate(lesson.get("sources") or [], start=1):
            if src.get("kind") != "free-online" or not src.get("url"):
                continue
            key = f"{lid}|{src['url']}"
            rec = {"lesson": lid, "url": src["url"], "title": src.get("title"),
                   "checked": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"), "ok": False}
            try:
                path, meta = download(src["url"], self.raw_dir, force=force)
                rec.update({"status": meta["status"], "bytes": meta["bytes"], "final_url": meta["final_url"]})
                pages = None
                if src.get("expand") == "children":
                    # an index page: fetch each child page and join them in order
                    kids = child_links(path, meta["final_url"])[:40]
                    only = src.get("children")  # optional list of substrings: keep matching child pages only
                    if only:
                        kids = [k for k in kids if any(o in k for o in only)]
                    parts = []
                    from urllib.parse import unquote
                    for k in kids:
                        kp, _ = download(k, self.raw_dir, force=force)
                        slug = unquote(k.rstrip("/").rsplit("/", 1)[-1]).replace("_", " ")
                        parts.append(slug + "\n\n" + normalize(html_text(kp)))
                    rec["children"] = len(kids)
                    text = normalize("\n\n".join(parts))
                    rec["kind"] = "html+children"
                elif path.suffix == ".pdf":
                    pages = pdf_pages(path)
                    text = normalize(strip_running_lines("\n\n".join(pages)))
                    rec["kind"] = "pdf"
                    rec["pages_total"] = len(pages)
                else:
                    text = normalize(html_text(path))
                    rec["kind"] = "html"
                excerpt, info = cut(text, src.get("extract"), pages)
                rec.update({k: v for k, v in info.items() if v is not None})
                rec["chars"] = len(excerpt)
                if info["start_found"] is False:
                    problems.append(f"{src.get('title')}: start anchor not found ({info['start_regex']})")
                if info["end_found"] is False:
                    problems.append(f"{src.get('title')}: end anchor not found ({info['end_regex']}); excerpt runs to the end/cap")
                if len(excerpt) < 300:
                    problems.append(f"{src.get('title')}: excerpt is only {len(excerpt)} characters")
                out = self.exc_dir / f"{lid}-{n}.html"
                out.write_text(to_html(excerpt, src.get("title", ""), src["url"], range_label(src.get("extract")), info["truncated"]), encoding="utf-8")
                (self.exc_dir / f"{lid}-{n}.txt").write_text(excerpt, encoding="utf-8")
                rec["excerpt"] = str(out.relative_to(self.repo.root))
                rec["ok"] = info["start_found"] is not False and len(excerpt) >= 300
            except Exception as e:  # noqa: BLE001 — we want every failure recorded, not raised
                rec["error"] = f"{type(e).__name__}: {e}"[:300]
                problems.append(f"{src.get('title')}: {rec['error']}")
            self.avail["sources"][key] = rec
            results.append(rec)
        summary = {"checked": dt.datetime.now(dt.UTC).isoformat(timespec="seconds"),
                   "ok": all(r["ok"] for r in results) if results else True,
                   "sources": len(results), "problems": problems}
        self.avail["lessons"][lid] = summary
        return {"lesson": lid, "title": lesson.get("title"), **summary, "results": results}


def upcoming_lessons(repo: la.Repo, ahead: int) -> list[dict]:
    progress = repo.progress()
    out = []
    for topic in repo.topics():
        cur = repo.curriculum(topic)
        tp = repo.topic_progress(progress, topic)
        n = 0
        for lesson in la.flatten(cur):
            if lesson.get("kind") == "seminar" or la.is_passed(tp, lesson["id"]):
                continue
            out.append(lesson)
            n += 1
            if n >= ahead:
                break
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="fetch", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=str(Path(__file__).resolve().parent.parent))
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("check"); p.add_argument("--ahead", type=int, default=8); p.add_argument("--force", action="store_true")
    p = sub.add_parser("lesson"); p.add_argument("lesson"); p.add_argument("--force", action="store_true")
    p = sub.add_parser("today"); p.add_argument("--date"); p.add_argument("--force", action="store_true")
    p = sub.add_parser("show"); p.add_argument("lesson")
    a = ap.parse_args(argv)
    repo = la.Repo(Path(a.root))
    f = Fetcher(repo)

    def out(obj):
        print(json.dumps(obj, indent=2, ensure_ascii=False, default=str))

    if a.cmd == "check":
        reports = [f.fetch_lesson(l, force=a.force) for l in upcoming_lessons(repo, a.ahead)]
        f.save()
        out({"ok": all(r["ok"] for r in reports), "lessons": [{k: r[k] for k in ("lesson", "title", "ok", "problems")} for r in reports]})
        return 0 if all(r["ok"] for r in reports) else 1
    if a.cmd == "lesson":
        _, lesson = la.find_lesson(repo, a.lesson)
        rep = f.fetch_lesson(lesson, force=a.force); f.save(); out(rep)
        return 0 if rep["ok"] else 1
    if a.cmd == "today":
        date = dt.date.fromisoformat(a.date) if a.date else dt.date.today()
        reports = []
        for plan in la.today(repo, date)["topics"]:
            if plan.get("lesson"):
                _, lesson = la.find_lesson(repo, plan["lesson"]["id"])
                reports.append(f.fetch_lesson(lesson, force=a.force))
        f.save(); out(reports)
        return 0
    if a.cmd == "show":
        for p in sorted(f.exc_dir.glob(f"{a.lesson}-*.txt")):
            print(f"===== {p.name} ({len(p.read_text())} chars)\n")
            print(p.read_text()[:6000])
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
