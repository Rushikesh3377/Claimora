"""
Claimora tool layer.

Key design point: every tool is parameterized by a `policy_set` (the
tenant/company's policy folder under data/policies/<policy_set>/). The
tools themselves contain zero company-specific logic — onboarding a new
company means adding a new policy folder, not touching this file. This
is what makes Claimora a platform rather than a single-purpose script.
"""
import json
import re
from pathlib import Path
from datetime import datetime
from difflib import SequenceMatcher
from functools import lru_cache

POLICIES_DIR = Path(__file__).parent.parent / "data" / "policies"

_SECTION_PATTERN = re.compile(r"^## (Section \d+: .+)$", re.MULTILINE)


@lru_cache(maxsize=16)
def _load_policy_set(policy_set: str):
    """Load and cache a tenant's policy, limits, and claim history."""
    base = POLICIES_DIR / policy_set
    if not base.exists():
        raise ValueError(f"Unknown policy set: '{policy_set}'. Available: {[p.name for p in POLICIES_DIR.iterdir() if p.is_dir()]}")

    with open(base / "policy.md", encoding="utf-8") as f:
        policy_text = f.read()
    with open(base / "limits.json", encoding="utf-8") as f:
        limits = json.load(f)
    with open(base / "claim_history.json", encoding="utf-8") as f:
        history = json.load(f)

    matches = list(_SECTION_PATTERN.finditer(policy_text))
    sections = []
    for i, m in enumerate(matches):
        start = m.start()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(policy_text)
        sections.append({"title": m.group(1), "text": policy_text[start:end].strip()})

    return {"sections": sections, "limits": limits, "history": history}


def policy_lookup(query: str, policy_set: str = "default") -> dict:
    """Retrieve the most relevant policy section(s) for a free-text query."""
    data = _load_policy_set(policy_set)
    query_l = query.lower()
    scored = []
    for sec in data["sections"]:
        text_l = sec["text"].lower()
        score = 2.0 if query_l in text_l else 0.0
        score += SequenceMatcher(None, query_l, sec["title"].lower()).ratio()
        scored.append((score, sec))
    scored.sort(key=lambda x: x[0], reverse=True)
    top = [s for score, s in scored[:2] if score > 0.15] or [scored[0][1]]
    return {
        "query": query,
        "matched_sections": [s["title"] for s in top],
        "context": "\n\n".join(s["text"] for s in top),
    }


def limit_checker(category: str, amount: float, city: str, policy_set: str = "default") -> dict:
    """Check a claimed amount against the tenant's limit table."""
    data = _load_policy_set(policy_set)
    limits = data["limits"]

    tier = "Tier3"
    for tier_name, cities in limits["city_tiers"].items():
        if city in cities:
            tier = tier_name
            break

    cat_limits = limits["limits"].get(category)
    if cat_limits is None:
        return {"category": category, "found": False, "reason": f"No limit table entry for category '{category}'"}

    limit = cat_limits.get(tier)
    return {
        "category": category,
        "city": city,
        "city_tier": tier,
        "limit": limit,
        "claimed_amount": amount,
        "within_limit": amount <= limit,
        "excess_amount": max(0, amount - limit),
        "global_manual_review_threshold": limits["global_manual_review_threshold"],
        "exceeds_global_manual_review_threshold": amount > limits["global_manual_review_threshold"],
    }


