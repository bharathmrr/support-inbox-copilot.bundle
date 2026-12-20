"""Information extraction from email text.

Pulls structured references (ticket, order and invoice ids, amounts, error
codes, firmware versions, products, plans) and customer *claims* (for example
"you promised me a refund" or "it is still not fixed") out of the message.
Claims matter because they are what reply drafts must never echo back as fact
without ticket evidence.

Quoted history ("On ... wrote:" blocks and ``>`` lines) is removed first, so
an agent's earlier words are not mistaken for the customer's.
"""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation

from .models import Email, ExtractedInfo

TICKET_RE = re.compile(r"\bTKT-?(\d{1,8})\b", re.IGNORECASE)
TICKET_WORD_RE = re.compile(r"\bticket\s*(?:#|no\.?|number)\s*(\d{5})\b", re.IGNORECASE)
ORDER_RE = re.compile(r"\bORD-?(\d{3,8})\b", re.IGNORECASE)
INVOICE_RE = re.compile(r"\bINV-?(\d{3,8})\b", re.IGNORECASE)
AMOUNT_RE = re.compile(r"(?:\$|USD\s?)(\d{1,3}(?:,\d{3})+(?:\.\d{2})?|\d+(?:\.\d{1,2})?)")
ERROR_CODE_RE = re.compile(r"\b(E\d{3})\b")
FIRMWARE_RE = re.compile(
    r"\bfirmware(?:\s+version)?(?:\s+is)?(?:\s+to)?\s+v?(\d+\.\d+(?:\.\d+)?)\b", re.IGNORECASE
)
SERIAL_RE = re.compile(
    r"\bserial(?:\s+number)?(?:\s+is|:)?\s+([A-Z0-9]{1,4}-\d{4,8})\b", re.IGNORECASE
)
EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+'-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b")

PRODUCT_PATTERNS: dict[str, re.Pattern[str]] = {
    "Brightline Hub": re.compile(r"\bhub\b", re.IGNORECASE),
    "Brightline Cam 2": re.compile(r"\bcam(?:era)?\s*2\b|\bcam 2\b", re.IGNORECASE),
    "Brightline Doorbell Pro": re.compile(r"\bdoorbell\b", re.IGNORECASE),
    "Brightline Thermostat": re.compile(r"\bthermostat\b", re.IGNORECASE),
    "Brightline Smart Plug": re.compile(r"\bsmart\s*plugs?\b|\bplugs?\b", re.IGNORECASE),
    "Brightline Plus": re.compile(r"\bbrightline\s+plus\b|\bsubscription\b", re.IGNORECASE),
}
GENERIC_CAMERA_RE = re.compile(r"\bcamera|c[aá]mara\b", re.IGNORECASE)

PLAN_PATTERNS = {
    "monthly": re.compile(r"\bmonthly\b|\bper month\b", re.IGNORECASE),
    "annual": re.compile(r"\bannual(?:ly)?\b|\byearly\b|\bper year\b", re.IGNORECASE),
}

CLAIMED_PLAN_RES = [
    re.compile(
        r"\b(?:i'?m|i am|i was|i've been|we're|we are) (?:currently )?on (?:the |a |my )?(monthly|annual|yearly)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bmy (?:plan|subscription) is (?:the |a )?(monthly|annual|yearly)\b", re.IGNORECASE
    ),
    re.compile(
        r"\bmy (?:brightline plus )?(monthly|annual|yearly) (?:plan|subscription|price)\b",
        re.IGNORECASE,
    ),
]

NEGATION_RE = re.compile(
    r"\b(?:not|never|no|hasn't|haven't|didn't|doesn't|isn't|wasn't|won't|can't)\b|n't\b",
    re.IGNORECASE,
)

CLAIM_PATTERNS: dict[str, list[re.Pattern[str]]] = {
    # Customer says someone promised / told them they would get money back.
    "claims_refund_promised": [
        re.compile(
            r"\b(?:promised|told|assured|guaranteed)\b[^.?!]{0,60}\b(?:refund|money back|full amount|get [^.?!]{0,20} back)\b",
            re.IGNORECASE,
        ),
        re.compile(r"\brefund\b[^.?!]{0,40}\bwas (?:promised|approved|agreed)\b", re.IGNORECASE),
    ],
    # Customer says the problem persists, possibly despite a "resolved" status.
    "claims_not_resolved": [
        re.compile(
            r"\b(?:still|again)\b[^.?!]{0,40}\b(?:disconnect\w*|not working|doesn't|does not|isn't|won't|broken|fails?|ignor\w+)\b",
            re.IGNORECASE,
        ),
        re.compile(r"\bnot (?:fixed|resolved|solved)\b|\bNOT fixed\b", re.IGNORECASE),
        re.compile(r"\bmarked\b[^.?!]{0,40}\bresolved\b[^.?!]{0,20}\bbut\b", re.IGNORECASE),
        re.compile(r"\bstill no fix\b|\bnothing changed\b", re.IGNORECASE),
    ],
    # Customer confirms the issue is fixed or the refund arrived.
    "confirms_resolved": [
        re.compile(
            r"\b(?:worked|is working now|are now (?:paired and )?working|now working|fixed it|"
            r"thanks for sorting|problem (?:is|has been) solved|has (?:just )?(?:shown up|arrived))\b",
            re.IGNORECASE,
        ),
    ],
    # Customer has contacted support repeatedly or waited a long time.
    "repeat_contact": [
        re.compile(r"\b(?:second|third|fourth|fifth|\d+(?:st|nd|rd|th)) time\b", re.IGNORECASE),
        re.compile(
            r"\b(?:nobody|no one|no-one) has (?:replied|responded|got back)\b", re.IGNORECASE
        ),
        re.compile(
            r"\b(?:two|three|four|\d+) weeks\b[^.?!]{0,30}\b(?:no|still|nobody)\b", re.IGNORECASE
        ),
        re.compile(
            r"\bit'?s been (?:\w+ )?(?:days|weeks)\b|\bit'?s been (?:two|three|four|five|six|\d+) days\b",
            re.IGNORECASE,
        ),
        re.compile(
            r"\bfollowing up\b|\bstill (?:haven't|have not) (?:received|heard)\b", re.IGNORECASE
        ),
    ],
    # Customer supplied information that an agent asked for.
    "provides_requested_info": [
        re.compile(r"\bas requested\b|\battached\b|\bhere is\b|\bplease find\b", re.IGNORECASE),
    ],
}

