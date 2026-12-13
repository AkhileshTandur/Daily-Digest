#!/usr/bin/env python3
"""Find the job boards of Y Combinator startups and save them to companies_discovered.json.

Uses the public YC company directory (yc-oss/api). For every active YC company
in the US or remote, it guesses the board name from the company slug, name and
website, and checks Ashby, Greenhouse and Lever. A board counts as found only if
it really exists and lists at least one job. Run weekly; it only adds companies.
"""
import asyncio
import json
import re
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

import aiohttp

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "companies_discovered.json"
COMPANIES = ROOT / "companies.json"
YC_URL = "https://raw.githubusercontent.com/yc-oss/api/main/companies/all.json"
US_REGIONS = {"United States of America", "America / Canada", "Remote", "Fully Remote", "Partly Remote"}
TIME_BUDGET = 1300  # seconds
STATS = {"retry": 0, "gave_up": 0}


def candidates(co):
    names = set()
    if co.get("slug"):
        names.add(co["slug"].lower())
    base = re.sub(r"\(.*?\)", "", co.get("name") or "").lower().strip()
    if base:
        names.add(re.sub(r"[^a-z0-9]", "", base))
        names.add(re.sub(r"[^a-z0-9]+", "-", base).strip("-"))
    host = urlparse(co.get("website") or "").netloc.lower().removeprefix("www.")
    if host:
        names.add(host.split(".")[0])
    return [n for n in names if 2 <= len(n) <= 60]


async def try_board(session, ats, slug):
    urls = {
        "ashby": f"https://api.ashbyhq.com/posting-api/job-board/{slug}",
        "greenhouse": f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs",
        "lever": f"https://api.lever.co/v0/postings/{slug}?mode=json&limit=5",
    }
    d = None
    for attempt in range(4):
        try:
            async with session.get(urls[ats], timeout=aiohttp.ClientTimeout(total=15)) as r:
                if r.status == 429 or r.status >= 500:
                    STATS["retry"] += 1
                    await asyncio.sleep(3 * (attempt + 1))
                    continue
                if r.status != 200:
                    return False
                d = await r.json(content_type=None)
                break
        except Exception:
            await asyncio.sleep(2)
    if d is None:
        STATS["gave_up"] += 1
        return False
    jobs = d if isinstance(d, list) else (d.get("jobs") if isinstance(d, dict) else None)
    return bool(jobs)


async def main():
    async with aiohttp.ClientSession(headers={"User-Agent": "jobwatch/1.0"}) as session:
        async with session.get(YC_URL) as r:
            yc = json.loads(await r.text())
        known = {b["id"] for b in json.loads(COMPANIES.read_text())} if COMPANIES.exists() else set()
        found = {b["id"]: b for b in json.loads(OUT.read_text())} if OUT.exists() else {}
        known |= set(found)

        todo = [c for c in yc if c.get("status") in ("Active", "Public")
                and US_REGIONS & set(c.get("regions") or [])]
        print(f"{len(todo)} active US/remote YC companies to check")
        sem = asyncio.Semaphore(20)
        t0 = time.time()

        async def check(co):
            if time.time() - t0 > TIME_BUDGET:
                return
            async with sem:
                for slug in candidates(co):
                    for ats in ("ashby", "greenhouse", "lever"):
                        bid = f"{ats}:{slug}"
                        if bid in known:
                            return  # already watching this company
                        if await try_board(session, ats, slug):
                            found[bid] = {"ats": ats, "slug": slug, "id": bid, "name": co["name"]}
                            known.add(bid)
                            return

        await asyncio.gather(*(check(c) for c in todo))

    OUT.write_text(json.dumps(sorted(found.values(), key=lambda b: b["name"].lower()), indent=1, ensure_ascii=False))
    print(f"{len(found)} startup boards saved to {OUT.name} ({time.time() - t0:.0f}s, "
          f"{STATS['retry']} rate-limit retries, {STATS['gave_up']} checks gave up)")


if __name__ == "__main__":
    if sys.platform.startswith("win"):
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    asyncio.run(main())
