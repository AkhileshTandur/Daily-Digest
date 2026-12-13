#!/usr/bin/env python3
"""jobwatch: check thousands of company job boards and alert on new entry-level tech jobs.

Every run it pulls each company's public job feed (Greenhouse, Lever, Ashby,
Workday, SmartRecruiters, Amazon), finds jobs it has never seen before, keeps the
entry-level tech ones in the US (and India if enabled), and sends them to Telegram
and/or ntfy. State lives in seen.json, so a job is only ever sent once.

Env vars (all optional):
  TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID   send alerts to Telegram
  NTFY_TOPIC                            send alerts to https://ntfy.sh/<topic>
  JOBWATCH_LIMIT                        only check the first N companies (testing)
"""
import asyncio
import html
import json
import os
import random
import re
import sys
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

import aiohttp

ROOT = Path(__file__).resolve().parent
COMPANIES_FILE = ROOT / "companies.json"
CONFIG_FILE = ROOT / "config.json"
SEEN_FILE = ROOT / "seen.json"
RECENT_FILE = ROOT / "recent_jobs.json"

UA = "Mozilla/5.0 (compatible; jobwatch/1.0; personal job alerts)"
NOW = datetime.now(timezone.utc)

# ---------------------------------------------------------------- filters

US_STATES = (
    "Alabama|Alaska|Arizona|Arkansas|California|Colorado|Connecticut|Delaware|Florida|Georgia|"
    "Hawaii|Idaho|Illinois|Indiana|Iowa|Kansas|Kentucky|Louisiana|Maine|Maryland|Massachusetts|"
    "Michigan|Minnesota|Mississippi|Missouri|Montana|Nebraska|Nevada|New Hampshire|New Jersey|"
    "New Mexico|New York|North Carolina|North Dakota|Ohio|Oklahoma|Oregon|Pennsylvania|"
    "Rhode Island|South Carolina|South Dakota|Tennessee|Texas|Utah|Vermont|Virginia|Washington|"
    "West Virginia|Wisconsin|Wyoming|District of Columbia"
)
US_ABBR = (
    "AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV|NH|NJ|"
    "NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC"
)
US_CITIES = (
    "San Francisco|San Jose|Seattle|New York City|NYC|Austin|Boston|Chicago|Los Angeles|Atlanta|"
    "Denver|Palo Alto|Mountain View|Sunnyvale|Menlo Park|Redmond|Bellevue|Santa Clara|Bay Area|"
    "Silicon Valley|Pittsburgh|Philadelphia|Dallas|Houston|Miami|Phoenix|Salt Lake City|Portland|"
    "San Diego|Raleigh|Durham|Nashville|Detroit|Minneapolis|Columbus|Charlotte|Washington DC"
)
RE_US = re.compile(rf"(?i)united states|\busa\b|\bu\.s\.a?\b|\bus\b|\bamericas?\b|\b(?:{US_STATES})\b|\b(?:{US_CITIES})\b")
RE_US_ABBR = re.compile(rf"(?:,|\s-)\s*(?:{US_ABBR})\b")
RE_INDIA = re.compile(
    r"(?i)\bindia\b|bangalore|bengaluru|hyderabad|pune|chennai|mumbai|delhi|gurgaon|gurugram|"
    r"noida|kolkata|ahmedabad|kochi|coimbatore|jaipur|thiruvananthapuram|trivandrum|mysore|mysuru"
)
RE_NON_US = re.compile(
    r"(?i)\b(canada|toronto|vancouver|montreal|uk|united kingdom|england|london|ireland|dublin|"
    r"germany|berlin|munich|france|paris|netherlands|amsterdam|spain|madrid|barcelona|portugal|"
    r"lisbon|poland|warsaw|krakow|romania|israel|tel aviv|singapore|japan|tokyo|china|shanghai|"
    r"beijing|hong kong|taiwan|korea|seoul|australia|sydney|melbourne|new zealand|brazil|"
    r"mexico|argentina|colombia|chile|philippines|vietnam|indonesia|malaysia|uae|dubai|"
    r"switzerland|zurich|sweden|stockholm|denmark|norway|finland|italy|belgium|austria|"
    r"czech|hungary|ukraine|serbia|greece|turkey|egypt|nigeria|kenya|south africa|emea|apac|"
    r"latam|europe)\b"
)
# "Engineer I", "Analyst 1", "Level 1" (not II, AI, UI, I/O)
RE_LEVEL_NUM = re.compile(r"(?<![\w./&])(?:I|1)(?![\w./+&])")


