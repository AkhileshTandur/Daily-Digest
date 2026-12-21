#!/usr/bin/env python3
"""pwc_watch: full scan of PwC's US Workday boards for entry-level engineering roles.

The main jobwatch only looks at the 20 newest postings per Workday board and reaches
each board about once every half day. This script searches PwC's boards in full with
engineering keywords, so no new-grad SWE, AI/ML, data or FDE role is missed.

New matches go to the same Telegram chat / ntfy topic as jobwatch.
State lives in pwc_seen.json, so each job is sent once.

Env vars (all optional):
  TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID   send alerts to Telegram
  NTFY_TOPIC                            send alerts to https://ntfy.sh/<topic>
  PWC_TEST=true                         also send a "connected" message
"""
import html
import json
import os
import re
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
STATE_FILE = ROOT / "pwc_seen.json"
BASE = "https://pwc.wd3.myworkdayjobs.com"
SITES = ["US_Entry_Level_Careers", "US_Experienced_Careers", "Global_Campus_Careers"]
QUERIES = [
    "software", "engineer", "engineering", "developer", "AI", "artificial intelligence",
    "machine learning", "data scientist", "data engineering", "cloud", "devops",
    "forward deployed", "full stack", "2027",
]

TECH = re.compile(
    r"\b(software|engineer|engineering|developer|ai|genai|llm|artificial intelligence|"
    r"machine learning|ml|data scien\w*|data engineer\w*|cloud|devops|forward deployed|"
    r"full[- ]?stack|platform|automation engineer)\b", re.I)
LEVEL = re.compile(r"\b(associate|new grad|entry[- ]level|20(27|28))\b", re.I)
EXCLUDE = re.compile(
    r"\b(senior|sr\.?|manager|director|partner|principal|lead|leader|head|intern|"
    r"internship|trainee|tax jd|accounting|accountant|audit|sox|cpa|"
    r"20(2[0-6]))\b", re.I)  # start years before 2027 are too early for a May 2027 grad
NON_US = re.compile(
    r"\b(india|canada|united kingdom|uk|mexico|brazil|philippines|poland|ireland|"
    r"germany|australia|singapore|china|japan|argentina|romania|slovakia)\b", re.I)

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
PT = ZoneInfo("America/Los_Angeles")


def http(method, url, body=None, headers=None, timeout=20):
    data = json.dumps(body).encode() if body is not None else None
    h = {"User-Agent": UA, "Accept": "application/json", **(headers or {})}
    if data is not None:
        h["Content-Type"] = "application/json"
    for attempt in range(4):
        try:
            req = urllib.request.Request(url, data=data, headers=h, method=method)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.loads(r.read().decode())
        except Exception as e:  # 429s and timeouts: back off and retry
            print(f"  retry {attempt + 1} for {url}: {e}")
            time.sleep(4 * (attempt + 1))
    return None


def search(site, query):
    api = f"{BASE}/wday/cxs/pwc/{site}/jobs"
    out, offset, total = {}, 0, None
    while total is None or offset < total:
        d = http("POST", api, {"appliedFacets": {}, "limit": 20, "offset": offset, "searchText": query})
        if not d:
            break
        if total is None:
            total = min(d.get("total", 0), 400)
        posts = d.get("jobPostings", [])
        if not posts:
            break
        for j in posts:
            path = j.get("externalPath")
            if path:
                out[path] = {
                    "key": f"{site}{path}",
                    "site": site,
                    "path": path,
                    "title": (j.get("title") or "").strip(),
                    "location": j.get("locationsText") or "",
                    "posted": j.get("postedOn") or "",
                    "url": f"{BASE}/en-US/{site}{path}",
                }
        offset += 20
        time.sleep(0.7)
    return out


from jobwatch import region_of, sponsorship, years_required, grad_year_ok, Filters  # same checks as the main watcher

_CFG = json.loads((ROOT / "config.json").read_text(encoding="utf-8"))
FILTERS = Filters(_CFG)
MAX_YEARS = _CFG.get("max_years_experience", 3)


def is_us(location):
    # every listed place must be checkable; a posting is kept only if region_of says US
    return region_of(location) == "US"


def wanted(job):
    t = job["title"]
    return bool(TECH.search(t) and LEVEL.search(t) and not EXCLUDE.search(t)
                and not re.search(r"\btax\s+llm\b", t, re.I)
                and FILTERS.title_ok(t) and is_us(job["location"]))


