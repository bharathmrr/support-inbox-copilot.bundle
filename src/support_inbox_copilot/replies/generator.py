"""Deterministic reply drafting.

Drafts are assembled from small, reviewed phrase blocks:

    greeting -> acknowledgement -> risk handling -> topic update (verified facts only)
    -> conflict handling -> information requests -> closing -> signature

Rules the generator follows (and the guardrails re-check):

* Ticket details are used only when the sender's identity matches the ticket.
* Refund and resolution statements come only from ``VerifiedFacts``.
* Where the system lacks knowledge (product specs, invoice files) the draft
  contains an explicit ``[[AGENT: ...]]`` placeholder rather than invented text.
* Conflicts are acknowledged neutrally; neither version is stated as fact.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..models import (
    Category,
    Classification,
    Email,
    ExtractedInfo,
    Finding,
    FindingKind,
    ReplyDraft,
    RiskAssessment,
    RiskFlag,
    TicketMatch,
)
from ..priority import URGENCY_RE
from .facts import VerifiedFacts, money_token
from .guardrails import PLACEHOLDER_RE

TEAM_NAMES = {
    "billing": "billing",
    "technical_support": "technical support",
    "logistics": "logistics",
    "account_services": "account services",
    "trust_and_safety": "Trust & Safety",
    "customer_relations": "customer relations",
}
STATUS_PHRASES = {
    "open": "open with our {team} team",
    "in_progress": "being worked on by our {team} team",
    "pending_customer": "waiting on some information from you",
    "escalated": "with a senior member of our {team} team",
}
QUESTION_RE = re.compile(r"[^.!?\n]*\?")
INVOICE_COPY_RE = re.compile(r"\bcopy of (?:invoice|my invoice)\b|\binvoice copy\b", re.IGNORECASE)
CANCEL_RE = re.compile(r"\bcancel\b", re.IGNORECASE)
REFUND_WORD_RE = re.compile(r"\brefund\b|\bmoney back\b", re.IGNORECASE)
OUTAGE_RE = re.compile(r"\boutage\b|\bservice unavailable\b", re.IGNORECASE)


@dataclass
class ReplyContext:
    email: Email
    extracted: ExtractedInfo
    classification: Classification
    risk: RiskAssessment
    match: TicketMatch
    findings: list[Finding]
    facts: VerifiedFacts
    support_team_name: str
    company_name: str

    def conflict_codes(self) -> set[str]:
        return {f.code for f in self.findings if f.kind is FindingKind.CONFLICT}

    def missing_codes(self) -> set[str]:
        return {f.code for f in self.findings if f.kind is FindingKind.MISSING}


def _reply_subject(subject: str, company: str) -> str:
    if not subject:
        return f"Re: Your message to {company} Support"
    return subject if subject.lower().startswith("re:") else f"Re: {subject}"


def _team(ticket_team: str | None, default: str) -> str:
    return TEAM_NAMES.get(ticket_team or "", default)


class TemplateReplyGenerator:
    name = "template"

    def generate(self, ctx: ReplyContext) -> ReplyDraft:
        subject = _reply_subject(ctx.email.subject, ctx.company_name)
        if ctx.classification.is_promotional:
            return ReplyDraft(
                subject="",
                body="",
                generator=self.name,
                reply_recommended=False,
                facts_used=["promotional_message"],
            )
        if not ctx.email.sender_email:
            # Nobody to reply to (unreadable record or missing sender).
            return ReplyDraft(subject="", body="", generator=self.name, reply_recommended=False)

        paragraphs: list[str] = []
        if ctx.extracted.language != "en":
            paragraphs.append(
                "[[AGENT: The customer wrote in a language other than English. Translate this reply "
                "or pass it to a colleague who speaks the customer's language before sending.]]"
            )

        paragraphs.append(self._greeting(ctx))
        paragraphs.append(self._acknowledgement(ctx))

        risk_paragraphs = self._risk_paragraphs(ctx)
        paragraphs.extend(risk_paragraphs)

        conflicts = ctx.conflict_codes()
        if "identity_mismatch" in conflicts:
            paragraphs.append(self._identity_paragraph(ctx))
        else:
            conflict_paragraphs = self._conflict_paragraphs(ctx)
            if conflict_paragraphs:
                paragraphs.extend(conflict_paragraphs)
            elif not self._risk_overrides_topic(ctx):
                paragraphs.extend(self._topic_paragraphs(ctx))
            paragraphs.extend(self._secondary_paragraphs(ctx))

        requests = self._information_requests(ctx)
        if requests:
            paragraphs.append(
                "To help us move this forward, could you please reply with:\n"
                + "\n".join(f"- {r}" for r in requests)
            )

        paragraphs.append(self._closing(ctx))
        paragraphs.append(f"Kind regards,\n{ctx.support_team_name}")

        body = "\n\n".join(p for p in paragraphs if p)
        return ReplyDraft(
            subject=subject,
            body=body,
            generator=self.name,
            placeholders=PLACEHOLDER_RE.findall(body),
            facts_used=list(ctx.facts.used),
        )

    # -- building blocks ----------------------------------------------------

    def _greeting(self, ctx: ReplyContext) -> str:
        name = None
        if ctx.facts.ticket is not None:
            name = ctx.facts.ticket.customer_first_name
        name = name or ctx.email.sender_first_name
        return f"Hi {name}," if name else "Hello,"

    def _acknowledgement(self, ctx: ReplyContext) -> str:
        risk, category = ctx.risk, ctx.classification.category
        if risk.has(RiskFlag.SECURITY) and risk.weight(RiskFlag.SECURITY) >= 100:
            return "Thank you for contacting us straight away. I'm sorry this has happened, and I understand how worrying it is."
        if risk.has(RiskFlag.SECURITY):
            return "Thank you for reporting this to us, and well done for checking before clicking anything."
        if risk.has(RiskFlag.PRODUCT_SAFETY):
            return (
                "Thank you for telling us about this so quickly. Your safety is our first concern."
            )
        if risk.has(RiskFlag.PRIVACY_REQUEST):
            return "Thank you for your message."
        if risk.has(RiskFlag.FINANCIAL_DISPUTE):
            return "Thank you for getting in touch, and I'm sorry for the worry this charge has caused."
        if not ctx.email.body:
            subject = f' (subject: "{ctx.email.subject}")' if ctx.email.subject else ""
            return f"Thank you for getting in touch. Your message{subject} reached us without any text, so I don't yet have the details of what's happening."
        if category is Category.COMPLAINT or risk.sentiment == "negative":
            return "I'm sorry for the frustration this has caused, and I understand why you're unhappy with how this has gone so far."
        if ctx.facts.customer_confirms_resolved:
            return "Thank you for the update."
        urgent = bool(URGENCY_RE.search(f"{ctx.email.subject} {ctx.extracted.new_content}"))
        if urgent and category in (
            Category.TECHNICAL,
            Category.ACCOUNT_ACCESS,
            Category.ORDER_STATUS,
        ):
            return "Thank you for getting in touch. I'm sorry for the trouble, and I understand this is urgent for you."
        return {
            Category.BILLING: "Thank you for getting in touch about your billing question.",
            Category.REFUND: "Thank you for getting in touch about your refund.",
            Category.TECHNICAL: "Thank you for getting in touch, and I'm sorry for the trouble with your device.",
            Category.ACCOUNT_ACCESS: "Thank you for getting in touch. I'm sorry you're having trouble with your account.",
            Category.ORDER_STATUS: "Thank you for getting in touch about your order.",
            Category.GENERAL_ENQUIRY: "Thank you for getting in touch.",
            Category.OTHER: "Thank you for your message.",
        }.get(category, "Thank you for getting in touch.")

    def _risk_overrides_topic(self, ctx: ReplyContext) -> bool:
        return any(
            ctx.risk.has(f)
            for f in (
                RiskFlag.SECURITY,
                RiskFlag.PRODUCT_SAFETY,
                RiskFlag.LEGAL,
                RiskFlag.PRIVACY_REQUEST,
                RiskFlag.FINANCIAL_DISPUTE,
            )
        )

    def _risk_paragraphs(self, ctx: ReplyContext) -> list[str]:
        risk = ctx.risk
        out: list[str] = []
        if risk.has(RiskFlag.SECURITY):
            if risk.weight(RiskFlag.SECURITY) >= 100:
                out.append(
                    "I've flagged your message to our Trust & Safety team as a priority so they can review "
                    "the activity on your account and help you secure it. In the meantime, if you can still "
                    "sign in, please change your password, and don't share any verification codes with anyone. "
                    "The team will contact you at this email address about next steps."
                )
            else:
                out.append(
                    "Please don't click any links or enter card or login details from that message. I've passed "
                    "your report to our security team so they can investigate it. If you want to check your "
                    "account, please sign in through the Brightline app directly rather than through a link in an email."
                )
        if risk.has(RiskFlag.PRODUCT_SAFETY):
            out.append(
                "Please keep the device unplugged and don't use it again. As a precaution, please also avoid "
                "using any other units from the same order until our product safety team has reviewed your "
                "report. I've escalated this to them as a priority, and they will contact you about next steps."
            )
        if risk.has(RiskFlag.LEGAL):
            out.append(
                "I've escalated your case to our customer relations team, who will review the full history "
                "and respond to you directly."
            )
        if risk.has(RiskFlag.PRIVACY_REQUEST):
            out.append(
                "This email confirms that we have received your request. I've passed it to our privacy team, "
                "who handle data-protection requests, and they will respond to you about the next steps."
            )
        if risk.has(RiskFlag.FINANCIAL_DISPUTE):
            out.append(
                "I've passed your message to our billing team as a priority so they can review the charge "
                "on your account. I can't confirm the outcome yet, but the team will contact you about it."
            )
        if risk.has(RiskFlag.STAFF_COMPLAINT):
            out.append(
                "I've passed your complaint to a team lead, who will review what happened and follow up "
                "with you personally."
            )
        elif risk.has(RiskFlag.REPUTATIONAL):
            out.append(
                "I've escalated your case to a team lead so it gets the attention it should have had already, "
                "and they will follow up with you."
            )
        return out

    def _identity_paragraph(self, ctx: ReplyContext) -> str:
        refs = ", ".join(ctx.extracted.ticket_ids or ctx.extracted.order_ids)
        ref_text = f" about {refs}" if refs else ""
        return (
            f"For your security, we can only share case details{ref_text} with the email address registered "
            "to that account. Please reply from the email address you used when you placed the order or "
            "opened the case, so that we can confirm it's you. If you no longer have access to that address, "
            "let us know and our team will help you verify your identity another way."
        )

    def _conflict_paragraphs(self, ctx: ReplyContext) -> list[str]:
        codes = ctx.conflict_codes()
        facts = ctx.facts
        ticket = facts.ticket
        out: list[str] = []
        if "ticket_not_found" in codes:
            missing = [
                t
                for t in ctx.extracted.ticket_ids
                if ctx.match.ticket is None or t != ctx.match.ticket.ticket_id
            ]
            out.append(
                f"I wasn't able to find a case with the reference {', '.join(missing)}. Could you double-check "
                "the reference number, or send your order number so I can find your details?"
            )
        if "ambiguous_ticket_match" in codes:
            out.append(
                "I can see more than one open case on your account. Could you let me know which issue you'd "
                "like an update on, so I can give you the right information?"
            )
        if "conflicting_ticket_records" in codes:
            out.append(
                "I'm checking the latest status with our team, because I want to confirm the details on our "
                "side before giving you an update. We'll come back to you once that's confirmed."
            )
        if "status_conflict" in codes and ticket is not None:
            out.append(
                f"I can see your case ({ticket.ticket_id}) was closed on our side, but from your email the "
                "problem is clearly still happening. I've asked for the case to be reviewed and reopened "
                "with a senior member of the team."
            )
        if "unverified_refund_promise" in codes and ticket is not None:
            facts.use("refund_status_pending")
            out.append(
                "I can see your refund request on our system. It is still being reviewed and no decision has "
                "been made yet, so I can't confirm the outcome at this stage. I've also noted what you were "
                "told previously, so the team can take that into account."
            )
        if "amount_mismatch" in codes and ticket is not None and facts.refund_amount is not None:
            state = (
                "approved"
                if facts.refund_approved
                else ("processed" if facts.refund_processed else "recorded")
            )
            facts.use(f"refund_{state}_amount")
            mentioned = ", ".join(money_token(a) for a in ctx.extracted.amounts)
            out.append(
                f"Our records show a refund of {money_token(facts.refund_amount)} was {state} for this return, "
                f"which is different from the {mentioned} you mentioned. I've asked our billing team to check "
                "this before we confirm anything further."
            )
        if "plan_mismatch" in codes and ticket is not None:
            facts.use("ticket_plan")
            out.append(
                f"Our records show the subscription on your account as {ticket.product}, which doesn't match "
                "what you've described. I've asked our billing team to check your plan history and the charge "
                "before we confirm anything further."
            )
        if "order_mismatch" in codes:
            out.append(
                "The order number in your email doesn't match the case on our records, so I've asked a "
                "colleague to check the details before we go further."
            )
        return out

    # -- topic updates (verified facts only) -----------------------------

    def _status_line(self, ctx: ReplyContext, default_team: str) -> str | None:
        ticket = ctx.facts.ticket
        if ticket is None or not ticket.is_open:
            return None
        phrase = STATUS_PHRASES.get(ticket.status)
        if phrase is None:
            return None
        ctx.facts.use("ticket_status")
        return f"Your case ({ticket.ticket_id}) is {phrase.format(team=_team(ticket.assigned_team, default_team))}."

    def _topic_paragraphs(self, ctx: ReplyContext) -> list[str]:
        category = ctx.classification.category
        handler = {
            Category.BILLING: self._billing,
            Category.REFUND: self._refund,
            Category.TECHNICAL: self._technical,
            Category.ACCOUNT_ACCESS: self._account,
            Category.ORDER_STATUS: self._order,
            Category.GENERAL_ENQUIRY: self._general,
            Category.COMPLAINT: self._complaint,
            Category.OTHER: self._other,
        }[category]
        return [p for p in handler(ctx) if p]

    def _billing(self, ctx: ReplyContext) -> list[str]:
        out: list[str] = []
        text = ctx.extracted.new_content
        if INVOICE_COPY_RE.search(text) and ctx.extracted.invoice_ids:
            invoice = ctx.extracted.invoice_ids[0]
            out.append(f"I've noted your request for a copy of invoice {invoice}.")
            out.append(
                f"[[AGENT: Attach invoice {invoice} from the billing system before sending.]]"
            )
            return out
        if CANCEL_RE.search(text) and (
            "Brightline Plus" in ctx.extracted.products or ctx.extracted.plan_mentions
        ):
            refund = " and your question about a refund" if REFUND_WORD_RE.search(text) else ""
            out.append(
                f"I've passed your request to cancel your subscription{refund} to our billing team. "
                "I can't confirm what's possible for the renewal payment yet, but the team will review your "
                "account and come back to you."
            )
            return out
        status = self._status_line(ctx, "billing")
        if status:
            invoice = (
                f" on invoice {ctx.extracted.invoice_ids[0]}" if ctx.extracted.invoice_ids else ""
            )
            out.append(
                f"{status} The team is reviewing the charges you've described{invoice}. I can't confirm the "
                "outcome yet, but we'll update you as soon as the review is complete."
            )
        else:
            out.append(
                "I've passed your question to our billing team so they can review your account and the "
                "charges you've described. We'll get back to you once they've checked."
            )
        return out

    def _refund(self, ctx: ReplyContext) -> list[str]:
        facts = ctx.facts
        ticket = facts.ticket
        out: list[str] = []
        if ticket is not None and facts.refund_processed and facts.refund_amount is not None:
            facts.use("refund_processed")
            when = f" on {facts.refund_processed_date}" if facts.refund_processed_date else ""
            if facts.customer_confirms_resolved:
                out.append(
                    "I'm glad to hear the refund has reached your account. If there's anything else we can "
                    "help with, just reply to this email."
                )
            else:
                out.append(
                    f"Our records show a refund of {money_token(facts.refund_amount)} was processed to your "
                    f"original payment method{when}. Depending on your bank, it can take a few business days "
                    "for a refund to appear on your statement."
                )
            return out
        if ticket is not None and facts.refund_approved and facts.refund_amount is not None:
            facts.use("refund_approved")
            out.append(
                f"Your refund of {money_token(facts.refund_amount)} has been approved and is waiting to be "
                "processed by our payments team. I don't have an exact processing date yet, but we'll let you "
                "know once it has been processed."
            )
            return out
        if ticket is not None and facts.refund_pending_decision:
            facts.use("refund_pending_decision")
            out.append(
                f"Your refund request ({ticket.ticket_id}) is with our team for review. No decision has been "
                "made yet, so I can't confirm the outcome at this stage. We'll be in touch once the review is complete."
            )
            return out
        if ticket is not None and facts.refund_rejected:
            out.append(
                "I've asked a colleague to review your case in full and come back to you about your refund request."
            )
            return out
        if ticket is not None and facts.shipped_date:
            facts.use("order_shipped")
            request = (
                "cancellation and refund request"
                if CANCEL_RE.search(ctx.extracted.new_content)
                else "refund request"
            )
            out.append(
                f"Our records show your order {ticket.order_id} was shipped on {facts.shipped_date}. I've passed "
                f"your {request} to our team, who will confirm the options available now that it's on its way."
            )
            return out
        out.append(
            "I've passed your refund request to our team for review. I can't confirm the outcome at this stage, "
            "but we'll come back to you once the request has been reviewed."
        )
        return out

    def _technical(self, ctx: ReplyContext) -> list[str]:
        facts = ctx.facts
        ext = ctx.extracted
        out: list[str] = []
        if facts.customer_confirms_resolved:
            if facts.resolution_confirmed:
                facts.use("resolution_confirmed_by_customer")
            out.append(
                "I'm glad everything is working now. If anything changes, just reply to this email and we'll pick it up."
            )
            return out
        details = []
        if ext.error_codes:
            details.append(f"error code {', '.join(ext.error_codes)}")
        if ext.firmware_versions:
            details.append(f"firmware version {', '.join(ext.firmware_versions)}")
        if ext.serial_numbers:
            details.append(f"serial number {', '.join(ext.serial_numbers)}")
        if details:
            out.append(
                f"Thank you for including the {' and '.join(details)}. That helps our team a lot."
            )
        if facts.known_issue:
            facts.use("known_issue")
            line = "Our engineering team is aware of an issue that matches what you're seeing and is investigating it."
            if facts.no_eta:
                facts.use("no_fix_date")
                line += " I don't have a confirmed fix date yet."
            out.append(line)
        status = self._status_line(ctx, "technical support")
        if status:
            if facts.escalated_specialist:
                facts.use("escalated_specialist")
                status += " It has been escalated to our specialist (tier 2) team."
            out.append(status + " We'll update you as soon as we have news.")
        elif facts.ticket is None and OUTAGE_RE.search(ext.new_content):
            out.append(
                "I've passed your report to our technical team so they can check whether there is a wider "
                "service issue. We'll update you as soon as we know more."
            )
        elif facts.ticket is None:
            out.append(
                "I've passed the details to our technical support team so they can look into this. If you "
                "see any error messages, please send them over, as they help us diagnose the problem faster."
            )
        return out

    def _account(self, ctx: ReplyContext) -> list[str]:
        facts = ctx.facts
        out: list[str] = []
        if facts.ticket is not None and facts.outstanding_request:
            if ctx.email.attachments:
                facts.use("customer_supplied_requested_info")
                out.append(
                    f"Thank you for sending this. I've passed it to our account services team so they can "
                    f"verify your ownership of the account ({facts.ticket.ticket_id}). Once that's done, they "
                    "will follow up with the next steps."
                )
            else:
                facts.use("outstanding_request")
                out.append(
                    "To protect your account, we need to verify that you own it before we can make any changes "
                    "to how you sign in."
                )
            return out
        if facts.verification_sent:
            facts.use("verification_sent")
            out.append(
                "Our records show a verification email was sent to the current email address on your account. "
                "Please check your spam or junk folder for it. If it isn't there, let us know and our account "
                "services team will help."
            )
            return out
        status = self._status_line(ctx, "account services")
        if status:
            out.append(status)
        out.append(
            "I've passed your request to our account services team. For your security, they may need to "
            "confirm that you own the account before making any changes."
        )
        return out

    def _order(self, ctx: ReplyContext) -> list[str]:
        facts = ctx.facts
        out: list[str] = []
        ticket = facts.ticket
        if (
            ticket is not None
            and ctx.email.attachments
            and "awaiting" in (ticket.last_agent_note or "").lower()
        ):
            facts.use("customer_supplied_requested_info")
            out.append(
                f"Thank you for sending the photo. I've passed it to our logistics team with your case "
                f"({ticket.ticket_id}), and they will review it and confirm the next steps."
            )
            return out
        cancel_request = bool(CANCEL_RE.search(ctx.extracted.new_content))
        if facts.shipping_delay:
            facts.use("shipping_delay")
            line = "Our records show the carrier has reported a delay at their regional hub."
            if facts.no_eta:
                facts.use("no_delivery_estimate")
                line += " We haven't yet received a new delivery estimate from them."
            out.append(line)
        if facts.shipped_date:
            facts.use("order_shipped")
            line = f"Our records show your order was shipped on {facts.shipped_date}."
            if cancel_request:
                what = (
                    "cancellation and refund request"
                    if REFUND_WORD_RE.search(ctx.extracted.new_content)
                    else "cancellation request"
                )
                out.append(
                    f"{line} I've passed your {what} to our team, who will confirm the options available "
                    "now that it's on its way."
                )
                return out
            if facts.tracking_sent:
                facts.use("tracking_sent")
                line += " The tracking details were emailed to you, so it's worth checking your inbox and spam folder for them."
            out.append(line)
        if facts.packed_awaiting_carrier:
            facts.use("packed_awaiting_carrier")
            out.append(
                "Our records show your order has been packed and is waiting to be collected by the carrier. "
                "I don't have a confirmed shipping date yet."
            )
        status = self._status_line(ctx, "logistics")
        if status:
            out.append(status + " We'll update you as soon as we have more information.")
        elif ticket is None:
            order = f" {ctx.extracted.order_ids[0]}" if ctx.extracted.order_ids else ""
            out.append(
                f"I've passed your order{order} to our logistics team so they can check its status, and "
                "we'll come back to you with an update."
            )
        return out

    def _general(self, ctx: ReplyContext) -> list[str]:
        questions = [
            q.strip() for q in QUESTION_RE.findall(ctx.extracted.new_content) if len(q.strip()) > 10
        ]
        out: list[str] = []
        if questions:
            out.append("You asked: " + " ".join(f'"{q}"' for q in questions))
            out.append(
                "[[AGENT: Answer the customer's question(s) using verified product documentation only. "
                "Do not guess compatibility or specifications.]]"
            )
        else:
            out.append(
                "I've passed your message to the right team, and we'll come back to you shortly."
            )
        return out

    def _complaint(self, ctx: ReplyContext) -> list[str]:
        already_escalated = ctx.risk.has(RiskFlag.STAFF_COMPLAINT) or ctx.risk.has(
            RiskFlag.REPUTATIONAL
        )
        out = (
            []
            if already_escalated
            else [
                "I've flagged your case so that a senior member of the team reviews it and contacts you, "
                "rather than another standard reply."
            ]
        )
        status = self._status_line(ctx, "support")
        if status:
            out.append(status)
        return out

    def _other(self, ctx: ReplyContext) -> list[str]:
        if ctx.facts.customer_confirms_resolved:
            return ["If there's anything else we can help with, just reply to this email."]
        return ["I've passed your message to the right team so they can look at it."]

    def _secondary_paragraphs(self, ctx: ReplyContext) -> list[str]:
        out: list[str] = []
        primary = ctx.classification.category
        for category in ctx.classification.secondary:
            if category in (primary, Category.COMPLAINT, Category.GENERAL_ENQUIRY, Category.OTHER):
                continue
            if primary is Category.COMPLAINT:
                continue
            if category is Category.BILLING and primary is not Category.REFUND:
                out.append(
                    "On your billing question: I've asked our billing team to confirm how billing applies in "
                    "your situation, so that you get an accurate answer rather than a guess."
                )
            break
        return out

    def _information_requests(self, ctx: ReplyContext) -> list[str]:
        codes = ctx.missing_codes()
        conflicts = ctx.conflict_codes()
        requests: list[str] = []
        if "identity_mismatch" in conflicts:
            return requests
        if "missing_description" in codes:
            requests.append(
                "a short description of the problem, including any error message you see"
            )
        if "missing_product" in codes:
            requests.append("which Brightline product this is about")
        if "missing_order_id" in codes and "ticket_not_found" not in conflicts:
            requests.append("your order number (it starts with ORD-)")
        if "requested_info_outstanding" in codes and ctx.facts.outstanding_request:
            requests.append(ctx.facts.outstanding_request)
        return requests

    def _closing(self, ctx: ReplyContext) -> str:
        if ctx.facts.customer_confirms_resolved and not ctx.conflict_codes():
            return ""
        return "Thank you for your patience. If anything changes in the meantime, just reply to this email."
