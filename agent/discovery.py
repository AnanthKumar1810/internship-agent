import ipaddress
import json
import os
import re
import secrets
import socket
import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import requests
from bs4 import BeautifulSoup

from . import config
from .sources.internshala import fetch_internshala_listings
from .sources.linkedin_public import fetch_linkedin_listings
from .sources.naukri import fetch_naukri_listings

BOARDS = ("linkedin.com", "naukri.com", "internshala.com")
ATS = ("greenhouse.io", "lever.co", "ashbyhq.com", "myworkdayjobs.com", "smartrecruiters.com")
TRACKING = {"source", "ref", "refid", "gh_src", "trk", "trackingid", "li_fat_id", "lever-source"}


def host_is(host, domain):
    return host == domain or host.endswith("." + domain)


def canonical(url):
    try:
        p = urlsplit(url.strip())
        if p.scheme != "https" or not p.hostname or p.username or p.password or p.port not in (None, 443):
            raise ValueError
    except (AttributeError, ValueError):
        raise ValueError("Use an HTTPS application URL without credentials or a custom port.") from None
    query = sorted((k, v) for k, v in parse_qsl(p.query, keep_blank_values=True)
                   if not k.lower().startswith("utm_") and k.lower() not in TRACKING)
    return urlunsplit(("https", p.hostname.lower(), p.path.rstrip("/") or "/", urlencode(query), ""))


def public_get(url, *, limit=2_000_000):
    for _ in range(5):
        url = canonical(url)
        host = urlsplit(url).hostname
        answers = socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
        if any(not ipaddress.ip_address(a[4][0]).is_global for a in answers):
            raise ValueError("Application URL did not resolve to a public host.")
        with requests.get(url, timeout=(8, 12), headers={"User-Agent": config.USER_AGENT},
                          allow_redirects=False, stream=True) as response:
            if response.status_code in (301, 302, 303, 307, 308):
                url = urljoin(url, response.headers.get("Location", ""))
                continue
            if response.status_code in (404, 410):
                return url, response.status_code, ""
            response.raise_for_status()
            data = bytearray()
            for chunk in response.iter_content(32768):
                data.extend(chunk)
                if len(data) > limit:
                    raise ValueError("Application page exceeded the fetch limit.")
            return url, response.status_code, data.decode("utf-8", errors="replace")
    raise ValueError("Too many redirects from application URL.")


def clean_html(text):
    return BeautifulSoup(text or "", "html.parser").get_text("\n", strip=True)


def structured_postings(soup):
    def walk(node):
        if isinstance(node, list):
            for child in node:
                yield from walk(child)
        elif isinstance(node, dict):
            types = node.get("@type") or []
            if types == "JobPosting" or isinstance(types, list) and "JobPosting" in types:
                yield node
            for child in node.values():
                if isinstance(child, (dict, list)):
                    yield from walk(child)

    for script in soup.select('script[type="application/ld+json"]'):
        try:
            yield from walk(json.loads(script.get_text().strip()))
        except (ValueError, TypeError):
            continue


def expired(value):
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return False
    if len(value) == 10:
        return parsed.date() < datetime.now(timezone.utc).date()
    return parsed.replace(tzinfo=parsed.tzinfo or timezone.utc) < datetime.now(timezone.utc)


@dataclass(frozen=True)
class Posting:
    source_id: str
    url: str
    title: str
    company: str
    location: str = ""
    description: str = ""
    requisition: str = ""
    status: str = "unknown"
    source_url: str = ""

    def keys(self):
        result = {self.source_id, "url:" + canonical(self.url)}
        if self.source_url:
            result.add("url:" + canonical(self.source_url))
        target = urlsplit(canonical(self.url))
        gh_id = dict(parse_qsl(target.query)).get("gh_jid")
        if host_is(target.hostname, "greenhouse.io"):
            match = re.search(r"/(?:jobs|job_app)/(\d+)(?:/|$)", target.path)
            if match:
                gh_id = match[1]
        if gh_id and gh_id.isdecimal():
            result.add("greenhouse-job:" + gh_id)
        if self.requisition and self.company:
            employer = re.sub(r"[\W_]+", "", self.company.casefold())
            result.add("req:" + employer + ":" + self.requisition.casefold().strip())
        return sorted(result)


