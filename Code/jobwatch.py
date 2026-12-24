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
import unicodedata
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import quote, unquote
from zoneinfo import ZoneInfo

import aiohttp

ROOT = Path(__file__).resolve().parent
COMPANIES_FILE = ROOT / "companies.json"
CONFIG_FILE = ROOT / "config.json"
# JOBWATCH_MODE=workday runs only the Workday boards, slowly and nonstop, in a process of its
# own (Workday refuses fast checking). It keeps its own state and alert log.
MODE = os.getenv("JOBWATCH_MODE", "")
# "workday": the slow Workday lane. "fast": top companies + new grad lists every 5 minutes.
SEEN_FILE = ROOT / {"workday": "seen_workday.json", "fast": "seen_fast.json"}.get(MODE, "seen.json")
RECENT_FILE = ROOT / {"workday": "recent_jobs_workday.json", "fast": "recent_jobs_fast.json"}.get(MODE, "recent_jobs.json")
ALL_RECENT_FILES = [ROOT / "recent_jobs.json", ROOT / "recent_jobs_workday.json", ROOT / "recent_jobs_fast.json"]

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
RE_US = re.compile(rf"(?i)united states|\busa\b|\bu\.s\.a?\b|\bus\b|\b(?:north )?americas?\b|\b(?:{US_STATES})\b|\b(?:{US_CITIES})\b")
# "Latin America", "South America" are not the US
RE_NOT_US_AMERICA = re.compile(r"(?i)\b(?:latin|south|central)\s+america")
RE_US_ABBR = re.compile(rf"(?:,|\s-)\s*(?:{US_ABBR})\b")
RE_INDIA = re.compile(
    r"(?i)\bindia\b|bangalore|bengaluru|hyderabad|pune|chennai|mumbai|delhi|gurgaon|gurugram|"
    r"noida|kolkata|ahmedabad|kochi|coimbatore|jaipur|thiruvananthapuram|trivandrum|mysore|mysuru|"
    r"karnataka|telangana|maharashtra|tamil nadu|andhra pradesh|kerala|gujarat|haryana|"
    r"uttar pradesh|west bengal"
)
# "City, KA, IN": a region code then IN means India, "Indianapolis, IN" stays Indiana
RE_INDIA_CODE = re.compile(r",\s*[A-Za-z]{2,}\s*,\s*IN\s*$")
RE_NON_US = re.compile(
    r"(?i)\b(afghanistan|albania|algeria|andorra|angola|antigua|argentina|armenia|australia|austria|azerbaijan|bahamas|bahrain|bangladesh|barbados|belarus|belgium|belize|benin|bhutan|bolivia|bosnia|botswana|brazil|brunei|bulgaria|burkina faso|burundi|cambodia|cameroon|canada|cape verde|chad|chile|china|colombia|comoros|congo|costa rica|croatia|cuba|cyprus|czech|czechia|denmark|djibouti|dominican republic|ecuador|egypt|el salvador|estonia|eswatini|ethiopia|fiji|finland|france|gabon|gambia|germany|ghana|greece|grenada|guatemala|guinea|guyana|haiti|honduras|hong kong|hungary|iceland|indonesia|iran|iraq|ireland|israel|italy|ivory coast|cote d'ivoire|jamaica|japan|jordan|kazakhstan|kenya|kosovo|kuwait|kyrgyzstan|laos|latvia|lebanon|lesotho|liberia|libya|liechtenstein|lithuania|luxembourg|macau|madagascar|malawi|malaysia|maldives|mali|malta|mauritania|mauritius|mexico|moldova|monaco|mongolia|montenegro|morocco|mozambique|myanmar|namibia|nepal|netherlands|new zealand|nicaragua|niger|nigeria|north macedonia|norway|oman|pakistan|palestine|panama|papua new guinea|paraguay|peru|philippines|poland|portugal|qatar|romania|russia|rwanda|saudi arabia|ksa|senegal|serbia|seychelles|sierra leone|singapore|slovakia|slovenia|somalia|south africa|south korea|korea|spain|sri lanka|sudan|suriname|sweden|switzerland|syria|taiwan|tajikistan|tanzania|thailand|togo|trinidad|tunisia|turkey|türkiye|turkmenistan|uganda|ukraine|uae|united arab emirates|uk|united kingdom|england|scotland|wales|northern ireland|uruguay|uzbekistan|venezuela|vietnam|viet nam|yemen|zambia|zimbabwe|emea|apac|latam|europe|asia|middle east|africa|oceania|"
    r"toronto|vancouver|montreal|ottawa|calgary|waterloo|london|dublin|berlin|munich|hamburg|frankfurt|paris|amsterdam|madrid|barcelona|lisbon|warsaw|krakow|wroclaw|bucharest|cluj|sofia|belgrade|kyiv|kiev|prague|budapest|vienna|zurich|geneva|zug|basel|lausanne|bern|lugano|yogyakarta|stockholm|copenhagen|oslo|helsinki|tallinn|riga|vilnius|milan|milano|rome|brussels|athens|istanbul|tel aviv|haifa|riyadh|jeddah|dammam|neom|dubai|abu dhabi|doha|cairo|lagos|nairobi|johannesburg|cape town|singapore|tokyo|osaka|shanghai|beijing|shenzhen|guangzhou|hangzhou|taipei|seoul|sydney|melbourne|brisbane|auckland|manila|jakarta|bangkok|kuala lumpur|ho chi minh|hồ chí minh|hanoi|são paulo|sao paulo|rio de janeiro|mexico city|guadalajara|monterrey|bogota|bogotá|medellin|medellín|lima|santiago|buenos aires|montevideo|karachi|lahore|islamabad|dhaka|colombo|kathmandu)\b"
)
# "Engineer I", "Analyst 1", "Level 1" (not II, AI, UI, I/O)
RE_LEVEL_NUM = re.compile(r"(?<![\w./&])(?:I|1)(?![\w./+&])")


# SmartRecruiters jobs carry their country as "(country VN)", written by our own fetcher
RE_COUNTRY_CODE = re.compile(r"\(country ([A-Za-z]{2})\)")


# ISO codes that are not also US state codes, as their own token: "-REMOTE, AU-", "Belo Horizonte, BRA"
RE_FOREIGN_CODE = re.compile(
    r"(?:^|[\s,(/-])(AU|UK|GB|FR|NL|ES|IE|PL|SG|JP|CN|KR|BR|MX|CL|PH|VN|AE|NZ|SE|DK|NO|FI|CH|AT|BE|PT|CZ|"
    r"RO|HU|GR|TR|EG|NG|KE|ZA|TW|HK|TH|PK|BD|LK|UA|RU|CR|UY|PE|EE|LV|LT|BG|RS|HR|SK|SI|LU|IS|"
    r"BRA|CAN|GBR|DEU|FRA|MEX|JPN|CHN|AUS|IRL|ESP|ITA|NLD|POL|ISR|SGP|KOR|ARE|SAU|CRI|ARG|COL|CHL|PHL|"
    r"VNM|ZAF|EGY|TUR|ROU|CZE|HUN|SWE|NOR|DNK|FIN|CHE|AUT|BEL|PRT|NZL|TWN|HKG|THA|PAK|UKR|POR)(?=$|[\s,)/-])")
RE_FOREIGN_CITY = re.compile(
    r"(?i)\b(adelaide|perth|canberra|hobart|gold coast|wellington|christchurch|edmonton|winnipeg|halifax|"
    r"quebec|edinburgh|glasgow|leeds|belfast|cardiff|lyon|marseille|toulouse|rotterdam|utrecht|eindhoven|"
    r"the hague|antwerp|ghent|cologne|köln|stuttgart|düsseldorf|dusseldorf|leipzig|dresden|nuremberg|"
    r"gothenburg|malmö|malmo|aarhus|bergen|tampere|espoo|porto|seville|bilbao|turin|bologna|florence|"
    r"gdansk|poznan|poznań|lodz|łódź|brno|bratislava|ljubljana|zagreb|thessaloniki|ankara|izmir|tbilisi|"
    r"yerevan|baku|almaty|tashkent|minsk|gibraltar|hsinchu|kaohsiung|busan|fukuoka|nagoya|kyoto|yokohama|"
    r"chengdu|wuhan|nanjing|suzhou|penang|cebu|da nang|phnom penh|yangon|chiang mai|amman|beirut|muscat|"
    r"manama|accra|kigali|addis ababa|casablanca|tunis|kampala|dar es salaam|lusaka|querétaro|queretaro|"
    r"tijuana|puebla|rosario|curitiba|porto alegre|recife|florianópolis|florianopolis|belo horizonte|"
    r"campinas|quito|guayaquil|santo domingo|asunción|asuncion|caracas|noida|bangalore|hsin-?chu|taoyuan|tainan|"
    r"basingstoke|guildford|swindon|bracknell|slough|milton keynes|sheffield|nottingham|dundee|stevenage|"
    r"farnborough|crawley|cheltenham)\b")


