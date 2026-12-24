#!/usr/bin/env python3
"""Build companies.json: every company job board found in Simplify's public job data.

Simplify's listings link straight to each company's job board (Greenhouse, Lever,
Ashby, Workday, SmartRecruiters), so the links tell us the exact board name for
thousands of companies. Run this once a week to pick up new companies.

Add companies by hand in companies_extra.json (same format as companies.json).
"""
import json
import re
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "companies.json"
EXTRA = ROOT / "companies_extra.json"

# job lists whose entries link straight to company job boards
SOURCES = [
    "https://raw.githubusercontent.com/SimplifyJobs/New-Grad-Positions/dev/.github/scripts/listings.json",
    "https://raw.githubusercontent.com/SimplifyJobs/Summer2026-Internships/dev/.github/scripts/listings.json",
    "https://raw.githubusercontent.com/SimplifyJobs/Summer2025-Internships/dev/.github/scripts/listings.json",
    "https://raw.githubusercontent.com/vanshb03/New-Grad-2027/dev/.github/scripts/listings.json",
    "https://raw.githubusercontent.com/vanshb03/Summer2026-Internships/dev/.github/scripts/listings.json",
]
# README pages: every job-board link in the text is used
README_SOURCES = [
    "https://raw.githubusercontent.com/speedyapply/2026-SWE-College-Jobs/main/README.md",
    "https://raw.githubusercontent.com/speedyapply/2027-SWE-College-Jobs/main/README.md",
    "https://raw.githubusercontent.com/speedyapply/2026-AI-College-Jobs/main/README.md",
    "https://raw.githubusercontent.com/speedyapply/2027-AI-College-Jobs/main/README.md",
]
DISCOVERED = ROOT / "companies_discovered.json"  # written by discover_startups.py
DISCOVERED_CC = ROOT / "companies_discovered_cc.json"  # written by discover_commoncrawl.py

PATTERNS = [
    ("greenhouse", re.compile(r"(?:job-)?boards(?:\.eu)?\.greenhouse\.io/(?:embed/job_app\?for=)?([A-Za-z0-9_-]+)")),
    ("lever", re.compile(r"jobs\.lever\.co/([A-Za-z0-9_.-]+)")),
    ("ashby", re.compile(r"jobs\.ashbyhq\.com/([A-Za-z0-9_.%-]+)")),
    ("smartrecruiters", re.compile(r"(?:jobs|careers)\.smartrecruiters\.com/([A-Za-z0-9_-]+)")),
    ("workday", re.compile(r"https?://([a-z0-9-]+)\.(wd\d+)\.myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?([A-Za-z0-9_-]+)")),
    ("workable", re.compile(r"apply\.workable\.com/(?!j/|api/)([A-Za-z0-9_-]+)")),
    ("bamboohr", re.compile(r"https?://([a-z0-9-]+)\.bamboohr\.com/(?:careers|jobs|hiring)")),
    ("jobvite", re.compile(r"jobs\.jobvite\.com/(?:careers/)?([A-Za-z0-9_-]+)")),
    ("icims", re.compile(r"https?://([a-z0-9-]+)\.icims\.com/jobs")),
    ("recruitee", re.compile(r"https?://([a-z0-9-]+)\.recruitee\.com")),
    ("breezy", re.compile(r"https?://([a-z0-9-]+)\.breezy\.hr")),
    ("jazzhr", re.compile(r"https?://([a-z0-9-]+)\.applytojob\.com")),
    ("rippling", re.compile(r"ats\.rippling\.com/(?:[a-z]{2}-[A-Z]{2}/)?([A-Za-z0-9_-]+)")),
    ("eightfold", re.compile(r"https?://([a-z0-9-]+)\.eightfold\.ai")),
    ("oracle", re.compile(r"https?://([a-z0-9]+\.fa(?:\.[a-z0-9]+)?\.oraclecloud\.com)/hcmUI/CandidateExperience/[a-z]{2}/sites/([A-Za-z0-9_]+)")),
]
# Eightfold sites that live on the company's own domain instead of <name>.eightfold.ai
EIGHTFOLD_HOSTS = {"explore.jobs.netflix.net": "netflix.com"}
SKIP_SLUGS = {"embed", "jobs", "job", "v1", "boards", "agency", "careers", "en-US", "wday", "j", "api", "www", "app"}
SKIP_WORKDAY_SITES = {"job", "details", "wday", "login"}


def board_from_url(url):
    for host, dom in EIGHTFOLD_HOSTS.items():
        if f"//{host}/" in (url or ""):
            return {"ats": "eightfold", "host": host, "domain": dom, "id": f"eightfold:{dom.split('.')[0]}"}
    for ats, pat in PATTERNS:
        m = pat.search(url or "")
        if not m:
            continue
        if ats == "oracle":
            host, site = m.groups()
            return {"ats": ats, "host": host, "site": site, "id": f"oracle:{host.split('.')[0]}/{site}"}
        if ats == "eightfold":
            name = m.group(1)
            if name in SKIP_SLUGS:
                return None
            dom = (re.search(r"[?&]domain=([a-z0-9.-]+)", url) or [None, f"{name}.com"])[1]
            return {"ats": ats, "host": f"{name}.eightfold.ai", "domain": dom, "id": f"eightfold:{name}"}
        if ats == "workday":
            tenant, dc, site = m.groups()
            if site in SKIP_WORKDAY_SITES or "internal" in site.lower():
                return None
            return {"ats": ats, "tenant": tenant, "dc": dc, "site": site,
                    "id": f"workday:{tenant}/{dc}/{site}"}
        slug = m.group(1)
        if slug in SKIP_SLUGS:
            return None
        if ats == "greenhouse" and ".eu." in url:
            return None  # EU-hosted boards are almost all non-US jobs
        return {"ats": ats, "slug": slug, "id": f"{ats}:{slug.lower()}"}
    return None


def fetch(url):
    with urllib.request.urlopen(url, timeout=60) as r:
        return r.read().decode("utf-8", "replace")


def main():
    boards = {}

    def add(b, name):
        if b:
            b["name"] = (name or b.get("slug") or b.get("tenant") or b.get("host") or "").strip()
            boards.setdefault(b["id"], b)

    for src in SOURCES:
        try:
            listings = json.loads(fetch(src))
        except Exception as e:  # keep going with the other sources
            print(f"could not load {src}: {e}", file=sys.stderr)
            continue
        for item in listings:
            add(board_from_url(item.get("url", "")), item.get("company_name"))

    for src in README_SOURCES:
        try:
            text = fetch(src)
        except Exception as e:
            print(f"could not load {src}: {e}", file=sys.stderr)
            continue
        for url in re.findall(r"https?://[^\s)\"'<>|\]]+", text):
            b = board_from_url(url)
            add(b, b and (b.get("slug") or b.get("tenant")))

    for extra in (DISCOVERED, DISCOVERED_CC, EXTRA):
        if extra.exists():
            for b in json.loads(extra.read_text()):
                boards[b["id"]] = b

    if not boards:
        sys.exit("No companies found, keeping the old companies.json")

    out = sorted(boards.values(), key=lambda b: (b["ats"], b["name"].lower()))
    OUT.write_text(json.dumps(out, indent=1, ensure_ascii=False))
    counts = {}
    for b in out:
        counts[b["ats"]] = counts.get(b["ats"], 0) + 1
    print(f"{len(out)} company boards -> {OUT.name}: {counts}")


if __name__ == "__main__":
    main()
