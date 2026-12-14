#!/usr/bin/env python3
"""One-time catch-up: every new grad / entry-level role that is open right now.

Uses the same boards and the same checks as jobwatch.py (US only, tech role,
experience, graduation year, sponsorship), but looks at every open job instead of
only new ones, and searches Workday and the big-tech sites for graduate roles.
Writes backlog_newgrad.json and backlog_newgrad.csv. Sends nothing.
"""
import asyncio
import csv
import json
import os
import time
from collections import Counter

import aiohttp

import jobwatch as jw

OUT_JSON = jw.ROOT / "backlog_newgrad.json"
OUT_CSV = jw.ROOT / "backlog_newgrad.csv"
WORKDAY_QUERIES = ["graduate"]
FETCH_BUDGET = 25 * 60      # non-Workday boards and big tech
WORKDAY_BUDGET = 45 * 60    # Workday is slow (rate limits): stop after this
DESCRIBE_BUDGET = 40 * 60   # reading job descriptions


async def microsoft_grad(f, c):
    out = {}
    for q in ("new grad", "university graduate", "entry level", "software engineer"):
        for start in range(0, 100, 10):
            d = await f.request("GET", "https://apply.careers.microsoft.com/api/pcsx/search?domain=microsoft.com"
                                       f"&query={q.replace(' ', '%20')}&location=United%20States&start={start}")
            for j in (d.get("data") or {}).get("positions") or []:
                out[j["id"]] = jw.job(c, "microsoft", j["id"], j.get("name"),
                                      "; ".join(j.get("standardizedLocations") or j.get("locations") or []),
                                      f"https://apply.careers.microsoft.com/careers/job/{j['id']}",
                                      jw.datetime.fromtimestamp(j["postedTs"], tz=jw.timezone.utc) if j.get("postedTs") else None)
    return list(out.values())


async def apple_grad(f, c):
    out = {}
    for q in ("new grad", "university", "entry level", "associate"):
        for page in (1, 2, 3):
            body = {"query": q, "filters": {"locations": ["postLocation-USA"]}, "page": page, "locale": "en-us",
                    "sort": "relevance", "format": {"longDate": "MMMM D, YYYY", "mediumDate": "MMM D, YYYY"}}
            d = await f.request("POST", "https://jobs.apple.com/api/v1/search", json=body,
                                headers={"Accept": "application/json"})
            for j in (d.get("res") or {}).get("searchResults") or []:
                pid = j.get("positionId") or j.get("id")
                locs = ["; ".join(x for x in [l.get("city"), l.get("stateProvince"), l.get("countryName")] if x)
                        or l.get("name", "") for l in j.get("locations") or []]
                out[pid] = jw.job(c, "apple", pid, j.get("postingTitle"), " | ".join(locs),
                                  f"https://jobs.apple.com/en-us/details/{pid}/{j.get('transformedPostingTitle', '')}",
                                  jw.parse_iso(j.get("postDateInGMT")))
    return list(out.values())


async def google_grad(f, c):
    out = {}
    for page in range(1, 11):
        html_page = await f.request(
            "GET", "https://www.google.com/about/careers/applications/jobs/results/"
                   f"?location=United%20States&target_level=EARLY&page={page}", text=True)
        m = jw.re.search(r"AF_initDataCallback\(\{key: 'ds:1', hash: '\d+', data:(.*?), sideChannel: \{\}\}\);",
                         html_page, jw.re.S)
        if not m:
            break
        rows = (json.loads(m.group(1)) or [[]])[0] or []
        if not rows:
            break
        for row in rows:
            if not isinstance(row, list) or len(row) < 2:
                continue
            strings = list(jw._strings(row))
            locs = sorted({x for x in strings if jw.re.search(r", USA$|United States$", x) and len(x) < 80})
            slug = jw.re.sub(r"[^a-z0-9]+", "-", str(row[1]).lower()).strip("-")
            desc = jw.html_to_text(" ".join(x for x in strings if len(x) > 40))
            out[row[0]] = jw.job(c, "google", row[0], row[1], "; ".join(locs) or "United States",
                                 f"https://www.google.com/about/careers/applications/jobs/results/{row[0]}-{slug}",
                                 None, desc=desc)
    return list(out.values())


