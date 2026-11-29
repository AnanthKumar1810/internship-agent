
import base64
import hmac
import html
import re
import secrets
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from .delivery import resolve_delivery
from .discovery import Posting, canonical, ingest, save_posting
from .resume import NAMES, validated_profile

CSS = """
:root {color-scheme:light;background:#f4f6f9;color:#1b2432;font:16px/1.5 system-ui,sans-serif}
* {box-sizing:border-box} body{margin:0 auto;max-width:65rem;padding:2rem 1rem 4rem}
h1,h2,h3{line-height:1.2;margin:.25em 0 .65em} h1{font-size:clamp(2rem,5vw,3rem)}
h2{font-size:1.35rem} h3{font-size:1.03rem}
header {border-bottom:1px solid #dce2eb;padding:0 0 1.3rem;margin-bottom:1.7rem}
a{color:#124c88;text-underline-offset:.2em} p{margin:.4rem 0 1rem;overflow-wrap:anywhere}
section,article,details{background:#fff;border:1px solid #dce2eb;border-radius:.8rem;padding:1.15rem;margin:.85rem 0}
button,.button{display:inline-block;text-decoration:none;border:1px solid #184677;border-radius:.45rem;
padding:.55rem .9rem;background:#184677;color:white;font:inherit;font-weight:600;cursor:pointer}
button.secondary,.button.secondary{color:#184677;background:#fff}
:focus-visible{outline:3px solid #be731a;outline-offset:3px}
.stack{display:flex;gap:.55rem;align-items:center;flex-wrap:wrap}
.muted{color:#4b586b;font-size:.92rem}.alert{border-left:4px solid #be731a;padding-left:.75rem}
.grid{display:grid;gap:.65rem;grid-template-columns:repeat(auto-fit,minmax(min(16rem,100%),1fr))}
label{display:block;font-weight:600;margin:.45rem 0}
input:not([type=checkbox]),textarea{display:block;width:100%;font:inherit;padding:.5rem;border:1px solid #7d899a;border-radius:.3rem}
textarea{min-height:10rem} summary{cursor:pointer;font-weight:650} pre{white-space:pre-wrap;font:inherit}
"""


def e(value):
    return html.escape(str(value), quote=True)


def layout(title, contents):
    return (f'<!doctype html><html lang="en"><meta charset="utf-8">'
            f'<meta name="viewport" content="width=device-width,initial-scale=1">'
            f'<title>{e(title)} | Internship Agent</title><style>{CSS}</style>'
            f'<main><header><h1>{e(title)}</h1></header>{contents}</main></html>')


def form(action, csrf, label, params=None, secondary=False):
    hidden = "".join(f'<input type="hidden" name="{e(key)}" value="{e(value)}">'
                     for key, value in (params or {}).items())
    style = ' class="secondary"' if secondary else ""
    return (f'<form method="post" action="{e(action)}"><input type="hidden" name="csrf" value="{csrf}">'
            f'{hidden}<button{style}>{e(label)}</button></form>')


