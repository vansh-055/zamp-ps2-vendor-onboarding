# Vendor onboarding

A vendor sends a form and PDF documents. The app answers **approved**, **pending** or **rejected**, says why, and says what is needed next. A person approves every email before the vendor sees it.

One engine serves several organisations (hospital, defence, construction, manufacturer, IT services). They differ by settings, not by code. All organisations and vendors here are made up.

## 3-minute tour

Log in as **`interviewer`**. The password comes with the link. On a free host the first page can take about a minute to wake up.

The interviewer login sees every organisation. It can use the demo, but cannot reset data or change passwords or API keys.

1. **Vendors.** Each row shows the status, who must act next and the main reason.
2. **Marigold Dialysis Supplies.** The bank account is in a director's name, not the company's. Open the failed check, then **Audit trail**: every step, with what went in and what came out.
3. **Outbox**, then the Marigold email. What failed is on the left, the draft on the right. Edit it if you like and click **Approve and send**. Then open the vendor's private page from the vendor screen.
4. **Tessellate Precision Components** (either one), then **Compare across organisations**. Same vendor, same files: approved by the hospital, held by the defence buyer because of its ownership rule.
5. **Silverpine Healthcare.** It shares a bank account with a blacklisted vendor. Compare the internal note with the email: the vendor is not told.
6. **Orvanta Pharma.** The drug licence is about to expire. Click **Correct and resubmit**, attach the renewed sample and submit. Only the new file is read again.
7. **New vendor**, load any sample and submit to watch a live run.

If the list is empty, start at step 7. Loading a sample again replaces the earlier copy of that sample.

## The flow

```mermaid
flowchart TD
    A[Vendor: web form, hosted link or API] --> B[Save form and PDFs, load the organisation's rules]
    B --> C[AI reads each PDF into fields]
    C --> D[Code runs the checks]
    D --> E[Code decides: approved, pending or rejected]
    E --> F[Code writes the email, a person approves it]
    F --> G[Outbox: a person edits and approves]
    G --> H[Vendor's private page shows the email]
    H -->|something to fix| I[Vendor resubmits]
    I --> B
```

## What the AI does, and what code does

| Job | Done by | Why |
|---|---|---|
| Read a PDF into fields (name, PAN, account, dates, stamp) | AI (Gemini) | Layouts differ too much for fixed rules |
| Every check | Plain Python functions (`app/checks.py`) | The same input gives the same answer, and it can be explained |
| The decision | Plain Python (`app/decide.py`) | A model must not be able to talk its way to "approved" |
| Wording the problems in the email | Code | Fixed, plain wording that never teaches how to beat a rule |
| The status sentence, and checking the draft | Code (`app/writer.py`) | The draft is thrown away if it adds a number, date, link or item |
| Sending | A person clicks | Nothing goes out on its own |

The reader is not told what the form says, so it cannot "confirm" it. The writer is given only what the vendor may be told, so it cannot leak a secret reason. Text inside documents and vendor fields is treated as data, not instructions.

## Edge cases

| Case | What happens |
|---|---|
| PAN and GSTIN are each valid but for different companies | Held for a reviewer. The vendor is told what disagrees |
| Bank account in a director's name | Held |
| New name and PAN, same account as a blacklisted vendor | Held. The vendor only hears "being reviewed" |
| PAN is on the blacklist | Rejected, with no reason given |
| Licence expired or about to expire | Vendor asked to renew. Other files are not read again |
| Sub-contractor with insurance still to come | Approved with a condition |
| ISO 9001 where aerospace work needs AS9100 | Vendor asked for the right certificate |
| Wrong kind of file, or unreadable | Vendor asked for the right or a clearer copy |
| The AI is busy while reading | Tried up to three more times. The live run says so |
| The AI fails while reading | Pending, for a person. Never approved |
| Same vendor twice in one organisation | Held as a duplicate |
| Reviewer clears a hold, then the evidence changes | The hold comes back |
| Double click on send | One send |
| Restart during a run | Marked interrupted and pending. Run it again |

All checks run even when an early one fails, so the vendor hears everything at once.

## API

