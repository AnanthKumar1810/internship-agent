
import base64
import hashlib
import json
import os
import re
import threading
from urllib.parse import quote

import requests

from .settings import ROOT, read_json

CACHE_LOCK = threading.Lock()


def load_projects(private):
    projects = read_json(ROOT / "examples" / "portfolio.json")
    if (private / "portfolio.json").exists():
        projects.extend(read_json(private / "portfolio.json"))
    return projects


def source_text(private, source):
    repo, ref, path = (source[key] for key in ("repo", "commit", "path"))
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo) or not re.fullmatch(r"[0-9a-f]{40}", ref):
        raise ValueError("GitHub evidence requires a repository and a full commit SHA.")
    target = private / "github" / (hashlib.sha256(f"{repo}/{ref}/{path}".encode()).hexdigest() + ".json")
    with CACHE_LOCK:
        if target.exists():
            return read_json(target)["text"]
        headers = {"Accept": "application/vnd.github+json"}
        token = os.getenv("AGENT_GITHUB_TOKEN")
        if token:
            headers["Authorization"] = "Bearer " + token
        reply = requests.get(f"https://api.github.com/repos/{repo}/contents/{quote(path, safe='/')}",
                             params={"ref": ref}, headers=headers, timeout=(8, 15))
        reply.raise_for_status()
        result = reply.json()
        if result.get("encoding") != "base64" or result.get("size", 0) > 350000:
            raise ValueError("Expected a small GitHub text file.")
        raw = base64.b64decode(result["content"])
        blob = hashlib.sha1(f"blob {len(raw)}\0".encode() + raw).hexdigest()
        if blob != result["sha"]:
            raise ValueError("GitHub evidence did not match its file hash.")
        text = raw.decode("utf-8")
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_suffix(".tmp")
        temp.write_text(json.dumps({"repo": repo, "commit": ref, "path": path, "text": text}), encoding="utf-8")
        temp.replace(target)
        return text


def verify_projects(private, records=None):
    verified, issues = [], []
    for project in load_projects(private) if records is None else records:
        claims = []
        for claim in project["claims"]:
            links = []
            try:
                if not claim.get("sources"):
                    raise ValueError("Missing sources")
                for source in claim["sources"]:
                    text = source_text(private, source)
                    anchors = source.get("anchors", [])
                    if not anchors or not all(anchor in text for anchor in anchors):
                        raise ValueError("Source excerpts unavailable")
                    links.append(f"https://github.com/{source['repo']}/blob/{source['commit']}/{quote(source['path'])}")
                claims.append({**claim, "links": links})
            except (requests.RequestException, ValueError, OSError, KeyError, TypeError) as exc:
                issues.append(f"{project['name']}: a claim could not be verified ({type(exc).__name__}).")
        if claims:
            verified.append({**project, "claims": claims})
    return verified, issues
