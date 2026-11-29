
import html
import os
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formatdate

from .resume import BUNDLE

TYPES = {"resume.pdf": ("application", "pdf"), "resume.tex": ("application", "x-tex"),
         "ats-report.md": ("text", "markdown")}


def message(settings, row, openings):
    email = EmailMessage()
    email["From"] = os.getenv("SMTP_USER", "internship-agent@example.invalid")
    email["To"] = os.getenv("EMAIL_TO", "review@example.invalid")
    email["Date"] = formatdate(localtime=False)
    email["Message-ID"] = "<" + row["id"] + "@internship-agent.local>"
    if row["kind"] == "digest":
        email["Subject"] = f"{len(openings)} new internship openings"
        plain, markup = [], ["<h1>New internship openings</h1>"]
        for opening in openings:
            base = settings.public_url + "/choose/" + opening["token"]
            plain.append(f"{opening['title']} · {opening['company']} · {opening['location']}\n"
                         f"Posting: {opening['url']}\nPursue: {base}?choice=pursue\nSkip: {base}?choice=skip")
            text = html.escape(f"{opening['title']} · {opening['company']} · {opening['location']}")
            url = html.escape(opening["url"], quote=True)
            markup.append(f'<p><strong>{text}</strong><br><a href="{url}">Opening</a> · '
                          f'<a href="{base}?choice=pursue">Pursue</a> · <a href="{base}?choice=skip">Skip</a></p>')
        email.set_content("\n\n".join(plain))
        email.add_alternative("".join(markup), subtype="html")
    else:
        opening = openings[0]
        title = " ".join(opening["title"].split())[:170]
        company = " ".join(opening["company"].split())[:100]
        email["Subject"] = f"Resume ready for review: {title} at {company}"
        email.set_content("Your tailored PDF, editable LaTeX source and ATS report are attached.\n"
                          f"Original application: {opening['url']}\n\n"
                          "Review the resume and any eligibility items before you apply.")
        folder = settings.private / "drafts" / opening["id"]
        for filename in BUNDLE:
            email.add_attachment((folder / filename).read_bytes(), maintype=TYPES[filename][0],
                                 subtype=TYPES[filename][1], filename=filename)
    return email


def send_smtp(email):
    """Called after reservation. A connection drop during DATA has uncertain acceptance."""
    host = os.getenv("SMTP_HOST", "smtp.gmail.com")
    port = int(os.getenv("SMTP_PORT", "587"))
    with smtplib.SMTP(host, port, timeout=25) as server:
        server.ehlo()
        server.starttls(context=ssl.create_default_context())
        server.ehlo()
        server.login(os.environ["SMTP_USER"], os.environ["SMTP_PASS"])
        refused = server.send_message(email)
        if refused:
            raise smtplib.SMTPRecipientsRefused(refused)


def deliver_pending(store, settings, send=send_smtp):
    configured = os.getenv("AGENT_PREVIEW_ONLY") != "1" and all(
        os.getenv(key) for key in ("SMTP_USER", "SMTP_PASS", "EMAIL_TO")
    )
    with store.connect() as db:
        pending = db.execute("SELECT * FROM delivery WHERE state IN ('pending','preview') ORDER BY rowid").fetchall()
    for row in pending:
        if row["state"] == "preview" and not configured:
            continue
        with store.connect(write=True) as db:
            if not db.execute("""
                UPDATE delivery SET state='sending', error='' WHERE id=? AND state=?
            """, (row["id"], row["state"])).rowcount:
                continue
            if row["kind"] == "digest":
                openings = db.execute("SELECT * FROM openings WHERE digest_id=? ORDER BY company, title", (row["id"],)).fetchall()
            else:
                openings = db.execute("SELECT * FROM openings WHERE id=?", (row["opening_id"],)).fetchall()
        state, error = "preview", ""
        try:
            mail = message(settings, row, openings)
            preview = settings.private / "outbox"
            preview.mkdir(exist_ok=True)
            (preview / (row["id"] + ".eml")).write_bytes(mail.as_bytes())
        except (OSError, ValueError, LookupError) as exc:
            state, error = "failed", f"Could not build email ({type(exc).__name__})."
        else:
            if configured:
                try:
                    send(mail)
                    state = "accepted"
                except (smtplib.SMTPAuthenticationError, smtplib.SMTPRecipientsRefused,
                        smtplib.SMTPSenderRefused, smtplib.SMTPDataError, smtplib.SMTPNotSupportedError,
                        ValueError) as exc:
                    state, error = "failed", f"Email explicitly refused ({type(exc).__name__})."
                except (smtplib.SMTPException, OSError) as exc:
                    state, error = "uncertain", f"Email handoff could not be confirmed ({type(exc).__name__})."
        with store.connect(write=True) as db:
            db.execute("UPDATE delivery SET state=?, error=? WHERE id=?", (state, error, row["id"]))


def resolve_delivery(store, item_id, choice):
    if choice not in {"accepted", "pending"}:
        raise ValueError("Choose whether the inbox received the email.")
    with store.connect(write=True) as db:
        if not db.execute("""
            UPDATE delivery SET state=?, error='' WHERE id=? AND state IN ('failed','uncertain')
        """, (choice, item_id)).rowcount:
            raise ValueError("This delivery no longer needs reconciliation.")
