# 🏡 Real Estate Listings Agent

Crawls 6 Indian real-estate websites and delivers curated, deduplicated listings
to users via **WhatsApp** and **Email** on a configurable schedule.

---

## Project Structure

```
Real Estate Listings Agent/
├── backend/
│   ├── app.py                        ← FastAPI application (entry point)
│   ├── config.py                     ← Settings loaded from .env
│   ├── requirements.txt
│   ├── .env.example                  ← Copy to .env and fill in credentials
│   ├── data/
│   │   └── india_locations.json      ← All states, districts, major towns
│   ├── models/
│   │   └── database.py               ← SQLAlchemy models + DB helpers
│   ├── crawlers/
│   │   ├── base_crawler.py           ← robots.txt check, rate-limiting, base class
│   │   ├── crawler_99acres.py
│   │   ├── crawler_magicbricks.py
│   │   ├── crawler_housing.py
│   │   ├── crawler_nobroker.py
│   │   ├── crawler_squareyards.py
│   │   └── crawler_olx.py
│   └── services/
│       ├── crawler_orchestrator.py   ← Runs crawlers in order, deduplicates
│       ├── notification_service.py   ← WhatsApp (Twilio) + Email (SMTP) + Excel
│       └── scheduler_service.py      ← APScheduler — 8 AM IST recurring jobs
└── frontend/
    └── index.html                    ← Full-featured single-page form
```

---

## Setup

### 1. Install dependencies

```bash
cd "Real Estate Listings Agent/backend"
python -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt
```

### 2. Configure environment

```bash
cp .env.example .env
# Edit .env with your Twilio and SMTP credentials
```

**Twilio (WhatsApp)**
- Sign up at https://www.twilio.com
- Enable the WhatsApp Sandbox (Messaging → Try it out → Send a WhatsApp message)
- Users must first text `join <sandbox-word>` to +14155238886 to opt-in
- For production: apply for a WhatsApp Business number

**Email (SMTP)**
- Gmail: enable 2-factor auth, create an App Password at https://myaccount.google.com/apppasswords
- Set `SMTP_USER`, `SMTP_PASSWORD`, `SMTP_FROM` in `.env`

### 3. Run the server

```bash
cd "Real Estate Listings Agent/backend"
uvicorn app:app --host 0.0.0.0 --port 8000 --reload
```

Open http://localhost:8000 in your browser.

---

## How It Works

### User Flow
1. User fills in the form at `http://localhost:8000`
2. On submission the backend:
   - Validates all inputs
   - Checks that the same WhatsApp/email hasn't subscribed more than 5 times
   - Saves the user preference to SQLite
   - **Immediately triggers a crawl** in a background thread
   - Schedules the next recurring crawl at **8:00 AM IST** based on chosen frequency

### Crawling
- Sites are crawled **in this exact order**: 99acres → Magicbricks → Housing → NoBroker → SquareYards → OLX
- **robots.txt is checked before every crawl** — if a path is disallowed, it is skipped
- A 2.5-second delay is respected between requests
- If a site returns no data, the crawler moves on (no retries)
- Results are deduplicated via an MD5 hash of URL + title + price

### Output Rules
| New listings found | Action |
|---|---|
| > 3 | Send 3 random listings inline; send the rest as Excel attachment in email |
| 1–3 | Send all listings inline; no Excel |
| 0 | Send "No new listings available" message |

Every message/email ends with the **next scheduled update date**.

---

## API Endpoints

| Method | Path | Description |
|---|---|---|
| GET | `/` | Serve frontend |
| GET | `/api/locations` | India state/district/town data |
| POST | `/api/subscribe` | Create a subscription & trigger crawl |
| GET | `/api/subscriptions/{id}` | View a subscription |
| DELETE | `/api/subscriptions/{id}` | Cancel a subscription |
| GET | `/health` | Health check |

---

## Important Notes

### robots.txt Compliance
All crawlers fetch and honour each site's `robots.txt` before crawling.
If a site disallows automated access to its search pages, that site will be skipped.

### Website Structure Changes
These sites are JavaScript-heavy SPAs. The crawlers use a layered approach:
1. Extract data from embedded JSON (`__NEXT_DATA__`, `window.__STATE__`, JSON-LD)
2. Fall back to DOM selectors if JSON extraction fails

If a site changes its markup or obfuscates its JSON, the relevant crawler file
will need to be updated.

### Terms of Service
Always review each website's Terms of Service before running this tool.
Automated crawling may be restricted even if robots.txt permits it.

---

## Dependencies

| Package | Purpose |
|---|---|
| fastapi, uvicorn | Web framework & server |
| sqlalchemy | ORM + SQLite storage |
| apscheduler | Scheduled crawl jobs (persisted in SQLite) |
| requests, beautifulsoup4, lxml | HTTP fetching & HTML parsing |
| twilio | WhatsApp message delivery |
| openpyxl | Excel file generation |
| pytz | IST timezone handling |
| pydantic-settings | Config from .env |
