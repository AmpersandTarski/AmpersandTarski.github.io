#!/usr/bin/env python3
"""Find the broken links of the Ampersand documentation site and say where they come from.

The site at https://ampersandtarski.github.io is assembled from the docs/ folders of
three repositories (Ampersand on branch `documentation`, prototype and RAP on `main`)
and from the pages of this repository (ampersand-docs/).  This script

1. reads the sitemap of the published site,
2. lets lychee (https://lychee.cli.rs) check every link on every page, with the
   settings of scripts/lychee.toml,
3. removes duplicates (a link in the navbar appears on every page),
4. sorts each failure into a category, and
5. looks each broken URL up in the source files, so the report names file and line.

Usage:
    scripts/check-links.py [--site URL] [--source NAME=DIR ...] [--out report.md]

Without --source the script downloads the same archives the Dockerfile builds from.
The exit code is 1 if a link is broken, its anchor is missing, or its host is gone;
links that a server refuses to robots (401, 403, 429) are reported but do not fail.
"""
import argparse
import collections
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import zipfile
from urllib.parse import urlparse, unquote

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)

ARCHIVES = {
    "ampersand": "https://github.com/AmpersandTarski/ampersand/archive/refs/heads/documentation.zip",
    "prototype": "https://github.com/AmpersandTarski/prototype/archive/refs/heads/main.zip",
    "rap": "https://github.com/AmpersandTarski/RAP/archive/refs/heads/main.zip",
}

CATEGORIES = [
    ("broken", "Broken: the target does not exist (4xx, 5xx)"),
    ("anchor", "Missing anchor: the page exists, the #fragment does not"),
    ("host", "Host unreachable: no connection, refused, or an untrusted certificate"),
    ("robots", "Refused to robots (401, 403, 429): check by hand, usually fine"),
    ("other", "Other"),
]

TEXT_EXT = (".md", ".mdx", ".js", ".jsx", ".ts", ".tsx", ".json", ".html", ".css", ".yml", ".yaml")


def classify(status):
    code = status.get("code")
    text = status.get("text", "")
    if "fragment" in text.lower():
        return "anchor"
    if code in (401, 403, 429, 999):
        return "robots"
    if isinstance(code, int) and code >= 300:
        return "broken"
    if "Network error" in text or "certificate" in text.lower() or "timed out" in text.lower():
        return "host"
    return "other"


PUBLIC = "https://ampersandtarski.github.io"


def sitemap_pages(site):
    with urllib.request.urlopen(site.rstrip("/") + "/sitemap.xml", timeout=30) as r:
        xml = r.read().decode("utf-8")
    # The sitemap always names the public address; a local build is checked at its own.
    return [u.replace(PUBLIC, site.rstrip("/"), 1) for u in re.findall(r"<loc>([^<]+)</loc>", xml)]


def download_sources(workdir):
    sources = {}
    for name, url in ARCHIVES.items():
        zpath = os.path.join(workdir, name + ".zip")
        urllib.request.urlretrieve(url, zpath)
        with zipfile.ZipFile(zpath) as z:
            members = [m for m in z.namelist() if "/docs/" in m]
            z.extractall(os.path.join(workdir, name), members)
        top = os.listdir(os.path.join(workdir, name))[0]
        sources[name] = os.path.join(workdir, name, top, "docs")
    sources["site"] = os.path.join(REPO, "ampersand-docs")
    return sources


def run_lychee(pages, workdir, site):
    out = os.path.join(workdir, "lychee.json")
    # --include wins over the excludes of lychee.toml, so a local build on localhost is checked too.
    cmd = ["lychee", "--config", os.path.join(HERE, "lychee.toml"),
           "--include", "^" + re.escape(site.rstrip("/")),
           "--format", "json", "--output", out, "--no-progress"] + pages
    run = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    if not os.path.exists(out):
        sys.exit("lychee produced no result:\n" + run.stderr)
    with open(out) as f:
        return json.load(f)


def collect(result):
    """Map each failing URL to its status and the pages on which it occurs."""
    failures = {}
    for page, errors in result.get("error_map", {}).items():
        for e in errors:
            url = e["url"]
            # lychee 0.24 reports some links without an anchor as "url##" and then
            # misses the empty fragment; the page itself was found, so that is no failure.
            if url.endswith("##") and "fragment" in e["status"].get("text", "").lower():
                continue
            entry = failures.setdefault(url, {"status": None, "pages": set()})
            entry["pages"].add(page)
            # A cached result repeats a failure seen elsewhere; keep the original status.
            if entry["status"] is None or "cached" in entry["status"].get("text", ""):
                entry["status"] = e["status"]
    return failures