QUOTE_HEADER_RE = re.compile(
    r"^\s*(?:On .{3,120}wrote:|-{2,}\s*Original Message\s*-{2,}|From: .+)\s*$", re.IGNORECASE
)

ENGLISH_STOPWORDS = frozenset(
    [
        "the",
        "and",
        "to",
        "of",
        "i",
        "my",
        "is",
        "it",
        "you",
        "a",
        "in",
        "for",
        "on",
        "that",
        "this",
        "have",
        "with",
        "be",
        "was",
        "me",
        "your",
        "are",
        "can",
        "not",
        "but",
        "at",
        "from",
        "or",
        "please",
        "thanks",
        "thank",
        "hi",
        "hello",
        "just",
        "what",
        "when",
        "will",
        "would",
        "could",
        "get",
        "has",
        "been",
    ]
)


def strip_quoted_text(body: str) -> str:
    """Remove quoted reply history so only the customer's new text is analysed."""
    kept: list[str] = []
    for line in body.splitlines():
        if QUOTE_HEADER_RE.match(line):
            break
        if line.lstrip().startswith(">"):
            continue
        kept.append(line)
    return "\n".join(kept).strip()


def detect_language(text: str) -> str:
    """Very small heuristic: 'en' when English function words are common, else 'non_en'."""
    tokens = re.findall(r"[a-záéíóúñüàèìòùçâêîôûäëïöß']+", text.lower())
    if len(tokens) < 8:
        return "en"
    english = sum(1 for t in tokens if t in ENGLISH_STOPWORDS)
    return "en" if english / len(tokens) >= 0.12 else "non_en"


def detect_claimed_plan(text: str) -> str | None:
    for pattern in CLAIMED_PLAN_RES:
        match = pattern.search(text)
        if match:
            plan = match.group(1).lower()
            return "annual" if plan == "yearly" else plan
    return None


def _unique(items: list[str]) -> list[str]:
    seen: list[str] = []
    for item in items:
        if item not in seen:
            seen.append(item)
    return seen


def _has_negation_before(text: str, start: int) -> bool:
    sentence_start = max(
        text.rfind(".", 0, start), text.rfind("!", 0, start), text.rfind("?", 0, start)
    )
    window = text[sentence_start + 1 : start]
    return bool(NEGATION_RE.search(window[-30:]))


def _detect_claims(text: str) -> list[str]:
    claims: list[str] = []
    for claim, patterns in CLAIM_PATTERNS.items():
        for pattern in patterns:
            match = pattern.search(text)
            if not match:
                continue
            if claim == "confirms_resolved" and _has_negation_before(text, match.start()):
                continue
            claims.append(claim)
            break
    # "still not fixed" contains "fixed"; a not-resolved claim wins over confirmation.
    if "claims_not_resolved" in claims and "confirms_resolved" in claims:
        claims.remove("confirms_resolved")
    return claims


def extract(email: Email) -> ExtractedInfo:
    new_content = strip_quoted_text(email.body)
    text = f"{email.subject}\n{new_content}"

    amounts: list[Decimal] = []
    for raw in AMOUNT_RE.findall(text):
        try:
            value = Decimal(raw.replace(",", ""))
        except InvalidOperation:
            continue
        if value not in amounts:
            amounts.append(value)

    products = [name for name, pattern in PRODUCT_PATTERNS.items() if pattern.search(text)]
    if not any(
        p in products for p in ("Brightline Cam 2", "Brightline Doorbell Pro")
    ) and GENERIC_CAMERA_RE.search(text):
        products.append("camera (model not specified)")

    mentioned = [m.lower() for m in EMAIL_RE.findall(new_content)]

    return ExtractedInfo(
        new_content=new_content,
        ticket_ids=_unique(
            [f"TKT-{n}" for n in TICKET_RE.findall(text)]
            + [f"TKT-{n}" for n in TICKET_WORD_RE.findall(text)]
        ),
        order_ids=_unique([f"ORD-{n}" for n in ORDER_RE.findall(text)]),
        invoice_ids=_unique([f"INV-{n}" for n in INVOICE_RE.findall(text)]),
        amounts=amounts,
        error_codes=_unique(ERROR_CODE_RE.findall(text)),
        firmware_versions=_unique(FIRMWARE_RE.findall(text)),
        serial_numbers=_unique([s.upper() for s in SERIAL_RE.findall(text)]),
        products=products,
        mentioned_emails=_unique(mentioned),
        plan_mentions=[plan for plan, pattern in PLAN_PATTERNS.items() if pattern.search(text)],
        claimed_plan=detect_claimed_plan(text),
        claims=_detect_claims(new_content),
        language=detect_language(new_content or email.subject),
    )