def receipt_validator(amount: float, receipt_attached: bool, receipt_date: str | None,
                       claim_date: str, submitted_date: str, policy_set: str = "default") -> dict:
    """Validate receipt presence/requirement and date consistency."""
    data = _load_policy_set(policy_set)
    issues = []
    receipt_required = amount > data["limits"]["receipt_required_above"]

    if receipt_required and not receipt_attached:
        issues.append("Receipt required but not attached")

    date_mismatch = False
    if receipt_attached and receipt_date:
        try:
            d1 = datetime.fromisoformat(claim_date)
            d2 = datetime.fromisoformat(receipt_date)
            if abs((d1 - d2).days) > 1:
                date_mismatch = True
                issues.append(f"Receipt date {receipt_date} differs from claim date {claim_date} by more than 1 day")
        except ValueError:
            issues.append("Could not parse claim_date or receipt_date")

    late_submission = False
    try:
        days = (datetime.fromisoformat(submitted_date) - datetime.fromisoformat(claim_date)).days
        if days > 30:
            late_submission = True
            issues.append(f"Submitted {days} days after expense date (>30 day policy window)")
    except ValueError:
        issues.append("Could not parse submitted_date")

    return {
        "receipt_required": receipt_required,
        "receipt_attached": receipt_attached,
        "date_mismatch": date_mismatch,
        "late_submission": late_submission,
        "issues": issues,
        "passed": len(issues) == 0,
    }


def duplicate_detector(employee_id: str, amount: float, vendor: str, date: str,
                        claim_id: str | None = None, policy_set: str = "default") -> dict:
    """Check the claim against tenant claim history for likely duplicates."""
    data = _load_policy_set(policy_set)
    try:
        claim_date = datetime.fromisoformat(date)
    except ValueError:
        return {"checked": False, "reason": "invalid date format", "is_likely_duplicate": False}

    matches = []
    for hist in data["history"]:
        if hist["employee_id"] != employee_id:
            continue
        if claim_id is not None and hist.get("claim_id") == claim_id:
            continue
        try:
            hist_date = datetime.fromisoformat(hist["date"])
        except ValueError:
            continue
        date_close = abs((claim_date - hist_date).days) <= 2
        amount_close = abs(hist["amount"] - amount) <= 0.01 * max(hist["amount"], amount)
        vendor_sim = SequenceMatcher(None, vendor.lower(), hist["vendor"].lower()).ratio() > 0.8
        if date_close and amount_close and vendor_sim:
            matches.append(hist)

    return {
        "is_likely_duplicate": len(matches) > 0,
        "matched_claims": [m["claim_id"] for m in matches],
        "checked_against_history_size": len(data["history"]),
    }


def get_limits_config(policy_set: str = "default") -> dict:
    """Expose the raw limits config (used by the engine for override checks)."""
    return _load_policy_set(policy_set)["limits"]


TOOL_DEFINITIONS = [
    {
        "type": "function",
        "function": {
            "name": "policy_lookup",
            "description": "Retrieve relevant policy text for a category or topic. Always call this first for the claim's category.",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string", "description": "Topic or category to search policy for"}},
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "limit_checker",
            "description": "Check a claimed amount against the limit table for its category and city.",
            "parameters": {
                "type": "object",
                "properties": {"category": {"type": "string"}, "amount": {"type": "number"}, "city": {"type": "string"}},
                "required": ["category", "amount", "city"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "receipt_validator",
            "description": "Validate receipt presence, date match, and submission window.",
            "parameters": {
                "type": "object",
                "properties": {
                    "amount": {"type": "number"},
                    "receipt_attached": {"type": "boolean"},
                    "receipt_date": {"type": ["string", "null"]},
                    "claim_date": {"type": "string"},
                    "submitted_date": {"type": "string"},
                },
                "required": ["amount", "receipt_attached", "claim_date", "submitted_date"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "duplicate_detector",
            "description": "Check if a claim is a likely duplicate of a previously submitted claim.",
            "parameters": {
                "type": "object",
                "properties": {
                    "employee_id": {"type": "string"}, "amount": {"type": "number"},
                    "vendor": {"type": "string"}, "date": {"type": "string"},
                },
                "required": ["employee_id", "amount", "vendor", "date"],
            },
        },
    },
]

TOOL_FUNCTIONS = {
    "policy_lookup": policy_lookup,
    "limit_checker": limit_checker,
    "receipt_validator": receipt_validator,
    "duplicate_detector": duplicate_detector,
}
