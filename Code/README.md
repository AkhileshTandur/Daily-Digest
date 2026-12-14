# jobwatch

Checks the job boards of about 3,750 companies every 15 minutes and sends new entry-level tech jobs (US and India) to your phone on Telegram.

It reads each company's public job feed directly, so you see jobs that are only on the company's careers site, often before they reach LinkedIn or the GitHub job lists.

| Job board | Companies | Exact post time? |
|---|---|---|
| Workday | ~1,650 | Day only ("Posted Today") |
| Greenhouse | ~820 | Yes |
| Ashby | ~750 | Yes |
| Lever | ~300 | Yes |
| SmartRecruiters | ~215 | Yes |
| Amazon (amazon.jobs) | 1 | Day only |

The company list is built from the job links in Simplify's public data, and it refreshes itself every Sunday.

## How it decides what to send

1. It pulls every open job from every board.
2. It skips any job it has already seen. The first time it sees a company, it saves all of that company's current jobs without sending them, so you only get jobs that are really new.
3. It keeps a job only when all of these are true:
   - **Location:** in the US or India. Unknown locations are kept.
   - **Entry-level title:** the title has a word like new grad, university, entry level, early career, junior or associate, or ends in "I" or "1" (Engineer I, SDE I).
   - **Tech role:** the title names a tech role (software, data, ML/AI, QA, DevOps, solutions, APM and so on).
   - **Not excluded:** no senior/staff/lead/manager, II/III, intern, PhD, clearance, federal or defense words in the title.
   - **Not blocked:** the company isn't on your blocked list (defense and government contractors).
   - **Recent:** posted within the last 3 days.
4. It sends the matches to Telegram, newest first. India jobs are marked 🇮🇳.

It does **not** read the job descriptions, so it can't spot "no sponsorship" lines. Your hourly Claude search does that part.

## Setup (about 10 minutes)

### 1. Create a Telegram bot

1. In Telegram, message **@BotFather** and send `/newbot`. Pick any name. It gives you a **bot token**.
2. Open a chat with your new bot and send it any message, like "hi".
3. In a browser, open `https://api.telegram.org/bot<YOUR_TOKEN>/getUpdates` and find `"chat":{"id":123456789`. That number is your **chat ID**.

You can use ntfy instead: install the ntfy app, subscribe to a long random topic name, and set `NTFY_TOPIC` to that name instead of the two Telegram values.

### 2. Put the code on GitHub

1. Create a new **public** repository on GitHub, for example `jobwatch`. Public repos get free unlimited Actions minutes. A private repo would run out of its 2,000 free minutes in about a week. Your bot token stays secret either way (step 3). The repo only shows job links.
2. Upload every file from this folder, including the `.github` folder:
   ```bash
   cd jobwatch
   git init && git add . && git commit -m "jobwatch"
   git branch -M main
   git remote add origin https://github.com/<you>/jobwatch.git
   git push -u origin main
   ```

### 3. Add your secrets

In the repo, go to **Settings → Secrets and variables → Actions → New repository secret** and add:

- `TELEGRAM_BOT_TOKEN`
- `TELEGRAM_CHAT_ID`

### 4. Start it

1. Open the **Actions** tab and enable workflows if GitHub asks.
2. Click **jobwatch → Run workflow**.

The first run only saves the current jobs and sends nothing. From the second run on, you get alerts. After that it runs every 15 minutes by itself.

## Change what it looks for

Edit `config.json`:

- `regions`: `["US"]` for US only, `["US", "IN"]` for both.
- `include_plain_titles`: set to `true` to also get plain "Software Engineer" titles with no level word. You'll get many more alerts, including mid-level jobs.
- `level_words`, `tech_words`, `exclude_words`: regex word lists for titles.
- `blocked_companies`: companies never to send.
- `max_age_days`: drop jobs older than this.

To add a company by hand, put it in `companies_extra.json`. Examples:

```json
{"ats": "greenhouse", "slug": "stripe", "id": "greenhouse:stripe", "name": "Stripe"}
{"ats": "lever", "slug": "plaid", "id": "lever:plaid", "name": "Plaid"}
{"ats": "ashby", "slug": "openai", "id": "ashby:openai", "name": "OpenAI"}
{"ats": "workday", "tenant": "nvidia", "dc": "wd5", "site": "NVIDIAExternalCareerSite", "id": "workday:nvidia/wd5/NVIDIAExternalCareerSite", "name": "NVIDIA"}
```

The slug is the part of the company's job board link after the domain: `jobs.lever.co/plaid` → `plaid`. Then run **refresh company list** in the Actions tab.

## Run it on your own computer instead

```bash
pip install -r requirements.txt
set TELEGRAM_BOT_TOKEN=...        (Windows; use export on Mac/Linux)
set TELEGRAM_CHAT_ID=...
python jobwatch.py
```

Without the Telegram values, it prints the matches in the terminal. `JOBWATCH_LIMIT=50` checks only the first 50 companies, for a quick test.

## Files

- `jobwatch.py`: the checker
- `build_companies.py`: rebuilds `companies.json` from Simplify's data
- `config.json`: your filters
- `seen.json`: jobs already seen (updated by the bot)
- `recent_jobs.json`: everything it sent in the last 72 hours
- `.github/workflows/`: the 15-minute schedule and the weekly company refresh

## Not covered

Google, Meta, Apple and Microsoft run their own career sites with no public feed, so they aren't checked here. Your hourly Claude search covers them in its nightly "Company Sites – Posted Today" list.

Boards that return "not found" are skipped for a week and then tried again. The Actions log for each run shows how many boards were checked and which ones failed.

## PwC watch

`pwc_watch.py` (workflow: **pwc watch**, every 3 hours) does a full keyword search of PwC's US Workday boards, because the main jobwatch only sees the 20 newest postings per Workday board. It sends new entry-level engineering roles (software, AI/ML, data science/engineering, cloud, DevOps, forward deployed) to the same Telegram chat or ntfy topic.

- Keeps: titles with "Associate" (new-grad "Associate - Summer/Fall 2027" and "Experienced Associate"), "new grad", "entry level" or 2027/2028
- Skips: Senior Associate and above, intern/trainee, audit/tax/accounting, start years before 2027, non-US locations
- Each message shows locations, pay range when listed, and flags PwC's H-1B lottery line
- The first run sends every role that matches right now. After that, only new ones
- State is in `pwc_seen.json`. Change keywords or filters at the top of `pwc_watch.py`