def inspect(post, fetch=public_get, follow_apply=True):
    official = check_employer_posting(post, fetch)
    if official is not None:
        return official
    try:
        url, code, html = fetch(post.url)
    except (requests.RequestException, OSError, ValueError):
        return replace(post, status="unknown")
    if code in (404, 410):
        return replace(post, status="closed")
    soup = BeautifulSoup(html, "html.parser")
    schema = next(structured_postings(soup), {})
    if expired(schema.get("validThrough")) or re.search(
        r"\b(?:no longer accepting applications|this (?:job|posting) (?:is|has) (?:closed|expired)|"
        r"applications (?:are now|are|have) closed|job is no longer available|this job is no longer posted)\b",
        soup.get_text(" ", strip=True)[:35000], re.I
    ):
        return replace(post, status="closed")
    host = urlsplit(url).hostname
    is_board = any(host_is(host, board) for board in BOARDS)
    applies = []
    for link in soup.select("a[href]"):
        name = link.get_text(" ", strip=True)
        try:
            target = canonical(urljoin(url, link.get("href", "")))
        except ValueError:
            continue
        if re.search(r"\b(?:apply|application)\b", name, re.I) or link.get("data-tracking-control-name", "").endswith("apply"):
            applies.append(target)
    if is_board and follow_apply:
        for target in applies:
            if any(host_is(urlsplit(target).hostname, a) for a in ATS):
                resolved = inspect(replace(post, url=target, source_url=post.source_url or post.url),
                                   fetch=fetch, follow_apply=False)
                if resolved.status in {"open", "closed"}:
                    return resolved
    org = schema.get("hiringOrganization") or {}
    ident = schema.get("identifier") or {}
    req = ident.get("value", "") if isinstance(ident, dict) else ident if isinstance(ident, str) else ""
    description = clean_html(schema.get("description")) if isinstance(schema.get("description"), str) else ""
    if not description:
        article = soup.select_one("#job-description, .show-more-less-html, .job-description, "
                                  ".job__description, .posting-page .section-wrapper, main article")
        description = article.get_text("\n", strip=True) if article else ""
    is_ats = any(host_is(host, known) for known in ATS)
    matches_job = bool(schema and description) or (is_ats and bool(description))
    has_apply_form = bool(soup.select_one('form[action*="apply"], button[id*="apply"], #application'))
    status = "open" if matches_job and (applies or schema.get("directApply") is True or has_apply_form) else "unknown"
    return replace(post, url=canonical(url), requisition=str(req or post.requisition),
                   title=schema.get("title") or post.title, company=(org.get("name") if isinstance(org, dict) else "") or post.company,
                   description=description[:30000], status=status)


EMPLOYER_ENDPOINTS = {
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{}",
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{}/jobs?content=true",
    "lever": "https://api.lever.co/v0/postings/{}?mode=json",
}
INDIA_LOCATION = re.compile(
    r"\b(?:india|bengaluru|bangalore|hyderabad|mumbai|pune|chennai|delhi|gurgaon|gurugram|noida|"
    r"ahmedabad|visakhapatnam|vizag|kolkata|kochi|thiruvananthapuram|coimbatore|indore|mohali)\b", re.I
)
NONTECHNICAL_INTERNSHIP = re.compile(
    r"\b(?:marketing|sales|recruiting|recruitment|talent acquisition|human resources|"
    r"product ops|product operations|product user research|product management|"
    r"program management|project management|legal|accounting)\b", re.I
)
FEED_ERRORS = (requests.RequestException, OSError, ValueError, KeyError, TypeError, AttributeError)


def read_employer_feed(kind, board, fetch):
    if kind not in EMPLOYER_ENDPOINTS or not re.fullmatch(r"[A-Za-z0-9_-]+", board):
        raise ValueError("Invalid public employer board identifier.")
    _, code, body = fetch(EMPLOYER_ENDPOINTS[kind].format(board), limit=12_000_000)
    if code != 200:
        raise ValueError(f"HTTP {code}")
    data = json.loads(body)
    rows = data if kind == "lever" else data["jobs"]
    if not isinstance(rows, list):
        raise ValueError("Expected a public list of openings.")
    return rows


def job_identity(kind, job):
    identity = job.get("id")
    if not identity and kind == "ashby":
        identity = urlsplit(job.get("jobUrl", "")).path.rstrip("/").rsplit("/", 1)[-1]
    return str(identity or "")


