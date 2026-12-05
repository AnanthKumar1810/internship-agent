"""Subscriber matching, separate from the owner's private resume workflow."""
import re
from dataclasses import dataclass

DOMAINS = {
    "ai-ml": ("machine learning", "artificial intelligence", "deep learning", "ai", "ml", "llm"),
    "computer-vision": ("computer vision", "image processing", "object detection"),
    "data-science": ("data science", "data analyst", "data analytics"),
    "software": ("software", "backend", "frontend", "full stack", "developer"),
    "cybersecurity": ("cybersecurity", "cyber security", "information security"),
    "voice-ai": ("voice ai", "speech recognition", "speech synthesis", "audio"),
}

@dataclass(frozen=True)
class Preferences:
    year: int
    domains: tuple[str, ...]
    remote_only: bool = False
    include_unknown_year: bool = False

def contains(text, term):
    return bool(re.search(r"(?<!\w)" + re.escape(term) + r"(?!\w)", text, re.I))

def match(post, preferences):
    """Conservative title-based relevance; never claim unknown eligibility."""
    if post.status != "open" or not 1 <= preferences.year <= 4:
        return None
    domains = [d for d in preferences.domains if any(
        contains(post.title, term) for term in DOMAINS.get(d, ()))]
    if not domains:
        return None
    if preferences.remote_only and not contains(post.location, "remote"):
        return None
    # Only classify explicit, narrow year statements; other conditions need review.
    text = post.description
    words = {1: "first", 2: "second", 3: "third", 4: "fourth"}
    year = words[preferences.year]
    explicit = re.search(r"\b(?:only\s+)?(first|second|third|fourth|final)[ -]year students only\b", text, re.I)
    if explicit and explicit.group(1).lower() not in {year, "final" if preferences.year == 4 else year}:
        return None
    if not preferences.include_unknown_year:
        return None
    return {"domains": domains, "eligibility": "Review required", "score": len(domains)}
