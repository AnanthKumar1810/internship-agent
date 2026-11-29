
import hashlib
import json
import os
import re
import shutil
import subprocess
from urllib.parse import urlsplit

from .ats_scoring import check_pdf, concept_hits, evidence_for, normalize, rubric, score, semantic_review
from .evidence import verify_projects
from .settings import ROOT, read_json

BUNDLE = ("resume.pdf", "resume.tex", "ats-report.md")
NAMES = (*BUNDLE, "ats-report.json")
TOKEN = "%%TAILORED_RESUME_BODY%%"
TEX = {
    "\\": r"\textbackslash{}", "{": r"\{", "}": r"\}", "$": r"\$", "&": r"\&",
    "#": r"\#", "%": r"\%", "_": r"\_", "~": r"\textasciitilde{}", "^": r"\textasciicircum{}",
    "–": "--", "—": "---", "’": "'", "‘": "'", "“": '"', "”": '"', "\u00a0": " ",
}


def escape(text):
    return "".join(TEX.get(c, c) for c in str(text).replace("\n", " ").replace("\r", ""))


def safe_project_url(url):
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not re.fullmatch(r"[\w.-]+", parsed.netloc) or not re.fullmatch(r"/[\w./-]+", parsed.path):
        raise ValueError("Project URLs must be simple HTTPS repository links.")
    return url


def validated_profile(private):
    profile_path = private / "profile.json"
    if not profile_path.exists():
        raise ValueError("Add your private profile.json before generating a resume.")
    profile = read_json(profile_path)
    required = ["name", "email", "phone", "location", "school", "degree", "graduation_label"]
    missing = [key for key in required if not isinstance(profile.get(key), str) or not profile[key].strip()]
    if missing:
        raise ValueError("Fill in these profile fields: " + ", ".join(missing))
    return profile


def select_projects(projects, requirements, description):
    remaining, selected, covered = list(projects), [], set()
    role_concepts = set(concept_hits(description))
    while remaining and len(selected) < 3:
        ranked = []
        for project in remaining:
            evidence = [(claim["text"], "project") for claim in project["claims"]]
            reqs = {i for i, req in enumerate(requirements)
                    if req.kind != "eligibility" and evidence_for(req, evidence)[0] == "demonstrated"}
            matches = set(concept_hits(" ".join(claim["text"] for claim in project["claims"]))) & role_concepts
            gain = sum(8 if requirements[i].kind == "required" else 3 for i in reqs - covered)
            ranked.append((gain, len(reqs), len(matches), project["name"], project, reqs, matches))
        gain, count, match_count, _, project, reqs, matches = sorted(
            ranked, key=lambda item: (-item[0], -item[1], -item[2], item[3])
        )[0]
        if not (gain or count or match_count) and selected:
            break
        claims = sorted(project["claims"], key=lambda claim: (
            -sum((8 if req.kind == "required" else 3) for req in requirements if req.kind != "eligibility"
                 and evidence_for(req, [(claim["text"], "project")])[0] == "demonstrated"),
            -len(set(concept_hits(claim["text"])) & role_concepts),
        ))
        selected.append({**project, "claims": claims, "matches": sorted(matches),
                         "requirements": [requirements[i].text for i in sorted(reqs)]})
        covered.update(reqs)
        remaining.remove(project)
    return selected