def add_details(job):
    """Pull locations, start date and the H-1B line from the posting."""
    d = http("GET", f"{BASE}/wday/cxs/pwc/{job['site']}{job['path']}")
    info = (d or {}).get("jobPostingInfo", {})
    if not info:
        job["skip"] = True  # description unreadable: don't send it unchecked
        return job
    locs = [info.get("location")] + (info.get("additionalLocations") or [])
    locs = [l for l in locs if l]
    if locs:
        job["location"] = ", ".join(locs[:6]) + (f" +{len(locs) - 6} more" if len(locs) > 6 else "")
    text = html.unescape(re.sub(r"<[^>]+>", " ", info.get("jobDescription", "")))
    m = re.search(r"salary range for this position is:?\s*(\$[\d,]+(?:\.\d{2})?\s*-\s*\$[\d,]+(?:\.\d{2})?)", text, re.I)
    if m:
        job["pay"] = m.group(1)
    job["no_h1b"] = "H-1B lottery" in text
    spons, quote = sponsorship(text)
    yrs = years_required(text)
    if (not is_us(job["location"]) or spons in ("no", "unreadable") or job["no_h1b"]
            or (yrs is not None and yrs > MAX_YEARS) or grad_year_ok(text, job["title"]) is False):
        job["skip"] = True
        print(f"  skipped: {job['title']} ({spons} {quote[:80]!r}, years={yrs})")
    time.sleep(0.7)
    return job


def format_messages(jobs, header, limit=3800):
    msgs, cur = [], f"<b>{header}</b>\n\n"
    for j in jobs:
        bits = [x for x in (j.get("location"), j.get("pay"), j.get("posted")) if x]
        if j.get("no_h1b"):
            bits.append("no H-1B lottery sponsorship")
        block = (f"• <b>{html.escape(j['title'])}</b>\n  {html.escape(' · '.join(bits))}\n"
                 f"  <a href=\"{j['url']}\">Apply</a>\n\n")
        if len(cur) + len(block) > limit:
            msgs.append(cur)
            cur = ""
        cur += block
    if cur.strip():
        msgs.append(cur)
    return msgs


def send(msgs, title="PwC jobs"):
    token, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    topic = os.getenv("NTFY_TOPIC")
    for m in msgs:
        if token and chat:
            r = http("POST", f"https://api.telegram.org/bot{token}/sendMessage",
                     {"chat_id": chat, "text": m, "parse_mode": "HTML", "disable_web_page_preview": True})
            if not r:
                print("Telegram send failed", file=sys.stderr)
        if topic:
            plain = re.sub(r"<a href=\"([^\"]*)\">Apply</a>", r"\1", m)
            plain = html.unescape(re.sub(r"<[^>]+>", "", plain))
            req = urllib.request.Request(f"https://ntfy.sh/{topic}", data=plain.encode(),
                                         headers={"Title": title}, method="POST")
            try:
                urllib.request.urlopen(req, timeout=20)
            except Exception as e:
                print(f"ntfy error {e}", file=sys.stderr)
        if not (token and chat) and not topic:
            print(m)
        time.sleep(1)


def main():
    state = json.loads(STATE_FILE.read_text()) if STATE_FILE.exists() else {}
    seen = state.setdefault("seen", {})
    first_run = not seen
    today = datetime.now(PT).strftime("%Y-%m-%d")

    if os.getenv("PWC_TEST") == "true":
        send(["✅ PwC watch connected. New PwC engineering roles will show up here."])

    found = {}
    for site in SITES:
        for q in QUERIES:
            res = search(site, q)
            print(f"{site} / {q!r}: {len(res)}")
            found.update({j["key"]: j for j in res.values()})
    print(f"Unique PwC postings: {len(found)}")

    if not found:
        if state.get("last_ok", True):
            send(["⚠️ PwC watch found 0 postings. Workday may have blocked the runner or "
                  "changed its API. Check the Actions log."])
        state["last_ok"] = False
        STATE_FILE.write_text(json.dumps(state, indent=1, sort_keys=True))
        return
    state["last_ok"] = True

    new = []
    for key, job in found.items():
        if key in seen:
            continue
        seen[key] = today
        if wanted(job):
            job = add_details(job)
            if not job.get("skip"):
                new.append(job)

    # forget jobs that have been gone for a long time
    cutoff = 180
    for key in list(seen):
        if key not in found:
            try:
                age = (datetime.now(PT).date() - datetime.fromisoformat(seen[key]).date()).days
            except ValueError:
                age = 0
            if age > cutoff:
                del seen[key]

    if new:
        new.sort(key=lambda j: ("2027" not in j["title"] and "2028" not in j["title"], j["title"]))
        header = (f"PwC: {len(new)} current entry-level engineering roles (first scan)" if first_run
                  else f"PwC: {len(new)} new engineering role{'s' if len(new) > 1 else ''}")
        send(format_messages(new, header))
        state.setdefault("sent", {}).update({j["key"]: {"title": j["title"], "url": j["url"], "date": today} for j in new})
    else:
        print("No new matching PwC roles.")

    STATE_FILE.write_text(json.dumps(state, indent=1, sort_keys=True))


if __name__ == "__main__":
    main()