def needles(url, site):
    """The strings that a source file contains when it holds this link."""
    p = urlparse(url)
    if url.startswith(site) or p.netloc == urlparse(site).netloc:
        path = unquote(p.path).rstrip("/")
        last = path.rsplit("/", 1)[-1]
        found = []
        if p.fragment:
            # The anchor is the most distinctive part; a path segment such as
            # "reference-material" occurs in many unrelated lines.
            if last:
                found.append(last + ".md#" + p.fragment)
                found.append(last + "#" + p.fragment)
            found.append("#" + p.fragment + ")")
            found.append("#" + p.fragment)
        if last:
            found.append(last + ".md")
            found.append(path)
        return found
    bare = url.split("#")[0].rstrip("/")
    return [url, bare]


def index_sources(sources):
    files = []
    for name, root in sources.items():
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in ("node_modules", "build", ".docusaurus")]
            for fn in filenames:
                if fn.endswith(TEXT_EXT):
                    path = os.path.join(dirpath, fn)
                    try:
                        with open(path, encoding="utf-8") as f:
                            lines = f.read().splitlines()
                    except (UnicodeDecodeError, OSError):
                        continue
                    files.append((name, os.path.relpath(path, root), lines))
    return files


def locate(url, site, files):
    for needle in needles(url, site):
        hits = []
        for name, rel, lines in files:
            for i, line in enumerate(lines, 1):
                if needle in line:
                    hits.append((name, rel, i))
        if hits:
            return hits
    return []


def short(page, site):
    return page[len(site.rstrip("/")):] or "/"


def report(failures, sources, files, site, pages):
    by_cat = collections.defaultdict(list)
    for url, entry in failures.items():
        by_cat[classify(entry["status"])].append((url, entry))
    lines = ["# Broken links on " + site, ""]
    lines.append("Checked %d pages; %d distinct links fail." % (len(pages), len(failures)))
    lines.append("")
    lines.append("| Category | Links |")
    lines.append("| --- | --- |")
    for key, title in CATEGORIES:
        lines.append("| %s | %d |" % (title, len(by_cat[key])))
    lines.append("")
    per_repo = collections.Counter()
    for key, title in CATEGORIES:
        if not by_cat[key]:
            continue
        lines.append("## " + title)
        lines.append("")
        for url, entry in sorted(by_cat[key]):
            status = entry["status"]
            code = status.get("code") or status.get("text", "")[:60]
            lines.append("- `%s` (%s)" % (url, code))
            hits = locate(url, site, files)
            for name, rel, n in hits[:8]:
                lines.append("  - source: %s `docs/%s:%d`" % (name, rel, n)
                             if name != "site" else "  - source: site `ampersand-docs/%s:%d`" % (rel, n))
                if key != "robots":
                    per_repo[name] += 1
            if not hits:
                lines.append("  - source: not found in the sources; check the theme or the generated page")
            plist = sorted(short(p, site) for p in entry["pages"])
            more = " and %d more" % (len(plist) - 5) if len(plist) > 5 else ""
            lines.append("  - on: " + ", ".join(plist[:5]) + more)
        lines.append("")
    lines.insert(3 + 2 + len(CATEGORIES) + 1,
                 "Source locations to repair, per repository (robots excluded): "
                 + (", ".join("%s %d" % kv for kv in sorted(per_repo.items())) or "none") + ".\n")
    return "\n".join(lines) + "\n", by_cat


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--site", default="https://ampersandtarski.github.io")
    ap.add_argument("--source", action="append", default=[], metavar="NAME=DIR",
                    help="a source tree to look broken links up in; repeatable")
    ap.add_argument("--out", default="broken-links.md")
    ap.add_argument("--pages", help="check only the pages listed in this file (one URL per line)")
    args = ap.parse_args()
    if not shutil.which("lychee"):
        sys.exit("lychee is not installed: brew install lychee, or see https://lychee.cli.rs")
    workdir = tempfile.mkdtemp(prefix="check-links-")
    try:
        if args.source:
            sources = dict(s.split("=", 1) for s in args.source)
        else:
            sources = download_sources(workdir)
        if args.pages:
            with open(args.pages) as f:
                pages = [l.strip() for l in f if l.strip()]
        else:
            pages = sitemap_pages(args.site)
        result = run_lychee(pages, workdir, args.site)
        failures = collect(result)
        files = index_sources(sources)
        text, by_cat = report(failures, sources, files, args.site, pages)
        with open(args.out, "w") as f:
            f.write(text)
        counts = ", ".join("%s %d" % (k, len(by_cat[k])) for k, _ in CATEGORIES)
        print("%d pages, %d failing links (%s); report in %s"
              % (len(pages), len(failures), counts, args.out))
        hard = sum(len(by_cat[k]) for k in ("broken", "anchor", "host"))
        sys.exit(1 if hard else 0)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


if __name__ == "__main__":
    main()