def region_of(location):
    """Return 'US', 'IN' or None for a location string."""
    loc = (location or "").strip()
    # "Zürich", "São Paulo", "Malmö": compare without accents so the city lists match
    loc = "".join(ch for ch in unicodedata.normalize("NFKD", loc) if not unicodedata.combining(ch))
    if not loc:
        return "US"  # unknown location: keep it, better a false alarm than a miss
    # SmartRecruiters adds the country as "(VN)", trust that code over the city text
    code = RE_COUNTRY_CODE.search(loc)
    if code:
        return {"US": "US", "IN": "IN"}.get(code.group(1).upper())
    # India first: "Bengaluru, KA, IN" and "Chennai, TN" look like US state codes
    # but a posting listing a US city too ("San Francisco, CA; Bangalore") stays US
    if RE_INDIA.search(loc) or RE_INDIA_CODE.search(loc):
        return "US" if RE_US.search(loc) else "IN"
    us_text = RE_NOT_US_AMERICA.sub(" ", loc)
    # a US state, city or "United States" wins, even next to a foreign city
    if RE_US.search(us_text):
        return "US"
    # a foreign country or city beats a bare two-letter code ("Berlin, DE" is not Delaware)
    if (RE_NON_US.search(loc) or RE_NOT_US_AMERICA.search(loc) or RE_FOREIGN_CODE.search(loc)
            or RE_FOREIGN_CITY.search(loc)):
        return None
    if RE_US_ABBR.search(loc):
        return "US"
    # a city we don't recognise ("Cupertino", "Hybrid") or plain "Remote": keep it,
    # a few false alarms are better than missing a US job
    return "US"


# A title must name a tech ROLE and a tech AREA. "Software Engineer", "Data Analyst",
# "Security Engineer" pass. "Security Officer", "Electrical Engineer", "Finance Analyst" do not.
RE_ROLE = re.compile(
    r"(?i)\b(engineer(?:ing)?|developer|programmer|scientist|researcher|analyst|architect|consultant|"
    r"swe|sde|sdet|product manager|program manager|apm|tpm|atpm)\b")
RE_TECH_AREA = re.compile(
    r"(?i)\b(software|data|ml|machine learning|ai|a\.i\.|artificial intelligence|llm|genai|gen ai|nlp|"
    r"computer vision|vision|deep learning|cloud|devops|devsecops|mlops|platform|infrastructure|site reliability|"
    r"reliability|sre|backend|back[- ]end|frontend|front[- ]end|full[- ]?stack|web|mobile|ios|android|"
    r"security|cyber|cybersecurity|appsec|network|soc|incident response|threat|detection|firmware|"
    r"embedded software|embedded|qa|quality assurance|test automation|automation|test|sdet|solutions|"
    r"forward deployed|support|implementation|integration|analytics|business intelligence|bi|"
    r"research|applied|perception|autonomy|robotics|distributed|compute|kernel|compiler|graphics|game|"
    r"api|systems|database|sql|etl|it|product|tools|build|release|growth|payments|java|python|golang|"
    r"c\+\+|\.net|salesforce|unity|quant|quantitative|business|marketing|technical|"
    r"computer|computing|information|digital|swe|sde|sdet|drivers?|linux|unix|storage)\b")
# words that turn a tech-looking title into a different field
RE_NOT_TECH = re.compile(
    r"(?i)\b(electrical|electronics?|mechanical|civil|structural|chemical|environmental|transportation|"
    r"traffic|geotechnical|hydraulic|hvac|plumbing|controls engineer|airframe|propulsion|thermal|optical|"
    r"photonics|materials?|manufacturing|industrial|ehs|asic|rtl|design verification|analog|pcb|"
    r"components? engineer|vehicle|cfd|aeroacoustics?|rf|gnc|flight control|chip design|silicon|"
    r"product developer|project developer|business developer|land developer|lab|commissioning|"
    r"sox|commissions|capital markets|yield|benefits|people analyst|behavior(?:al)? analyst|bcba|"
    r"fraud|geopolitical|hedging|workforce management|contact center|call center|"
    r"contract|contractor|temporary|temp|part[- ]time|fixed[- ]term|ftc|freelance|seasonal|1099|"
    r"expressions? of interest|work from home|shift|supervisor|officer|concierge|inspector|"
    r"coordinator|representative|mechanic|operator|assistant engineer|component|field|satellites?|spacecraft|"
    r"avionics|nand|metrology|hardware engineer|vibration|condition monitoring|people operations|people ops|"
    r"internal(?=\s*[-–:])|internal candidates?|internal only|soc (?:integration|design|architect\w*|verification)|"
    r"afsim|fedramp|govcloud|il[456]|controls|actuation|actuators?|gas|custodian|hardware|"
    r"deals?|deal desk|revenue operations|revops|sales operations|sales ops|gtm|go-to-market|"
    r"order management|billing operations|drug|pharma\w*|biologics|bioassay|formulation|structures|"
    r"ai expert|ai trainer|ai tutor|annotator|annotation|data labeling|rater)\b")
# "Software Engineer 3", "Engineer IV", "SDE III": past entry level
RE_SENIOR_NUM = re.compile(r"(?i)\b(?:engineer|developer|scientist|analyst|sde|swe|architect)\s*[,-]?\s*(?:3|4|5|6|iii|iv|v|vi)\b"
                           r"|\b(?:l[4-9]|level\s*[3-9]|e[4-9]|ic[3-9])\b")
# government employers and contractors, matched on the company name
RE_GOV_COMPANY = re.compile(
    r"(?i)\b(city and county|city of|county of|state of|department of|commonwealth of|school district|"
    r"public schools|federal|government|national laborator(?:y|ies)|national lab|nasa|jet propulsion|"
    r"army|navy|air force|marine corps|veterans affairs)\b")


class Filters:
    def __init__(self, cfg):
        self.level = re.compile(rf"(?i)\b(?:{cfg['level_words']})\b")
        self.tech = re.compile(rf"(?i)\b(?:{cfg['tech_words']})\b")
        self.exclude = re.compile(rf"(?i)\b(?:{cfg['exclude_words']})\b")
        self.plain_ok = cfg.get("include_plain_titles", False)
        self.max_years = cfg.get("max_years_experience", 3)
        self.regions = set(cfg.get("regions", ["US"]))
        self.blocked = [b.lower() for b in cfg.get("blocked_companies", [])]

    def title_ok(self, title):
        t = title or ""
        # "Associate Product Manager" / APM are entry-level even though they say manager
        t_check = re.sub(r"(?i)associate (?:technical )?(?:product|program) manager|\bapm\b|\batpm\b",
                         "associate product", t)
        if self.exclude.search(t_check) or re.search(r"(?i)data entry", t):
            return False
        if not self.tech.search(t):
            return False
        # strict check: a tech role plus a tech area, nothing from another field, not past level 2
        area_text = re.sub(r"(?i)data\s+cent(?:er|re)s?", " ", t)  # "Data Center" ops is not data work
        if not RE_ROLE.search(t) or not RE_TECH_AREA.search(area_text):
            return False
        if RE_NOT_TECH.search(t_check) or RE_SENIOR_NUM.search(t):
            return False
        if self.level.search(t) or RE_LEVEL_NUM.search(t):
            return True
        return self.plain_ok

    def is_plain(self, title):
        """True when the title has no entry-level word, so the description must prove it is junior."""
        t = title or ""
        return not (self.level.search(t) or RE_LEVEL_NUM.search(t))

    def company_ok(self, name):
        n = (name or "").lower()
        squashed = re.sub(r"[^a-z]", "", n)  # "Cityofnewyork" has no spaces
        return (not any(b in n for b in self.blocked) and not RE_GOV_COMPANY.search(name or "")
                and not re.match(r"(cityof|countyof|stateof|cityandcountyof|departmentof|commonwealthof|townof)", squashed))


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


def job(company, ats, jid, title, location, url, posted, date_only=False, desc=None):
    return {
        "_c": company,
        "_jid": jid,
        "_desc": desc,
        "date_only": date_only,
        "key": f"{company['id']}#{jid}",
        "company": company["name"],
        "ats": ats,
        "title": (title or "").strip(),
        "location": (location or "").strip(),
        "url": url,
        "posted": posted.isoformat() if posted else None,
    }


def _strings(x):
    """Every string inside a nested list (used for Google's page data)."""
    if isinstance(x, str):
        yield x
    elif isinstance(x, list):
        for y in x:
            yield from _strings(y)


def html_to_text(h):
    if not h:
        return ""
    t = re.sub(r"(?i)<br\s*/?>|</p>|</li>|</div>|</h\d>", "\n", h)
    t = re.sub(r"<[^>]+>", " ", t)
    return re.sub(r"[ \t\r\f\v]+", " ", html.unescape(t))


