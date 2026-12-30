## Review the project

Review a sample opportunity and trace the evidence behind a resume draft.

**Try it.** Run `.\Start.ps1 demo` on Windows PowerShell for the isolated two-opening workflow. Open `http://localhost:8765/`, pursue the sample voice role and inspect the outbox preview. This mode sends no email.

For a browser-only walkthrough, clone or download the repository and open [`review/index.html`](review/index.html). The example cases require no account or API key.


# Internship Agent

A personal workflow for finding internships and preparing evidence-backed resume drafts. It extends the original Internshala, Naukri, LinkedIn and email agent.

## Start on Windows

1. Double-click **Start Internship Agent.cmd**. Keep the launcher open while you use the agent.
2. Open [the private dashboard](http://localhost:8765).
3. Use **Run discovery** for a live search or **Add an internship manually** to paste a verified opening and its full description. Choose **Pursue** and refresh the dashboard to download the result.
4. Review the resume and apply using the employer link. If email credentials are absent, the digest and resume emails are available under **Email outbox** as previews.

The launcher uses the bundled Python runtime if it is available alongside Tectonic. Otherwise install Python 3.11+ and Tectonic and put them on PATH. It installs Python packages on the first run. Tectonic may download packages when it first compiles a PDF.

From PowerShell, use **.\Start.ps1 demo** for an isolated sample with two openings. Pursue the voice role and skip the other. The sample shows an email digest in the outbox and never sends real email. If the regular dashboard is open, stop it first or set AGENT_PORT to a different port before launching demo mode.

## Your private settings

Local profile and draft data live in **.private/**, which Git ignores. The starter profile on the original machine was populated from an existing LaTeX resume. Check the contact fields, skills, education, and achievements before using it. To set up another machine, copy **examples/profile.json** into **.private/profile.json** and replace the sample values. Set eligibility facts only after confirming them. Use eligibility.enrolled for current enrollment, eligibility.graduation for the YYYY-MM graduation month, or eligibility.confirmed_answers for exact posting conditions paired with true or false.

- **Portfolio.** The five built-in projects use reviewed bullet records pinned to GitHub commits. The agent verifies supporting anchors in code, tests, workflow files, or documentation and caches GitHub files by commit. You can add more reviewed claims in **.private/portfolio.json** using **examples/portfolio.json** as the schema, then use **.\Start.ps1 sync-evidence**. If a repository uses private access, supply a fine-grained read token as AGENT_GITHUB_TOKEN. Updating claims to a newer commit requires reviewing the claim and its anchors. The agent does not promote repository text into a claim about your personal ownership on its own.
- **Resume template.** The bundled template preserves the styling of the original LaTeX preamble. To supply a new template, copy **examples/template.tex** to **.private/template.tex**, apply your changes and keep exactly one **%%TAILORED_RESUME_BODY%%** marker. The template should provide the project and role macros, and keep the generated body in reading order.
- **Email.** Copy **.env.example** to **.env**, then configure SMTP_USER, SMTP_PASS and EMAIL_TO for your own mailbox. SMTP on port 587 uses STARTTLS. Optional **AGENT_PREVIEW_ONLY=1** keeps all email in the outbox. Credentials stay in the private environment. Confirm delivery in your inbox before marking an uncertain send received or retrying it.
- **Filters.** Use AGENT_ROLE_KEYWORDS and AGENT_LOCATIONS for comma-separated filters. Eight official Greenhouse, Lever and Ashby boards are checked by default for technical internships in India. The [employer list](agent/sources/employers.json) can be extended with AGENT_EMPLOYERS. Set AGENT_USE_DEFAULT_EMPLOYERS=0 to use only your own list. Example JSON for testing the format: [{"type":"greenhouse","board":"an-employer-board-token","company":"Employer Name"}]. Listings from the original boards need an available posting page and enough application detail to establish that the role is open. Board pages that are blocked or ambiguous are skipped. Ashby roles must still be publicly listed. Supported employer links are rechecked against the employer feed before resume generation. Official feeds and the manual add form are usable independently.
- **Optional semantic review.** Configure AGENT_MODEL and an OpenAI-compatible AGENT_MODEL_URL if you want model-assisted qualification extraction and semantic review. An external model receives public posting text and selected project excerpts. Contact fields, eligibility facts and credentials are omitted. Model suggestions require a verbatim excerpt and appear as review suggestions. The coverage numbers are calculated from the local rubric.


## Other official portals

[AICTE National Internship Portal](https://internship.aicte-india.org/login_new.php) and the [MeitY Digital India Internship Portal](https://intern.meity.gov.in/) are manual resources. Their student portals require sign-in and a security check.

## Scheduling and links

Local mode runs discovery daily at **5:00 a.m. IST** by default while the service is running. Customize AGENT_DAILY_TIME and AGENT_TIMEZONE. It never sends an empty digest. The 24-hour interval is a search schedule, and a previously unseen older opening can qualify. Original posting URLs, requisition IDs where available, and board aliases suppress repeated entries. Imported IDs from the original history are presumed seen.

Email decision links use **localhost** by default and work on the machine running the agent. To use them from your phone, host this single service behind a trusted HTTPS reverse proxy, set AGENT_PUBLIC_URL to that HTTPS origin, and set AGENT_PASSWORD to a strong private password. The dashboard username is **agent**. Email choice links are scoped to one opening and require a confirmation click. Configure the proxy to avoid logging those URLs. Keep the database and output directory on persistent disk.

The GitHub Actions workflow defaults to sending a daily digest using the repository's existing SMTP secrets. This runs at 5:00 a.m. IST even when the computer is off. It reserves new listing identities in the repository before sending, and silence means there were no new matching openings unless the run failed. An explicit SMTP refusal releases reservations for a future run. If acceptance is uncertain, check the Actions log and inbox before releasing the reservations. The digest includes the original application URLs. Its Pursue and Skip links open the private dashboard on the computer running the agent. Starting a draft still requires confirming the choice there.

For phone links and full hosted delivery, set **AGENT_SCHEDULE=github** and **AGENT_DISPATCH_TOKEN** on the HTTPS service, then set the matching **INTERNSHIP_AGENT_URL** repository variable and **INTERNSHIP_AGENT_DISPATCH_TOKEN** secret. This selects the private-service workflow. Configure SMTP on that service to receive completed resumes by email. The local dashboard can otherwise provide them as downloads and previews.

## ATS results

The checks run against the exact compiled PDF. The report includes application conditions that need confirmation, two PDF text extraction passes, required and preferred coverage, the reason and extracted evidence for each requirement, and the project sources behind the bullets. The coverage number is the percentage of parsed criteria fully demonstrated on the PDF. A partial result earns no full credit. A layout problem holds the email and gives you the report and an option to retry from the dashboard. These are applicant-side diagnostics. Employer decisions can use application answers and criteria unavailable to this agent.

There is no form submission in this workflow. The agent sends review materials only to your configured mailbox.
