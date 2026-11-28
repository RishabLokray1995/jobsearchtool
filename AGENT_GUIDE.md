# Using jobsearch through an AI agent (Claude Code, etc.)

You don't have to learn the command line. Open an AI coding agent in this folder, describe the jobs
you want in plain English, and the agent runs the tool, reads every posting, and returns a ranked
shortlist with the reasons each job fits.

> **How it works:** the tool finds and fetches every job on a company's career site and applies
> your basic filters. The agent does the thinking: it ranks the jobs against your background, explains
> each match, and answers follow-up questions. No API key is needed.

---

## 1. One-time setup (about 5 minutes)

**a) Install the tool.** Skip this if `.venv/` already exists. In a terminal:

```bash
cd ~/Desktop/jobsearchtool
/opt/homebrew/bin/python3.11 -m venv .venv
.venv/bin/pip install -e '.[dev]'
.venv/bin/playwright install chromium
```

Or just ask the agent: *"set up this tool following the README"*.

**b) Create your profile.** Copy the example file and edit it:

```bash
cp criteria.example.yaml criteria.yaml
```

The `profile` part matters most: it's what the agent uses to judge "fit". Example:

```yaml
# criteria.yaml
keywords_any: ["software", "engineer", "developer"]   # keep these broad; the agent does the fine-grained ranking
exclude_title: ["intern"]
locations: ["Bay Area", "San Jose", "Remote - US"]
remote: any
posted_within_days: 60

profile: |
  Senior backend engineer, 6 years. Java, Python, Go. Distributed systems, Kafka,
  Kubernetes, AWS. Built high-traffic APIs and data pipelines.
  Want: senior/staff individual-contributor roles in backend, platform or infrastructure.
  Not interested in: frontend-only, QA, people-management roles.
  Salary floor ~$180K. Open to hybrid in the Bay Area or fully remote in the US.
```

Instead of writing a profile, you can point to a plain-text copy of your resume with `resume_path: ~/resume.txt`.

**c) Start the agent in this folder:**

```bash
cd ~/Desktop/jobsearchtool
claude
```

The agent reads `CLAUDE.md` automatically, so it already knows how to use the tool.

---

## 2. What to ask: sample prompts

### Basic search: company name only
```
find backend jobs at Ford that fit my profile
```
The agent finds Ford's official careers page, runs the search, and ranks the results.

### Basic search: with the careers link (faster, no guessing)
```
search https://www.careers.ford.com/en/search-jobs for software engineer roles that match my profile
```
Give the link when a company has several career sites (corporate vs retail, regional sites, acquired brands).

### Several companies at once
```
check Ford, GM and Rivian for senior backend or platform roles in Michigan or remote. Rank them all together.
```

### Without a profile file (one-off, describe yourself inline)
```
find data engineering jobs at Amazon in Seattle. I have 4 years of Python/Spark/Airflow
and want mid-level roles, no on-call heavy SRE work.
```

### Narrow by location, work mode or recency
```
only remote US jobs at Stripe posted in the last 2 weeks that fit my profile
```

### Override parts of your profile for one search
```
use my profile, but this time look for engineering manager roles at Figma
```
The agent copies your `criteria.yaml` for this search and adds your overrides. Your `criteria.yaml` never
changes, and no criteria file is written from scratch.

### See everything a company has (no filtering)
```
list every open job at https://jobs.lever.co/palantir and give me a breakdown by team and location
```

### Follow-up questions (the agent remembers the results)
```
which of these are most senior?
compare the top 3 against my profile in more detail
open the job page for #2 and summarize the requirements
which ones mention Kafka or Kubernetes?
save the top 10 to a separate file
```

### Update your profile
```
add "Rust" and "Terraform" to my profile and exclude contract roles from now on
```

### When something looks off
```
Ford's site says 553 results but you only found 19. Investigate and fix the tool.
```
The agent knows how to debug the tool. It tests its fix and tells you what it changed.
If the tool notices it got only part of a site's jobs, it prints `WARNING INCOMPLETE: fetched X of Y`.
The agent is instructed to fix the tool and rerun it, not to work around it, so later runs are complete too.

---

## 3. What you get back

A short ranked table in the chat, plus the full results saved in `resources/`. Example (illustrative):

```
Searched careers.ford.com: 551 jobs fetched → 41 passed your filters → 8 strong matches

| # | Title                                             | Location            | Why it fits                                  |
|---|---------------------------------------------------|---------------------|----------------------------------------------|
| 1 | Senior Software Engineer — DevOps & Platform, AI  | Dearborn, MI        | Platform/infra focus, K8s + cloud, senior IC  |
| 2 | Staff Software Engineer                           | Dearborn, MI        | Staff-level IC, backend services              |
| 3 | Senior Software Engineer (Agentic SDLC)           | Dearborn, MI        | Backend + AI tooling, senior IC               |
| 4 | Full Stack Software Engineer - AI Applications    | Palo Alto, CA       | Bay Area; backend-heavy full stack            |
| … |                                                   |                     |                                              |

Skipped: 9 manager/director roles, 6 embedded/firmware roles (outside your profile).
Saved: resources/ford_2026-11-25.json
```

Each row in the saved file has: title, location, remote, department, posted date, job URL, description
(when the site provides one), and the agent's score and reason if it wrote them back.

---

## 4. Good to know

| | |
|---|---|
| **How long does it take?** | First search on a new site: about 1–5 minutes (it works out how the site lists jobs). Repeat searches on the same site: seconds to a minute. |
| **Where are results saved?** | `resources/` in this folder, one file per search, named by site and date/time. |
| **Which sites work?** | Most of them. Sites on Greenhouse, Lever, Ashby, Workday, SmartRecruiters, Workable, Recruitee, BambooHR, Eightfold or Oracle are fastest. Custom sites (Amazon, Google, Ford…) work via their hidden data feed or by reading the page. |
| **What doesn't work?** | Career sites that require you to log in, or that show a CAPTCHA. The agent will tell you rather than try to get around them. |
| **Does my profile leave my computer?** | It's read by the agent you're chatting with, like anything else you share with it. The tool itself sends nothing anywhere except normal page requests to the career sites. |
| **Changed your search terms for a site and got the old results?** | Ask the agent to "rerun with refresh". Some sites remember the last search page. |

---

## 5. Prefer typing commands yourself?

The same tool works directly, without an agent:

```bash
.venv/bin/jobsearch https://www.careers.ford.com/en/search-jobs              # uses criteria.yaml, saves to resources/
.venv/bin/jobsearch https://jobs.lever.co/palantir --all                     # every job, no filters
.venv/bin/jobsearch https://www.figma.com/careers/ -o ~/Desktop/figma.csv    # choose where to save
```

See [README.md](README.md) for all options.