SPONSOR_WORDS = r"(?:visa|immigration|employment|work|h-?1-?b|h1b)?\s*(?:visa\s+)?sponsor(?:ship|ed|ing|s)?"
RE_SPONSOR_NO = [re.compile(p, re.I) for p in [
    r"(?:not|unable to|cannot|can't|won't|will not|does not|doesn't|do not|don't|is not able to|"
    r"are not able to|not able to|no longer|unable to provide)\s+(?:currently\s+)?(?:able to\s+)?"
    r"(?:provide|offer|support|consider|accept)?\s*(?:any\s+)?(?:candidates?\s+(?:who|that)\s+(?:will\s+)?(?:now or in the future\s+)?require\s+)?"
    + SPONSOR_WORDS,
    r"without\s+(?:the\s+)?(?:need\s+for\s+|requiring\s+)?(?:current\s+or\s+future\s+|now\s+or\s+in\s+the\s+future\s+)?" + SPONSOR_WORDS,
    r"sponsorship\s+(?:is\s+|will\s+)?(?:not|unavailable)",
    r"\bno\s+(?:visa\s+|h-?1-?b\s+|immigration\s+)?sponsorship",
    r"not\s+eligible\s+for\s+(?:visa\s+|immigration\s+)?sponsorship",
    r"(?:must|required to|need to)\s+be\s+(?:a\s+)?u\.?s\.?\s+citizen",
    r"u\.?s\.?\s+citizenship\s+(?:is\s+)?required",
    r"(?:requires?|must\s+(?:have|hold|possess|be\s+able\s+to\s+obtain)|eligib\w+\s+(?:for|to\s+obtain))\s+(?:an?\s+)?(?:active\s+)?(?:u\.?s\.?\s+)?(?:government\s+|dod\s+)?(?:security\s+)?clearance",
    r"\b(?:active|current)\s+(?:secret|top secret|ts/sci|security)\s+clearance",
    r"\bitar\b|u\.?s\.?\s+persons?\s+(?:as\s+defined|status|only)",
    r"(?:green\s+card|permanent\s+resident)\s+(?:holders?\s+)?(?:only|required)",
    r"(?:only|must\s+be)\s+(?:a\s+)?(?:u\.?s\.?\s+citizens?\s+(?:or|and)\s+)?(?:green\s+card\s+holders?|permanent\s+residents?)",
    r"authoriz\w+\s+to\s+work\s+in\s+the\s+(?:u\.?s\.?|united states)\s+without\s+(?:the\s+need\s+for\s+)?(?:current\s+or\s+future\s+)?(?:visa\s+|employer\s+)?sponsorship",
    r"(?:opt|cpt|f-?1|stem\s+opt)\b[^.\n]{0,60}\bnot\s+(?:eligible|accepted|considered)",
    r"requir\w*\s+(?:u\.?s\.?|united\s+states)\s+citizenship",
    r"(?:must|required to|need to)\s+be\s+(?:a\s+)?united\s+states\s+citizens?",
    r"(?:only|open\s+to)\s+(?:u\.?s\.?|united\s+states)\s+citizens",
    r"citizenship\s+(?:is\s+)?(?:required|mandatory)",
    r"(?:security\s+)?clearance\s+(?:is\s+)?required",
    r"ability\s+to\s+(?:obtain|maintain|hold|acquire)[^.\n]{0,40}clearance",
    r"(?:secret|top\s+secret|ts/sci|public\s+trust)\s+clearance",
    r"export\s+control[^.\n]{0,100}\b(?:u\.?s\.?\s+persons?|citizens?)",
    r"sponsorship\s+through\s+the\s+h-?1-?b\s+lottery",
    r"not\s+(?:be\s+)?(?:available|eligible|open|offered)\s+for\s+(?:any\s+)?(?:visa|immigration|h-?1-?b|work\s+visa|employment\s+visa)?\s*sponsorship",
    r"not\s+(?:offering|providing|sponsoring)\s+(?:any\s+)?(?:visa|immigration|h-?1-?b|work\s+visa)?\s*(?:sponsorship|visas?)",
    r"authorized\s+to\s+work\s+in\s+the\s+(?:u\.?s\.?|united\s+states)\s+on\s+a\s+permanent",
    r"permanent(?:,|\s+and)?\s+indefinite\s+basis",
    r"(?:limited|restricted)\s+to\s+(?:u\.?s\.?|united\s+states)\s+citizens",
    r"(?:u\.?s\.?|united\s+states)\s+citizens?\s+only",
    r"(?:possess|hold|have)\s+(?:u\.?s\.?|united\s+states)\s+citizenship",
    r"citizenship\s+is\s+a\s+(?:condition|requirement)",
    r"(?:obtain|maintain|hold)[^.\n]{0,30}(?:public\s+trust|security\s+clearance)",
    r"(?:authorized|eligible)\s+to\s+work\s+in\s+the\s+(?:u\.?s\.?|united\s+states)[^.\n]{0,40}without\s+(?:the\s+need\s+for\s+)?(?:current\s+or\s+future\s+)?(?:visa\s+|employer\s+|company\s+)?sponsorship",
]]
RE_SPONSOR_YES = [re.compile(p, re.I) for p in [
    r"(?:will|can|may|able to|happy to|we)\s+(?:also\s+)?(?:provide|offer|support|consider)\s+(?:visa|immigration|h-?1-?b|work\s+visa|employment\s+visa)\s+sponsorship",
    r"(?:visa|immigration|h-?1-?b)\s+sponsorship\s+(?:is\s+|may\s+be\s+|will\s+be\s+)?(?:available|provided|offered|supported|possible)",
    r"sponsorship\s+(?:is\s+)?available",
    r"\bwe\s+(?:do\s+)?sponsor\s+(?:visas|h-?1-?b|work\s+visas|immigration)",
    r"(?:open\s+to|willing\s+to|eligible\s+for)\s+(?:visa\s+|h-?1-?b\s+|immigration\s+)?sponsor(?:ing|ship)",
    r"(?:support|sponsor)s?\s+(?:new\s+)?h-?1-?b",
    r"(?:visa|immigration)\s+support\s+(?:is\s+)?(?:available|provided|offered)",
]]


def quote_around(t, m):
    """The sentence around a match, cut at sentence edges where possible."""
    start = max(t.rfind(". ", 0, m.start()) + 2, m.start() - 120, 0)
    end = t.find(".", m.end())
    end = min(end + 1 if end != -1 else len(t), m.end() + 120)
    return t[start:end].strip()


NUM_WORDS = {"zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
             "seven": 7, "eight": 8, "nine": 9, "ten": 10, "twelve": 12, "fifteen": 15}
_N = r"(\d{1,2}|" + "|".join(NUM_WORDS) + r")"
# "3+ years of experience", "5 or more years ... experience", "2-4 years of professional experience",
# "minimum of 6 years experience", "at least three (3) years of relevant experience"
RE_YEARS = re.compile(
    rf"(?i)\b{_N}\s*(?:\(\s*\d{{1,2}}\s*\))?\s*(?:\+|plus)?\s*(?:(?:-|–|to)\s*{_N}\s*\+?\s*)?"
    r"(?:or more\s+)?(?:years?|yrs?)\b(?:'|’)?[^.;\n]{0,60}?\b(?:experience|exp\b)"
)

# "7+ years in security engineering", "at least 5 years building distributed systems",
# "5 years working with Kubernetes": years without the word "experience"
RE_YEARS_ALT = re.compile(
    rf"(?i)(?:\b(?:at least|minimum(?: of)?|min\.?|over|more than)\s+{_N}\s*\+?\s*(?:years?|yrs?)\b"
    rf"|\b{_N}\s*\+\s*(?:years?|yrs?)\b"
    rf"|\b{_N}\s*(?:years?|yrs?)\s+(?:of\s+)?(?:in|with|as an?|working|building|developing|designing|leading|"
    r"doing|shipping|writing|hands-on|professional|industry|relevant|related|practical|production|"
    r"software|engineering|security|backend|frontend|full[- ]stack|data|ml|machine learning)\b)"
)
# phrases where a number of years is about the company, not the candidate
RE_YEARS_NOT_YOU = re.compile(r"(?i)(?:for (?:the )?(?:past|over|nearly|almost)|we(?:'ve| have)|founded|since|"
                              r"company|history|track record of|in business)[^.]{0,40}$")


RE_DEGREE = re.compile(r"(?i)\b(bachelor'?s?|b\.?s\.?|b\.?a\.?|undergraduate|master'?s?|m\.?s\.?|mba|"
                       r"graduate degree|advanced degree|ph\.?d\.?|doctorate|doctoral)\b")


def _degree_kind(word):
    w = word.lower().replace(".", "")
    if w.startswith(("ph", "doctor")):
        return "phd"
    if w.startswith(("master", "ms", "mba", "graduate", "advanced")):
        return "master"
    return "bachelor"


def years_required(text):
    """Minimum years of experience the description asks of someone with a Master's, or None.

    "Bachelor's and 5 years, or Master's and 3 years" gives 3 (the Master's path).
    PhD-only paths are ignored. Otherwise the highest stated minimum wins."""
    t = re.sub(r"\s+", " ", text or "")
    by_kind = {"bachelor": [], "master": [], "phd": [], "none": []}
    matches = list(RE_YEARS.finditer(t))
    for m in RE_YEARS_ALT.finditer(t):
        if any(m.start() < x.end() and x.start() < m.end() for x in matches):
            continue  # already counted by the main pattern
        if RE_YEARS_NOT_YOU.search(t[max(0, m.start() - 60):m.start()]):
            continue
        matches.append(m)
    for m in matches:
        # skip "Preferred: 5+ years" style lines: the nearest heading before the number decides
        before = t[max(0, m.start() - 400):m.start()].lower()
        pref = max((before.rfind(w) for w in ("preferred", "nice to have", "nice-to-have", "bonus", "plus if",
                                                "ideally", "desired")), default=-1)
        req = max((before.rfind(w) for w in ("required", "requirements", "minimum", "basic qualifications",
                                               "must have", "you have", "what you bring", "required qualifications")),
                  default=-1)
        if pref > req:
            continue
        raw = next(g for g in m.groups() if g).lower()
        n = int(raw) if raw.isdigit() else NUM_WORDS[raw]
        if n >= 20:  # skip "our 25 years of experience in the industry"
            continue
        # which degree this number belongs to: the closest degree word just before it
        # (same sentence only, so "PhD and 1 year. Otherwise 5+ years" keeps the 5 general)
        start = max(0, m.start() - 90, t.rfind(". ", 0, m.start()) + 1)
        degs = list(RE_DEGREE.finditer(t, start, m.start()))
        kind = _degree_kind(degs[-1].group(1)) if degs else "none"
        by_kind[kind].append(n)
    if by_kind["master"]:
        return max(by_kind["master"])
    rest = by_kind["bachelor"] + by_kind["none"]
    return max(rest) if rest else None