def normalize_employer_job(kind, board, company, job):
    req, apply_url = "", ""
    if kind == "greenhouse":
        if expired(job.get("application_deadline")):
            return None
        title, url = job["title"], job["absolute_url"]
        locations = [job.get("location", {}).get("name")]
        description = clean_html(job.get("content"))
        description = clean_html(description) if "<" in description else description
        req = str(job.get("requisition_id") or "")
    elif kind == "lever":
        title, url, apply_url = job["text"], job["hostedUrl"], job.get("applyUrl")
        categories = job.get("categories") or {}
        locations = [categories.get("location"), *(categories.get("allLocations") or [])]
        description = "\n".join([job.get("descriptionPlain") or "", *(
            (section.get("text") or "") + "\n" + clean_html(section.get("content"))
            for section in job.get("lists", [])
        )])
    else:
        if job.get("isListed") is not True:
            return None
        title, url, apply_url = job["title"], job["jobUrl"], job.get("applyUrl")
        address = (job.get("address") or {}).get("postalAddress") or {}
        locations = [job.get("location"), address.get("addressCountry"), *(
            entry.get("location") for entry in (job.get("secondaryLocations") or [])
        )]
        description = job.get("descriptionPlain") or clean_html(job.get("descriptionHtml"))
    identity = job_identity(kind, job)
    if not (identity and isinstance(title, str) and title.strip() and isinstance(description, str) and description.strip()):
        return None
    location = " | ".join(dict.fromkeys(item.strip() for item in locations if isinstance(item, str) and item.strip()))
    return Posting(f"{kind}:{board.casefold()}:{identity}", canonical(url), title, company, location,
                   description[:30000], req, "open", canonical(apply_url) if apply_url else "")


def check_employer_posting(post, fetch):
    url = urlsplit(post.url)
    kind = {"jobs.ashbyhq.com": "ashby", "jobs.lever.co": "lever",
            "boards.greenhouse.io": "greenhouse", "job-boards.greenhouse.io": "greenhouse"}.get(url.hostname)
    if kind is None:
        identity = dict(parse_qsl(url.query)).get("gh_jid", "")
        if not re.fullmatch(r"\d+", identity):
            return None
        feed = next((item for item in configured_employers(enabled_only=False)
                     if item["type"] == "greenhouse" and item.get("career_host") == url.hostname), None)
        if not feed:
            return None
        kind, board = "greenhouse", feed["board"]
    else:
        pattern = (r"/([A-Za-z0-9_-]+)/jobs/(\d+)/?" if kind == "greenhouse"
                   else r"/([A-Za-z0-9_-]+)/([a-fA-F0-9-]{36})(?:/(?:apply|application))?/?")
        matched = re.fullmatch(pattern, url.path)
        if not matched:
            return None
        board, identity = matched.groups()
    if not re.fullmatch(r"[A-Za-z0-9_-]+", board):
        return None
    try:
        if kind == "greenhouse":
            endpoint = f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs/{identity}"
            _, code, body = fetch(endpoint, limit=2_000_000)
            if code in (404, 410):
                return replace(post, status="closed")
            if code != 200:
                return None
            rows = [json.loads(body)]
        else:
            rows = read_employer_feed(kind, board, fetch)
        for job in rows:
            if job_identity(kind, job).casefold() != identity.casefold():
                continue
            normalized = normalize_employer_job(kind, board, post.company, job)
            if normalized:
                return replace(normalized, source_id=post.source_id, source_url=post.source_url or normalized.source_url)
            closed = (kind == "ashby" and job.get("isListed") is False) or expired(job.get("application_deadline"))
            state = "closed" if closed else "unknown"
            return replace(post, status=state)
        return replace(post, status="closed")
    except FEED_ERRORS:
        return None


def configured_employers(*, enabled_only=True):
    defaults = Path(__file__).parent / "sources" / "employers.json"
    enabled = not enabled_only or os.getenv("AGENT_USE_DEFAULT_EMPLOYERS", "1") == "1"
    built_in = json.loads(defaults.read_text(encoding="utf-8")) if enabled else []
    extra = json.loads(os.getenv("AGENT_EMPLOYERS", "[]"))
    feeds = {(row["type"], row["board"].casefold()): {"india_only": True, "technical_only": True, **row} for row in built_in}
    for row in extra:
        key = (row["type"], row["board"].casefold())
        feeds[key] = {**feeds.get(key, {}), **row}
    return feeds.values()


def employer_feeds(fetch=public_get):
    for feed in configured_employers():
        kind, board, company = feed["type"], feed["board"], feed["company"]
        try:
            jobs = read_employer_feed(kind, board, fetch)
        except FEED_ERRORS as exc:
            print(f"Employer feed {company} unavailable ({type(exc).__name__}).", flush=True)
            continue
        matches = 0
        for job in jobs:
            try:
                post = normalize_employer_job(kind, board, company, job)
                if not post or (feed.get("india_only") and not INDIA_LOCATION.search(post.location)):
                    continue
                if feed.get("technical_only") and NONTECHNICAL_INTERNSHIP.search(post.title):
                    continue
                if not relevant(post.title, post.location, post.description):
                    continue
            except FEED_ERRORS:
                continue
            matches += 1
            yield post
        print(f"Employer feed {company}: {matches} matching open postings checked.", flush=True)