def build_body(profile, selected, skills, extra=None):
    name, email, phone, location, school, degree, graduation = (
        profile[key] for key in ("name", "email", "phone", "location", "school", "degree", "graduation_label"))
    expected = [name, location, email, phone]
    tex = [r"{\LARGE\bfseries " + escape(name) + r"}\\[3pt]",
           escape(location) + r" \textbar{} " + escape(email) + r" \textbar{} " + escape(phone) + r"\\[2pt]"]
    if profile.get("headline"):
        tex.append(escape(profile["headline"]) + r"\\[2pt]")
        expected.append(profile["headline"])
    links = [profile[key] for key in ("github", "linkedin") if profile.get(key)]
    if links:
        tex.append(r" \textbar{} ".join(escape(link) for link in links))
        expected.extend(links)
    tex.extend([r"\section{Education}", r"\role{" + escape(school) + "}{" + escape(graduation) + "}",
                escape(degree) + (r"\\" if profile.get("cgpa") else "")])
    expected.extend(["Education", school, graduation, degree])
    if profile.get("cgpa"):
        tex.append("CGPA: " + escape(profile["cgpa"]))
        expected.append("CGPA: " + profile["cgpa"])

    snippets = []
    if skills:
        text = ", ".join(skills)
        tex.extend([r"\section{Technical Skills}", escape(text)])
        expected.extend(["Technical Skills", text])
        snippets.extend((skill, "skill") for skill in skills)
    if selected:
        tex.append(r"\section{Selected Software Projects}")
        expected.append("Selected Software Projects")
        for project in selected:
            title = project["name"]
            tex.extend([r"\project{" + escape(title) + "}{" + safe_project_url(project["url"]) + "}{" +
                        escape(project.get("subtitle", "")) + "}", r"\begin{itemize}"])
            expected.append(title)
            claims = project["claims"][:2]
            if extra and extra[0] == title:
                claims = [*claims, extra[1]]
            for claim in claims:
                tex.append(r"\item " + escape(claim["text"]))
                snippets.append((claim["text"], "project"))
                expected.append(claim["text"])
            tex.append(r"\end{itemize}")
    accomplishments = [item for item in profile.get("achievements", []) if item.get("confirmed") is True]
    if accomplishments:
        tex.extend([r"\section{Achievements}", r"\begin{itemize}"])
        expected.append("Achievements")
        for item in accomplishments[:2]:
            tex.append(r"\item " + escape(item["text"]))
            snippets.append((item["text"], "achievement"))
            expected.append(item["text"])
        tex.append(r"\end{itemize}")
    return "\n".join(tex), expected, snippets


def render(directory, template, body):
    path = directory / "resume.tex"
    path.write_text(template.replace(TOKEN, body), encoding="utf-8")
    compiler = os.getenv("AGENT_TECTONIC", "tectonic")
    compiler = shutil.which(compiler) or compiler
    env = dict(os.environ)
    env.setdefault("TECTONIC_CACHE_DIR", str(directory.parent.parent / "tex-cache"))
    command = [compiler, "--untrusted", "--outdir", str(directory), str(path)]
    if env.get("AGENT_TEX_BUNDLE"):
        command[1:1] = ["--bundle", env["AGENT_TEX_BUNDLE"]]
    if env.get("AGENT_TEX_OFFLINE") == "1":
        command.insert(1, "--only-cached")
    directory.joinpath("resume.pdf").unlink(missing_ok=True)
    try:
        run = subprocess.run(command, cwd=directory, env=env, text=True, encoding="utf-8", errors="replace",
                             capture_output=True, timeout=150, check=False)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f"LaTeX compiler could not run ({type(exc).__name__}). Verify Tectonic setup.") from None
    if run.returncode or not directory.joinpath("resume.pdf").is_file():
        useful = [line for line in (run.stderr or run.stdout).splitlines() if line.startswith(("error:", "warning:"))]
        raise ValueError("LaTeX compilation failed. " + (useful[-1][:340] if useful else "Check the template and TeX bundle."))