# a plain title with no years stated is kept unless the description reads senior
RE_SENIOR_DESC = re.compile(
    r"(?i)\b(senior[- ]level|staff[- ]level|"
    r"extensive experience|significant experience|substantial experience|proven track record|"
    r"seasoned|deep expertise|expert[- ]level|several years|many years|multiple years|"
    r"mentor(?:ing)? (?:junior|other) engineers|people manager|manage a team)\b"
)


# a plain title ("Software Engineer") is only sent when the description itself says it is junior
RE_ENTRY_DESC = re.compile(
    r"(?i)\b(new\s+grad(?:uate)?s?|recent\s+grad(?:uate)?s?|recently\s+graduated|entry[- ]level|"
    r"early[- ]career|early\s+in\s+your\s+career|university\s+grad(?:uate)?s?|college\s+grad(?:uate)?s?|"
    r"class\s+of\s+20(?:25|26|27)|graduating\s+(?:in\s+)?20(?:25|26|27)|0\s*(?:-|–|to)\s*[1-3]\s+years?|"
    r"no\s+(?:prior\s+)?(?:professional\s+)?experience\s+(?:is\s+)?required)\b"
)


# Graduation window in the description. You graduate May 2027, so a role only for
# people who graduated by 2026 (or earlier) is not for you.
RE_GRAD_CONTEXT = re.compile(
    r"(?i)(?:graduat\w*|class of|degree\s+(?:by|between|completed|conferred)|completed\s+(?:a|your)\s+degree|"
    r"recent\s+grad\w*)[^.\n]{0,90}")
RE_YEAR = re.compile(r"\b(20[1-3]\d)\b")
YOUR_GRAD_YEAR = 2027


def grad_year_ok(text, title=""):
    """False when the posting is clearly for an earlier graduating class than yours."""
    years = []
    for src in (title or "", text or ""):
        for m in RE_GRAD_CONTEXT.finditer(src):
            years += [int(y) for y in RE_YEAR.findall(m.group(0))]
    tyears = [int(y) for y in re.findall(r"\b(202[4-9])\b", title or "")]
    if tyears and max(tyears) < YOUR_GRAD_YEAR and re.search(r"(?i)new grad|graduate|class of|university|college|campus", title):
        return False
    if not years:
        return True
    return max(years) >= YOUR_GRAD_YEAR


def same_role_key(company, title):
    """Company + title with punctuation, spacing and case ignored, for spotting the same role twice."""
    norm = lambda x: re.sub(r"[^a-z0-9]+", "", (x or "").lower())
    t = (title or "").lower()
    t = re.sub(r"\b(new grads?|new graduates?|early careers?|entry[- ]level|university grad(uate)?|20(26|27)|class of)\b", " ", t)
    words = sorted(set(re.findall(r"[a-z0-9]+", t)))
    return (norm(company), " ".join(words))


def decide(j, filters, mode):
    """Final yes/no for a job whose description was checked. Returns (send?, reason)."""
    yrs = j.get("years")
    if j.get("grad_ok") is False:
        return False, "for an earlier graduating class than 2027"
    if yrs is not None and yrs > filters.max_years:
        return False, f"asks {yrs}+ years"
    if filters.is_plain(j["title"]):
        # no level word in the title: the description must show it is entry level
        if not (j.get("entry_desc") or (yrs is not None and yrs <= filters.max_years)):
            return False, "plain title, description does not show entry level"
        if j.get("senior_desc") and yrs is None:
            return False, "plain title, description reads senior"
    st = j.get("sponsorship")
    if st == "yes" or (mode == "allow_unmentioned" and st == "unknown"):
        return True, "ok"
    return False, {"no": "no sponsorship / citizenship / clearance", "unreadable": "description unreadable",
                   "unknown": "sponsorship not mentioned"}.get(st, st)


def sponsorship(text):
    """('yes'|'no'|'unknown', short quote from the description)."""
    t = re.sub(r"\s+", " ", text or "")
    if len(t) < 200:
        return "unreadable", ""
    for rx in RE_SPONSOR_NO:
        m = rx.search(t)
        if m:
            return "no", quote_around(t, m)
    for rx in RE_SPONSOR_YES:
        m = rx.search(t)
        if m:
            return "yes", quote_around(t, m)
    return "unknown", ""


class Lane:
    """A request lane for one host: caps parallel requests, spaces them out, and
    pauses the whole lane when the host says 429, so one block doesn't fail every board."""

    def __init__(self, parallel, gap_sec):
        self.sem = asyncio.Semaphore(parallel)
        self.gap = gap_sec
        self.next_at = 0.0
        self.paused_until = 0.0
        self.lock = asyncio.Lock()

    async def wait_turn(self):
        async with self.lock:
            now = time.monotonic()
            start = max(now, self.next_at, self.paused_until)
            self.next_at = start + self.gap
        if start > now:
            await asyncio.sleep(start - now)

    def pause(self, sec):
        self.paused_until = max(self.paused_until, time.monotonic() + sec)


def retry_after(r, default):
    try:
        return min(max(float(r.headers.get("Retry-After", default)), 1.0), 60.0)
    except ValueError:
        return default