def relevant(title, location, description=""):
    terms = [t.strip().casefold() for t in os.getenv(
        "AGENT_ROLE_KEYWORDS", ",".join([*config.KEYWORDS, "software", "backend", "frontend", "voice", "speech", "full stack",
                                      "generative ai", "gen ai", "quality assurance", "data engineering"])
    ).split(",") if t.strip()]
    locations = [t.strip().casefold() for t in os.getenv("AGENT_LOCATIONS", "").split(",") if t.strip()]
    header, detail = title.casefold(), description[:2000].casefold()
    return bool(re.search(r"\bintern(?:ship|s)?\b", header) and
                any(re.search(r"(?<!\w)" + re.escape(term) + r"(?!\w)", f"{header} {detail}") for term in terms)
                and (not locations or any(t in location.casefold() or (t == "india" and INDIA_LOCATION.search(location))
                                          for t in locations)))


def candidates():
    official = list(employer_feeds())
    adapters = [fetch_internshala_listings, fetch_naukri_listings, fetch_linkedin_listings]
    for fetch in adapters if os.getenv("AGENT_USE_EXISTING_BOARDS", "1") == "1" else []:
        try:
            rows = fetch()
        except (requests.RequestException, OSError, ValueError) as exc:
            print(f"{fetch.__name__} failed ({type(exc).__name__}).", flush=True)
            continue
        for row in rows:
            if relevant(row["title"], row["location"]):
                try:
                    link = canonical(row["link"])
                except ValueError:
                    continue
                post = inspect(Posting(row["id"], link, row["title"], row["company"], row["location"], source_url=link))
                if post.status == "open" and post.description:
                    yield post
    # Keep the original employer URL when a board lists the same opening.
    yield from official


def save_posting(db, post):
    keys = post.keys()
    aliases = list(db.execute(f"SELECT * FROM aliases WHERE alias IN ({','.join('?' for _ in keys)})", keys))
    identities = {row["opening_id"] for row in aliases if row["opening_id"]}
    legacy = any(row["legacy"] for row in aliases)
    if len(identities) > 1:
        # Exact aliases disagree. Avoid a second delivery until reviewed.
        for opening_id in identities:
            db.execute("UPDATE openings SET status='conflict' WHERE id=? AND digest_id IS NULL", (opening_id,))
        return None
    if identities:
        opening_id = next(iter(identities))
        db.execute("""
            UPDATE openings SET title=?, company=?, location=?, description=?, url=?,
                status=CASE WHEN status IN ('legacy','conflict') THEN status
                            WHEN ? AND digest_id IS NULL AND decision='undecided' THEN 'legacy' ELSE ? END, updated_at=CURRENT_TIMESTAMP
            WHERE id=?
        """, (post.title, post.company, post.location, post.description, post.url, legacy, post.status, opening_id))
    else:
        opening_id = uuid.uuid4().hex
        db.execute("""
            INSERT INTO openings(id,url,title,company,location,description,status,token)
            VALUES(?,?,?,?,?,?,?,?)
        """, (opening_id, post.url, post.title, post.company, post.location, post.description,
              "legacy" if legacy else post.status, secrets.token_urlsafe(32)))
    db.executemany("""
        INSERT INTO aliases(alias,opening_id) VALUES(?,?)
        ON CONFLICT(alias) DO UPDATE SET opening_id=excluded.opening_id WHERE aliases.opening_id IS NULL
    """, [(key, opening_id) for key in keys])
    return opening_id


def ingest(store, posts, *, make_digest=True):
    ids = set()
    with store.connect(write=True) as db:
        for post in posts:
            opening_id = save_posting(db, post)
            if opening_id:
                ids.add(opening_id)
        if not make_digest or not ids:
            return None
        ready = [row["id"] for row in db.execute("SELECT id FROM openings WHERE status='open' AND digest_id IS NULL AND decision='undecided'")
                 if row["id"] in ids]
        if not ready:
            return None
        digest = uuid.uuid4().hex
        db.execute("INSERT INTO delivery(id,kind) VALUES(?,'digest')", (digest,))
        db.executemany("UPDATE openings SET digest_id=? WHERE id=?", [(digest, item) for item in ready])
    return digest
