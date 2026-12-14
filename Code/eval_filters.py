#!/usr/bin/env python3
"""Filter check on real data: run every open job through the same filters as a new
posting and print a sample of what would be SENT and what would be DROPPED, with reasons.
Nothing is sent and no state is saved."""
import asyncio
import json
import os
import random
from collections import Counter
from datetime import timedelta

import aiohttp

import jobwatch_next as jw


async def main():
    cfg = jw.load_json(jw.CONFIG_FILE, {})
    filters = jw.Filters(cfg)
    mode = cfg.get("sponsorship_mode", "allow_unmentioned")
    companies = [c for c in jw.load_json(jw.COMPANIES_FILE, []) if c["ats"] != "workday"]
    days = int(os.getenv("EVAL_DAYS", "10"))
    sample_n = int(os.getenv("EVAL_SAMPLE", "260"))
    random.seed(7)

    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=40),
                                     headers={"User-Agent": jw.UA}) as session:
        f = jw.Fetcher(session, asyncio.Semaphore(40), 15, cfg=cfg)
        f.wants = filters.title_ok
        results = await asyncio.gather(*(f.fetch(c, cfg) for c in companies))
        all_jobs = [j for r in results if r for j in r]
        stage = Counter()
        cands = []
        for j in all_jobs:
            p = jw.parse_iso(j["posted"])
            if p and jw.NOW - p > timedelta(days=days):
                stage["older than %d days" % days] += 1
                continue
            reg = jw.region_of(j["location"])
            if reg not in filters.regions:
                stage["not US"] += 1
                continue
            if not filters.title_ok(j["title"]) or not filters.company_ok(j["company"]):
                stage["title/company filtered"] += 1
                continue
            stage["passed title+location"] += 1
            j["region"] = reg
            cands.append(j)
        # entry-level looking titles that the strict title rule drops: are any of them good jobs?
        lost = [j for j in all_jobs
                if (not jw.parse_iso(j["posted"]) or jw.NOW - jw.parse_iso(j["posted"]) <= timedelta(days=days))
                and jw.region_of(j["location"]) in filters.regions
                and (filters.level.search(j["title"]) or jw.RE_LEVEL_NUM.search(j["title"]))
                and not filters.title_ok(j["title"])]
        random.shuffle(lost)
        print(f"EVAL entry-level titles dropped by the title rule: {len(lost)}")
        for j in lost[:150]:
            print(f"EVAL LOST | {j['company'][:28]} | {j['title'][:80]}")
        print(f"EVAL boards read: {sum(1 for r in results if r)}/{len(companies)}, open jobs: {len(all_jobs)}")
        print("EVAL stages:", dict(stage))

        # spread the sample over companies so one big company doesn't fill it
        random.shuffle(cands)
        per, picked = Counter(), []
        for j in cands:
            if per[j["company"]] < 2:
                per[j["company"]] += 1
                picked.append(j)
            if len(picked) >= sample_n:
                break

        async def check(j):
            try:
                text = await asyncio.wait_for(f.describe(j), timeout=60)
            except Exception:
                text = None
            j["sponsorship"], j["sponsor_quote"] = jw.sponsorship(text)
            j["years"] = jw.years_required(text)
            j["senior_desc"] = not text or bool(jw.RE_SENIOR_DESC.search(text))
            j["entry_desc"] = bool(text and jw.RE_ENTRY_DESC.search(text))

        await asyncio.gather(*(check(j) for j in picked))
        reasons = Counter()
        for j in picked:
            ok, why = jw.decide(j, filters, mode)
            reasons["SEND" if ok else why] += 1
            tag = "SEND" if ok else "DROP"
            print(f"EVAL {tag} | {j['company'][:28]} | {j['title'][:70]} | {j['location'][:45]} | "
                  f"yrs={j['years']} plain={filters.is_plain(j['title'])} entry={j['entry_desc']} "
                  f"spons={j['sponsorship']} | {why} | {j['url']}")
            if j["sponsorship"] in ("no", "yes"):
                print(f"EVAL   quote: {j['sponsor_quote'][:200]}")
        print("EVAL decisions on sample:", dict(reasons))


if __name__ == "__main__":
    asyncio.run(main())