class Fetcher:
    def __init__(self, session, sem, timeout, workday_sem=None, cfg=None):
        cfg = cfg or {}
        self.s = session
        self.sem = sem
        self.timeout = aiohttp.ClientTimeout(total=timeout)
        self.failed = {}  # company id -> reason
        self._oracle_sites = {}  # Oracle career site name -> its API site number
        self.workday_429 = 0
        self.greenhouse_429 = 0
        # Greenhouse and Workday rate-limit by IP, so each gets its own slow lane
        self.lanes = {
            "greenhouse.io": Lane(cfg.get("greenhouse_concurrency", 8), cfg.get("greenhouse_gap_sec", 0.1)),
            "myworkdayjobs.com": Lane(cfg.get("workday_concurrency", 2), cfg.get("workday_gap_sec", 1.2)),
            # shared hosts for many companies: keep them gentle so they don't start refusing
            "apply.workable.com": Lane(cfg.get("workable_concurrency", 4), cfg.get("workable_gap_sec", 0.3)),
            "jobs.jobvite.com": Lane(cfg.get("jobvite_concurrency", 3), cfg.get("jobvite_gap_sec", 0.3)),
        }
        self.wants = lambda title: True  # set by run(): only keep descriptions for likely matches

    async def request(self, method, url, text=False, **kw):
        lane = next((l for host, l in self.lanes.items() if host in url), None)
        sem = lane.sem if lane else self.sem
        tries = 4 if lane else 3
        for attempt in range(tries):
            retry, wait = None, 4 + attempt * 6
            if lane:
                await lane.wait_turn()
            async with sem:
                try:
                    async with self.s.request(method, url, timeout=self.timeout, **kw) as r:
                        if r.status == 200:
                            return await (r.text() if text else r.json(content_type=None))
                        if r.status == 429 or r.status >= 500:
                            retry = f"HTTP {r.status}"
                            if r.status == 429:
                                wait = retry_after(r, 10 + attempt * 10)
                                if lane:
                                    lane.pause(wait)  # back off the whole host, not just this board
                                if "myworkdayjobs.com" in url:
                                    self.workday_429 += 1
                                elif "greenhouse.io" in url:
                                    self.greenhouse_429 += 1
                        else:
                            raise LookupError(f"HTTP {r.status}")
                except (aiohttp.ClientError, asyncio.TimeoutError, json.JSONDecodeError) as e:
                    retry = type(e).__name__
            if attempt < tries - 1:
                await asyncio.sleep(wait)  # wait without holding a connection slot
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
            desc = None
            if self.wants(j.get("text")):
                parts = [j.get("descriptionPlain") or "", j.get("additionalPlain") or ""]
                for l in j.get("lists") or []:
                    parts += [l.get("text") or "", re.sub(r"<[^>]+>", " ", l.get("content") or "")]
                desc = "\n".join(parts)
            loc = "; ".join(l for l in locs if l)
            country = (j.get("country") or "").upper()
            if country and country != "US":
                loc = f"{loc} (country {country})"
            out.append(job(c, "lever", j["id"], j.get("text"), loc,
                           j.get("hostedUrl"), parse_ms(j.get("createdAt")), desc=desc))
        return out

    async def ashby(self, c):
        d = await self.request("GET", f"https://api.ashbyhq.com/posting-api/job-board/{quote(unquote(c['slug']))}")
        out = []
        for j in d.get("jobs", []):
            if j.get("isListed") is False:
                continue
            locs = [j.get("location") or ""] + [s.get("location", "") for s in j.get("secondaryLocations") or []]
            country = (((j.get("address") or {}).get("postalAddress") or {}).get("addressCountry")) or ""
            loc = "; ".join(l for l in locs if l)
            if country and country not in loc:
                loc = f"{loc} ({country})" if loc else country
            desc = None
            if self.wants(j.get("title")):
                desc = j.get("descriptionPlain") or html_to_text(j.get("descriptionHtml"))
            out.append(job(c, "ashby", j["id"], j.get("title"), loc, j.get("jobUrl"),
                           parse_iso(j.get("publishedAt")), desc=desc))
        return out

    async def smartrecruiters(self, c):
        d = await self.request("GET", f"https://api.smartrecruiters.com/v1/companies/{c['slug']}/postings?limit=100")
        out = []
        for j in d.get("content", []):
            l = j.get("location") or {}
            country = (l.get("country") or "").upper()
            loc = ", ".join(x for x in [l.get("city"), l.get("region")] if x)
            loc = f"{loc} ({'United States' if country == 'US' else 'country ' + country})" if country else loc
            if l.get("remote"):
                loc += " Remote"
            out.append(job(c, "smartrecruiters", j["id"], j.get("name"), loc,
                           f"https://jobs.smartrecruiters.com/{c['slug']}/{j['id']}",
                           parse_iso(j.get("releasedDate"))))
        return out

    async def workday(self, c, queries):
        if self.workday_429 > 60:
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
                loc = j.get("locationsText") or ""
                hint = re.match(r"/job/([^/]+)/", path)
                if hint and (re.search(r"(?i)\d+\s+locations", loc) or not loc):
                    # "2 Locations" hides the places; the job's web address starts with the main one
                    loc = f"{loc} ({hint.group(1).replace('-', ' ').strip()})"
                found[path] = job(c, "workday", path, j.get("title"), loc,
                                  f"{base}/en-US/{c['site']}{path}", parse_workday_posted(j.get("postedOn")),
                                  date_only=True)
        return list(found.values())

    NEWGRAD_LISTS = [
        "https://raw.githubusercontent.com/SimplifyJobs/New-Grad-Positions/dev/.github/scripts/listings.json",
        "https://raw.githubusercontent.com/vanshb03/New-Grad-2027/dev/.github/scripts/listings.json",
    ]

    async def newgrad_lists(self, c):
        """Public new grad lists (Simplify, vanshb03). They cover Workday and other sites that
        block fast checking, and they are updated many times a day."""
        out, got = [], 0
        for url in self.NEWGRAD_LISTS:
            try:
                d = await self.request("GET", url)
            except LookupError:
                continue
            got += 1
            for it in d if isinstance(d, list) else []:
                if not it.get("active") or it.get("is_visible") is False:
                    continue
                co = {**c, "name": (it.get("company_name") or "").strip() or c["name"]}
                posted = datetime.fromtimestamp(it["date_posted"], tz=timezone.utc) if it.get("date_posted") else None
                j = job(co, "newgrad_list", it.get("id") or it.get("url"), it.get("title"),
                        "; ".join(it.get("locations") or []), it.get("url"), posted)
                j["_list_spons"] = it.get("sponsorship") or ""
                j["_list_src"] = "simplify" if "SimplifyJobs" in url else "list"
                j["_list_id"] = it.get("id")
                out.append(j)
        if not got:
            raise LookupError("no new grad list could be read")
        return out

    async def oracle(self, c):
        """Oracle Recruiting Cloud career sites (Oracle, Texas Instruments, JPMorgan Chase...).
        Uses the same public API the career site itself calls, newest postings first."""
        host, site = c["host"], c["site"]
        sn = c.get("site_number") or self._oracle_sites.get(host + site)
        if not sn:
            page = await self.request("GET", f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/requisitions",
                                      text=True)
            m = re.search(r"siteNumber\W{1,6}(CX[_0-9]*)", page)
            sn = m.group(1) if m else site
            self._oracle_sites[host + site] = sn
        c["_site_number"] = sn
        out = []
        for offset in (0, 50):
            url = (f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions?onlyData=true"
                   "&expand=requisitionList.secondaryLocations"
                   f"&finder=findReqs;siteNumber={sn},limit=50,offset={offset},sortBy=POSTING_DATES_DESC")
            d = await self.request("GET", url, headers={"Accept": "application/json"})
            items = (d.get("items") or [{}])[0].get("requisitionList") or []
            for j in items:
                locs = [j.get("PrimaryLocation") or ""] + [x.get("Name") or "" for x in j.get("secondaryLocations") or []]
                loc = "; ".join(l for l in locs if l)
                if j.get("PrimaryLocationCountry") and j["PrimaryLocationCountry"] not in loc:
                    loc += f" ({j['PrimaryLocationCountry']})"
                posted = parse_iso(j.get("PostedDate"))
                out.append(job(c, "oracle", j.get("Id"), j.get("Title"), loc,
                               f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{j.get('Id')}",
                               posted, date_only=bool(j.get("PostedDate") and len(j["PostedDate"]) <= 10)))
            if len(items) < 50:
                break
        return out

    async def workable(self, c):
        d = await self.request("GET", f"https://apply.workable.com/api/v1/widget/accounts/{c['slug']}?details=false")
        out = []
        for j in d.get("jobs") or []:
            locs = j.get("locations") or [{"city": j.get("city"), "region": j.get("state"), "country": j.get("country")}]
            loc = "; ".join(", ".join(x for x in [l.get("city"), l.get("region"), l.get("country")] if x) for l in locs)
            if j.get("telecommuting"):
                loc = (loc + " (Remote)").strip()
            out.append(job(c, "workable", j.get("shortcode"), j.get("title"), loc,
                           j.get("url") or f"https://apply.workable.com/{c['slug']}/j/{j.get('shortcode')}/",
                           parse_iso(j.get("published_on") or j.get("created_at")), date_only=True))
        return out

    async def bamboohr(self, c):
        d = await self.request("GET", f"https://{c['slug']}.bamboohr.com/careers/list",
                               headers={"Accept": "application/json"})
        out = []
        for j in d.get("result") or []:
            L = j.get("atsLocation") or j.get("location") or {}
            loc = ", ".join(x for x in [L.get("city"), L.get("state") or L.get("province"), L.get("country")] if x)
            if j.get("isRemote"):
                loc = (loc + " (Remote)").strip()
            out.append(job(c, "bamboohr", str(j.get("id")), j.get("jobOpeningName"), loc,
                           f"https://{c['slug']}.bamboohr.com/careers/{j.get('id')}", None))
        return out

    async def jobvite(self, c):
        page = await self.request("GET", f"https://jobs.jobvite.com/{c['slug']}/jobs", text=True)
        out, seen_ids = [], set()
        for m in re.finditer(r'<a[^>]+href="(/[^"/]+/job/([A-Za-z0-9]+))"[^>]*>(.*?)</a>', page, re.S):
            path, jid, title = m.group(1), m.group(2), html_to_text(m.group(3)).strip()
            if jid in seen_ids or not title:
                continue
            seen_ids.add(jid)
            near = page[m.end():m.end() + 800]
            lm = re.search(r'jv-job-list-location[^>]*>(.*?)</', near, re.S)
            loc = re.sub(r"\s+", " ", html_to_text(lm.group(1))).strip() if lm else ""
            out.append(job(c, "jobvite", jid, title, loc, "https://jobs.jobvite.com" + path, None))
        return out

    async def icims(self, c):
        base = f"https://{c['slug']}.icims.com"
        out, seen_ids = [], set()
        for pr in (0, 1):
            page = await self.request("GET", f"{base}/jobs/search?ss=1&in_iframe=1&pr={pr}", text=True)
            found = 0
            for m in re.finditer(r'<a\b([^>]*?href="(https?://[^"]+\.icims\.com/jobs/(\d+)/[^"?]*/job)[^"]*"[^>]*)>(.*?)</a>',
                                 page, re.S):
                attrs, url, jid, inner = m.group(1), m.group(2), m.group(3), m.group(4)
                if jid in seen_ids:
                    continue
                seen_ids.add(jid)
                found += 1
                tm = re.search(r'title="\d+\s*-\s*([^"]*)"', attrs)
                title = html.unescape(tm.group(1)) if tm else re.sub(r"\s+", " ", html_to_text(inner)).strip()
                near = html_to_text(page[m.end():m.end() + 1500])
                lm = re.search(r"\b([A-Z]{2})-([A-Z]{2})-([A-Za-z .'-]{2,40})", near)
                if lm:
                    loc = f"{lm.group(3).strip()}, {lm.group(2)}, {lm.group(1)}"
                else:
                    lm = re.search(r"\b([A-Z]{2})-([A-Za-z .'-]{2,40})", near)
                    loc = f"{lm.group(2).strip()}, {lm.group(1)}" if lm else ""
                out.append(job(c, "icims", jid, title, loc, url, None))
            if not found:
                break
        return out

    async def eightfold(self, c):
        """Eightfold career sites (Netflix, Qualcomm, PayPal, Starbucks...): newest US postings."""
        host, dom = c["host"], c["domain"]
        out = []
        for start in (0, 10, 20, 30, 40):
            try:
                d = await self.request("GET", f"https://{host}/api/pcsx/search?domain={dom}&query="
                                              f"&location=United%20States&start={start}&sort_by=timestamp")
                rows = (d.get("data") or {}).get("positions") or []
                for j in rows:
                    out.append(job(c, "eightfold", j["id"], j.get("name"),
                                   "; ".join(j.get("standardizedLocations") or j.get("locations") or []),
                                   f"https://{host}/careers/job/{j['id']}",
                                   datetime.fromtimestamp(j["postedTs"], tz=timezone.utc) if j.get("postedTs") else None))
            except LookupError:
                # older Eightfold sites only have the v2 API
                d = await self.request("GET", f"https://{host}/api/apply/v2/jobs?domain={dom}&start={start}&num=10"
                                              "&location=United%20States&sort_by=timestamp")
                rows = d.get("positions") or []
                for j in rows:
                    ts = j.get("t_create") or j.get("t_update")
                    out.append(job(c, "eightfold", j["id"], j.get("name"),
                                   "; ".join(j.get("locations") or [j.get("location") or ""]),
                                   j.get("canonicalPositionUrl") or f"https://{host}/careers/job/{j['id']}",
                                   datetime.fromtimestamp(ts, tz=timezone.utc) if ts else None))
            if len(rows) < 10:
                break
        return out

    async def recruitee(self, c):
        d = await self.request("GET", f"https://{c['slug']}.recruitee.com/api/offers/")
        out = []
        for j in d.get("offers") or []:
            loc = ", ".join(x for x in [j.get("city"), j.get("state_code") or j.get("state_name"),
                                        j.get("country_code") or j.get("country")] if x) or (j.get("location") or "")
            if j.get("remote"):
                loc = (loc + " (Remote)").strip()
            out.append(job(c, "recruitee", j.get("id"), j.get("title"), loc,
                           j.get("careers_url") or f"https://{c['slug']}.recruitee.com/o/{j.get('slug')}",
                           parse_iso((j.get("published_at") or j.get("created_at") or "").replace(" UTC", "+00:00").replace(" ", "T", 1)),
                           desc=html_to_text((j.get("description") or "") + " " + (j.get("requirements") or ""))))
        return out

    async def breezy(self, c):
        d = await self.request("GET", f"https://{c['slug']}.breezy.hr/json")
        out = []
        for j in d if isinstance(d, list) else []:
            L = j.get("location") or {}
            loc = L.get("name") or ", ".join(x for x in [L.get("city"), (L.get("state") or {}).get("name"),
                                                        (L.get("country") or {}).get("name")] if x)
            if L.get("is_remote"):
                loc = (loc + " (Remote)").strip()
            out.append(job(c, "breezy", j.get("id") or j.get("friendly_id"), j.get("name"), loc,
                           j.get("url") or f"https://{c['slug']}.breezy.hr/p/{j.get('friendly_id')}",
                           parse_iso(j.get("published_date")), date_only=False))
        return out

    async def jazzhr(self, c):
        base = f"https://{c['slug']}.applytojob.com"
        page = await self.request("GET", f"{base}/apply", text=True)
        out, seen_ids = [], set()
        for m in re.finditer(r'<a[^>]+href="((?:https?://[a-z0-9-]+\.applytojob\.com)?/apply/([A-Za-z0-9]{6,})/[^"]*)"[^>]*>(.*?)</a>',
                             page, re.S):
            path, jid, title = m.group(1), m.group(2), re.sub(r"\s+", " ", html_to_text(m.group(3))).strip()
            if jid in seen_ids or not title or jid.lower() in ("jobs", "apply"):
                continue
            seen_ids.add(jid)
            near = page[m.end():m.end() + 900]
            lm = re.search(r'fa-map-marker[^>]*>\s*</i>\s*([^<]{2,80})', near) or \
                re.search(r'<li[^>]*>\s*(?:<[^>]+>\s*)*([A-Za-z .\'-]+,\s*[A-Z]{2}\b[^<]{0,30})', near)
            loc = re.sub(r"\s+", " ", lm.group(1)).strip() if lm else ""
            out.append(job(c, "jazzhr", jid, title, loc, path if path.startswith("http") else base + path, None))
        return out

    async def rippling(self, c):
        page = await self.request("GET", f"https://ats.rippling.com/{c['slug']}/jobs", text=True)
        m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', page, re.S)
        if not m:
            raise LookupError("Rippling page format changed")
        data = json.loads(m.group(1))
        found = []

        def walk(x):
            # job postings are dicts with an id, a name/title and a work location; collect them wherever they sit
            if isinstance(x, dict):
                if x.get("id") and (x.get("name") or x.get("title")) and \
                        any(k in x for k in ("workLocation", "workLocations", "locations", "location")):
                    found.append(x)
                    return
                for v in x.values():
                    walk(v)
            elif isinstance(x, list):
                for v in x:
                    walk(v)
        walk(data.get("props") or data)
        out = []
        for j in found:
            locs = j.get("workLocations") or j.get("locations") or [j.get("workLocation") or j.get("location")]
            names = []
            for l in locs:
                if isinstance(l, dict):
                    names.append(l.get("label") or l.get("name") or ", ".join(
                        str(l.get(k)) for k in ("city", "state", "country") if l.get(k)))
                elif l:
                    names.append(str(l))
            out.append(job(c, "rippling", str(j["id"]), j.get("name") or j.get("title"), "; ".join(n for n in names if n),
                           j.get("url") or f"https://ats.rippling.com/{c['slug']}/jobs/{j['id']}", None))
        return out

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
                desc = "\n".join(html_to_text(j.get(k)) for k in
                                 ("description", "basic_qualifications", "preferred_qualifications"))
                out.append(job(c, "amazon", j.get("id_icims") or j.get("id"), j.get("title"),
                               j.get("normalized_location") or j.get("location"),
                               "https://www.amazon.jobs" + (j.get("job_path") or ""), posted,
                               date_only=True, desc=desc))
        return out

    async def apple(self, c):
        out = []
        for page in (1, 2, 3):
            body = {"query": "", "filters": {"locations": ["postLocation-USA"]}, "page": page,
                    "locale": "en-us", "sort": "newest",
                    "format": {"longDate": "MMMM D, YYYY", "mediumDate": "MMM D, YYYY"}}
            d = await self.request("POST", "https://jobs.apple.com/api/v1/search", json=body,
                                   headers={"Accept": "application/json"})
            for j in (d.get("res") or {}).get("searchResults") or []:
                pid = j.get("positionId") or j.get("id")
                locs = ["; ".join(x for x in [l.get("city"), l.get("stateProvince"), l.get("countryName")] if x)
                        or l.get("name", "") for l in j.get("locations") or []]
                out.append(job(c, "apple", pid, j.get("postingTitle"), " | ".join(locs),
                               f"https://jobs.apple.com/en-us/details/{pid}/{j.get('transformedPostingTitle', '')}",
                               parse_iso(j.get("postDateInGMT"))))
        return out

    async def microsoft(self, c):
        out = []
        for start in (0, 10, 20, 30, 40):
            d = await self.request("GET", "https://apply.careers.microsoft.com/api/pcsx/search?domain=microsoft.com"
                                          f"&query=&location=United%20States&start={start}&sort_by=timestamp")
            for j in (d.get("data") or {}).get("positions") or []:
                out.append(job(c, "microsoft", j["id"], j.get("name"),
                               "; ".join(j.get("standardizedLocations") or j.get("locations") or []),
                               f"https://apply.careers.microsoft.com/careers/job/{j['id']}",
                               datetime.fromtimestamp(j["postedTs"], tz=timezone.utc) if j.get("postedTs") else None))
        return out

    async def google(self, c):
        out = []
        for page in (1, 2, 3):
            html_page = await self.request(
                "GET", "https://www.google.com/about/careers/applications/jobs/results/"
                       f"?location=United%20States&target_level=EARLY&sort_by=date&page={page}", text=True)
            m = re.search(r"AF_initDataCallback\(\{key: 'ds:1', hash: '\d+', data:(.*?), sideChannel: \{\}\}\);",
                          html_page, re.S)
            if not m:
                raise LookupError("Google page format changed")
            rows = (json.loads(m.group(1)) or [[]])[0] or []
            for row in rows:
                if not isinstance(row, list) or len(row) < 2:
                    continue
                strings = list(_strings(row))
                locs = sorted({x for x in strings if re.search(r", USA$|United States$", x) and len(x) < 80})
                slug = re.sub(r"[^a-z0-9]+", "-", str(row[1]).lower()).strip("-")
                desc = html_to_text(" ".join(x for x in strings if len(x) > 40))
                out.append(job(c, "google", row[0], row[1], "; ".join(locs) or "United States",
                               f"https://www.google.com/about/careers/applications/jobs/results/{row[0]}-{slug}",
                               None, desc=desc if self.wants(row[1]) else None))
        return out

    async def describe(self, j):
        """Full description text for one job (fetched only for new matches)."""
        if j.get("_desc"):
            return j["_desc"]
        c, jid = j["_c"], j["_jid"]
        if c["ats"] == "newgrad_lists":
            urls = []
            if j.get("_list_src") == "simplify" and j.get("_list_id"):
                urls.append(f"https://simplify.jobs/p/{j['_list_id']}")
            if j.get("url") and "myworkdayjobs.com" not in j["url"]:
                urls.append(j["url"])
            for u in urls:
                try:
                    page = await self.request("GET", u, text=True)
                except LookupError:
                    continue
                t = html_to_text(re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", page))
                if len(t) > 600:
                    return t
            return None
        if c["ats"] == "greenhouse":
            d = await self.request("GET", f"https://boards-api.greenhouse.io/v1/boards/{c['slug']}/jobs/{jid}")
            return html_to_text(html.unescape(d.get("content") or ""))
        if c["ats"] == "smartrecruiters":
            d = await self.request("GET", f"https://api.smartrecruiters.com/v1/companies/{c['slug']}/postings/{jid}")
            secs = ((d.get("jobAd") or {}).get("sections") or {}).values()
            return html_to_text(" ".join((x or {}).get("text") or "" for x in secs))
        if c["ats"] == "google":
            page = await self.request("GET", j["url"], text=True)
            return html_to_text(re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", page))
        if c["ats"] == "apple":
            d = await self.request("GET", f"https://jobs.apple.com/api/v1/jobDetails/{jid}",
                                   headers={"Accept": "application/json"})
            r = d.get("res") or {}
            return html_to_text(" \n".join(str(v) for v in r.values() if isinstance(v, str)))
        if c["ats"] == "microsoft":
            d = await self.request("GET", "https://apply.careers.microsoft.com/api/pcsx/position_details"
                                          f"?position_id={jid}&domain=microsoft.com&hl=en")
            return html_to_text((d.get("data") or {}).get("jobDescription"))
        if c["ats"] == "workable":
            try:
                d = await self.request("GET", f"https://apply.workable.com/api/v2/accounts/{c['slug']}/jobs/{jid}")
                t = html_to_text(" \n".join(str(d.get(k) or "") for k in ("description", "requirements", "benefits")))
                if len(t) > 300:
                    return t
            except LookupError:
                pass
            page = await self.request("GET", j["url"], text=True)
            return html_to_text(re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", page))
        if c["ats"] == "bamboohr":
            d = await self.request("GET", f"https://{c['slug']}.bamboohr.com/careers/{jid}/detail",
                                   headers={"Accept": "application/json"})
            o = (d.get("result") or {}).get("jobOpening") or {}
            if o.get("datePosted"):
                j["posted"] = o["datePosted"]
            return html_to_text(o.get("description") or "")
        if c["ats"] == "eightfold":
            try:
                d = await self.request("GET", f"https://{c['host']}/api/pcsx/position_details?position_id={jid}"
                                              f"&domain={c['domain']}&hl=en")
                t = html_to_text((d.get("data") or {}).get("jobDescription"))
            except LookupError:
                d = await self.request("GET", f"https://{c['host']}/api/apply/v2/jobs/{jid}?domain={c['domain']}")
                t = html_to_text(d.get("job_description"))
            return t
        if c["ats"] == "rippling":
            page = await self.request("GET", j["url"], text=True)
            m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', page, re.S)
            if m:
                parts = []

                def strings(x):
                    if isinstance(x, str) and len(x) > 150:
                        parts.append(x)
                    elif isinstance(x, dict):
                        for v in x.values():
                            strings(v)
                    elif isinstance(x, list):
                        for v in x:
                            strings(v)
                strings(json.loads(m.group(1)))
                return html_to_text(" \n".join(parts))
            return html_to_text(re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", page))
        if c["ats"] in ("breezy", "jazzhr"):
            page = await self.request("GET", j["url"], text=True)
            return html_to_text(re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", page))
        if c["ats"] in ("jobvite", "icims"):
            u = j["url"] + ("&" if "?" in j["url"] else "?") + "in_iframe=1" if c["ats"] == "icims" else j["url"]
            page = await self.request("GET", u, text=True)
            return html_to_text(re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", page))
        if c["ats"] == "oracle":
            sn = c.get("site_number") or c.get("_site_number") or c["site"]
            d = await self.request("GET", f"https://{c['host']}/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails"
                                          f"?expand=all&onlyData=true&finder=ById;Id=%22{jid}%22,siteNumber={sn}",
                                   headers={"Accept": "application/json"})
            r = (d.get("items") or [{}])[0]
            return html_to_text(" \n".join(str(r.get(k) or "") for k in
                                ("ExternalDescriptionStr", "ExternalResponsibilitiesStr", "ExternalQualificationsStr",
                                 "CorporateDescriptionStr")))
        if c["ats"] == "workday":
            base = f"https://{c['tenant']}.{c['dc']}.myworkdayjobs.com"
            d = await self.request("GET", f"{base}/wday/cxs/{c['tenant']}/{c['site']}{jid}",
                                   headers={"Accept": "application/json"})
            info = d.get("jobPostingInfo") or {}
            locs = [info.get("location") or ""] + list(info.get("additionalLocations") or [])
            country = ((info.get("country") or {}).get("descriptor") or "")
            real = "; ".join(l for l in locs if l)
            if real or country:
                j["location"] = real + (f" ({country})" if country and country not in real else "")
            return html_to_text(info.get("jobDescription"))
        return None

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
        return "just appeared on their site"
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
    def is_fresh(j):
        p = parse_iso(j["posted"])
        if not p:
            return True
        if j.get("date_only"):
            return (NOW.date() - p.date()).days <= 0
        return NOW - p <= timedelta(hours=2)

    fresh = [j for j in jobs if is_fresh(j)]
    late = [j for j in jobs if not is_fresh(j)]
    head = f"🆕 <b>{len(jobs)} new job{'s' if len(jobs) != 1 else ''}</b> · {pt_now()}\n\n"
    blocks = []
    for j in fresh + late:
        if late and j is (late[0]):
            blocks.append("🕒 <b>Older posts, found just now</b> (posted a while ago, still open)\n")
        elif late and fresh and j is fresh[0]:
            blocks.append("⚡ <b>Just posted</b>\n")
        flag = "🇮🇳 " if j["region"] == "IN" else ""
        blocks.append(
            f"{flag}<b>{html.escape(j['company'])}</b> · {html.escape(j['title'])}\n"
            f"📍 {html.escape(j['location'] or 'Location not listed')} · {ago(j['posted'], j.get('date_only'))}\n"
            + (f"✅ Sponsors: <i>\u201c{html.escape(j['sponsor_quote'][:160])}\u201d</i>\n" if j.get("sponsorship") == "yes"
               else "🟡 Couldn't read the description: check sponsorship before applying\n" if j.get("desc_unread")
               else "🟡 Sponsorship not mentioned in the description\n")
            + 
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


async def send_text(session, text):
    token, chat = os.getenv("TELEGRAM_BOT_TOKEN"), os.getenv("TELEGRAM_CHAT_ID")
    if not (token and chat):
        print("Telegram secrets are missing, test message not sent")
        return
    async with session.post(f"https://api.telegram.org/bot{token}/sendMessage",
                            json={"chat_id": chat, "text": text}) as r:
        body = await r.text()
        print(f"Telegram test message: HTTP {r.status}" + ("" if r.status == 200 else f" {body[:200]}"))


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
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError):
        return default


async def run():
    t0 = time.time()
    cfg = load_json(CONFIG_FILE, {})
    filters = Filters(cfg)
    companies = load_json(COMPANIES_FILE, [])
    if not companies:
        sys.exit("companies.json is empty. Run: python build_companies.py")
    fast_ids = set(cfg.get("fast_ids", []))
    if MODE == "fast":
        cfg = {**cfg, **cfg.get("fast_mode", {})}
        companies = [c for c in companies if c["id"] in fast_ids]
    elif MODE == "" and cfg.get("fast_separate_process"):
        companies = [c for c in companies if c["id"] not in fast_ids]  # the fast lane checks these
    only = [a for a in os.getenv("JOBWATCH_ONLY", "").split(",") if a]
    if only:
        companies = [c for c in companies if c["ats"] in only]
    dry = os.getenv("JOBWATCH_DRYRUN") == "true"
    limit = int(os.getenv("JOBWATCH_LIMIT", "0") or 0)
    if limit:
        companies = companies[:limit]

    state = load_json(SEEN_FILE, {"jobs": {}, "companies": []})
    seen, known = state.get("jobs", {}), set(state.get("companies", []))
    # never alert twice, even if the saved state was lost: skip anything already sent recently
    for rf in ALL_RECENT_FILES:
        for r in load_json(rf, []):
            seen.setdefault(r.get("key"), int(time.time()))
    now_ts = int(NOW.timestamp())
    # boards that answered 404/410 are skipped for a week, then tried again
    dead = {k: v for k, v in state.get("dead", {}).items() if now_ts - v < 7 * 86400}
    # Workday blocks fast scanning, so check a rotating batch of Workday boards each run
    wd = [c for c in companies if c["ats"] == "workday"]
    others = [c for c in companies if c["ats"] != "workday"]
    if MODE == "workday":
        cfg = {**cfg, **cfg.get("workday_mode", {})}  # slower lane, bigger batch, longer budget
        if os.getenv("JOBWATCH_WD_PROFILE") == "github":
            cfg = {**cfg, **cfg.get("workday_github", {})}  # GitHub servers get far fewer Workday requests
        others = []
    elif cfg.get("workday_separate_process"):
        wd = []  # the Workday process checks those
    per_run = cfg.get("workday_per_run", 100)
    cursor = state.get("workday_cursor", 0) % max(len(wd), 1)
    # boards that were rate-limited last round go first, so none get skipped for a full rotation
    by_id = {c["id"]: c for c in wd}
    retry_wd = [by_id[i] for i in state.get("workday_retry", []) if i in by_id][:per_run * 3 // 4]  # keep room so the rotation still moves
    # on the laptop, the big tech companies on Workday are checked every round; the rest rotate
    prio_ids = set(cfg.get("workday_priority", [])) if MODE == "workday" else set()
    prio = [c for c in wd if c["id"] in prio_ids]
    if prio and cfg.get("skip_priority"):
        # GitHub's Workday run leaves the top companies to the laptop, so the two never send the same job
        wd = [c for c in wd if c["id"] not in prio_ids]
        retry_wd = [c for c in retry_wd if c["id"] not in prio_ids]
        cursor = state.get("workday_cursor", 0) % max(len(wd), 1)
        prio = []
    if prio:
        wd = [c for c in wd if c["id"] not in prio_ids]
        cursor = state.get("workday_cursor", 0) % max(len(wd), 1)
        retry_wd = [c for c in retry_wd if c["id"] not in prio_ids]
        n_prio = cfg.get("prio_per_run")
        if n_prio and n_prio < len(prio):
            # too few requests allowed to check every top company each round: rotate through them
            pc = state.get("prio_cursor", 0) % len(prio)
            prio = (prio + prio)[pc:pc + n_prio]
            state["prio_cursor"] = pc + n_prio
        per_run = max(per_run - len(prio), 0)
    fresh = (wd + wd)[cursor:cursor + min(per_run - len(retry_wd), len(wd))]
    next_cursor = (cursor + len(fresh)) % max(len(wd), 1)
    retry_ids = {c["id"] for c in retry_wd}
    wd_batch = prio + retry_wd + [c for c in fresh if c["id"] not in retry_ids]
    companies = others + wd_batch
    n_dead = len(companies)
    companies = [c for c in companies if c["id"] not in dead]
    n_dead -= len(companies)
    max_age = timedelta(days=cfg.get("max_age_days", 3))
    first_seen_age = timedelta(hours=cfg.get("first_seen_max_age_hours", 2))

    sem = asyncio.Semaphore(cfg.get("concurrency", 40))
    conn = aiohttp.TCPConnector(limit=cfg.get("concurrency", 40), ttl_dns_cache=600)
    async with aiohttp.ClientSession(connector=conn, headers={"User-Agent": UA}) as session:
        f = Fetcher(session, sem, cfg.get("request_timeout_sec", 10), cfg=cfg)
        f.wants = filters.title_ok
        if os.getenv("JOBWATCH_TEST") == "true":
            await send_text(session, "✅ Connected. New entry-level jobs will show up here every 15 minutes.")
        random.shuffle(companies)  # if time runs out, different boards get cut each run
        # boards missed last round (not reached, blocked, timed out) go first so nothing is skipped
        missed = set(state.get("retry_boards", []))
        companies.sort(key=lambda c: c["id"] not in missed)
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
        run_dups = {}
        recent_titles = {same_role_key(r.get("company", ""), r.get("title", ""))
                         for rf in ALL_RECENT_FILES for r in load_json(rf, [])}
        for c, jobs in zip(companies, results):
            if jobs is None:
                continue
            total += len(jobs)
            first_time = c["id"] not in known  # new board: remember its jobs quietly, no flood
            known.add(c["id"])
            if dry:
                print(f"[dry run] {c['name']}: {len(jobs)} jobs, e.g. " +
                      " | ".join(f"{j['title']} ({j['location'][:40]})" for j in jobs[:3]))
            for j in jobs:
                if j["key"] in seen and not dry:
                    continue
                seen[j["key"]] = now_ts
                if first_time and not dry:
                    # first successful read of a board (a newly added company or source): stay quiet
                    # about its existing jobs. Only a job posted in the last couple of hours goes
                    # through, so adding companies never floods you with day-old postings.
                    fp = parse_iso(j["posted"])
                    if not fp or j.get("date_only") or NOW - fp > first_seen_age:
                        continue
                region = region_of(j["location"])
                if region not in filters.regions:
                    continue
                any_title = dry and os.getenv("JOBWATCH_DRY_ANY") == "true"
                if not any_title and (not filters.title_ok(j["title"]) or not filters.company_ok(j["company"])):
                    continue
                p = parse_iso(j["posted"])
                if p and NOW - p > max_age:
                    continue  # old job that just became visible: skip
                j["region"] = region
                j["found"] = NOW.isoformat()
                dup = same_role_key(j["company"], j["title"])
                if dup in run_dups:
                    # the same role posted in several cities: one alert, all the places
                    first = run_dups[dup]
                    if j["location"] and j["location"] not in first["location"]:
                        first["location"] = f"{first['location']}; {j['location']}"
                    continue
                if dup in recent_titles:
                    continue  # already sent this role in the last few days (another city's posting)
                run_dups[dup] = j
                new.append(j)

        # read each new match's description and check sponsorship
        mode = cfg.get("sponsorship_mode", "explicit_only")
        dropped = {"no": 0, "unknown": 0, "unreadable": 0, "years": 0}

        async def check(j):
            try:
                text = await asyncio.wait_for(f.describe(j), timeout=120)
            except Exception:
                text = None
            j["sponsorship"], j["sponsor_quote"] = sponsorship(text)
            j["years"] = years_required(text)
            # unreadable description counts as senior-sounding, so a plain title is not sent blind
            j["senior_desc"] = not text or bool(RE_SENIOR_DESC.search(text))
            j["entry_desc"] = bool(text and RE_ENTRY_DESC.search(text))
            j["grad_ok"] = grad_year_ok(text, j["title"])
            if "_list_spons" in j:
                ls = j["_list_spons"]
                if ls in ("Does Not Offer Sponsorship", "U.S. Citizenship is Required"):
                    j["sponsorship"], j["sponsor_quote"] = "no", f"(new grad list says: {ls})"
                elif j["sponsorship"] == "unreadable":
                    # the page could not be read: go by the list, and say so in the alert
                    j["sponsorship"] = "yes" if ls == "Offers Sponsorship" else "unknown"
                    j["sponsor_quote"] = "(new grad list says it sponsors)" if ls == "Offers Sponsorship" else ""
                    j["desc_unread"] = True
                elif ls == "Offers Sponsorship" and j["sponsorship"] == "unknown":
                    j["sponsorship"], j["sponsor_quote"] = "yes", "(new grad list says it sponsors)"
                j["entry_desc"] = True  # these lists only carry new grad / entry roles

        if dry:
            picked = {}
            for j in new:
                picked.setdefault(j["company"], [])
                if len(picked[j["company"]]) < 3:
                    picked[j["company"]].append(j)
            new = [j for js in picked.values() for j in js]
        if new:
            await asyncio.gather(*(check(j) for j in new))
        # the job page can reveal the real locations ("2 Locations" on Workday): check again
        still_us = []
        for j in new:
            reg = region_of(j["location"])
            if reg in filters.regions:
                j["region"] = reg
                still_us.append(j)
            else:
                dropped["not US"] = dropped.get("not US", 0) + 1
        new = still_us
        if dry:
            for j in new:
                print(f"[dry run] match: {j['company']} | {j['title']} | {j['location'][:50]} | "
                      f"years={j.get('years')} sponsorship={j['sponsorship']} {j['sponsor_quote'][:120]} | {j['url']}")
            print(f"[dry run] failures: {f.failed}")
            return
        keep = []
        for j in new:
            ok, why = decide(j, filters, mode)
            if ok:
                keep.append(j)
            elif why.startswith(("asks", "plain")):
                dropped["years"] += 1
            else:
                dropped[j["sponsorship"]] = dropped.get(j["sponsorship"], 0) + 1
        new = keep
        for j in new:
            for k in ("_c", "_jid", "_desc", "senior_desc", "entry_desc", "grad_ok", "_list_spons", "_list_src", "_list_id"):
                j.pop(k, None)
        new.sort(key=lambda j: j["posted"] or "", reverse=True)
        new.sort(key=lambda j: j["sponsorship"] != "yes")
        await send_alerts(session, new)

    # keep state small: forget jobs not seen for a long time
    cutoff = now_ts - cfg.get("seen_retention_days", 120) * 86400
    seen = {k: v for k, v in seen.items() if v >= cutoff}
    for cid, reason in f.failed.items():
        if "HTTP 404" in reason or "HTTP 410" in reason:
            dead[cid] = now_ts
    # every board missed this round (not reached in time, blocked, timed out, server error)
    # is checked first next round. Only boards that are gone (404/410) are left out
    missed_now = [c["id"] for c, jobs in zip(companies, results) if jobs is None and c["id"] not in dead]
    # plus Workday boards still waiting from earlier rounds that didn't fit in this batch
    waiting = [i for i in state.get("workday_retry", []) if i not in {c["id"] for c in wd_batch}]
    workday_retry = list(dict.fromkeys([i for i in missed_now if i.startswith("workday:")] + waiting))
    retry_boards = [i for i in missed_now if not i.startswith("workday:")]
    SEEN_FILE.write_text(encoding="utf-8", data=json.dumps({"jobs": seen, "companies": sorted(known), "dead": dead,
                                     "workday_cursor": next_cursor, "workday_retry": workday_retry,
                                     "prio_cursor": state.get("prio_cursor", 0),
                                     "retry_boards": retry_boards},
                                    separators=(",", ":")))

    # rolling list of recent alerts (handy for other tools to read)
    recent_cut = NOW - timedelta(hours=cfg.get("recent_jobs_hours", 72))
    recent = [j for j in load_json(RECENT_FILE, []) if (parse_iso(j.get("found")) or NOW) >= recent_cut]
    recent = new + recent
    RECENT_FILE.write_text(json.dumps(recent, indent=1, ensure_ascii=False), encoding="utf-8")

    ok = len(companies) - len(f.failed) - n_unfinished
    if MODE == "workday":
        # a small progress note, so the Workday process can be watched while it runs
        (ROOT / "status_workday.json").write_text(encoding="utf-8", data=json.dumps({
            "at": NOW.isoformat(), "batch": f"{cursor}-{next_cursor} of {len(wd)}", "retried": len(retry_wd),
            "boards_read": ok, "boards_tried": len(companies), "not_reached": n_unfinished,
            "workday_429s": f.workday_429, "new_matches": len(new), "seconds": round(time.time() - t0)}, indent=1))
    print(f"Workday batch {cursor}-{next_cursor} of {len(wd)} (+{len(retry_wd)} retried), {f.workday_429} Workday 429s, "
          f"{f.greenhouse_429} Greenhouse 429s. "
          f"skipped {n_dead} dead boards, checked {ok}/{len(companies)} boards, {total} open jobs, {len(new)} new matches, "
          f"{len(f.failed)} boards failed, {n_unfinished} not reached (time limit), {time.time() - t0:.0f}s. "
          f"Sponsorship check dropped: {dropped['no']} say no sponsorship/citizenship/clearance, "
          f"{dropped['unknown']} don't mention it, {dropped['unreadable']} description unreadable "
          f"(mode: {mode}), {dropped['years']} need too much or unstated experience")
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