def region_of(location):
    """Return 'US', 'IN' or None for a location string."""
    loc = (location or "").strip()
    if not loc:
        return "US"  # unknown location: keep it, better a false alarm than a miss
    if RE_US.search(loc) or RE_US_ABBR.search(loc):
        return "US"
    if RE_INDIA.search(loc):
        return "IN"
    if RE_NON_US.search(loc):
        return None
    # a city we don't recognise ("Cupertino", "Hybrid") or plain "Remote": keep it,
    # a few false alarms are better than missing a US job
    return "US"


class Filters:
    def __init__(self, cfg):
        self.level = re.compile(rf"(?i)\b(?:{cfg['level_words']})\b")
        self.tech = re.compile(rf"(?i)\b(?:{cfg['tech_words']})\b")
        self.exclude = re.compile(rf"(?i)\b(?:{cfg['exclude_words']})\b")
        self.plain_ok = cfg.get("include_plain_titles", False)
        self.regions = set(cfg.get("regions", ["US"]))
        self.blocked = [b.lower() for b in cfg.get("blocked_companies", [])]

    def title_ok(self, title):
        t = title or ""
        # "Associate Product Manager" / APM are entry-level even though they say manager
        t_check = re.sub(r"(?i)associate product manager|\bapm\b", "associate product", t)
        if self.exclude.search(t_check) or re.search(r"(?i)data entry", t):
            return False
        if not self.tech.search(t):
            return False
        if self.level.search(t) or RE_LEVEL_NUM.search(t):
            return True
        return self.plain_ok

    def company_ok(self, name):
        n = (name or "").lower()
        return not any(b in n for b in self.blocked)


# ---------------------------------------------------------------- helpers

def parse_iso(s):
    if not s:
        return None
    try:
        return datetime.fromisoformat(str(s).replace("Z", "+00:00")).astimezone(timezone.utc)
    except ValueError:
        return None


def parse_ms(ms):
    try:
        return datetime.fromtimestamp(int(ms) / 1000, tz=timezone.utc)
    except (TypeError, ValueError):
        return None


def parse_workday_posted(text):
    """'Posted Today' / 'Posted Yesterday' / 'Posted 3 Days Ago' / 'Posted 30+ Days Ago'."""
    t = (text or "").lower()
    if "today" in t:
        return NOW
    if "yesterday" in t:
        return NOW - timedelta(days=1)
    m = re.search(r"(\d+)\+?\s*day", t)
    if m:
        return NOW - timedelta(days=int(m.group(1)))
    return None


def job(company, ats, jid, title, location, url, posted, date_only=False):
    return {
        "date_only": date_only,
        "key": f"{company['id']}#{jid}",
        "company": company["name"],
        "ats": ats,
        "title": (title or "").strip(),
        "location": (location or "").strip(),
        "url": url,
        "posted": posted.isoformat() if posted else None,
    }


