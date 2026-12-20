# Architecture

This document explains how Support Inbox Copilot is put together and why.

## Goals that drove the design

1. **Reliable customer communication over cleverness.** A wrong promise to a customer costs more than a slower reply, so the system prefers saying less and asking a human.
2. **Every email accounted for.** Support teams lose trust in tools that silently drop messages.
3. **Explainability.** An agent must see *why* an email was classified, prioritised and routed the way it was.
4. **Replaceable parts.** Data sources, the classifier and the LLM provider should each be swappable without touching the rest.

## Layering

```
            ┌──────────────────────────────────────────────┐
 interface  │ cli.py   web/app.py + static/   static_export  │
            ├──────────────────────────────────────────────┤
 orchestr.  │ pipeline.py  (EmailProcessor, run_pipeline)  │
            ├──────────────────────────────────────────────┤
 domain     │ extraction  classification  matching  risk   │
 stages     │ consistency  priority  replies/  review      │
            ├──────────────────────────────────────────────┤
 I/O        │ loaders.py  validation.py  output.py config  │
            ├──────────────────────────────────────────────┤
 types      │ models.py                                    │
            └──────────────────────────────────────────────┘
```

Dependencies only point downwards. Domain stages never read files or environment variables, and I/O modules contain no business rules. Every stage takes domain objects and returns domain objects, so it can be unit-tested with hand-built inputs (`tests/conftest.py` has `make_email` and `make_ticket`).

## Processing one email

```
Email ──► extract ──► classify ──► match ──► (re-classify with ticket hint if low confidence
                                              and the match came from an explicit reference)
      ──► assess_risk ──► find_issues ──► assess_priority
      ──► build_facts ──► ReplyService.draft (template ─► guardrails ─► [LLM ─► guardrails])
      ──► decide ──► ProcessedEmail
```

Ordering decisions:

- **Classify before matching.** The sender-email strategy needs the topic so it doesn't attach a refund question to an old delivery ticket. Classification may be refined afterwards, but only when the match came from an explicit ticket or order id, to avoid circular reasoning.
- **Draft before deciding.** The review decision depends on the draft: if guardrails had to remove a sentence, a human must look.

## Key components

### Validation never drops emails
`validate_inbox` turns every raw record, including `null`, into an `Email`. Problems become `Issue` objects with a severity. Errors force human review, and warnings are informational. Duplicate `message_id`s get unique `record_id`s (`MSG-0004-DUP1`) so every result has a stable key.

### Ticket repository and matcher
`TicketRepository` indexes tickets by id, order and customer email, and keeps the conflicts found between duplicate rows. `TicketMatcher` applies strategies from strongest to weakest evidence and records:

- `method` and `confidence`
- `identity_verified`: whether the sender equals the ticket's customer
- `candidates` and `notes`: what was considered and why

Ambiguity is a result in its own right (`ticket=None`, several candidates), never a coin flip.

### VerifiedFacts: one source of truth for replies
`replies/facts.py` converts an identity-verified ticket into booleans such as `refund_processed`, `refund_approved`, `resolution_confirmed`, `known_issue` and `shipped_date`, plus the set of tokens (ids, amounts, dates) a draft may mention. The **generator** decides what to say from these facts, and the **guardrails** check the result against the same facts. Because both read one object, a template change can't quietly bypass a guardrail.

### Guardrails
Two families of checks run sentence by sentence:

- **Promise rules.** A regex, plus the fact that would permit it (or `never`). Negation is evaluated per clause, so "No refund decision has been made" passes while "We can't change your plan, but your refund has been processed" is still caught.
- **Grounding.** Every id, amount or ISO date in a draft must be an allowed token.

`enforce()` removes violating sentences and records them. A template draft that needed edits is routed to a human. An LLM draft with any violation is discarded in favour of the template.

### Review decision
`review.decide` is a pure function that collects reasons at three levels (`escalate`, `human`, `info`). The final status is the most severe level present. Reasons are kept separate from the status, which lets the UI show the explanation and lets the summary count reasons across the inbox.

### Error boundary and reconciliation
`EmailProcessor.process` wraps each email. An unexpected exception produces a `NEEDS_HUMAN_REVIEW` result with `processing_error` set, and the batch continues. `build_summary` then proves that input positions 1..N each have exactly one result with a unique id.

### Atomic outputs
`output._atomic_write` writes to a temporary file and renames it, so the dashboard (or any downstream reader) never sees a half-written file during reprocessing.

## Extension points

| To change… | Do this |
|---|---|
| Inbox or ticket source | Add a loader that returns `RawDataset`; validation and everything after it is unchanged |
| Classifier | Keep the `classify(email, extracted, ticket_hint) -> Classification` signature; a model-based classifier can sit behind it and still report signals and confidence |
| LLM provider | Implement the `DraftPolisher` protocol (`name`, `polish(draft, email) -> str`, raising `LLMError` on failure) |
| Escalation policy | Edit `ESCALATION_RULES` / `TICKET_REQUIRED` in `review.py` |
| Brand / signature | `SIC_COMPANY_NAME`, `SIC_SUPPORT_TEAM_NAME` |

## Two ways to serve the dashboard

The front end (`web/static/`) runs against either data source, selected by a `sic-mode` meta tag:

- **server**: talks to the FastAPI JSON API (`make run`). Supports reprocessing.
- **static**: `support-inbox-copilot export-static` runs the pipeline, copies the assets, writes the three output files to `data/` and switches the meta tag. The browser loads those files and applies the same filtering and ordering as the API. GitHub Pages hosts this build as the live demo.

All asset and API URLs are relative, so both builds work at a domain root or under a sub-path such as `/<repo>/` on GitHub Pages.

## Security and privacy notes

- Email content is untrusted. The dashboard renders it with `textContent` only, and the LLM prompt marks it as data and forbids following instructions inside it.
- Ticket details are shared in drafts only after the identity check passes. Otherwise the draft asks the customer to write from the registered address.
- API keys come from the environment only, and `.env` is git-ignored.
- There is no code path that sends email.