Each organisation also has a public form at `/apply/{org_id}` (add `?reference=your-id`), and an API under `/api/v1`. Create a key on the organisation's settings page. It is shown once. Documentation is at `/docs`.

```
POST /api/v1/vendors
Authorization: Bearer zk_<your key>
Idempotency-Key: erp-1042-first
Content-Type: multipart/form-data
  data = {"legal_name": "Bluefern Surgicals Private Limited", "company_type": "private_limited",
          "role": "dealer", "category": "consumables", "pan": "AACCB6190H",
          "gstin": "27AAFCT2208L1Z9", "account_number": "501100781645", "ifsc": "DEMO0000103",
          "contact_name": "Devika Rane", "contact_email": "devika@example.com",
          "reference": "ERP-1042"}
  pan_card, gst_certificate, bank_letter, incorporation_certificate, dealer_authorisation = PDF files

202
{"id": 5, "reference": "ERP-1042",
 "status_url": "https://<host>/api/v1/vendors/5", "private_link": "https://<host>/v/<token>"}

GET /api/v1/vendors/5
200
{"id": 5, "reference": "ERP-1042", "legal_name": "Bluefern Surgicals Private Limited",
 "status": "being_reviewed", "waiting_on": "reviewer", "needs_reviewer": true,
 "to_fix": [], "conditions": []}
```

`to_fix` fills in once a reviewer has approved the email. Each entry has `document`, `problem` (what was found) and `fix` (what to do). Then send corrections to `POST /api/v1/vendors/5/resubmit`. There are no webhooks yet: ask for the status.

## Run it locally

Python 3.12.

```
python -m venv .venv
.venv\Scripts\activate          (macOS or Linux: source .venv/bin/activate)
pip install -r requirements.txt
set GEMINI_API_KEY=your-key     (PowerShell: $env:GEMINI_API_KEY="your-key")
python -m app.web
```

Open http://127.0.0.1:8000. With no passwords set there is no login, and the app answers only your own computer.

Tests use no network: `python -m pytest`

| Setting | What it does |
|---|---|
| `GEMINI_API_KEY`, `GEMINI_MODEL` | The AI. Without a key every run ends pending |
| `ZAMPA_ADMIN_PASSWORD` | Turns logins on. Login name `admin` |
| `ZAMPA_INTERVIEWER_PASSWORD` | Login name `interviewer` |
| `ZAMPA_PASSWORD_HOSPITAL` (and so on) | Staff of one organisation. Login name is the organisation id |
| `ZAMPA_TRUST_PROXY`, `ZAMPA_PROXY_HOPS` | Only behind a proxy: believe its headers, and how many proxies there are |
| `ZAMPA_LOAD_DEMO` | Copy a local `demo_data/` folder in when there are no vendors (not in the repo; `python -m app.demo` saves one) |
| `ZAMPA_MAX_AI_CALLS_PER_DAY`, `ZAMPA_MAX_SUBMISSIONS_PER_HOUR` | Limits (200 and 30) |
| `ZAMPA_DB` | Where the database is (default `data/app.db`) |

`render.yaml` deploys it on Render's standard plan (2 GB, for the OCR model) with a 1 GB disk at `/var/data` that keeps the database and uploads.

## Where things are

`app/checks.py` checks, `app/decide.py` decision, `app/reader.py` reads documents and `app/writer.py` writes the email (by rules), `app/pipeline.py` the eight stages, `app/web.py` and `app/api.py` the screens and API, `app/auth.py` access, `settings/` one file per organisation.

## Limits

- **Documents are assumed genuine.** The checks compare the form and the documents with each other. Nothing is confirmed with the issuer. Production would need verified documents (for example through DigiLocker's Entity Locker) and a bank account verification check.
- **Only clean, generated sample PDFs were tested.** Messy scans and photos were not. No accuracy is claimed for them.
- **No real email is sent.** The outbox records an approved email as sent.
- **The audit trail does not record logins or document views.**
- Files and the database are not encrypted by the app. There is no automatic deletion of old files and no virus scan.
- The free Gemini tier is not suitable for real vendor documents. Upload samples only.
- Login sessions and some limits are kept in memory, so it runs as one process.
- The `/docs` page loads its scripts from a public CDN.