def handler_for(service):
    store, settings = service.store, service.settings
    admin_csrf = secrets.token_urlsafe(32)
    choice_key = secrets.token_bytes(32)

    class Handler(BaseHTTPRequestHandler):
        def setup(self):
            self.request.settimeout(20)
            super().setup()

        def log_message(self, *args):
            # Email decision tokens should not appear in access logs.
            return

        def respond(self, status, body=b"", *, content_type="text/html; charset=utf-8", headers=None):
            if isinstance(body, str):
                body = body.encode()
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)

        def valid_host(self):
            try:
                p = urlsplit("//" + self.headers.get("Host", ""))
                return (not p.username and not p.path and not p.query and not p.fragment and
                        p.hostname in {"localhost", "127.0.0.1", "::1", urlsplit(settings.public_url).hostname})
            except ValueError:
                return False

        def authenticated(self):
            if not settings.password:
                return True
            value = "Basic " + base64.b64encode(("agent:" + settings.password).encode()).decode()
            if hmac.compare_digest(self.headers.get("Authorization", "").encode(), value.encode()):
                return True
            self.respond(401, layout("Sign in", "<p>Use your Internship Agent account.</p>"),
                         headers={"WWW-Authenticate": 'Basic realm="Internship Agent", charset="UTF-8"'})
            return False

        def dashboard(self, notice=""):
            profile_note = ""
            try:
                validated_profile(settings.private)
            except (ValueError, OSError):
                profile_note = '<p class="alert">Complete the private profile before pursuing a role.</p>'
            posts = []
            for job in store.list_openings():
                item_id = job["id"]
                chips = e(f"{job['company']} · {job['location'] or 'Location unspecified'}")
                actions = ""
                if job["decision"] == "undecided":
                    actions = (form("/decide", admin_csrf, "Pursue", {"id": item_id, "choice": "pursue"}) +
                               form("/decide", admin_csrf, "Skip", {"id": item_id, "choice": "skip"}, True))
                if job["resume_state"] in {"ready", "review PDF"}:
                    actions = "".join(f'<a class="button secondary" href="/draft/{item_id}/{filename}">{label}</a>'
                                      for filename, label in zip(NAMES[:3], ("Resume PDF", "LaTeX", "ATS report")))
                if job["resume_state"] in {"failed", "review PDF"}:
                    actions += form("/retry", admin_csrf, "Retry draft", {"id": item_id}, True)
                posts.append(f'<article><h3><a rel="noreferrer" href="{e(job["url"])}">{e(job["title"])}</a></h3>'
                             f'<p class="muted">{chips} · {e(job["decision"])} · {e(job["resume_state"] or job["status"])}</p>'
                             f'<p>{e(job["resume_error"] or "")}</p><div class="stack">{actions}</div></article>')
            with store.connect() as db:
                delivery = db.execute("SELECT * FROM delivery ORDER BY rowid DESC LIMIT 40").fetchall()
            mails = []
            for row in delivery:
                actions = ""
                if row["state"] in {"failed", "uncertain"}:
                    actions = (form("/mail", admin_csrf, "Received", {"id": row["id"], "choice": "accepted"}, True) +
                               form("/mail", admin_csrf, "Retry email", {"id": row["id"], "choice": "pending"}, True))
                filename = row["id"] + ".eml"
                preview = (f'<a href="/outbox/{filename}">Download email preview</a>'
                           if (settings.private / "outbox" / filename).is_file() else "")
                mails.append(f'<article><h3>{e(row["kind"].title())} · {e(row["state"])}</h3>'
                             f'<p>{e(row["error"])}</p><div class="stack">{preview}{actions}</div></article>')
            state = store.get("discovery_state", "idle")
            summary = store.get("discovery_summary", "No discovery run yet.")
            manual = (f'<details><summary>Add an internship manually</summary><form method="post" action="/add">'
                      f'<input type="hidden" name="csrf" value="{admin_csrf}"><div class="grid">'
                      '<label>Role<input name="title" required maxlength="200"></label>'
                      '<label>Company<input name="company" required maxlength="150"></label>'
                      '<label>Location<input name="location" maxlength="150"></label></div>'
                      '<label>Original application URL<input type="url" name="url" required maxlength="900"></label>'
                      '<label>Full job description<textarea name="description" required maxlength="30000"></textarea></label>'
                      '<label><input name="confirmed" value="yes" type="checkbox" required> I checked that the application is open.</label>'
                      '<button>Add opening</button></form></details>')
            lead = f'<p class="alert">{e(notice)}</p>' if notice else ""
            return layout("Internship Agent", lead + profile_note +
                          f'<section><h2>Discovery</h2><p role="status">{e(state.title())}. {e(summary)}</p>'
                          + form("/discover", admin_csrf, "Run discovery") + '</section>' + manual +
                          '<h2>Openings</h2>' + ("".join(posts) or "<p>No openings yet.</p>") +
                          '<details><summary>Email outbox</summary>' + ("".join(mails) or "<p>No emails yet.</p>") + '</details>')

        def get_choice(self, path, query):
            token = path.rsplit("/", 1)[-1]
            job = store.opening(token=token)
            if not job:
                return self.respond(404, layout("Opening unavailable", "<p>This choice link is invalid.</p>"))
            csrf = hmac.new(choice_key, token.encode(), "sha256").hexdigest()
            choice = parse_qs(query).get("choice", [""])[0]
            buttons = {name: form(path, csrf, name.title(), {"choice": name}, name == "skip")
                       for name in ("pursue", "skip")}
            if job["decision"] != "undecided":
                controls = f'<p>Decision recorded as <strong>{e(job["decision"])}</strong>.</p>'
            elif choice in buttons:
                controls = buttons[choice]
            else:
                controls = buttons["pursue"] + buttons["skip"]
            return self.respond(200, layout(job["title"], f'<p>{e(job["company"])} · {e(job["location"])}</p>'
                                            f'<p><a rel="noreferrer" href="{e(job["url"])}">Open application page</a></p>'
                                            f'<div class="stack">{controls}</div>'))

        def do_GET(self):
            if not self.valid_host():
                return self.respond(421)
            parsed = urlsplit(self.path)
            path = parsed.path
            if path.startswith("/choose/"):
                return self.get_choice(path, parsed.query)
            if not self.authenticated():
                return
            if path == "/":
                return self.respond(200, self.dashboard())
            if path == "/import":
                fields = parse_qs(parsed.query, max_num_fields=8)
                def field(key):
                    return fields.get(key, [""])[0].strip()
                try:
                    url = canonical(field("url")[:2048])
                    title, company, location = field("title")[:200], field("company")[:150], field("location")[:150]
                    choice = field("choice")
                    if not title or not company or choice not in {"pursue", "skip"}:
                        raise ValueError("The digest link is incomplete.")
                except ValueError as exc:
                    return self.respond(400, layout("Opening unavailable", f"<p>{e(exc)}</p>"))
                params = {"url": url, "title": title, "company": company, "location": location, "choice": choice}
                body = (f'<p>{e(company)} · {e(location)}</p>'
                        f'<p><a rel="noreferrer" href="{e(url)}">Open application</a></p>'
                        + form("/import", admin_csrf, choice.title(), params, choice == "skip"))
                return self.respond(200, layout(title, body))
            draft = re.fullmatch(r"/draft/([a-f0-9]{32})/([a-z.-]+)", path)
            outbox = re.fullmatch(r"/outbox/([a-f0-9]{32}\.eml)", path)
            file = None
            if draft and draft[2] in NAMES:
                with store.connect() as db:
                    accessible = db.execute("""
                        SELECT 1 FROM resume_jobs WHERE opening_id=? AND state IN ('ready','review PDF')
                    """, (draft[1],)).fetchone()
                if accessible:
                    file = settings.private / "drafts" / draft[1] / draft[2]
            if outbox:
                file = settings.private / "outbox" / outbox[1]
            if file and file.is_file():
                return self.respond(200, file.read_bytes(), content_type="application/octet-stream",
                                    headers={"Content-Disposition": f'attachment; filename="{file.name}"'})
            return self.respond(404, layout("Page unavailable", '<a href="/">Go to openings</a>'))

        def redirect(self, path="/"):
            return self.respond(303, headers={"Location": path})

        def do_POST(self):
            if not self.valid_host():
                return self.respond(421)
            path = urlsplit(self.path).path
            if path == "/dispatch":
                expected = f"Bearer {settings.dispatch_token}"
                if (settings.schedule != "github" or not settings.dispatch_token or
                        not hmac.compare_digest(self.headers.get("Authorization", "").encode(), expected.encode())):
                    return self.respond(401)
                service.request_discovery()
                return self.respond(202, "Discovery requested.", content_type="text/plain; charset=utf-8")
            tokenized = re.fullmatch(r"/choose/([A-Za-z0-9_-]{43})", path)
            if not tokenized and not self.authenticated():
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 150000:
                    raise ValueError("Invalid form size.")
                form_data = parse_qs(self.rfile.read(length).decode("utf-8"), max_num_fields=20)
                def value(key):
                    return form_data.get(key, [""])[0].strip()
                expected = hmac.new(choice_key, tokenized[1].encode(), "sha256").hexdigest() if tokenized else admin_csrf
                if not hmac.compare_digest(value("csrf").encode(), expected.encode()):
                    return self.respond(403, layout("Form expired", "<p>Open the page again and retry.</p>"))
                if tokenized:
                    opening = store.opening(token=tokenized[1])
                    if not opening:
                        raise ValueError("Opening unavailable.")
                    store.decide(opening["id"], value("choice"))
                    service.wakeup.set()
                    return self.redirect(path)
                if path == "/discover":
                    service.request_discovery()
                elif path == "/decide":
                    store.decide(value("id"), value("choice"))
                elif path == "/retry":
                    store.retry_resume(value("id"))
                elif path == "/mail":
                    resolve_delivery(store, value("id"), value("choice"))
                elif path == "/import":
                    title, company, location = (value(key) for key in ("title", "company", "location"))
                    choice = value("choice")
                    if not title or not company or choice not in {"pursue", "skip"}:
                        raise ValueError("The digest link is incomplete.")
                    url = canonical(value("url")[:2048])
                    with store.connect(write=True) as db:
                        existing = db.execute("""
                            SELECT id FROM openings WHERE url=?
                            UNION SELECT opening_id FROM aliases WHERE alias=? AND opening_id IS NOT NULL
                        """, (url, "url:" + url)).fetchall()
                        if len(existing) > 1:
                            raise ValueError("This opening has conflicting identities.")
                        item_id = existing[0][0] if existing else save_posting(
                            db, Posting("url:" + url, url, title[:200], company[:150], location[:150])
                        )
                    store.decide(item_id, choice)
                elif path == "/add":
                    title, company, loc, desc = (value(key) for key in ("title", "company", "location", "description"))
                    if not title or not company or not 25 <= len(desc) <= 30000 or value("confirmed") != "yes":
                        raise ValueError("Provide an open role, company and the full job description.")
                    link = canonical(value("url"))
                    ingest(store, [Posting("manual:" + link, link, title[:200], company[:150], loc[:150],
                                           desc, status="manual")], make_digest=False)
                else:
                    return self.respond(404)
            except (ValueError, UnicodeError) as exc:
                if tokenized:
                    return self.respond(409, layout("Decision unavailable", f'<p>{e(exc)}</p>'))
                return self.respond(400, self.dashboard(str(exc)))
            service.wakeup.set()
            return self.redirect()

    return Handler


def serve(service):
    settings = service.settings
    with ThreadingHTTPServer((settings.bind, settings.port), handler_for(service)) as server:
        service.start()
        try:
            print(f"Internship Agent is open at http://{settings.bind}:{settings.port}/", flush=True)
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            service.close()
