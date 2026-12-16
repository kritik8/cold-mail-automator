# Cold Mail Automator

A clean, local Python application for personalized internship and early-career cold-email outreach built for **Kritik Jain** (`B.Tech Information Technology, IIIT Bhopal`).

---

## Key Features

- **Dual-Mailbox Round-Robin Sending & 2-Day Threaded Follow-ups**:
  - Balances daily sends evenly across `jkritik8@gmail.com` and `jkritik894@gmail.com`.
  - Default daily limits: **15 initial + 15 follow-ups per mailbox** (30/account, 60/day) with randomized jitter (`120s–360s`).
  - Tracks `sender_email` and `Message-ID` in `data/send_history.json` so 2-day follow-ups are always sent from the exact same mailbox in the same email thread (`In-Reply-To` / `References`).
- **Smart Resume Matching & Personalization**:
  - Matches each lead to the best-fit resume (`Kritik_Jain_CV.pdf` through `Kritik_Jain_CV5.pdf`, including Python/FastAPI-centered `Kritik_Jain_CV5.pdf`) via `config/resumes.json`.
  - Uses LiteLLM with deterministic offline fallback and automated cliché/quality checks (`src/quality_checker.py`).
- **Unified Lead Ingestion & Deduplication**:
  - `src/csv_loader.py` and `src/clean_leads.py` support `.xlsx` and `.csv` (including multi-row preamble header detection), normalize schemas, and filter out `data/send_history.json`, `data/do_not_contact.txt` (emails and domains), duplicates, and invalid emails into `data/active_campaign.csv`.
- **LiteLLM Startup Lead Finder**:
  - `src/lead_finder.py` discovers hiring startups from Y Combinator and startup funding RSS feeds, extracts structured role fits (`SDE Intern`, `FDE Intern`, `GTM`) via LiteLLM, generates founder email patterns, verifies DNS MX records via `dnspython`, and appends deduplicated leads to `data/raw_leads/discovered_leads_YYYY_MM_DD.csv`.

---

## Project Structure

```text
cold-mail-automator/
├── main.py                      # Unified CLI entrypoint
├── requirements.txt             # Python dependencies
├── pytest.ini                   # Pytest configuration
├── .env.example                 # Environment & dual-SMTP template
├── config/
│   ├── profile.json             # Sender profile, links, and signature
│   └── resumes.json             # Structured resume profiles
├── resumes/                     # PDF resumes (Kritik_Jain_CV*.pdf)
├── data/
│   ├── raw_leads/               # Raw CSV/XLSX lead inputs & discovered leads
│   ├── active_campaign.csv      # Single active sending queue
│   ├── send_history.json        # Master deduplication & thread history log
│   └── do_not_contact.txt       # Master email & domain blocklist
├── logs/
│   └── app.log                  # Execution logs (credentials redacted)
├── output/                      # Optional interactive draft outputs
├── src/
│   ├── clean_leads.py           # CSV/XLSX cleaner & active_campaign.csv ingestor
│   ├── company_research.py      # Public website text scraper
│   ├── config.py                # Dual-SMTP & rate-limit settings loader
│   ├── csv_loader.py            # CSV/XLSX parser with preamble detection
│   ├── email_generator.py       # Initial & 2-day follow-up draft generator
│   ├── lead_finder.py           # YC/RSS + LiteLLM + MX lead discovery
│   ├── llm.py                   # LiteLLM client with deterministic fallback
│   ├── logger.py                # Credential-masked logger
│   ├── models.py                # Pydantic data models
│   ├── pdf_parser.py            # Resume PDF text extractor & profiler
│   ├── quality_checker.py       # Tone & constraint gatekeeper
│   ├── resume_selector.py       # Heuristic + LLM resume matcher
│   ├── reviewer.py              # Interactive CLI draft reviewer
│   ├── scheduler.py             # Dual-mailbox batch & 2-day follow-up dispatcher
│   ├── smtp_sender.py           # Multi-account SMTP TLS/MIME sender
│   └── storage.py               # Persistence for history, blocklist & active queue
└── tests/
    └── test_all.py              # Unit and integration tests
```

---

## Quickstart & Commands

### 1. Setup
```powershell
pip install -r requirements.txt
copy .env.example .env
```
Fill in `SMTP_EMAIL_1`, `SMTP_PASSWORD_1`, `SMTP_EMAIL_2`, `SMTP_PASSWORD_2` (Gmail App Passwords), and your LiteLLM credentials in `.env`.

### 2. Ingest Raw Leads (`.csv` or `.xlsx`)
```powershell
python -m src.clean_leads "data/raw_leads/December Ending Batch.xlsx"
```

### 3. Dry-Run & Live Dispatch (Dual-Mailbox + 2-Day Follow-ups)
```powershell
# Preview today's queues, sample emails, and 2-day follow-up schedule
python -m src.scheduler --dry-run

# Send today's batch live across both Gmail accounts
python -m src.scheduler --live
```
Optional overrides: `--initial-limit 15 --followup-limit 15 --phase-gap-min 20 --phase-gap-max 25 --min-delay 60 --max-delay 120 --sender jkritik8@gmail.com`.

### 4. Discover New Leads (SDE / FDE / GTM)
```powershell
python -m src.lead_finder --source all --limit 15
```

### 5. Status, SMTP Test & Tests
```powershell
python main.py status
python main.py test-email
pytest -v
```
