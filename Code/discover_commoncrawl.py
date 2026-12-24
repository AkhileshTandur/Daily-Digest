#!/usr/bin/env python3
"""Find company job boards in Common Crawl and save the real ones to companies_discovered_cc.json.

Common Crawl (commoncrawl.org) is a free public archive of billions of web pages.
Its URL index lets us list every page it saw on jobs.lever.co, boards.greenhouse.io,
jobs.ashbyhq.com and jobs.smartrecruiters.com. Each URL contains the company's board
name. Every new board name is then checked against the job board's public feed and
kept only if it exists and lists at least one job.
"""
import asyncio
import json
import re
import sys
import time
import urllib.parse
from pathlib import Path

import aiohttp

from build_companies import board_from_url

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "companies_discovered_cc.json"
PROGRESS = ROOT / "cc_progress.json"  # which (site, index) pairs are already fully read
KNOWN_FILES = [ROOT / "companies.json", ROOT / "companies_discovered.json", OUT]
INDEXES_TO_USE = 3
CRAWL_BUDGET = 25 * 60   # seconds for reading the index
CHECK_BUDGET = 25 * 60   # seconds for checking boards
PREFIXES = [
    "jobs.lever.co/",
    "jobs.ashbyhq.com/",
    "boards.greenhouse.io/",
    "job-boards.greenhouse.io/",
    "jobs.smartrecruiters.com/",
    "apply.workable.com/",
    "jobs.jobvite.com/",
    "*.bamboohr.com",   # a "*." entry means every subdomain (each company has its own)
    "*.icims.com",
    "*.recruitee.com",
    "*.breezy.hr",
    "*.applytojob.com",
    "ats.rippling.com/",
]
UA = {"User-Agent": "jobwatch/1.0 (personal job alerts; reads the CC index politely)"}


async def get_text(session, url, tries=6):
    for i in range(tries):
        try:
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=120)) as r:
                if r.status == 200:
                    return await r.text()
                if r.status == 404:
                    return ""
        except Exception:
            pass
        await asyncio.sleep(5 * (i + 1))  # the index server asks for patience
    return None


async def crawl_slugs(session):
    info = json.loads(await get_text(session, "https://index.commoncrawl.org/collinfo.json"))
    indexes = [x["cdx-api"] for x in info[:INDEXES_TO_USE]]
    boards, t0 = {}, time.time()
    done = set(json.loads(PROGRESS.read_text())) if PROGRESS.exists() else set()
    for prefix in PREFIXES:
        for api in indexes:
            pair = f"{prefix} {api.rsplit('/', 1)[-1]}"
            if pair in done:
                continue
            if prefix.startswith("*."):
                q = f"{api}?url={urllib.parse.quote(prefix[2:])}&matchType=domain&output=json&fl=url"
            else:
                q = f"{api}?url={urllib.parse.quote(prefix)}&matchType=prefix&output=json&fl=url"
            meta = await get_text(session, q + "&showNumPages=true")
            try:
                pages = json.loads(meta)["pages"]
            except Exception:
                print(f"  skip {prefix} in {api.rsplit('/', 1)[-1]}: no page count")
                continue
            before = len(boards)
            for p in range(pages):
                if time.time() - t0 > CRAWL_BUDGET:
                    print("  crawl time budget reached")
                    return boards
                text = await get_text(session, f"{q}&page={p}")
                if not text:
                    continue
                for line in text.splitlines():
                    try:
                        b = board_from_url(json.loads(line)["url"])
                    except Exception:
                        continue
                    if b and b["ats"] != "workday" and "slug" in b:
                        boards.setdefault(b["id"], b)
                await asyncio.sleep(1)
            print(f"  {prefix} in {api.rsplit('/', 1)[-1]}: {pages} pages, +{len(boards) - before} board names")
            done.add(pair)
            PROGRESS.write_text(json.dumps(sorted(done), indent=1))
    return boards


