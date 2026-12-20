"""Ticket matching: link each email to the service ticket it is about.

Strategy, strongest evidence first:

1. **Explicit ticket reference** (``TKT-12345`` in subject/body) - exact lookup.
2. **Order reference** (``ORD-12345``) - tickets for that order.
3. **Sender email** - the customer's tickets, preferring a single open ticket
   whose category is compatible with the email's classified intent.

Two properties matter as much as finding the ticket:

* ``identity_verified`` - the sender's address equals the ticket's customer
  address. Reply drafts only use ticket details when this is true, so an
  email quoting someone else's ticket number cannot extract their data.
* Ambiguity is reported, not guessed. When several open tickets fit equally,
  no ticket is chosen and the candidates are listed for a human.
"""

from __future__ import annotations

from collections import defaultdict

from .models import Category, Email, ExtractedInfo, MatchMethod, Ticket, TicketMatch

# Which ticket categories are a plausible fit for each email category.
COMPATIBLE_TICKET_CATEGORIES: dict[Category, set[str]] = {
    Category.BILLING: {"billing", "refund"},
    Category.REFUND: {"refund", "billing", "complaint"},
    Category.TECHNICAL: {"technical", "complaint"},
    Category.ACCOUNT_ACCESS: {"account_access"},
    Category.ORDER_STATUS: {"order_status", "refund"},
    Category.COMPLAINT: {
        "complaint",
        "technical",
        "billing",
        "refund",
        "order_status",
        "account_access",
    },
}
# "Any update on my case?" carries no topic, so any open ticket may fit (if it is the only one).
ANY_TICKET_CATEGORIES = frozenset({Category.GENERAL_ENQUIRY})


class TicketRepository:
    """In-memory index of validated tickets."""

    def __init__(self, tickets: list[Ticket], conflicts: dict[str, list[str]] | None = None):
        self._by_id: dict[str, Ticket] = {}
        self._by_order: dict[str, list[Ticket]] = defaultdict(list)
        self._by_email: dict[str, list[Ticket]] = defaultdict(list)
        self.conflicts: dict[str, list[str]] = conflicts or {}
        for ticket in tickets:
            self._by_id.setdefault(ticket.ticket_id, ticket)
            if ticket.order_id:
                self._by_order[ticket.order_id].append(ticket)
            if ticket.customer_email:
                self._by_email[ticket.customer_email].append(ticket)

    def __len__(self) -> int:
        return len(self._by_id)

    def get(self, ticket_id: str) -> Ticket | None:
        return self._by_id.get(ticket_id.upper())

    def by_order(self, order_id: str) -> list[Ticket]:
        return list(self._by_order.get(order_id.upper(), []))

    def by_email(self, email: str | None) -> list[Ticket]:
        return list(self._by_email.get(email.lower(), [])) if email else []


def _sort_key(ticket: Ticket) -> tuple[int, float]:
    updated = ticket.updated_at.timestamp() if ticket.updated_at else 0.0
    return (0 if ticket.is_open else 1, -updated)