class Fetcher:
    def __init__(self, session, sem, timeout, workday_sem=None):
        self.s = session
        self.sem = sem
        self.workday_sem = workday_sem or sem
        self.timeout = aiohttp.ClientTimeout(total=timeout)
        self.failed = {}  # company id -> reason
        self.workday_429 = 0

    async def request(self, method, url, **kw):
        sem = self.workday_sem if "myworkdayjobs.com" in url else self.sem
        for attempt in range(3):
            retry = None
            async with sem:
                try:
                    async with self.s.request(method, url, timeout=self.timeout, **kw) as r:
                        if r.status == 200:
                            return await r.json(content_type=None)
                        if r.status == 429 or r.status >= 500:
                            retry = f"HTTP {r.status}"
                            if r.status == 429 and sem is self.workday_sem:
                                self.workday_429 += 1
                        else:
                            raise LookupError(f"HTTP {r.status}")
                except (aiohttp.ClientError, asyncio.TimeoutError, json.JSONDecodeError) as e:
                    retry = type(e).__name__
            if attempt < 2:
                await asyncio.sleep(4 + attempt * 6)  # wait without holding a connection slot
        raise LookupError(retry or "gave up")

    # --- one function per job board type -------------------------------

    async def greenhouse(self, c):
        d = await self.request("GET", f"https://boards-api.greenhouse.io/v1/boards/{c['slug']}/jobs")
        return [job(c, "greenhouse", j["id"], j.get("title"), (j.get("location") or {}).get("name"),
                    j.get("absolute_url"), parse_iso(j.get("first_published") or j.get("updated_at")))
                for j in d.get("jobs", [])]

    async def lever(self, c):
        d = await self.request("GET", f"https://api.lever.co/v0/postings/{c['slug']}?mode=json")
        out = []
        for j in d if isinstance(d, list) else []:
            cat = j.get("categories") or {}
            locs = cat.get("allLocations") or [cat.get("location") or ""]
            out.append(job(c, "lever", j["id"], j.get("text"), "; ".join(l for l in locs if l),
                           j.get("hostedUrl"), parse_ms(j.get("createdAt"))))
        return out

    async def ashby(self, c):
        d = await self.request("GET", f"https://api.ashbyhq.com/posting-api/job-board/{quote(c['slug'])}")
        out = []
        for j in d.get("jobs", []):
            if j.get("isListed") is False:
                continue
            locs = [j.get("location") or ""] + [s.get("location", "") for s in j.get("secondaryLocations") or []]
            country = (((j.get("address") or {}).get("postalAddress") or {}).get("addressCountry")) or ""
            loc = "; ".join(l for l in locs if l)
            if country and country not in loc:
                loc = f"{loc} ({country})" if loc else country
            out.append(job(c, "ashby", j["id"], j.get("title"), loc, j.get("jobUrl"),
                           parse_iso(j.get("publishedAt"))))
        return out

    async def smartrecruiters(self, c):
        d = await self.request("GET", f"https://api.smartrecruiters.com/v1/companies/{c['slug']}/postings?limit=100")
        out = []
        for j in d.get("content", []):
            l = j.get("location") or {}
            country = (l.get("country") or "").upper()
            loc = ", ".join(x for x in [l.get("city"), l.get("region")] if x)
            loc = f"{loc} ({'United States' if country == 'US' else country})" if country else loc
            if l.get("remote"):
                loc += " Remote"
            out.append(job(c, "smartrecruiters", j["id"], j.get("name"), loc,
                           f"https://jobs.smartrecruiters.com/{c['slug']}/{j['id']}",
                           parse_iso(j.get("releasedDate"))))
        return out

    async def workday(self, c, queries):
        if self.workday_429 > 25:
            raise LookupError("skipped, Workday rate limit hit this run")
        base = f"https://{c['tenant']}.{c['dc']}.myworkdayjobs.com"
        api = f"{base}/wday/cxs/{c['tenant']}/{c['site']}/jobs"
        found = {}
        for q in queries:
            body = {"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": q}
            d = await self.request("POST", api, json=body, headers={"Accept": "application/json"})
            for j in d.get("jobPostings", []):
                path = j.get("externalPath")
                if not path or path in found:
                    continue
                found[path] = job(c, "workday", path, j.get("title"), j.get("locationsText"),
                                  f"{base}/en-US/{c['site']}{path}", parse_workday_posted(j.get("postedOn")),
                                  date_only=True)
        return list(found.values())

    async def amazon(self, c):
        out = []
        for country in ("USA", "IND"):
            url = ("https://www.amazon.jobs/en/search.json?offset=0&result_limit=100&sort=recent"
                   f"&country%5B%5D={country}&base_query=")
            d = await self.request("GET", url)
            for j in d.get("jobs", []):
                posted = None
                try:
                    posted = datetime.strptime(j.get("posted_date", ""), "%B %d, %Y").replace(tzinfo=timezone.utc)
                except ValueError:
                    pass
                out.append(job(c, "amazon", j.get("id_icims") or j.get("id"), j.get("title"),
                               j.get("normalized_location") or j.get("location"),
                               "https://www.amazon.jobs" + (j.get("job_path") or ""), posted, date_only=True))
        return out

    async def fetch(self, c, cfg):
        try:
            ats = c["ats"]
            if ats == "workday":
                return await self.workday(c, cfg.get("workday_queries", [""]))
            return await getattr(self, ats)(c)
        except LookupError as e:
            self.failed[c["id"]] = str(e)
        except Exception as e:  # never let one bad board kill the run
            self.failed[c["id"]] = f"{type(e).__name__}: {e}"[:120]
        return None


