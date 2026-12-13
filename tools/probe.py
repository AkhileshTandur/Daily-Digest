import json, re, urllib.request, urllib.error
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36",
      "Accept-Language": "en-US,en;q=0.9"}
def get(name, url, data=None, headers=None, pat=None):
    h = dict(UA); h.update(headers or {})
    try:
        req = urllib.request.Request(url, data=data.encode() if data else None, headers=h)
        with urllib.request.urlopen(req, timeout=25) as r:
            body = r.read().decode("utf-8", "replace"); code = r.status
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:300]; code = e.code
    except Exception as e:
        print(f"== {name}: ERROR {type(e).__name__} {e}"); return
    hits = re.findall(pat, body)[:5] if pat else []
    print(f"== {name}: HTTP {code}, {len(body)} bytes, matches={len(re.findall(pat, body)) if pat else '-'}")
    print("   sample:", hits if hits else body[:400].replace("\n", " "))
get("google html", "https://www.google.com/about/careers/applications/jobs/results/?location=United%20States&target_level=EARLY&sort_by=date",
    pat=r"jobs/results/(\d{6,}-[a-z0-9-]+)")
get("google api v3", "https://careers.google.com/api/v3/search/?location=United%20States&page_size=20&sort_by=date&target_level=EARLY")
get("ms gcs", "https://gcsservices.careers.microsoft.com/search/api/v1/search?l=en_us&pg=1&pgSz=20&o=Recent&flt=true&lc=United%20States",
    pat=r'"title":"([^"]+)"')
get("ms eightfold", "https://apply.careers.microsoft.com/api/apply/v2/jobs?domain=microsoft.com&start=0&num=20&location=United%20States&sort_by=timestamp",
    pat=r'"name":"([^"]+)"')
get("ms pcsx", "https://apply.careers.microsoft.com/api/pcsx/search?domain=microsoft.com&query=&location=United%20States&start=0&sort_by=timestamp",
    pat=r'"name":"([^"]+)"')
get("apple html", "https://jobs.apple.com/en-us/search?location=united-states-USA&sort=newest", pat=r'/en-us/details/(\d+[^"]*)')
get("apple api", "https://jobs.apple.com/api/role/search",
    data=json.dumps({"query": "", "filters": {"postingpostLocation": ["postLocation-USA"]}, "page": 1, "locale": "en-us", "sort": "newest"}),
    headers={"Content-Type": "application/json"}, pat=r'"postingTitle":"([^"]+)"')
get("apple api v1", "https://jobs.apple.com/api/v1/search",
    data=json.dumps({"query": "", "filters": {"locations": ["postLocation-USA"]}, "page": 1, "locale": "en-us", "sort": "newest", "format": {"longDate": "MMMM D, YYYY", "mediumDate": "MMM D, YYYY"}}),
    headers={"Content-Type": "application/json"}, pat=r'"postingTitle":"([^"]+)"')
get("meta html", "https://www.metacareers.com/jobs?sort_by_new=true&offices[0]=North%20America", pat=r'/jobs/(\d{10,})')
get("meta v2", "https://www.metacareers.com/jobsearch?sort_by_new=true", pat=r'/(?:v2/)?jobs/(\d{10,})')
get("linkedin guest", "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=new%20grad%20software%20engineer&location=United%20States&f_TPR=r3600&start=0",
    pat=r'urn:li:jobPosting:(\d+)')
get("linkedin guest2", "https://www.linkedin.com/jobs-guest/jobs/api/seeMoreJobPostings/search?keywords=entry%20level%20data&location=United%20States&f_TPR=r3600&f_E=2&start=0",
    pat=r'base-search-card__title">\s*([^<]+)')