def write_report(directory, job, report):
    def one_line(value):
        return " ".join(str(value).split())

    lines = [f"# {one_line(job['title'])} at {one_line(job['company'])}", "",
             f"Original application: {job['url']}", "", f"Eligibility: {report['eligibility']}",
             f"PDF readability: {report['pdf']['status']}", ""]
    for kind, result in report["coverage"].items():
        if result["score"] is None:
            lines.append(f"- {kind.title()} coverage: unavailable")
        else:
            lines.append(f"- {kind.title()} coverage: {result['score']}/100 ({result['demonstrated']}/{result['applicable']} demonstrated)")
    lines += ["", "Coverage measures evidence visible in the PDF. Employer screening follows the employer's process.",
              "", "## Qualifications", ""]
    for row in report["requirements"]:
        lines.append(f"- [{row['kind']}] {one_line(row['requirement'])} — {row['status']}. {row['why']}")
        if row.get("semantic_review"):
            hint = row["semantic_review"]
            lines.append(f"  Semantic review suggestion: {one_line(hint['quote'])}. {one_line(hint['reason'])}")
        for label, key in (("PDF evidence", "resume_evidence"), ("Possible edit", "suggestion")):
            if row.get(key):
                lines.append(f"  {label}: {one_line(row[key])}")
    lines += ["", "## Project evidence", ""]
    for project in report["projects"]:
        reason = ", ".join(project["requirements"] or project["matches"]) or "General portfolio evidence"
        lines.append(f"- {project['name']} — {reason}")
        for claim in project["claims"]:
            lines.append(f"  - {claim['text']} [{claim.get('scope', 'source checked')}]")
            lines.extend(f"    - {url}" for url in claim["links"])
    lines += ["", "## Review notes", "", *(f"- {note}" for note in report["notes"])]
    directory.joinpath("ats-report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    directory.joinpath("ats-report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")


def generate(private, job, *, projects=None):
    profile = validated_profile(private)
    projects, issues = verify_projects(private, projects)
    if not projects:
        raise ValueError("No verified portfolio evidence is available. Check the evidence cache or GitHub connection.")
    requirements, notes = rubric(job["description"])
    selected = select_projects(projects, requirements, job["description"])
    private_template = private / "template.tex"
    template = (private_template if private_template.exists() else ROOT / "examples" / "template.tex").read_text(encoding="utf-8-sig")
    if template.count(TOKEN) != 1:
        raise ValueError(f"Place {TOKEN} exactly once in the LaTeX template body.")
    if not re.fullmatch(r"[a-f0-9]{32}", job["id"]):
        raise ValueError("Invalid draft ID.")
    folder = private / "drafts" / job["id"]
    folder.mkdir(parents=True, exist_ok=True)
    wanted = set(concept_hits(job["description"]))
    skills = sorted(set(profile.get("skills", [])), key=lambda item: (not bool(wanted.intersection(concept_hits(item))), item.casefold()))[:12]

    def evaluate(extra=None):
        body, expected, candidates = build_body(profile, selected, skills, extra)
        render(folder, template, body)
        plain, parsed = check_pdf(folder / "resume.pdf", expected)
        snippets = [(text, kind) for text, kind in candidates if normalize(text) in normalize(plain)]
        return score(requirements, snippets, profile.get("eligibility", {}), parsed)

    report = evaluate()
    while report["pdf"]["pages"] > 1 and len(selected) > 1:
        selected.pop()
        report = evaluate()
    accepted = None
    if report["pdf"]["status"] == "pass":
        gaps = [req for req, row in zip(requirements, report["requirements"])
                if req.kind == "required" and row["status"] != "demonstrated"]
        for project in selected:
            for claim in project["claims"][2:]:
                if not any(evidence_for(req, [(claim["text"], "project")])[0] == "demonstrated" for req in gaps):
                    continue
                extra = (project["name"], claim)
                result = evaluate(extra)
                if (result["pdf"]["status"] == "pass" and
                        result["coverage"]["required"]["demonstrated"] > report["coverage"]["required"]["demonstrated"]):
                    report, accepted = result, extra
                    notes.append(f"Added a verified bullet from {project['name']} after the first coverage check.")
                else:
                    report = evaluate()
                break
            if accepted:
                break

    if report["pdf"]["status"] == "pass" and os.getenv("AGENT_MODEL"):
        _, _, modeled = build_body(profile, selected, skills, accepted)
        notes.extend(semantic_review(report["requirements"], modeled))
    actual_projects = []
    for project in selected:
        actual = project["claims"][:2]
        if accepted and project["name"] == accepted[0]:
            actual = [*actual, accepted[1]]
        actual_projects.append({**project, "claims": actual})
    used = {claim["text"] for project in actual_projects for claim in project["claims"]}
    for req, row in zip(requirements, report["requirements"]):
        if req.kind == "eligibility" or row["status"] == "demonstrated":
            continue
        for project in projects:
            candidate = next((claim for claim in project["claims"] if claim["text"] not in used and
                              evidence_for(req, [(claim["text"], "project")])[0] == "demonstrated"), None)
            if candidate:
                row["suggestion"] = project["name"] + " has a source-checked example: " + candidate["text"]
                break
    report.update({
        "rubric_version": 1,
        "description_sha256": hashlib.sha256(job["description"].encode()).hexdigest(),
        "pdf_sha256": hashlib.sha256((folder / "resume.pdf").read_bytes()).hexdigest(),
        "projects": actual_projects,
        "notes": [*notes, *issues, *report["pdf"]["issues"],
                  "Review the tailored draft and confirm your contributions before submitting."],
    })
    (folder / "posting.txt").write_text(job["description"], encoding="utf-8")
    write_report(folder, job, report)
    return report
