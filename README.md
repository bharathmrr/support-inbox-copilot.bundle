# Support Inbox Copilot

AI-assisted triage for a customer-support inbox. Support Inbox Copilot reads every incoming email, matches it to the customer's service ticket, works out what the customer wants and how urgent it is, drafts a professional reply using **only verified ticket facts**, and routes each email to `READY_FOR_REVIEW`, `NEEDS_HUMAN_REVIEW` or `ESCALATE`, with a plain-English explanation.

**Live demo:** [https://bharathmrr.github.io/support-inbox-copilot.bundle/](https://bharathmrr.github.io/support-inbox-copilot.bundle/). This is the dashboard with results for the sample data, rebuilt by GitHub Actions on every push to `main`.

> **Drafts only.** The system never sends email. There is no send endpoint, and every reply is a draft for a human agent to read, edit and send.

```bash
make run          # creates .venv, installs, processes the inbox, opens the dashboard at http://127.0.0.1:8000
```

---

## Contents

1. [Features](#features)
2. [Technology stack](#technology-stack)
3. [Installation](#installation)
4. [Environment configuration](#environment-configuration)
5. [Running it](#running-it)
6. [Outputs](#outputs)
7. [Architecture](#architecture)
8. [Decision rules](#decision-rules)
9. [The data](#the-data)
10. [Testing](#testing)
11. [Limitations and future improvements](#limitations-and-future-improvements)

---

## Features

**Data processing**
- Loads the inbox (JSON array, or object with `messages`/`emails`) and the ticket export (**CSV or JSON**).
- Validates every record without dropping any: malformed entries, `null` records, invalid sender addresses, empty bodies, bad timestamps and duplicate message ids each become explicit issues.
- Validates tickets: rows without a `ticket_id` are excluded and reported, invalid emails and dates are flagged, and **duplicate ticket rows with conflicting data** are detected and surfaced on any email that matches them.
- Extracts ticket, order and invoice ids, amounts, error codes, firmware versions, serial numbers, products, the plan the customer *claims* to be on, attachments and language.
- Detects customer **claims** ("you promised me a refund", "still not fixed", "it's working now", "third time contacting you") and checks them against the ticket.
- Strips quoted reply history, so an agent's earlier words are never mistaken for the customer's.

**Ticket matching**: explicit ticket id, then order id, then the sender's own tickets filtered by topic. Sender identity is verified against the ticket. Ambiguous cases are reported with candidates rather than guessed.

**Classification**: eight categories derived from the data (Billing, Refund, Technical, Account access, Order/service status, General enquiry, Complaint, Other), secondary intents for multi-issue emails, a confidence score and the exact signals that fired. Promotional or spam mail is recognised and gets no reply.

**Priority**: `URGENT` / `HIGH` / `MEDIUM` / `LOW` from an additive, itemised score covering risk, urgency language, service impact, money disputes, repeat contact, sentiment, ticket priority and ticket age.

**Risk detection**: security (account compromise, phishing), legal threats, product safety, chargebacks, privacy/GDPR requests, staff complaints, reputational threats and churn risk. Each comes with the evidence snippet.

**Guarded reply drafts**
- Empathetic, concise templates that preserve the customer's context and ask clearly for missing information.
- Never states refunds, approvals or resolutions unless the ticket proves them. Never invents ids, amounts or dates. Never shares a ticket's details with someone who isn't that ticket's customer.
- Writes explicit `[[AGENT: ...]]` placeholders where the system lacks knowledge (product specs, invoice files) instead of guessing.
- Optional LLM polishing (Anthropic Claude). LLM output passes the **same guardrails**, and any failure falls back to the template.

**Review and escalation**: every email gets one status plus reasons and, for escalations, the team to route to.

**Dashboard**: KPI tiles, classification and priority charts (each with a table view), a filterable and searchable email list, and a detail view with the review decision, original email, matched ticket, analysis and an editable draft with copy-to-clipboard. You can reprocess the inbox and download all three output files from the dashboard.

## Technology stack

| Layer | Choice | Why |
|---|---|---|
| Language | Python 3.11+ (tested on 3.11–3.13) | `StrEnum`, modern typing |
| Core pipeline | Standard library only | Deterministic, auditable, no hidden model behaviour |
| Web API | FastAPI + Uvicorn | Typed endpoints, test client, small footprint |
| Front end | Plain HTML/CSS/JS served by FastAPI | No build step, no Node toolchain |
| Optional LLM | Anthropic Messages API via `urllib` | No SDK dependency; key read from the environment |
| Quality | pytest, ruff, GitHub Actions | 165 tests, lint and format gates in CI |
| Hosting | GitHub Pages (static live demo), Docker | Free, deployed automatically from `main` |
| Packaging | `pyproject.toml`, Makefile, Dockerfile | One-command local run or container |

## Installation

Requirements: Python 3.11 or newer.

```bash
git clone https://github.com/bharathmrr/support-inbox-copilot.bundle.git
cd support-inbox-copilot.bundle
make run
```

Without `make` (Windows, for example):

```bash
python -m venv .venv
.venv\Scripts\activate            # macOS/Linux: source .venv/bin/activate
pip install -e ".[dev]"
support-inbox-copilot run
```

With Docker:

```bash
docker compose up --build         # dashboard on http://localhost:8000, files in ./output
```

## Environment configuration

Copy `.env.example` to `.env` if you want to change anything. Every value is optional. Real environment variables take precedence over `.env`.

| Variable | Default | Purpose |
|---|---|---|
| `SIC_INBOX_PATH` | `data/client-inbox.json` | Inbox export |
| `SIC_TICKETS_PATH` | `data/service-tickets.csv` | Ticket export (`.csv` or `.json`) |
| `SIC_OUTPUT_DIR` | `output` | Where result files are written |
| `SIC_REFERENCE_TIME` | newest email timestamp | "Now" for ticket-age rules. Pin it for reproducible runs |
| `SIC_COMPANY_NAME` / `SIC_SUPPORT_TEAM_NAME` | Brightline Home / … Support Team | Used in reply subjects and signatures |
| `SIC_HOST` / `SIC_PORT` | `127.0.0.1` / `8000` | Dashboard bind address |
| `SIC_LLM_PROVIDER` | `none` | `anthropic` to enable LLM polishing |
| `SIC_LLM_MODEL` | `claude-sonnet-5-5` | Model id used when the LLM is enabled |
| `SIC_LLM_TIMEOUT_SECONDS` | `20` | Per-request timeout before falling back |
| `ANTHROPIC_API_KEY` | – | Required only when `SIC_LLM_PROVIDER=anthropic`. Never commit it |

If the provider is set but the key is missing, the app logs a warning and uses template drafts. If the API errors or times out, that email uses its template draft. The processing summary records LLM attempts and fallbacks.

## Running it

```bash
support-inbox-copilot run        # process, then serve the dashboard (default)
support-inbox-copilot process    # process only; writes output/ files and prints a summary
support-inbox-copilot serve      # dashboard over existing output (processes first if missing)
support-inbox-copilot export-static --out site   # static dashboard (no server needed), used for the live demo

# options for any command
--inbox path/to/inbox.json --tickets path/to/tickets.csv --output out/ [--host 0.0.0.0 --port 9000]
```

Example `process` output on the supplied data:

```
Support Inbox Copilot - processing complete
  emails processed     : 45 / 45
  READY_FOR_REVIEW     : 18
  NEEDS_HUMAN_REVIEW   : 19
  ESCALATE             : 8
  matched to a ticket  : 30
  priority             : URGENT 5, HIGH 10, MEDIUM 16, LOW 14
  every email has a result: yes
  emails sent          : 0 (drafts only)
```

### Live demo (GitHub Pages)

`.github/workflows/pages.yml` runs on every push to `main`. It installs the package, runs `support-inbox-copilot export-static`, and publishes the result to the `gh-pages` branch, which GitHub Pages serves. The static build is the same dashboard in read-only mode: it loads the three output files and filters them in the browser. Reprocessing and custom data need the full app (`make run` or Docker), and any host that runs a Python web process can serve that with `support-inbox-copilot run --host 0.0.0.0 --port $PORT`.

### API

| Method | Path | Description |
|---|---|---|
| GET | `/api/health` | Liveness, plus `auto_send: false` |
| GET | `/api/summary` | Contents of `processing_summary.json` |
| GET | `/api/emails?status=&category=&priority=&q=` | Filtered list, most severe first |
| GET | `/api/emails/{record_id}` | Full processing result for one email |
| POST | `/api/process` | Re-run the pipeline and rewrite the output files |
| GET | `/api/download/{json\|csv\|summary}` | Download an output file |

## Outputs

All three files are regenerated on every run and committed under [`output/`](output/) for the supplied data.

| File | Contents |
|---|---|
| `processed_emails.json` | One object per inbox record: original email, validation issues, extracted info, classification with signals, risk, priority with reasons, ticket match with notes, missing/conflicting findings, suggested reply and review decision |
| `processed_emails.csv` | The same results flattened to one row per email, for spreadsheets and BI tools |
| `processing_summary.json` | Totals, breakdowns by status, category, priority, match method, risk flag and escalation team, review reason counts, email and ticket validation issues, guardrail and LLM stats, and a **reconciliation** block proving every input record has exactly one result |

## Architecture

The pipeline is a sequence of single-purpose modules that communicate only through the dataclasses in `models.py`. Every stage except output is a pure function of its inputs, which keeps each one independently testable.

```mermaid
flowchart LR
    A[loaders.py<br/>read files] --> B[validation.py<br/>emails + tickets]
    B --> C[extraction.py<br/>ids, amounts, claims]
    C --> D[classification.py<br/>category + confidence]
    D --> E[matching.py<br/>ticket + identity]
    E --> F[risk.py<br/>flags + sentiment]
    F --> G[consistency.py<br/>missing / conflicts]
    G --> H[priority.py<br/>score + reasons]
    H --> I[replies/<br/>facts → template → LLM? → guardrails]
    I --> J[review.py<br/>status + reasons]
    J --> K[output.py<br/>JSON · CSV · summary]
    K --> L[web/<br/>FastAPI + dashboard]
```

| Module | Responsibility |
|---|---|
| `config.py` | Settings from environment / `.env` |
| `models.py` | Domain types (Email, Ticket, Classification, ReplyDraft, ReviewDecision, …) |
| `loaders.py` | **Data loading**: read files, locate the record list, fail fast on unreadable input |
| `validation.py` | **Data validation**: raw records to domain objects, issues, duplicates, ticket conflicts |
| `extraction.py` | Structured references, customer claims, quote stripping, language |
| `matching.py` | **Ticket matching**: `TicketRepository` index and `TicketMatcher` strategies |
| `classification.py` | **Email classification**: weighted, explainable signals |
| `risk.py` | Risk flags with evidence, sentiment |
| `priority.py` | **Priority assessment**: itemised score mapped to four levels |
| `consistency.py` | Missing and conflicting information |
| `replies/facts.py` | `VerifiedFacts`: the only ticket facts a draft may assert |
| `replies/generator.py` | **Reply generation**: deterministic templates |
| `replies/guardrails.py` | Promise rules and grounding checks; removes violating sentences |
| `replies/llm.py`, `replies/service.py` | Optional LLM polish with automatic fallback |
| `review.py` | **Review decisions**: status, reasons, escalation teams |
| `output.py` | **Output generation**: atomic writes of the three files |
| `pipeline.py` | Orchestration, plus a per-email error boundary |
| `cli.py`, `web/` | Command line and dashboard |

Design principles that shaped the code (more in [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)):

- **Deterministic first.** Rules, regexes and scores you can read, test and explain. The LLM is an optional style layer, never the source of facts.
- **Fail safe.** Anything unknown or uncertain goes to a human: no ticket, low confidence, conflicts, malformed input, non-English, or guardrail edits.
- **Single source of truth for facts.** The generator and the guardrails both use the same `VerifiedFacts` object, so they can't disagree.
- **Privacy by design.** Ticket details are used only when the sender's address matches the ticket's customer.
- **No email left behind.** Validation never drops a record, each email is processed in its own error boundary, and the summary reconciles input against output.

## Decision rules

| Status | When |
|---|---|
| `ESCALATE` | Security (account compromise or phishing), legal threat, product safety hazard, chargeback or payment dispute, privacy/GDPR request, complaint about staff, or a public/reputational threat in a complaint. Includes the team to route to |
| `NEEDS_HUMAN_REVIEW` | Malformed or incomplete input, duplicate message, no matching ticket (for ticket-dependent categories), ambiguous match, any record conflict (identity, status, amount, plan, order, conflicting ticket rows, unknown ticket id, unverified refund promise), low classification confidence, non-English, other complaints, or guardrail edits to the template |
| `READY_FOR_REVIEW` | None of the above. The draft still needs a normal agent check before it is sent. Informational notes (placeholders to fill, information requested from the customer, churn risk) are listed but don't block |

**Reply guardrails**, enforced on every draft:

| Rule | Allowed only when |
|---|---|
| "refund has been processed/issued" | ticket `refund_status = processed` |
| "refund has been approved" | ticket `refund_status` is `approved` or `processed` |
| "we will refund / you will receive a refund" | refund approved or processed |
| "has been resolved / fixed" | ticket is resolved/closed **and** the customer confirms it |
| deadlines ("within 24 hours", "by Friday"), guarantees, compensation, replacement promises, admissions of liability | never |
| any `TKT-`, `ORD-`, `INV-` id, `$` amount or ISO date | it appears in the customer's email or the identity-verified ticket |

## The data

> The task specified two input files. Only the instructions were provided, so the data in `data/` is a **synthetic dataset written for this project**. All names, addresses (`example.com/.net/.org`), orders and tickets are fictional. Swap in real exports with `--inbox` / `--tickets` or the environment variables; no code changes are needed.

The fictional company, Brightline Home, sells smart-home devices (Hub, Cam 2, Doorbell Pro, Thermostat, Smart Plug) and a *Brightline Plus* subscription. The dataset is designed to exercise every requirement:

| Scenario | Example records |
|---|---|
| Clean billing, refund, technical, order and account cases | MSG-0001, 0002, 0004, 0022, 0030, 0034, 0036, 0043 |
| Refund processed vs approved vs under review | MSG-0002 / 0030 / 0003 |
| Customer claims a promised refund that isn't on record | MSG-0003 |
| Refund amount disagreement | MSG-0014 ($249 claimed, $199 approved) |
| Plan disagreement (monthly vs annual) | MSG-0029 |
| Ticket marked resolved, customer says it isn't | MSG-0011 |
| Someone else's ticket id or order id | MSG-0012, MSG-0035 |
| Ticket id that doesn't exist | MSG-0013 |
| Conflicting duplicate ticket rows | MSG-0008 (TKT-10450) |
| Several open tickets, vague email | MSG-0024 |
| Security: account takeover, phishing | MSG-0006, MSG-0027 |
| Legal threat, chargeback, GDPR, product safety | MSG-0007, 0016, 0031, 0015 |
| Rude-agent complaint, social-media threat | MSG-0032, MSG-0033 |
| Malformed: empty body, invalid sender, bad timestamp, `null` record, duplicate id | MSG-0019, 0020, 0022, position 23, MSG-0004 (×2) |
| Non-English, spam, thank-you notes, multi-intent | MSG-0040, 0026, 0025/0042, 0041 |
| Ticket rows: missing id, invalid email, invalid date | `service-tickets.csv` last rows |

## Testing

```bash
make test            # or: pytest
make lint            # ruff check + format check
```

165 tests, all passing. Unit tests sit beside each module's concerns, and `test_supplied_dataset.py` pins the expected outcome for specific records in `data/`.

| File | Covers |
|---|---|
| `test_loading_and_validation.py` | Missing, empty, malformed and unsupported files; `null` records; invalid senders; empty bodies; bad timestamps; duplicate ids; multi-line CSV; ticket row validation and conflicting duplicates |
| `test_matching.py` | Ticket-id, order-id and sender strategies; case-insensitivity; someone else's ticket or order; unknown-ticket fallback; ambiguity; irrelevant closed tickets |
| `test_classification_and_priority.py` | Representative cases per category, complaint dominance, spam, empty messages, quote stripping, each risk flag (including "unauthorised *charge*" ≠ security), priority scoring |
| `test_reply_guardrails.py` | Every promise rule with and without evidence, per-clause negation, invented ids/amounts/dates, sentence removal, no data leaks to non-owners, refunds under review never promised, LLM rejection, fallback and acceptance |
| `test_supplied_dataset.py` | Matching, classification and priority expectations on real records; each escalation goes to the right team; conflicts, missing context and bad input need a human; clean cases are ready; a whole-inbox sweep showing no draft contains an unsupported claim |
| `test_static_export.py` | Static live-demo build: static mode, relative asset paths, data files, rebuilds, CLI |
| `test_pipeline_and_outputs.py`, `test_api.py` | Every input gets exactly one result, files are consistent, CSV handles multi-line text, runs are deterministic, one failing email doesn't stop the batch, fail-fast on missing files; API filters, 404s, downloads, reprocessing, and **no send endpoint exists** |

## Limitations and future improvements

- **Rule-based language understanding.** The regex signals were tuned on this inbox and will miss unusual phrasings. Next steps: an embedding or fine-tuned classifier behind the same `classify()` interface, evaluated on a labelled set with per-category precision and recall.
- **English only.** Non-English mail is detected and routed to a human, not understood. Add language detection and translation.
- **Knowledge gaps become placeholders.** Product questions and invoice copies need an agent. Connecting a product knowledge base and the billing system would fill them automatically.
- **No authentication on the dashboard.** It binds to `127.0.0.1` by default. Add SSO and role-based access before deploying it for a team.
- **Draft edits aren't saved** and review outcomes aren't recorded. A small database for agent edits, approve/reject actions and audit trails would also give the feedback loop needed to improve classification.
- **Batch, file-based processing.** A production version would read from a mail provider (Gmail or Microsoft Graph) and a helpdesk API (Zendesk, Freshdesk), process incrementally, and push drafts back as helpdesk drafts. Sending would stay with humans.
- **Docker.** The Dockerfile and compose file are included but weren't built in the development environment, which had no Docker daemon. CI covers the Python package on 3.11–3.13.
- **The live demo is read-only.** It shows results precomputed from the sample data. Hosting the full app (with reprocessing) needs a Python host such as Render, Railway or Fly.io.

## License

Released under the GNU General Public License v3.0. See [LICENSE](LICENSE).
