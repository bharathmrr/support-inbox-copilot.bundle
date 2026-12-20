"""Risk and sentiment detection.

Risk flags are independent of category: a billing email can also be a legal
threat. Each flag carries a weight (used by priority scoring) and the exact
text that triggered it (shown to reviewers as evidence).
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from .models import Email, ExtractedInfo, RiskAssessment, RiskFlag, RiskSignal


@dataclass(frozen=True)
class RiskRule:
    flag: RiskFlag
    pattern: re.Pattern[str]
    weight: int


def _r(flag: RiskFlag, pattern: str, weight: int) -> RiskRule:
    return RiskRule(flag, re.compile(pattern, re.IGNORECASE), weight)


RISK_RULES: list[RiskRule] = [
    # Account compromise outranks a phishing report: one is an active incident.
    _r(
        RiskFlag.SECURITY,
        r"\bhacked\b|\bcompromised\b|\bunauthori[sz]ed (?:access|login|log-?in|sign-?in)\b",
        100,
    ),
    _r(
        RiskFlag.SECURITY,
        r"\bsomeone (?:else )?(?:has )?(?:logged|signed|got) in(?:to)?\b|\blogged into my (?:\w+ )?account\b",
        100,
    ),
    _r(
        RiskFlag.SECURITY,
        r"\bviewed my (?:\w+ )?(?:camera )?(?:footage|recordings?)\b|\bdata breach\b",
        100,
    ),
    _r(RiskFlag.SECURITY, r"\bphishing\b|\bpretending to be\b|\bsuspicious email\b|\bscam\b", 60),
    _r(
        RiskFlag.LEGAL,
        r"\blawyer\b|\bsolicitor\b|\battorney\b|\blegal action\b|\bsue\b|\blawsuit\b",
        80,
    ),
    _r(
        RiskFlag.LEGAL,
        r"\bsmall claims\b|\bcourt\b|\bconsumer protection\b|\bombudsman\b|\btrading standards\b|\bregulator\b",
        80,
    ),
    _r(
        RiskFlag.PRIVACY_REQUEST,
        r"\bgdpr\b|\bccpa\b|\bright to (?:erasure|be forgotten)\b|\barticle 1[57]\b",
        50,
    ),
    _r(
        RiskFlag.PRIVACY_REQUEST,
        r"\b(?:delete|erase|erasure of) (?:all )?(?:of )?(?:my )?(?:personal )?data\b|\bsubject access request\b",
        50,
    ),
    _r(
        RiskFlag.PRODUCT_SAFETY,
        r"\bsmok(?:e|ing)\b|\bburning\b|\bon fire\b|\bcaught fire\b|\bsparks?\b|\bsparking\b",
        100,
    ),
    _r(
        RiskFlag.PRODUCT_SAFETY,
        r"\bmelt(?:ed|ing)\b|\boverheat\w*\b|\belectric(?:al)? shock\b|\bscorch\w*\b",
        100,
    ),
    _r(
        RiskFlag.FINANCIAL_DISPUTE,
        r"\bchargeback\b|\bdispute (?:the|this) (?:charge|payment)\b|\bdispute with my bank\b",
        70,
    ),
    _r(RiskFlag.FINANCIAL_DISPUTE, r"\bfraud(?:ulent)?\b|\breport (?:this|it) to my bank\b", 70),
    _r(
        RiskFlag.REPUTATIONAL,
        r"\btwitter\b|\bfacebook\b|\binstagram\b|\btiktok\b|\bsocial media\b|\btrustpilot\b",
        40,
    ),
    _r(
        RiskFlag.REPUTATIONAL,
        r"\b1-star\b|\bone[- ]star\b|\bbad reviews?\b|\bpost about this\b|\bgo to the press\b",
        40,
    ),
    _r(
        RiskFlag.STAFF_COMPLAINT,
        r"\brude\b|\bhung up on me\b|\bunprofessional\b|\bspeak to a manager\b|\bsupervisor\b",
        25,
    ),
    _r(
        RiskFlag.CHURN_RISK,
        r"\bcancel(?:l?ing)? (?:my )?(?:subscription|plan|account)\b|\bconsidering cancel\w*\b|\bswitch(?:ing)? to (?:a )?competitor\b",
        15,
    ),
    _r(
        RiskFlag.CHURN_RISK,
        r"\b(?:annual|monthly)? ?(?:subscription|plan)\b[^.?!]{0,40}\bcancel it\b",
        15,
    ),
]

NEGATIVE_RE = re.compile(
    r"\bunacceptable\b|\bridiculous\b|\bfurious\b|\bangry\b|\bfrustrat\w+\b|\bdisappoint\w*\b|"
    r"\bterrible\b|\bworst\b|\bscared\b|\bupset\b|\bfed up\b|\bappalling\b|\brude\b|\bfaulty\b|"
    r"\bnobody\b|\bfinal (?:notice|email)\b",
    re.IGNORECASE,
)
POSITIVE_RE = re.compile(
    r"\bthanks for (?:your help|sorting)\b|\bthank you for (?:your help|sorting)\b|\bworked\b|"
    r"\bgreat\b|\bappreciate\b|\bperfect\b|\bbrilliant\b",
    re.IGNORECASE,
)
SHOUTING_RE = re.compile(r"\b[A-Z]{4,}\b")
SHOUTING_ALLOWLIST = {"URGENT", "ASAP", "GDPR", "CCPA", "HTTP", "STOP"}


def _evidence(text: str, start: int, end: int) -> str:
    left = max(0, start - 30)
    right = min(len(text), end + 30)
    snippet = text[left:right].replace("\n", " ").strip()
    return ("..." if left > 0 else "") + snippet + ("..." if right < len(text) else "")


def assess_risk(email: Email, extracted: ExtractedInfo) -> RiskAssessment:
    text = f"{email.subject}\n{extracted.new_content}"
    signals: list[RiskSignal] = []
    seen: set[RiskFlag] = set()
    for rule in RISK_RULES:
        match = rule.pattern.search(text)
        if not match:
            continue
        if rule.flag in seen:
            # keep only the strongest signal per flag
            existing = next(s for s in signals if s.flag is rule.flag)
            if rule.weight <= existing.weight:
                continue
            signals.remove(existing)
        signals.append(
            RiskSignal(rule.flag, rule.weight, _evidence(text, match.start(), match.end()))
        )
        seen.add(rule.flag)

    negative = len(NEGATIVE_RE.findall(text))
    shouting = [
        w
        for w in SHOUTING_RE.findall(text)
        if w not in SHOUTING_ALLOWLIST and not w.startswith(("TKT", "ORD", "INV"))
    ]
    negative += 1 if shouting else 0
    positive = len(POSITIVE_RE.findall(text))
    if negative >= 2 or (negative >= 1 and positive == 0 and signals):
        sentiment = "negative"
    elif positive > negative:
        sentiment = "positive"
    else:
        sentiment = "neutral"

    signals.sort(key=lambda s: -s.weight)
    return RiskAssessment(signals=signals, sentiment=sentiment)
