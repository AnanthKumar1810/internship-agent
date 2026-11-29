
import threading
import traceback
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

from .delivery import deliver_pending
from .discovery import Posting, candidates, ingest, inspect
from .resume import generate
from .settings import ROOT
from .store import Store


class Service:
    def __init__(self, settings, fetch_candidates=candidates, generate_resume=generate, check_posting=inspect):
        self.settings = settings
        self.store = Store(settings.private / "internships.sqlite3")
        self.store.import_legacy(ROOT / "seen_listings.json")
        self.fetch_candidates = fetch_candidates
        self.generate_resume = generate_resume
        self.check_posting = check_posting
        self.wakeup = threading.Event()
        self.stop = threading.Event()
        self.worker = None
        self.zone = ZoneInfo(settings.timezone)
        self.daily = datetime.strptime(settings.daily_time, "%H:%M").time()

    def start(self):
        self.store.recover()
        self.worker = threading.Thread(target=self.loop, daemon=True, name="internship-worker")
        self.worker.start()

    def close(self):
        self.stop.set()
        self.wakeup.set()
        if self.worker:
            self.worker.join()

    def request_discovery(self):
        with self.store.connect(write=True) as db:
            state = db.execute("SELECT value FROM metadata WHERE key='discovery_state'").fetchone()
            if state and state["value"] in ("requested", "running"):
                return
            db.execute("INSERT OR REPLACE INTO metadata VALUES('discovery_state','requested')")
        self.wakeup.set()

    def loop(self):
        if self.store.get("discovery_state") == "running":
            self.store.set("discovery_state", "requested")
        while not self.stop.is_set():
            try:
                now = datetime.now(self.zone)
                day = now.date().isoformat()
                when = now.time()
                if (self.settings.schedule == "local" and when >= self.daily and
                        self.store.get("last_scheduled_day") != day):
                    self.request_discovery()
                    self.store.set("last_scheduled_day", day)
                if self.store.get("discovery_state") == "requested":
                    self.discover()
                self.work_one()
                deliver_pending(self.store, self.settings)
            except Exception:
                traceback.print_exc()
            self.wakeup.wait(4)
            self.wakeup.clear()

    def discover(self):
        self.store.set("discovery_state", "running")
        try:
            posts = list(self.fetch_candidates())
            ingest(self.store, posts)
            self.store.set("discovery_state", "complete")
            self.store.set("discovery_summary", f"Last run checked {len(posts)} eligible postings.")
        except Exception as exc:
            self.store.set("discovery_summary", f"Discovery failed ({type(exc).__name__}). See the service log.")
            self.store.set("discovery_state", "failed")
            traceback.print_exc()

    def work_one(self):
        with self.store.connect(write=True) as db:
            row = db.execute("""
                SELECT o.* FROM openings o JOIN resume_jobs j ON o.id=j.opening_id
                WHERE j.state='queued' ORDER BY j.rowid LIMIT 1
            """).fetchone()
            if not row:
                return False
            db.execute("UPDATE resume_jobs SET state='running' WHERE opening_id=?", (row["id"],))
        job = dict(row)
        try:
            if job["status"] != "manual":
                candidate = Posting(job["id"], job["url"], job["title"], job["company"],
                                    job["location"], job["description"])
                fresh = self.check_posting(candidate)
                if fresh.status == "closed":
                    raise ValueError("The employer posting is closed.")
                if fresh.status != "open":
                    raise ValueError("The opening could not be reverified. Retry or add the verified description manually.")
                job.update(description=fresh.description, url=fresh.url)
            result = self.generate_resume(self.settings.private, job)
            ready = result["pdf"]["status"] == "pass"
            with self.store.connect(write=True) as db:
                db.execute("UPDATE openings SET description=? WHERE id=?", (job["description"], job["id"]))
                db.execute("UPDATE resume_jobs SET state=?,error='' WHERE opening_id=?",
                           ("ready" if ready else "review PDF", job["id"]))
                if ready:
                    db.execute("INSERT INTO delivery(id,kind,opening_id) VALUES(?,'resume',?)",
                               (uuid.uuid4().hex, job["id"]))
        except Exception as exc:
            detail = str(exc)[:400] if isinstance(exc, ValueError) else f"Draft generation failed ({type(exc).__name__})."
            with self.store.connect(write=True) as db:
                db.execute("UPDATE resume_jobs SET state='failed',error=? WHERE opening_id=?", (detail, job["id"]))
            if not isinstance(exc, ValueError):
                traceback.print_exc()
        return True
