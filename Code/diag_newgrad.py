#!/usr/bin/env python3
"""Diagnosis: every role with a new grad word in its title posted in the last N days,
and for each one the step that would stop it (or SEND). Sends nothing, saves nothing."""
import asyncio
import json
import os
import re
from collections import Counter
from datetime import timedelta

import aiohttp

import jobwatch as jw

RE_NEWGRAD = re.compile(r"(?i)new\s*grad|graduate|university|college|campus|early[- ]career|entry[- ]level|"
                        r"class of|20(?:26|27)\b|junior|\bjr\b|associate|\b(?:I|1)\b")


async def main():
    days = int(os.getenv("DIAG_DAYS", "4"))
    cfg = jw.load_json(jw.CONFIG_FILE, {})
    filters = jw.Filters(cfg)
    mode = cfg.get("sponsorship_mode", "allow_unmentioned")
    companies = [c for c in jw.load_json(jw.COMPANIES_FILE, []) if c["ats"] != "workday"]
    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=40),
                                     headers={"User-Agent": jw.UA}) as session:
        f = jw.Fetcher(session, asyncio.Semaphore(40), 15, cfg=cfg)
        f.wants = filters.title_ok
        results = await asyncio.gather(*(f.fetch(c, cfg) for c in companies))
        jobs = [j for r in results if r for j in r]
        print(f"DIAG boards read {sum(1 for r in results if r)}/{len(companies)}, open jobs {len(jobs)}")
        recent = []
        for j in jobs:
            p = jw.parse_iso(j["posted"])
            if not p or jw.NOW - p > timedelta(days=days):
                continue
            if not RE_NEWGRAD.search(j["title"]):
                continue
            recent.append(j)
        print(f"DIAG entry-level-worded titles posted in the last {days} days: {len(recent)}")
        stage = Counter()
        todo = []
        for j in recent:
            reg = jw.region_of(j["location"])
            if reg not in filters.regions:
                j["stop"] = "not US"
            elif not filters.company_ok(j["company"]):
                j["stop"] = "blocked company"
            elif not filters.title_ok(j["title"]):
                j["stop"] = "title rule"
            else:
                j["stop"] = None
                todo.append(j)

        async def check(j):
            try:
                text = await asyncio.wait_for(f.describe(j), timeout=60)
            except Exception:
                text = None
            j["sponsorship"], j["sponsor_quote"] = jw.sponsorship(text)
            j["years"] = jw.years_required(text)
            j["senior_desc"] = not text or bool(jw.RE_SENIOR_DESC.search(text))
            j["entry_desc"] = bool(text and jw.RE_ENTRY_DESC.search(text))
            j["grad_ok"] = jw.grad_year_ok(text, j["title"])
            if jw.region_of(j["location"]) not in filters.regions:
                j["stop"] = "not US (job page)"
                return
            ok, why = jw.decide(j, filters, mode)
            j["stop"] = None if ok else why

        await asyncio.gather(*(check(j) for j in todo))
        for j in recent:
            stage[j["stop"] or "SEND"] += 1
        print("DIAG outcome:", dict(stage))
        # print every strong new-grad title, and a sample of the rest
        strong = re.compile(r"(?i)new\s*grad|graduate|university|college|campus|early[- ]career|entry[- ]level|class of|2027")
        for j in sorted(recent, key=lambda x: (x["stop"] or "")):
            if strong.search(j["title"]) or j["stop"] is None or j["stop"] not in ("not US", "title rule"):
                print(f"DIAG {j['stop'] or 'SEND'} | {j['company'][:26]} | {j['title'][:80]} | {j['location'][:40]} | "
                      f"posted {j['posted'][:16] if j['posted'] else '?'} | {j['url']}")
        print("DIAG --- title-rule drops (sample):")
        for j in [x for x in recent if x["stop"] == "title rule"][:80]:
            print(f"DIAG TITLE | {j['company'][:26]} | {j['title'][:90]}")


if __name__ == "__main__":
    asyncio.run(main())
