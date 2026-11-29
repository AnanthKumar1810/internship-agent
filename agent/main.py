
import argparse
import os
from dataclasses import replace

from .settings import ROOT, Settings, load_environment


def main():
    parser = argparse.ArgumentParser(description="Find internships and prepare tailored application drafts.")
    parser.add_argument("command", nargs="?", choices=["serve", "demo", "check", "sync-evidence"], default="serve")
    args = parser.parse_args()
    load_environment(ROOT / ".env")
    if args.command == "demo":
        os.environ["AGENT_SCHEDULE"] = "manual"
        os.environ["AGENT_PREVIEW_ONLY"] = "1"
        os.environ["AGENT_MODEL"] = ""
    from .service import Service
    from .discovery import Posting, ingest
    from .evidence import verify_projects
    from .resume import validated_profile
    from .web import serve
    settings = Settings.load()
    if args.command == "demo":
        settings = replace(settings, private=settings.private / "demo", bind="127.0.0.1",
                           public_url=f"http://localhost:{settings.port}", password="", dispatch_token="")
    service = Service(settings)
    if args.command == "check":
        import shutil
        validated_profile(settings.private)
        if not shutil.which(os.getenv("AGENT_TECTONIC", "tectonic")):
            parser.exit(1, "Tectonic was not found. Install it or set AGENT_TECTONIC.\n")
        print("Profile and LaTeX compiler found. The end-to-end demo checks PDF generation.")
    elif args.command == "sync-evidence":
        records, issues = verify_projects(settings.private)
        for issue in issues:
            print(issue)
        print(f"Verified {sum(len(record['claims']) for record in records)} claims in {len(records)} projects.")
        if not records:
            parser.exit(1)
    elif args.command == "demo":
        import shutil
        import hashlib
        import json
        profile = settings.private / "profile.json"
        if not profile.exists():
            shutil.copyfile(ROOT / "examples" / "profile.json", profile)
        # The sample uses source text copied from our pinned public source records.
        fixture = ROOT / "examples" / "demo-sources.json"
        if fixture.is_file():
            cache = settings.private / "github"
            cache.mkdir(exist_ok=True)
            for source in json.loads(fixture.read_text(encoding="utf-8")):
                key = "/".join(source[k] for k in ("repo", "commit", "path"))
                (cache / (hashlib.sha256(key.encode()).hexdigest() + ".json")).write_text(
                    json.dumps(source), encoding="utf-8")
        sample = []
        for number, title in enumerate(("Voice AI Intern (sample)", "Python Software Intern (sample)"), 1):
            link = f"https://example.com/internships/sample-{number}"
            details = ((ROOT / "examples" / "voice-posting.txt").read_text(encoding="utf-8") if number == 1 else
                       "Required Qualifications\nExperience building with Python\nPreferred Qualifications\nFastAPI")
            sample.append(Posting(f"demo:{number}", link, title, "Example Employer", "Remote",
                                  details, status="open"))
        ingest(service.store, sample)
        # Sample entries have no live application URL or discovery source.
        service.fetch_candidates = lambda: sample
        service.check_posting = lambda post: replace(post, status="open")
        serve(service)
    else:
        serve(service)


if __name__ == "__main__":
    main()