async def main():
    t0 = time.time()
    cfg = jw.load_json(jw.CONFIG_FILE, {})
    filters = jw.Filters(cfg)
    mode = cfg.get("sponsorship_mode", "allow_unmentioned")
    companies = jw.load_json(jw.COMPANIES_FILE, [])
    async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(limit=40),
                                     headers={"User-Agent": jw.UA}) as session:
        f = jw.Fetcher(session, asyncio.Semaphore(40), 20, cfg=cfg)
        f.wants = filters.title_ok
        f.workday_429 = -10**9  # never give up on Workday in this one-time run

        async def fetch(c):
            try:
                if c["ats"] == "workday":
                    return await f.workday(c, WORKDAY_QUERIES)
                if c["ats"] == "microsoft":
                    return await microsoft_grad(f, c)
                if c["ats"] == "apple":
                    return await apple_grad(f, c)
                if c["ats"] == "google":
                    return await google_grad(f, c)
                return await f.fetch(c, cfg)
            except Exception as e:
                f.failed[c["id"]] = f"{type(e).__name__}: {e}"[:100]
                return None

        async def run_with_budget(group, budget, label):
            tasks = [asyncio.create_task(fetch(c)) for c in group]
            done, pending = await asyncio.wait(tasks, timeout=budget) if tasks else (set(), set())
            for t in pending:
                t.cancel()
            out = [t.result() if t in done and not t.cancelled() else None for t in tasks]
            print(f"{label}: read {sum(1 for r in out if r is not None)}/{len(group)} boards, "
                  f"{len(pending)} not reached in time, {time.time() - t0:.0f}s", flush=True)
            return out

        fast = [c for c in companies if c["ats"] != "workday"]
        slow = [c for c in companies if c["ats"] == "workday"]
        results = await run_with_budget(fast, FETCH_BUDGET, "non-Workday")
        results += await run_with_budget(slow, WORKDAY_BUDGET, "Workday")
        fails = Counter(f"{k.split(':')[0]} {v}" for k, v in f.failed.items())
        print("failures:", fails.most_common(8))

        stage, cands, seen = Counter(), [], set()
        for r in results or []:
            for j in r or []:
                if jw.region_of(j["location"]) != "US":
                    stage["not US"] += 1
                    continue
                if not filters.title_ok(j["title"]) or not filters.company_ok(j["company"]):
                    stage["not an entry-level tech title"] += 1
                    continue
                if filters.is_plain(j["title"]):
                    stage["no new grad / entry level word in title"] += 1
                    continue
                key = (j["company"].lower(), j["title"].lower(), j["location"].lower())
                if key in seen:
                    continue
                seen.add(key)
                cands.append(j)
        print(f"{len(cands)} open entry-level titles in the US. stages: {dict(stage)}")

        async def check(j):
            try:
                text = await asyncio.wait_for(f.describe(j), timeout=90)
            except Exception:
                text = None
            j["sponsorship"], j["sponsor_quote"] = jw.sponsorship(text)
            j["years"] = jw.years_required(text)
            j["senior_desc"] = not text or bool(jw.RE_SENIOR_DESC.search(text))
            j["entry_desc"] = bool(text and jw.RE_ENTRY_DESC.search(text))
            j["grad_ok"] = jw.grad_year_ok(text, j["title"])

        tasks = [asyncio.create_task(check(j)) for j in cands]
        done, pending = await asyncio.wait(tasks, timeout=DESCRIBE_BUDGET) if tasks else (set(), set())
        for t in pending:
            t.cancel()
        print(f"read {len(done)}/{len(cands)} descriptions, {time.time() - t0:.0f}s", flush=True)

    keep, why = [], Counter()
    for j in cands:
        if "sponsorship" not in j:
            why["description not read in time"] += 1
            continue
        if jw.region_of(j["location"]) != "US":  # the job page can reveal non-US locations
            why["not US after reading the job page"] += 1
            continue
        ok, reason = jw.decide(j, filters, mode)
        why["kept" if ok else reason] += 1
        if ok:
            keep.append({
                "company": j["company"], "title": j["title"], "location": j["location"],
                "posted": (j["posted"] or "")[:10], "sponsorship": j["sponsorship"],
                "sponsor_quote": j.get("sponsor_quote", "")[:300], "years": j.get("years"),
                "url": j["url"], "source": j["ats"],
            })
    keep.sort(key=lambda x: (x["sponsorship"] != "yes", x["posted"] == "", x["posted"]), reverse=False)
    keep.sort(key=lambda x: (x["sponsorship"] != "yes"))
    OUT_JSON.write_text(json.dumps(keep, indent=1, ensure_ascii=False))
    with OUT_CSV.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(keep[0].keys()) if keep else ["company"])
        w.writeheader()
        w.writerows(keep)
    print(f"decisions: {dict(why)}")
    print(f"{len(keep)} roles saved, total {time.time() - t0:.0f}s")


if __name__ == "__main__":
    asyncio.run(main())
