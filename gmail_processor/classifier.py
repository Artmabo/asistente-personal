"""
Classifier: inspects a Gmail message and decides its type + action.

Priority order (first match wins):
  1. Contact rules  — specific sender emails (protected contacts)
  2. Keyword rules  — subject / sender contains keywords
  3. Category rules — Gmail auto-categories (CATEGORY_PROMOTIONS, etc.)
  4. Domain rules   — sender domain matches
  5. Default        — unknown, no action
"""
import re
from dataclasses import dataclass, field
from functools import lru_cache
from . import rules as cfg
from .utils import get_header, extract_email_address


@dataclass
class Classification:
    email_type: str              # personal | important | spam | promotion | social | unknown
    action: str                  # mark_important | archive | trash | label_only
    labels: list[str] = field(default_factory=list)
    protected: bool = False      # If True, trash action is blocked regardless of rule


class EmailClassifier:
    def classify(self, message: dict) -> Classification:
        """
        Classifies a Gmail message (metadata format).
        `message` must include payload.headers (From, Subject) and labelIds.
        """
        headers  = message.get("payload", {}).get("headers", [])
        label_ids = message.get("labelIds", [])

        sender  = extract_email_address(get_header(headers, "From"))
        domain  = sender.split("@")[-1] if "@" in sender else ""
        subject = get_header(headers, "Subject")
        search_text = f"{sender} {subject}"

        # 1. Contact rules (highest priority — always protected)
        # Supports exact email matches AND domain-prefix entries like "@anahuac.mx"
        contact_key = sender if sender in cfg.CONTACT_RULES else (
            f"@{domain}" if domain and f"@{domain}" in cfg.CONTACT_RULES else None
        )
        if contact_key:
            rule = cfg.CONTACT_RULES[contact_key]
            action = "mark_important" if rule.get("mark_important") else "label_only"
            return Classification(
                email_type="personal",
                action=action,
                labels=[rule["label"]] if rule.get("label") else [],
                protected=True,
            )

        # 2. Keyword rules
        for rule in cfg.KEYWORD_RULES:
            if _matches_any(search_text, rule["keywords"], rule.get("case_sensitive", False)):
                return Classification(
                    email_type="spam" if rule["action"] == "trash" else "important",
                    action=rule["action"],
                    labels=[rule["label"]] if rule.get("label") else [],
                    protected=False,
                )

        # 3. Gmail category labels
        for category, rule in cfg.CATEGORY_RULES.items():
            if category in label_ids:
                return Classification(
                    email_type=category.replace("CATEGORY_", "").lower(),
                    action=rule["action"],
                    labels=[rule["label"]] if rule.get("label") else [],
                    protected=False,
                )

        # 4. Domain rules
        for rule in cfg.DOMAIN_RULES:
            if domain in rule["domains"]:
                return Classification(
                    email_type="important",
                    action=rule["action"],
                    labels=[rule["label"]] if rule.get("label") else [],
                    protected=rule["action"] == "mark_important",
                )

        # 5. Default
        return Classification(email_type="unknown", action="label_only", protected=False)


# ── Helpers ───────────────────────────────────────────────────────────────────

def _matches_any(text: str, keywords: list[str], case_sensitive: bool) -> bool:
    """Returns True if any keyword appears in `text` starting at a word boundary.

    A keyword only matches at the start of a word, so "junta" no longer matches
    inside "adjunta"/"conjunta", but plurals and suffixes still match
    ("factura" → "facturas", "premio" → "premios").
    """
    if not text or not keywords:
        return False
    return _keyword_pattern(tuple(keywords), case_sensitive).search(text) is not None


@lru_cache(maxsize=64)
def _keyword_pattern(keywords: tuple[str, ...], case_sensitive: bool) -> re.Pattern:
    """Compiles (once per rule) a single regex matching any keyword at a word start."""
    alternatives = "|".join(re.escape(kw) for kw in keywords if kw)
    if not alternatives:
        return re.compile(r"(?!)")  # matches nothing
    flags = 0 if case_sensitive else re.IGNORECASE
    return re.compile(rf"(?<!\w)(?:{alternatives})", flags)