async def check_board(session, sem, b):
    slug = urllib.parse.quote(urllib.parse.unquote(b["slug"]))
    url = {
        "ashby": f"https://api.ashbyhq.com/posting-api/job-board/{slug}",
        "greenhouse": f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs",
        "lever": f"https://api.lever.co/v0/postings/{slug}?mode=json&limit=3",
        "smartrecruiters": f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=1",
        "workable": f"https://apply.workable.com/api/v1/widget/accounts/{slug}?details=false",
        "bamboohr": f"https://{slug}.bamboohr.com/careers/list",
        "jobvite": f"https://jobs.jobvite.com/{slug}/jobs",
        "icims": f"https://{slug}.icims.com/jobs/search?ss=1&in_iframe=1",
        "recruitee": f"https://{slug}.recruitee.com/api/offers/",
        "breezy": f"https://{slug}.breezy.hr/json",
        "jazzhr": f"https://{slug}.applytojob.com/apply",
        "rippling": f"https://ats.rippling.com/{slug}/jobs",
    }[b["ats"]]
    html_board = b["ats"] in ("jobvite", "icims", "jazzhr", "rippling")
    async with sem:
        for attempt in range(4):
            try:
                async with session.get(url, timeout=aiohttp.ClientTimeout(total=15)) as r:
                    if r.status == 429 or r.status >= 500:
                        await asyncio.sleep(3 * (attempt + 1))
                        continue
                    if r.status != 200:
                        return None
                    if html_board:
                        page = await r.text()
                        # keep it only if the page lists at least one job
                        if not re.search(r"/job/[A-Za-z0-9]+|icims\.com/jobs/\d+/|/apply/[A-Za-z0-9]{6,}/|/jobs/[0-9a-f-]{8,}", page):
                            return None
                        return {"ats": b["ats"], "slug": b["slug"], "id": b["id"],
                                "name": b["slug"].replace("careers-", "").replace("-", " ").title()}
                    d = await r.json(content_type=None)
                    break
            except Exception:
                await asyncio.sleep(2)
        else:
            return None
    if isinstance(d, list):
        jobs = d
    elif b["ats"] == "smartrecruiters":
        jobs = d.get("content") or []
    elif b["ats"] == "bamboohr":
        jobs = d.get("result") or []
    elif b["ats"] == "recruitee":
        jobs = d.get("offers") or []
    else:
        jobs = d.get("jobs") or []
    if not jobs:
        return None
    name = (d.get("name") if b["ats"] == "workable" and isinstance(d, dict) else None) or \
        (jobs[0].get("company_name") if isinstance(jobs[0], dict) else None) or \
        urllib.parse.unquote(b["slug"]).replace("-", " ").title()
    return {"ats": b["ats"], "slug": b["slug"], "id": b["id"], "name": name}


async def main():
    known = set()
    for f in KNOWN_FILES:
        if f.exists():
            known |= {b["id"] for b in json.loads(f.read_text())}
    found = {b["id"]: b for b in json.loads(OUT.read_text())} if OUT.exists() else {}

    async with aiohttp.ClientSession(headers=UA) as session:
        print("Reading the Common Crawl index...")
        boards = await crawl_slugs(session)
        new = [b for bid, b in boards.items() if bid not in known]
        print(f"{len(boards)} board names found, {len(new)} not watched yet. Checking them...")

        sem, t0, ok = asyncio.Semaphore(30), time.time(), 0
        for i in range(0, len(new), 500):
            if time.time() - t0 > CHECK_BUDGET:
                print("  check time budget reached, the rest will be checked next run")
                break
            results = await asyncio.gather(*(check_board(session, sem, b) for b in new[i:i + 500]))
            for r in results:
                if r:
                    found[r["id"]] = r
                    ok += 1
    OUT.write_text(json.dumps(sorted(found.values(), key=lambda b: b["name"].lower()), indent=1, ensure_ascii=False))
    print(f"{ok} new real job boards added, {len(found)} total in {OUT.name}")


if __name__ == "__main__":
    asyncio.run(main())