# ---------------------------------------------------------------- alerts

def ago(posted_iso, date_only=False):
    p = parse_iso(posted_iso)
    if not p:
        return "time not shown"
    if date_only:
        days = (NOW.date() - p.date()).days
        return "posted today" if days <= 0 else "posted yesterday" if days == 1 else f"posted {days}d ago"
    mins = int((NOW - p).total_seconds() // 60)
    if mins < 60:
        return f"posted {max(mins, 0)}m ago"
    if mins < 48 * 60:
        return f"posted {mins // 60}h ago"
    return f"posted {mins // 1440}d ago"


def pt_now():
    return NOW.astimezone(ZoneInfo("America/Los_Angeles")).strftime("%b %d, %I:%M %p PT").replace(" 0", " ")


def format_messages(jobs, limit=3800):
    head = f"🆕 <b>{len(jobs)} new job{'s' if len(jobs) != 1 else ''}</b> · {pt_now()}\n\n"
    blocks = []
    for j in jobs:
        flag = "🇮🇳 " if j["region"] == "IN" else ""
        blocks.append(
            f"{flag}<b>{html.escape(j['company'])}</b> · {html.escape(j['title'])}\n"
            f"📍 {html.escape(j['location'] or 'Location not listed')} · {ago(j['posted'], j.get('date_only'))}\n"
            f"<a href=\"{html.escape(j['url'] or '', quote=True)}\">Apply</a>\n"
        )
    msgs, cur = [], head
    for b in blocks:
        if len(cur) + len(b) + 1 > limit:
            msgs.append(cur)
            cur = ""
        cur += b + "\n"
    if cur.strip():
        msgs.append(cur)
    return msgs


async def send_alerts(session, jobs):
    if not jobs:
        return
    token, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    topic = os.getenv("NTFY_TOPIC")
    msgs = format_messages(jobs)
    if token and chat:
        for m in msgs:
            async with session.post(f"https://api.telegram.org/bot{token}/sendMessage",
                                    json={"chat_id": chat, "text": m, "parse_mode": "HTML",
                                          "disable_web_page_preview": True}) as r:
                if r.status != 200:
                    print(f"Telegram error {r.status}: {(await r.text())[:200]}", file=sys.stderr)
            await asyncio.sleep(1)
    if topic:
        for m in msgs:
            plain = re.sub(r"<a href=\"([^\"]*)\">Apply</a>", r"\1", m)
            plain = html.unescape(re.sub(r"<[^>]+>", "", plain))
            async with session.post(f"https://ntfy.sh/{topic}", data=plain.encode(),
                                    headers={"Title": "New jobs"}) as r:
                if r.status != 200:
                    print(f"ntfy error {r.status}", file=sys.stderr)
    if not (token and chat) and not topic:
        print("\n".join(msgs))


# ---------------------------------------------------------------- main

def load_json(path, default):
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return default


async def run():
    t0 = time.time()
    cfg = load_json(CONFIG_FILE, {})
    filters = Filters(cfg)
    companies = load_json(COMPANIES_FILE, [])
    if not companies:
        sys.exit("companies.json is empty. Run: python build_companies.py")
    limit = int(os.getenv("JOBWATCH_LIMIT", "0") or 0)
    if limit:
        companies = companies[:limit]

    state = load_json(SEEN_FILE, {"jobs": {}, "companies": []})
    seen, known = state.get("jobs", {}), set(state.get("companies", []))
    now_ts = int(NOW.timestamp())
    # boards that answered 404/410 are skipped for a week, then tried again
    dead = {k: v for k, v in state.get("dead", {}).items() if now_ts - v < 7 * 86400}
    # Workday blocks fast scanning, so check a rotating batch of Workday boards each run
    wd = [c for c in companies if c["ats"] == "workday"]
    others = [c for c in companies if c["ats"] != "workday"]
    per_run = cfg.get("workday_per_run", 100)
    cursor = state.get("workday_cursor", 0) % max(len(wd), 1)
    wd_batch = (wd + wd)[cursor:cursor + min(per_run, len(wd))]
    next_cursor = (cursor + len(wd_batch)) % max(len(wd), 1)
    companies = others + wd_batch
    n_dead = len(companies)
    companies = [c for c in companies if c["id"] not in dead]
    n_dead -= len(companies)
    max_age = timedelta(days=cfg.get("max_age_days", 3))

    sem = asyncio.Semaphore(cfg.get("concurrency", 40))
    conn = aiohttp.TCPConnector(limit=cfg.get("concurrency", 40), ttl_dns_cache=600)
    async with aiohttp.ClientSession(connector=conn, headers={"User-Agent": UA}) as session:
        wsem = asyncio.Semaphore(cfg.get("workday_concurrency", 8))
        f = Fetcher(session, sem, cfg.get("request_timeout_sec", 10), wsem)
        random.shuffle(companies)  # if time runs out, different boards get cut each run
        tasks = [asyncio.create_task(f.fetch(c, cfg)) for c in companies]
        budget = cfg.get("time_budget_sec", 480)
        done, pending = await asyncio.wait(tasks, timeout=budget)
        for t in pending:
            t.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        results = [t.result() if t in done and not t.cancelled() else None for t in tasks]
        n_unfinished = len(pending)

        new, total = [], 0
        for c, jobs in zip(companies, results):
            if jobs is None:
                continue
            total += len(jobs)
            first_time = c["id"] not in known  # new board: remember its jobs quietly, no flood
            known.add(c["id"])
            for j in jobs:
                if j["key"] in seen:
                    continue
                seen[j["key"]] = now_ts
                if first_time:
                    continue
                region = region_of(j["location"])
                if region not in filters.regions:
                    continue
                if not filters.title_ok(j["title"]) or not filters.company_ok(j["company"]):
                    continue
                p = parse_iso(j["posted"])
                if p and NOW - p > max_age:
                    continue  # old job that just became visible: skip
                j["region"] = region
                j["found"] = NOW.isoformat()
                new.append(j)

        new.sort(key=lambda j: j["posted"] or "", reverse=True)
        await send_alerts(session, new)

    # keep state small: forget jobs not seen for a long time
    cutoff = now_ts - cfg.get("seen_retention_days", 120) * 86400
    seen = {k: v for k, v in seen.items() if v >= cutoff}
    for cid, reason in f.failed.items():
        if "HTTP 404" in reason or "HTTP 410" in reason:
            dead[cid] = now_ts
    SEEN_FILE.write_text(json.dumps({"jobs": seen, "companies": sorted(known), "dead": dead,
                                     "workday_cursor": next_cursor},
                                    separators=(",", ":")))

    # rolling list of recent alerts (handy for other tools to read)
    recent_cut = NOW - timedelta(hours=cfg.get("recent_jobs_hours", 72))
    recent = [j for j in load_json(RECENT_FILE, []) if (parse_iso(j.get("found")) or NOW) >= recent_cut]
    recent = new + recent
    RECENT_FILE.write_text(json.dumps(recent, indent=1, ensure_ascii=False))

    ok = len(companies) - len(f.failed) - n_unfinished
    print(f"Workday batch {cursor}-{cursor + len(wd_batch)} of {len(wd)}, {f.workday_429} Workday 429s. "
          f"skipped {n_dead} dead boards, checked {ok}/{len(companies)} boards, {total} open jobs, {len(new)} new matches, "
          f"{len(f.failed)} boards failed, {n_unfinished} not reached (time limit), {time.time() - t0:.0f}s")
    if f.failed:
        reasons = {}
        for cid, why in f.failed.items():
            k = f"{cid.split(':')[0]} {why}"
            reasons[k] = reasons.get(k, 0) + 1
        print("failures by type: " + ", ".join(f"{k}: {v}" for k, v in sorted(reasons.items(), key=lambda x: -x[1])[:12]))
        sample = list(f.failed.items())[:15]
        print("failed (sample): " + ", ".join(f"{k} [{v}]" for k, v in sample))


if __name__ == "__main__":
    asyncio.run(run())
