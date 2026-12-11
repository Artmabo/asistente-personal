"""
Shared utilities for gmail_processor modules.
"""
import os


def get_api_key() -> str | None:
    """Returns the Anthropic API key from environment (loads .env if present)."""
    try:
        from dotenv import load_dotenv
        load_dotenv()
    except ImportError:
        pass
    return os.getenv("ANTHROPIC_API_KEY")


def get_header(headers: list[dict], name: str) -> str:
    """Returns the value of the first header matching `name` (case-insensitive)."""
    name_lower = name.lower()
    for h in headers:
        if h.get("name", "").lower() == name_lower:
            return h.get("value", "")
    return ""


def extract_email_address(raw: str) -> str:
    """Extracts a bare email address from a raw From/To header value.

    Uses rfind to handle display names that contain angle brackets, e.g.:
    '"User <nickname>" <user@example.com>' → 'user@example.com'
    """
    if not raw:
        return ""
    if "<" in raw:
        start = raw.rfind("<")
        end   = raw.find(">", start)
        if end > start:
            return raw[start + 1 : end].strip().lower()
    return raw.strip().lower()


def domain_matches(domain: str, domains) -> bool:
    """Returns True if `domain` equals, or is a subdomain of, any entry in `domains`.

    Bulk senders commonly use subdomains (e.g. 'info.banamex.com',
    'email.spotify.com'), so a plain `domain in domains` check misses them.
    'mail.banamex.com' matches 'banamex.com'; 'notbanamex.com' does not.
    """
    if not domain:
        return False
    domain = domain.lower()
    for d in domains:
        d = d.lower().lstrip("@")
        if domain == d or domain.endswith("." + d):
            return True
    return False


def find_contact_rule_key(sender: str, contact_rules: dict) -> str | None:
    """Returns the CONTACT_RULES key that applies to `sender`, or None.

    Exact address entries win; otherwise '@domain' entries match the sender's
    domain and any of its subdomains (e.g. '@anahuac.mx' covers 'red.anahuac.mx').
    """
    if not sender:
        return None
    if sender in contact_rules:
        return sender
    if "@" not in sender:
        return None
    domain = sender.rsplit("@", 1)[-1]
    parts = domain.split(".")
    for i in range(len(parts) - 1):
        key = "@" + ".".join(parts[i:])
        if key in contact_rules:
            return key
    return None
