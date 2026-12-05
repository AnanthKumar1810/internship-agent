"""Conservative subscriber matching, independent of private resume profiles."""
import re
from dataclasses import dataclass

DOMAINS = {
    "ai-ml": ("machine learning", "artificial intelligence", "deep learning", "ai", "ml", "llm", "generative ai", "nlp"),
    "computer-vision": ("computer vision", "image processing", "object detection", "opencv", "cv"),
    "data-science": ("data science", "data analyst", "data analytics", "data engineering"),
    "software": ("software", "backend", "frontend", "full stack", "developer"),
    "cybersecurity": ("cybersecurity", "cyber security", "information security"),
    "voice-ai": ("voice ai", "speech recognition", "speech synthesis", "audio"),
    "robotics-iot": ("robotics", "iot", "embedded", "internet of things"),
}

@dataclass(frozen=True)
class Preferences:
    year: int
    domains: tuple[str, ...]
    remote_only: bool = False
    include_unknown_year: bool = True
    training_preferred: bool = False

def contains(text, term):
    return bool(re.search(r"(?<!\w)" + re.escape(term) + r"(?!\w)", text, re.I))

YEAR = r"(?:first|second|third|fourth|final|1st|2nd|3rd|4th)"
YEAR_NUM = dict(first=1, second=2, third=3, fourth=4, final=4,
                **{"1st":1,"2nd":2,"3rd":3,"4th":4})

def year_status(description, year):
    # Do not infer year from years of professional experience or graduation date.
    text = description.casefold()
    exclusion = re.search(r"\b(?:only\s+("+YEAR+r")[- ]year students|("+YEAR+r")[- ]year students only)\b", text)
    if exclusion:
        return "year stated" if YEAR_NUM[exclusion.group(1) or exclusion.group(2)] == year else "excluded"
    minimum = re.search(r"\b("+YEAR+r")[- ]year (?:students )?(?:or above|and above|or later)\b", text)
    if minimum:
        return "year stated" if year >= YEAR_NUM[minimum.group(1)] else "excluded"
    if re.search(r"\b(?:all (?:academic )?years|students from any year|any year of study)\b", text):
        return "year stated"
    return "year unknown"

def match(post, preferences):
    if post.status != "open" or not 1 <= preferences.year <= 4:
        return None
    domains = [d for d in preferences.domains if any(
        contains(post.title, term) for term in DOMAINS.get(d, ()))]
    if not domains:
        return None
    if preferences.remote_only and not re.search(r"\b(?:remote|work from home|wfh)\b", post.location, re.I):
        return None
    eligibility = year_status(post.description, preferences.year)
    if eligibility == "excluded" or (eligibility == "year unknown" and not preferences.include_unknown_year):
        return None
    training = bool(re.search(r"\b(?:training provided|training included|no prior experience required|beginner.friendly|mentorship provided)\b", post.description, re.I))
    return {"domains": domains, "eligibility": eligibility, "training": training,
            "score": 3 * len(domains) + (2 if eligibility == "year stated" else 0) + int(training and preferences.training_preferred)}
