"""Isolated subscriber service. Run behind HTTPS with a persistent private volume."""
import hashlib
import json
import os
import re
import secrets
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from .subscriber_matching import DOMAINS, Preferences, match

SCHEMA = """
CREATE TABLE IF NOT EXISTS subscribers (
 id INTEGER PRIMARY KEY, email TEXT UNIQUE NOT NULL, prefs TEXT NOT NULL,
 active INTEGER NOT NULL DEFAULT 0, token TEXT UNIQUE, expires INTEGER,
 pending TEXT, requested INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS sent (
 subscriber INTEGER NOT NULL REFERENCES subscribers(id), alias TEXT NOT NULL,
 PRIMARY KEY(subscriber,alias)
);
CREATE TABLE IF NOT EXISTS digests (
 subscriber INTEGER NOT NULL REFERENCES subscribers(id), day TEXT NOT NULL,
 state TEXT NOT NULL, PRIMARY KEY(subscriber,day)
);
CREATE TABLE IF NOT EXISTS limits (bucket TEXT PRIMARY KEY, count INTEGER NOT NULL);
"""

def digest_token(token):
    return hashlib.sha256(token.encode()).hexdigest()

class Subscribers:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with self.db() as db:
            db.executescript(SCHEMA)
        os.chmod(self.path, 0o600)

    @contextmanager
    def db(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        try:
            with db:
                yield db
        finally:
            db.close()

    def request(self, email, prefs):
        email = email.strip().lower()
        if len(email) > 254 or not re.fullmatch(r"[a-z0-9.!#$%&'*+/=?^_\x60{|}~-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)+", email):
            raise ValueError("Enter a valid email address.")
        if prefs.year not in range(1,5) or not prefs.domains or set(prefs.domains) - DOMAINS.keys():
            raise ValueError("Select an academic year and at least one domain.")
        now = int(time.time())
        token = secrets.token_urlsafe(32)
        payload = json.dumps(prefs.__dict__)
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT requested FROM subscribers WHERE email=?", (email,)).fetchone()
            if row and now - row["requested"] < 300:
                return None
            bucket = "verify:" + str(now // 3600)
            db.execute("DELETE FROM limits WHERE bucket < ?", ("verify:" + str(now // 3600 - 24),))
            db.execute("INSERT OR IGNORE INTO limits VALUES (?,0)", (bucket,))
            if db.execute("UPDATE limits SET count=count+1 WHERE bucket=? AND count<30", (bucket,)).rowcount != 1:
                return None
            db.execute("""INSERT INTO subscribers(email,prefs,token,expires,pending,requested)
                       VALUES(?,?,?,?,?,?) ON CONFLICT(email) DO UPDATE SET
                       token=excluded.token,expires=excluded.expires,pending=excluded.pending,requested=excluded.requested""",
                       (email,payload,digest_token(token),now+3600,payload,now))
        return token

    def confirm(self, token):
        with self.db() as db:
            return db.execute("""UPDATE subscribers SET active=1,prefs=pending,pending=NULL,token=NULL,expires=NULL
                      WHERE token=? AND expires>=? AND pending IS NOT NULL""",
                      (digest_token(token),int(time.time()))).rowcount == 1

    def stop(self, email, proof, secret):
        import hmac
        expected = unsubscribe_proof(email,secret)
        if not hmac.compare_digest(expected, proof):
            return False
        with self.db() as db:
            return db.execute("UPDATE subscribers SET active=0,token=NULL,pending=NULL,expires=NULL WHERE email=?", (email,)).rowcount == 1

def unsubscribe_proof(email, secret):
    import hmac
    return hmac.new(secret.encode(), ("unsubscribe:"+email).encode(), hashlib.sha256).hexdigest()

def origin():
    value = os.environ["SUBSCRIBER_PUBLIC_URL"].rstrip("/")
    p = urlsplit(value)
    if p.scheme != "https" or not p.hostname or p.username or p.password or p.path or p.query or p.fragment or p.hostname in ("localhost","127.0.0.1","::1"):
        raise ValueError("SUBSCRIBER_PUBLIC_URL must be a public HTTPS origin.")
    return value

def secret():
    value = os.environ["SUBSCRIBER_SECRET"]
    if len(value) < 32:
        raise ValueError("Set a random SUBSCRIBER_SECRET of at least 32 characters.")
    return value

def mail_to(email, subject, body):
    message = EmailMessage()
    message["From"] = os.environ["SMTP_USER"]
    message["To"] = email
    message["Subject"] = subject
    message.set_content(body)
    return message

def send_daily(store, posts, send, day=None):
    """Reserve each daily digest before SMTP; ambiguous sends require review."""
    from urllib.parse import urlencode
    day = day or datetime.now(ZoneInfo("Asia/Kolkata")).date().isoformat()
    base, key = origin(), secret()
    posts = list(posts)
    with store.db() as db:
        users = db.execute("SELECT * FROM subscribers WHERE active=1 ORDER BY id").fetchall()
    for user in users:
        uid = user["id"]
        prefs = Preferences(**json.loads(user["prefs"]))
        with store.db() as db:
            db.execute("BEGIN IMMEDIATE")
            current = db.execute("SELECT active,prefs FROM subscribers WHERE id=?", (uid,)).fetchone()
            if not current or not current["active"] or current["prefs"] != user["prefs"]:
                continue
            if db.execute("SELECT 1 FROM digests WHERE subscriber=? AND day=?", (uid,day)).fetchone():
                continue
            seen = {r[0] for r in db.execute("SELECT alias FROM sent WHERE subscriber=?", (uid,))}
            ranked = []
            for post in posts:
                result = match(post,prefs)
                if result:
                    ranked.append((post,result))
            ranked.sort(key=lambda x: (-x[1]["score"],x[0].company,x[0].title))
            rows, aliases = [], set()
            for post,result in ranked:
                keys = set(post.keys())
                if keys & (seen | aliases):
                    continue
                rows.append((post,result))
                aliases.update(keys)
                if len(rows) >= 20:
                    break
            db.execute("INSERT INTO digests VALUES (?,?,'reserved')",(uid,day))
            db.executemany("INSERT INTO sent VALUES (?,?)", [(uid,a) for a in aliases])
        link = base + "/unsubscribe?" + urlencode({"email":user["email"],"proof":unsubscribe_proof(user["email"],key)})
        lines = ["Your daily internship digest", "Academic year: "+str(prefs.year), ""]
        for post,result in rows:
            lines.extend([post.title+" | "+post.company, post.location or "Location not stated",
                          "Academic year: "+result["eligibility"]+"; check all employer requirements.",
                          "Training: "+("mentioned" if result["training"] else "not confirmed"),
                          post.url,""])
        if not rows:
            lines.append("No new matching verified-open postings were found in today's available sources.")
        lines.extend(["","Change preferences by submitting your email again: "+base,
                      "Stop emails: "+link])
        message = mail_to(user["email"],f"Internship digest: {len(rows)} new matches", "\n".join(lines))
        message["List-Unsubscribe"] = "<"+link+">"
        try:
            send(message)
        except Exception:
            state = "uncertain"
        else:
            state = "accepted"
        with store.db() as db:
            db.execute("UPDATE digests SET state=? WHERE subscriber=? AND day=?", (state,uid,day))
