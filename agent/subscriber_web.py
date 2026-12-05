"""Public subscriber UI; intentionally does not mount the owner's dashboard."""
import html
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit, urlencode
from pathlib import Path
from .subscriber_matching import DOMAINS, Preferences
from .subscribers import Subscribers, origin, secret, mail_to
from .delivery import send_smtp

def page(body):
    return ('<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">'
            '<title>Internship Agent</title><style>body{font:16px system-ui;background:#f4f6fa;color:#182332;margin:0}main{max-width:560px;margin:32px auto;padding:24px;background:white;border-radius:14px}label{display:block;margin:12px 0}input[type=email],select,button{box-sizing:border-box;width:100%;padding:12px;font:inherit}button{background:#164b85;color:white;border:0;border-radius:8px;cursor:pointer}fieldset{border:1px solid #ccd4df;border-radius:8px}small{color:#49586a}</style><main>'+body+'</main></html>').encode()

def handler(store):
    base, key = origin(), secret()
    options = ''.join('<label><input type="checkbox" name="domain" value="'+d+'"> '+html.escape(d.replace("-"," ").upper())+'</label>' for d in DOMAINS)
    home = ('<h1>Find internships that fit you</h1><p>Get a daily email with verified-open opportunities. Academic eligibility is labeled when unknown.</p>'
            '<form method="post" action="/subscribe"><label>Email<input type="email" name="email" required maxlength="254"></label>'
            '<label>Academic year<select name="year"><option value="1">First year</option><option value="2" selected>Second year</option><option value="3">Third year</option><option value="4">Fourth year</option></select></label>'
            '<fieldset><legend>Preferred domains</legend>'+options+'</fieldset><label><input type="checkbox" name="remote"> Remote only</label>'
            '<label><input type="checkbox" name="unknown" checked> Include postings with unspecified year</label>'
            '<label><input type="checkbox" name="training"> Prioritize training and beginner-friendly roles</label>'
            '<label><input type="checkbox" name="consent" required> I agree to receive daily internship emails; I can unsubscribe at any time.</label>'
            '<button>Send verification email</button></form><p><small>We store your email, preferences and delivery history for this service. To change preferences, submit this form again and verify your email.</small></p>')
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            # Do not log URLs containing verification or unsubscribe credentials.
            pass
        def reply(self, body, status=200):
            data=page(body)
            self.send_response(status)
            for k,v in {"Content-Type":"text/html; charset=utf-8","Content-Length":str(len(data)),"Cache-Control":"no-store","Referrer-Policy":"no-referrer","X-Content-Type-Options":"nosniff","Content-Security-Policy":"default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'"}.items():
                self.send_header(k,v)
            self.end_headers()
            self.wfile.write(data)
        def do_GET(self):
            parsed=urlsplit(self.path)
            if parsed.path=="/":
                return self.reply(home)
            if parsed.path=="/health":
                return self.reply("OK")
            if parsed.path in ("/verify","/unsubscribe"):
                fields=parse_qs(parsed.query)
                names=("token",) if parsed.path=="/verify" else ("email","proof")
                hidden=''.join('<input type="hidden" name="'+n+'" value="'+html.escape(fields.get(n,[""])[0],quote=True)+'">' for n in names)
                title="Confirm subscription" if parsed.path=="/verify" else "Stop daily emails"
                return self.reply('<h1>'+title+'</h1><form method="post" action="'+parsed.path+'">'+hidden+'<button>'+title+'</button></form>')
            self.reply("Not found",404)
        def do_POST(self):
            if self.headers.get("Origin") not in (None,base):
                return self.reply("Invalid origin",403)
            try:
                size=int(self.headers.get("Content-Length","0"))
                if not 0<size<=8192 or self.headers.get_content_type()!="application/x-www-form-urlencoded":
                    raise ValueError()
                fields=parse_qs(self.rfile.read(size).decode(),max_num_fields=30)
                get=lambda n:fields.get(n,[""])[0]
                if self.path=="/subscribe":
                    if not get("consent"):
                        raise ValueError()
                    email=get("email").strip().lower()
                    prefs=Preferences(int(get("year")),tuple(fields.get("domain",[])),bool(get("remote")),bool(get("unknown")),bool(get("training")))
                    token=store.request(email,prefs)
                    if token:
                        link=base+"/verify?"+urlencode({"token":token})
                        try:
                            send_smtp(mail_to(email,"Confirm your internship subscription","Confirm your request within one hour: "+link+"\nIf you did not request this, ignore this email."))
                        except Exception:
                            return self.reply("Email service temporarily unavailable. Try again later.",503)
                    return self.reply("If eligible for a verification email, check your inbox.")
                if self.path=="/verify":
                    ok=store.confirm(get("token"))
                    return self.reply("Subscription confirmed." if ok else "Invalid or expired link.",200 if ok else 400)
                if self.path=="/unsubscribe":
                    store.stop(get("email"),get("proof"),key)
                    return self.reply("If the link was valid, daily emails have stopped.")
            except (ValueError,UnicodeError):
                return self.reply("Invalid request. Return to the registration page and check your entries.",400)
            self.reply("Not found",404)
    return Handler

def main():
    store=Subscribers(Path(os.environ["SUBSCRIBER_DB"]))
    with ThreadingHTTPServer((os.getenv("SUBSCRIBER_BIND","127.0.0.1"),int(os.getenv("SUBSCRIBER_PORT","8080"))),handler(store)) as server:
        server.serve_forever()

if __name__=="__main__":
    main()
