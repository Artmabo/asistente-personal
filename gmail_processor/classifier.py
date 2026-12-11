"""
Classifier: inspects a Gmail message and decides its type + action.

Priority order (first match wins):
  1. Contact rules  — specific sender emails (protected contacts)
  2. Keyword rules  — subject / sender contains keywords
  3. Category rules — Gmail auto-categories (CATEGORY_PROMOTIONS, etc.)
  4. Domain rules   — sender domain matches
  5. Default        — unknown, no action
"""
from dataclasses import dataclass, field
from . import rules as cfg
from .utils import get_header, extract_email_address, domain_matches, find_contact_rule_key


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
        domain  = sender.rsplit("@", 1)[-1] if "@" in sender else ""
        subject = get_header(headers, "Subject")
        search_text = f"{sender} {subject}"

        # 1. Contact rules (highest priority — always protected)
        # Supports exact email matches AND domain entries like "@anahuac.mx"
        # (which also cover subdomains such as "red.anahuac.mx").
        contact_key = find_contact_rule_key(sender, cfg.CONTACT_RULES)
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
        # Senders from trusted (mark_important) domains are never trashed by a
        # keyword match — e.g. a bank email whose subject says "premio" or that
        # carries an "unsubscribe" footer must fall through to its domain rule.
        trusted = _is_trusted_domain(domain)
        for rule in cfg.KEYWORD_RULES:
            if trusted and rule["action"] == "trash":
                continue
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
            if domain_matches(domain, rule["domains"]):
                return Classification(
                    email_type="important",
                    action=rule["action"],
                    labels=[rule["label"]] if rule.get("label") else [],
                    protected=rule["action"] == "mark_important",
                )

        # 5. Default
        return Classification(email_type="unknown", action="label_only", protected=False)


# ── Helpers ───────────────────────────────────────────────────────────────────

def _is_trusted_domain(domain: str) -> bool:
    """True if `domain` belongs to a mark_important DOMAIN_RULE or a cleanup safe domain."""
    if not domain:
        return False
    trusted = [
        d
        for rule in cfg.DOMAIN_RULES
        if rule.get("action") == "mark_important"
        for d in rule["domains"]
    ]
    trusted += cfg.CLEANUP_RULES.get("safe_domains", [])
    return domain_matches(domain, trusted)


def _matches_any(text: str, keywords: list[str], case_sensitive: bool) -> bool:
    haystack = text if case_sensitive else text.lower()
    return any((kw if case_sensitive else kw.lower()) in haystack for kw in keywords)
