
"""Prepare a daily digest on GitHub Actions using the existing SMTP secrets."""
import argparse
import html
import json
import os
import smtplib
import uuid
from email.message import EmailMessage
from email.utils import formatdate
from urllib.parse import urlencode, urlsplit

from .delivery import send_smtp
from .discovery import candidates, ingest
from .settings import ROOT, read_json
from .store import Store


def prepare(posts, history, payload_path):
    """Persist only public listing identities. The payload stays on the runner."""
    payload_path.unlink(missing_ok=True)
    initial = set(read_json(history))
    store_path = payload_path.with_suffix(".sqlite3")
    store_path.parent.mkdir(parents=True, exist_ok=True)
    store_path.unlink(missing_ok=True)
    store = Store(store_path)
    store.import_legacy(history)
    digest = ingest(store, posts)
    with store.connect() as db:
        rows = db.execute(
            "SELECT url,title,company,location FROM openings WHERE digest_id=? ORDER BY company,title",
            (digest,),
        ).fetchall() if digest else []
        aliases = {row["alias"] for row in db.execute("SELECT alias FROM aliases")}
    # A legacy board ID may now resolve to an original URL. Keep that alias
    # even when there is no new digest.
    if aliases != initial:
        temp = history.with_suffix(".tmp")
        temp.write_text(json.dumps(sorted(aliases), ensure_ascii=True, indent=2) + "\n", encoding="utf-8")
        temp.replace(history)
    if rows:
        payload = {"id": digest, "openings": [dict(row) for row in rows]}
        payload_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    print(f"Prepared {len(rows)} new openings.", flush=True)


def build_message(payload):
    mail = EmailMessage()
    mail["From"] = os.environ["SMTP_USER"]
    mail["To"] = os.environ["EMAIL_TO"]
    mail["Date"] = formatdate()
    mail["Message-ID"] = "<" + uuid.UUID(hex=payload["id"]).hex + "@internship-agent.local>"
    rows = payload["openings"]
    mail["Subject"] = f"{len(rows)} new internship opening(s)"
    # An email may be opened on a different device; never send localhost links.
    base = os.getenv("AGENT_EMAIL_DASHBOARD_URL", "").rstrip("/")
    parsed = urlsplit(base)
    hosted = bool(parsed.scheme == "https" and parsed.hostname and
                  parsed.hostname not in {"localhost", "127.0.0.1", "::1"} and
                  not parsed.username and not parsed.password and not parsed.path and
                  not parsed.query and not parsed.fragment)
    intro = "Open the employer application link to review the role."
    if not hosted:
        intro += " For private resume drafting, open the agent on your computer separately."
    lines = [intro, ""]
    sections = [f"<p>{html.escape(intro)}</p>"]
    for row in rows:
        label = f"{row['title']} · {row['company']} · {row['location']}"
        lines += [label, f"Application: {row['url']}"]
        links = f'<a href="{html.escape(row["url"], quote=True)}">View / apply on employer site</a>'
        if hosted:
            pursue = base + "/import?" + urlencode({**row, "choice": "pursue"})
            skip = base + "/import?" + urlencode({**row, "choice": "skip"})
            lines += ["Prepare private draft: " + pursue, "Skip: " + skip]
            links += f' · <a href="{html.escape(pursue, quote=True)}">Prepare private draft</a> · <a href="{html.escape(skip, quote=True)}">Skip</a>'
        lines.append("")
        sections.append(f'<p><strong>{html.escape(label)}</strong><br>{links}</p>')
    mail.set_content("\n".join(lines))
    mail.add_alternative("".join(sections), subtype="html")
    return mail


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["prepare", "send"])
    args = parser.parse_args()
    for key in ("SMTP_USER", "SMTP_PASS", "EMAIL_TO"):
        if not os.getenv(key):
            parser.exit(1, "Configure the repository SMTP_USER, SMTP_PASS and EMAIL_TO secrets.\n")
    payload = ROOT / ".private" / "cloud" / "digest.json"
    if args.command == "prepare":
        prepare(candidates(), ROOT / "seen_listings.json", payload)
    elif payload.exists():
        message = build_message(read_json(payload))
        try:
            send_smtp(message)
        except (smtplib.SMTPAuthenticationError, smtplib.SMTPSenderRefused,
                smtplib.SMTPRecipientsRefused, smtplib.SMTPDataError) as exc:
            payload.with_suffix(".refused").touch()
            parser.exit(1, f"SMTP explicitly refused the digest ({type(exc).__name__}).\n")
        payload.unlink()
        print("SMTP accepted the daily digest.", flush=True)
    else:
        print("No new internships. No email sent.", flush=True)


if __name__ == "__main__":
    main()
