"""Email classification: deterministic, explainable intent detection.

Each category has weighted regex signals. Matches in the subject line count
1.5x because customers usually summarise their intent there. The category
with the highest score wins; every category above 40% of the winner's score
is kept as a secondary intent so multi-issue emails are visible to agents.

Complaints are special: tone markers ("unacceptable", "formal complaint",
"third time") describe *how* the customer feels rather than *what* the topic
is. When complaint markers are strong the email is a Complaint and the topical
category becomes secondary, so it is handled with appropriate care.

Every decision records the signals that fired, so the UI can show *why* an
email landed in a category.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .models import Category, Classification, Email, ExtractedInfo, Ticket


@dataclass(frozen=True)
class Signal:
    pattern: re.Pattern[str]
    weight: float
    label: str


def _s(pattern: str, weight: float, label: str | None = None) -> Signal:
    return Signal(re.compile(pattern, re.IGNORECASE), weight, label or pattern)


CATEGORY_SIGNALS: dict[Category, list[Signal]] = {
    Category.BILLING: [
        _s(r"\bcharged?\b|\bcharges\b", 2.0, "charge"),
        _s(
            r"\bcharged twice\b|\bdouble[- ]charged\b|\bovercharged\b|\bduplicate charge\b",
            2.5,
            "duplicate/over charge",
        ),
        _s(r"\bbill(?:ed|ing)?\b", 1.5, "billing"),
        _s(r"\binvoice\b|\bINV-\d+", 2.0, "invoice"),
        _s(r"\bsubscription\b|\bbrightline plus\b", 1.0, "subscription"),
        _s(r"\b(?:monthly|annual) (?:plan|price|subscription)\b|\bprice\b", 1.5, "plan/price"),
        _s(r"\brenew(?:al|ed)\b", 1.5, "renewal"),
        _s(r"\bpayment\b|\bcard on file\b|\bbank statement\b|\bcard statement\b", 1.5, "payment"),
        _s(r"\btax return\b|\breceipt for\b", 1.0, "tax/receipt"),
    ],
    Category.REFUND: [
        _s(r"\brefund(?:s|ed)?\b", 3.0, "refund"),
        _s(r"\bmoney back\b|\breimburse", 3.0, "money back"),
        _s(r"\breturn(?:ed)?\b", 1.0, "return"),
        _s(r"\bfull amount\b", 1.5, "full amount"),
    ],
    Category.TECHNICAL: [
        _s(r"\boffline\b", 2.0, "offline"),
        _s(r"\berror\b|\bE\d{3}\b", 2.0, "error"),
        _s(r"\bfirmware\b", 1.5, "firmware"),
        _s(
            r"\bnot working\b|\bdoesn't work\b|\bdoes not work\b|\bstopped working\b|\bisn't working\b|\bhasn't loaded\b",
            2.0,
            "not working",
        ),
        _s(
            r"\b(?:won't|can't|cannot|doesn't|does not|unable to) (?:connect|pair|load|reach|detect)\b|\bnot detected\b",
            2.0,
            "cannot connect",
        ),
        _s(r"\bdisconnect\w*\b|\bwi-?fi\b|\brouter\b", 1.5, "connectivity"),
        _s(
            r"\brebooting\b|\brestarted?\b|\bfactory reset\b|\bpair(?:ed|ing)?\b",
            1.5,
            "device behaviour",
        ),
        _s(
            r"\blive view\b|\bnight vision\b|\brecordings?\b|\bschedule\b|\bchime\b|\bsetup\b",
            1.5,
            "feature fault",
        ),
        _s(
            r"\bservice unavailable\b|\boutage\b|\bapp (?:crash|shows)\w*",
            2.5,
            "service availability",
        ),
        _s(r"\bsmoking\b|\boverheat\w*\b|\bswitching off\b", 1.5, "hardware fault"),
    ],
    Category.ACCOUNT_ACCESS: [
        _s(
            r"\blog ?in\b|\bsign ?in\b|\blogged into\b|\bcan't get in\b|\bget back in\b",
            2.5,
            "login",
        ),
        _s(r"\bpassword\b|\breset (?:my )?2fa\b", 2.0, "password"),
        _s(
            r"\blocked out\b|\baccount recovery\b|\brecover (?:my )?access\b",
            3.0,
            "locked out / recovery",
        ),
        _s(
            r"\b2fa\b|\btwo[- ]factor\b|\bverification (?:code|email)\b|\bauthenticat\w+",
            2.0,
            "2FA/verification",
        ),
        _s(
            r"\b(?:change|update) (?:the |my )?(?:email|account email)\b|\baccount email\b|\bemail address on my\b",
            2.5,
            "account email",
        ),
        _s(
            r"\bhacked\b|\bcompromised\b|\bunauthori[sz]ed (?:access|login)\b|\bphishing\b|\bpretending to be\b",
            3.0,
            "account security",
        ),
    ],
    Category.ORDER_STATUS: [
        _s(r"\border\b|\bORD-\d+", 0.5, "order reference"),
        _s(r"\bdeliver(?:y|ed)?\b|\btracking\b|\bshipp?(?:ed|ing)?\b|\bdispatch", 2.0, "delivery"),
        _s(
            r"\bwhere is my\b|\bwhen will (?:it|my \w+) (?:arrive|ship|be shipped)\b|\bsupposed to arrive\b|\barrive\b",
            2.0,
            "where is it",
        ),
        _s(r"\bwrong item\b|\breceived (?:a|the wrong)\b|\bpacking slip\b", 3.0, "wrong item"),
        _s(r"\bcancel (?:my |the )?(?:\w+ )?order\b", 2.0, "cancel order"),
    ],
    Category.GENERAL_ENQUIRY: [
        _s(
            r"\bthinking (?:about|of) buying\b|\bbefore (?:I )?buy\b|\binterested in\b",
            3.0,
            "pre-sales",
        ),
        _s(
            r"\bdoes it (?:work|support)\b|\bcompatible\b|\bcan it\b|\bwork with\b",
            2.0,
            "compatibility question",
        ),
        _s(
            r"\bany (?:update|news)\b|\bupdate on my case\b|\bchecking (?:if|in)\b",
            1.5,
            "status check",
        ),
        _s(r"\binformation\b|\bquestion about\b|\bhow do i\b", 1.0, "information request"),
    ],
    Category.COMPLAINT: [
        _s(
            r"\bunacceptable\b|\bridiculous\b|\bdisgraceful\b|\bappalling\b|\bdisgusted\b",
            2.5,
            "strong dissatisfaction",
        ),
        _s(
            r"\bformal complaint\b|\bmake a complaint\b|\bcomplain(?:t|ing)?\b",
            3.0,
            "explicit complaint",
        ),
        _s(r"\b(?:third|fourth|fifth) time\b|\bfinal (?:notice|email)\b", 2.5, "repeated failure"),
        _s(r"\bspeak to a manager\b|\bsupervisor\b|\brude\b|\bhung up\b", 2.5, "service failure"),
        _s(r"\b1-star\b|\bone star\b|\bworst\b|\bterrible\b", 2.0, "public dissatisfaction"),
        _s(
            r"\bstill no fix\b|\bnobody has replied\b|\bTHREE faulty\b|\bfaulty\b",
            1.5,
            "unresolved failure",
        ),
    ],
    Category.OTHER: [
        _s(
            r"\bgdpr\b|\bpersonal data\b|\berasure\b|\bdelete (?:all )?my data\b",
            3.0,
            "data protection request",
        ),
    ],
}

PROMOTIONAL_RE = re.compile(
    r"\bunsubscribe\b|\bseo\b|\bdear website owner\b|\bspecial pricing\b|\bfree audit\b|"
    r"\bguaranteed (?:first[- ]page )?rankings?\b|\blimited time offer\b",
    re.IGNORECASE,
)

COMPLAINT_DOMINANCE = 0.6  # complaint wins if its score >= 60% of the top topical score
SECONDARY_RATIO = 0.4
SUBJECT_WEIGHT = 1.5
TICKET_HINT_WEIGHT = 1.5
LOW_SCORE = 2.0

TICKET_CATEGORY_MAP = {c.value: c for c in Category}


def _score(
    text: str, weight: float, scores: dict[Category, float], signals: list[str], where: str
) -> None:
    for category, rules in CATEGORY_SIGNALS.items():
        for rule in rules:
            if rule.pattern.search(text):
                scores[category] = scores.get(category, 0.0) + rule.weight * weight
                signals.append(f"{category.value}:{rule.label} ({where})")


def classify(
    email: Email, extracted: ExtractedInfo, ticket_hint: Ticket | None = None
) -> Classification:
    subject = email.subject or ""
    body = extracted.new_content or ""
    full_text = f"{subject}\n{body}"

    if PROMOTIONAL_RE.search(full_text) and len(PROMOTIONAL_RE.findall(full_text)) >= 2:
        return Classification(
            category=Category.OTHER,
            confidence=0.95,
            signals=["other:promotional / unsolicited marketing"],
            is_promotional=True,
        )

    scores: dict[Category, float] = {}
    signals: list[str] = []
    if subject:
        _score(subject, SUBJECT_WEIGHT, scores, signals, "subject")
    if body:
        _score(body, 1.0, scores, signals, "body")

    if ticket_hint is not None and ticket_hint.category in TICKET_CATEGORY_MAP:
        hinted = TICKET_CATEGORY_MAP[ticket_hint.category]
        scores[hinted] = scores.get(hinted, 0.0) + TICKET_HINT_WEIGHT
        signals.append(f"{hinted.value}:matched ticket category ({ticket_hint.ticket_id})")

    if not scores or max(scores.values()) < LOW_SCORE:
        # Nothing substantive: a question is a general enquiry, anything else is "other".
        fallback = Category.GENERAL_ENQUIRY if "?" in full_text else Category.OTHER
        top = max(scores.values()) if scores else 0.0
        if scores and top >= 1.0:
            fallback = max(scores, key=scores.get)
        return Classification(
            category=fallback,
            confidence=0.3,
            scores={c.value: s for c, s in scores.items()},
            signals=signals or ["no category signals matched"],
        )

    topical = {c: s for c, s in scores.items() if c is not Category.COMPLAINT}
    complaint_score = scores.get(Category.COMPLAINT, 0.0)
    top_topical = max(topical, key=topical.get) if topical else None
    top_topical_score = topical.get(top_topical, 0.0) if top_topical else 0.0

    if complaint_score >= 2.5 and complaint_score >= COMPLAINT_DOMINANCE * top_topical_score:
        primary = Category.COMPLAINT
        primary_score = max(complaint_score, top_topical_score)
    else:
        primary = top_topical if top_topical else Category.COMPLAINT
        primary_score = scores[primary]

    if primary is Category.COMPLAINT and top_topical is not None:
        # The topic of a complaint always matters to the agent handling it.
        secondary = sorted(
            (c for c, s in topical.items() if s >= SECONDARY_RATIO * top_topical_score),
            key=lambda c: -scores[c],
        )
    else:
        secondary = sorted(
            (
                c
                for c, s in scores.items()
                if c is not primary and s >= SECONDARY_RATIO * primary_score
            ),
            key=lambda c: -scores[c],
        )
    total = sum(scores.values())
    confidence = min(0.99, 0.35 + 0.65 * (scores[primary] / total)) if total else 0.3
    if primary_score < 3.5:
        confidence = min(confidence, 0.6)

    return Classification(
        category=primary,
        confidence=confidence,
        secondary=secondary,
        scores={c.value: round(s, 2) for c, s in sorted(scores.items(), key=lambda kv: -kv[1])},
        signals=signals,
    )
