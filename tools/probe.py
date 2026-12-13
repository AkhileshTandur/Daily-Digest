import json, re, urllib.request, urllib.error, time
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36",
      "Accept-Language": "en-US,en;q=0.9"}


def get(url, data=None, headers=None):
    h = dict(UA); h.update(headers or {})
    req = urllib.request.Request(url, data=data.encode() if data else None, headers=h)
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def show(name, x):
    print(f"== {name}:", str(x)[:1800].replace("\n", " "))


# Apple
c, b = get("https://jobs.apple.com/api/v1/search",
           json.dumps({"query": "", "filters": {"locations": ["postLocation-USA"]}, "page": 1, "locale": "en-us",
                       "sort": "newest", "format": {"longDate": "MMMM D, YYYY", "mediumDate": "MMM D, YYYY"}}),
           {"Content-Type": "application/json"})
try:
    d = json.loads(b)
    show("apple top", list(d.keys()))
    res = d.get("res", d)
    show("apple res keys", list(res.keys()))
    sr = res.get("searchResults") or []
    show("apple count", (len(sr), res.get("totalRecords")))
    show("apple item", sr[0] if sr else "")
    if sr:
        pid = sr[0].get("positionId") or sr[0].get("id")
        for u in [f"https://jobs.apple.com/api/v1/jobDetails/{pid}", f"https://jobs.apple.com/api/role/detail/{pid}"]:
            c2, b2 = get(u)
            show(f"apple detail {u[-40:]} HTTP {c2}", b2[:700])
except Exception as e:
    show("apple error", (c, e, b[:300]))

# Microsoft (retry if rate limited)
for attempt in range(3):
    c, b = get("https://apply.careers.microsoft.com/api/pcsx/search?domain=microsoft.com&query=&location=United%20States&start=0&sort_by=timestamp")
    if c == 200:
        break
    time.sleep(10)
try:
    d = json.loads(b)
    pos = d["data"]["positions"]
    show("ms count", (len(pos), d["data"].get("count"), list(d["data"].keys())))
    show("ms item keys", list(pos[0].keys()))
    show("ms item", {k: pos[0].get(k) for k in ("id", "displayJobId", "name", "standardizedLocations", "postedTs", "positionUrl")})
    pid = pos[0]["id"]
    for u in [f"https://apply.careers.microsoft.com/api/pcsx/position_details?position_id={pid}&domain=microsoft.com&hl=en",
              f"https://apply.careers.microsoft.com/careers/job/{pid}"]:
        time.sleep(2)
        c2, b2 = get(u)
        show(f"ms detail {u[-70:]} HTTP {c2}", re.sub(r"\s+", " ", b2)[:700])
except Exception as e:
    show("ms error", (c, e, b[:300]))

# Google
c, b = get("https://www.google.com/about/careers/applications/jobs/results/?location=United%20States&target_level=EARLY&sort_by=date")
i = b.find("jobs/results/")
show("google around first link", re.sub(r"\s+", " ", b[max(0, i - 1200):i + 1500]))
m = re.search(r"AF_initDataCallback\(\{key: 'ds:1'.{0,2500}", b, re.S)
show("google ds1", m.group(0) if m else "none")
links = re.findall(r"jobs/results/(\d{6,}-[a-z0-9-]+)", b)
if links:
    c2, b2 = get("https://www.google.com/about/careers/applications/jobs/results/" + links[0])
    t = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", b2))
    j = t.find("Minimum qualifications")
    show(f"google detail HTTP {c2}", t[max(0, j - 300):j + 600])