class TicketMatcher:
    def __init__(self, repository: TicketRepository):
        self.repository = repository

    def match(self, email: Email, extracted: ExtractedInfo, category: Category) -> TicketMatch:
        sender = email.sender_email if email.sender_email and "@" in email.sender_email else None

        carried_notes: list[str] = []
        by_ticket = self._match_by_ticket_id(extracted, sender)
        if by_ticket is not None and by_ticket.matched:
            return by_ticket
        if by_ticket is not None:
            # Referenced ticket does not exist: keep the note, try weaker evidence.
            carried_notes = by_ticket.notes
        result = self._match_by_order_id(extracted, sender) or self._match_by_sender(
            sender, category
        )
        result.notes = carried_notes + result.notes
        return result

    # -- strategies -------------------------------------------------------

    def _match_by_ticket_id(
        self, extracted: ExtractedInfo, sender: str | None
    ) -> TicketMatch | None:
        if not extracted.ticket_ids:
            return None
        notes: list[str] = []
        found: list[Ticket] = []
        for ticket_id in extracted.ticket_ids:
            ticket = self.repository.get(ticket_id)
            if ticket is None:
                notes.append(f"Referenced ticket {ticket_id} does not exist in the ticket export.")
            else:
                found.append(ticket)
        if not found:
            return TicketMatch(None, MatchMethod.NONE, 0.0, notes=notes)
        ticket = found[0]
        if len(found) > 1:
            notes.append(
                "Email references several tickets: " + ", ".join(t.ticket_id for t in found)
            )
        verified = bool(sender and ticket.customer_email == sender)
        if not verified:
            notes.append(
                f"Sender {sender or '(unknown)'} is not the customer on {ticket.ticket_id}; "
                "ticket details must not be shared until identity is confirmed."
            )
        return TicketMatch(
            ticket,
            MatchMethod.TICKET_ID,
            1.0 if verified else 0.6,
            identity_verified=verified,
            candidates=[t.ticket_id for t in found],
            notes=notes,
        )

    def _match_by_order_id(
        self, extracted: ExtractedInfo, sender: str | None
    ) -> TicketMatch | None:
        if not extracted.order_ids:
            return None
        candidates: list[Ticket] = []
        for order_id in extracted.order_ids:
            candidates.extend(self.repository.by_order(order_id))
        if not candidates:
            return None  # fall through to sender matching; order may be new
        candidates.sort(key=_sort_key)
        own = [t for t in candidates if sender and t.customer_email == sender]
        if own:
            ticket = own[0]
            notes = []
            if len({t.ticket_id for t in own}) > 1:
                notes.append(
                    "Several tickets exist for this order; the most recent open one was chosen."
                )
            return TicketMatch(
                ticket,
                MatchMethod.ORDER_ID,
                0.95 if len(own) == 1 else 0.8,
                identity_verified=True,
                candidates=[t.ticket_id for t in own],
                notes=notes,
            )
        ticket = candidates[0]
        return TicketMatch(
            ticket,
            MatchMethod.ORDER_ID,
            0.5,
            identity_verified=False,
            candidates=[t.ticket_id for t in candidates],
            notes=[
                f"Order {ticket.order_id} belongs to ticket {ticket.ticket_id}, but the sender "
                f"{sender or '(unknown)'} is not the customer on record."
            ],
        )

    def _match_by_sender(self, sender: str | None, category: Category) -> TicketMatch:
        if not sender:
            return TicketMatch(
                None, MatchMethod.NONE, 0.0, notes=["No valid sender address to match on."]
            )
        tickets = sorted(self.repository.by_email(sender), key=_sort_key)
        if not tickets:
            return TicketMatch(
                None, MatchMethod.NONE, 0.0, notes=["No tickets found for this customer."]
            )

        if category in ANY_TICKET_CATEGORIES:
            pool = tickets
        else:
            compatible = COMPATIBLE_TICKET_CATEGORIES.get(category, set())
            pool = [t for t in tickets if t.category in compatible]
        open_pool = [t for t in pool if t.is_open]

        if len(open_pool) == 1:
            return TicketMatch(
                open_pool[0],
                MatchMethod.CUSTOMER_EMAIL,
                0.75,
                identity_verified=True,
                candidates=[open_pool[0].ticket_id],
                notes=["Matched on the customer's only open ticket in a compatible category."],
            )
        if len(open_pool) > 1:
            return TicketMatch(
                None,
                MatchMethod.NONE,
                0.0,
                candidates=[t.ticket_id for t in open_pool],
                notes=[
                    "Customer has several open tickets that could fit; a human must pick the right one."
                ],
            )
        if pool:
            ticket = pool[0]  # most recently updated closed ticket
            return TicketMatch(
                ticket,
                MatchMethod.CUSTOMER_EMAIL,
                0.6 if len(pool) == 1 else 0.5,
                identity_verified=True,
                candidates=[t.ticket_id for t in pool],
                notes=[
                    f"Matched on a {ticket.status} ticket for this customer in a compatible category."
                ],
            )
        return TicketMatch(
            None,
            MatchMethod.NONE,
            0.0,
            notes=[
                "Customer has tickets on record, but none fits this email's topic: "
                + ", ".join(f"{t.ticket_id} ({t.category}, {t.status})" for t in tickets)
            ],
        )
