# jobsearch — one tool for any company's career portal

Give it a careers URL (and optionally your criteria). It figures out how that site
lists jobs, pulls **every** open posting, filters them, and ranks them against your profile.

> **Prefer plain English?** See [AGENT_GUIDE.md](AGENT_GUIDE.md) for using the tool through an AI agent
> such as Claude Code, with sample prompts.

```bash
jobsearch https://www.ebayinc.com/careers/                 # uses ./criteria.yaml if present, saves to resources/
jobsearch https://jobs.lever.co/palantir https://www.figma.com/careers/ --no-llm   # several at once, no LLM
jobsearch https://www.careers.ford.com/en/search-jobs -c ford.yaml -o ~/Desktop/ford.json
```

## How it works (cheapest strategy first)

| Step | What | LLM? |
|---|---|---|
| 0. Recipe cache | If this domain was solved before, replay the saved recipe (`~/.jobsearch/recipes.json`). | no |
| 1. Known ATS | Fingerprint the URL, then the static HTML, then the rendered page (iframes, links, XHR hosts) for Greenhouse, Lever, Ashby, Workday, SmartRecruiters, Workable, Recruitee, BambooHR, Eightfold, Oracle Recruiting Cloud → call their public JSON API. | no |
| 2. API discovery | Playwright loads the page (follows "View open roles", runs a search, scrolls) while logging JSON traffic. Responses are ranked by how job-list-like they are; a recipe (endpoint, field map, offset/page/cursor paging) is inferred heuristically and, if an LLM is configured, confirmed/corrected by it. Replayed over plain HTTP, or via in-page `fetch()` when cookies/CSRF are required. | optional |
| 3. DOM extraction | schema.org `JobPosting` JSON-LD; else group page links by URL shape (`/jobs/*/*`), take the job-link group, click "Next"/"Load more" until done; else the LLM reads the page text. | optional |
| Match | Hard filters from YAML → LLM scores survivors 0–100 against your profile (descriptions are fetched only for survivors). | optional |

Everything except the last-resort page-reading works with **no LLM at all**; the LLM makes
discovery more robust on unusual sites and powers relevance scoring. When the tool is driven by
a chat agent, the agent itself plays the LLM's role — see [Using this tool from an AI agent](#using-this-tool-from-an-ai-agent).

## Setup

```bash
/opt/homebrew/bin/python3.11 -m venv .venv
.venv/bin/pip install -e '.[dev]'
.venv/bin/playwright install chromium
```

Optional built-in LLM (any LiteLLM provider):

```bash
export ANTHROPIC_API_KEY=...                       # default models: Claude Sonnet 5.5 / Haiku 5.5
# or e.g.
export OPENAI_API_KEY=... JOBSEARCH_SMART_MODEL=openai/gpt-4o JOBSEARCH_FAST_MODEL=openai/gpt-4o-mini
# or local
export JOBSEARCH_SMART_MODEL=ollama/llama3.1 JOBSEARCH_FAST_MODEL=ollama/llama3.1
```

Without a key the tool prints a warning and continues heuristics-only.

## Criteria

Copy [`criteria.example.yaml`](criteria.example.yaml) to `criteria.yaml` at the project root and edit it.
Fields: `keywords_any`, `keywords_all`, `exclude_title`, `locations` (aliases like `Bay Area`, `Remote - US`
understood), `remote`, `posted_within_days`, `search_text` (typed into the portal's search / sent to the
ATS, narrows huge boards server-side), `profile` / `resume_path`, `min_score`.

Which criteria file is used:
1. `-c <file>` if given. With `--from-root`, that file is first (re)built from the project-root `criteria.yaml`;
2. otherwise `./criteria.yaml` in the current directory;
3. otherwise `criteria.yaml` at the project root;
4. otherwise none — every job is listed. `--all` forces this even if a criteria file exists.

The first line of output says which file was used (`criteria: …`), including provenance and overrides for `--from-root`.

### One root file, never write a criteria file from scratch

`criteria.yaml` at the project root is the single source of truth, and a search never modifies it. For a
one-off search, build the company file as a **copy** of it plus only the extra filters the request adds:

```bash
.venv/bin/jobsearch "<careers-url>" -c resources/criteria_<company>.yaml --from-root \
  --set posted_within_days=30 --add keywords_any=software --no-llm --limit 0 -o resources/<company>_<date>.json
```

`--set KEY=VALUE` replaces a field; `--add KEY=VALUE` appends to a list field without duplicating. Both need
`--from-root`, `KEY` must be a real criteria field, values are YAML-parsed and lists are comma-separated
(`--set locations=Remote - US,USA`).

Why: a from-scratch file silently drops every filter that lives only in the root file. A Hasbro search run with a
file containing only `keywords_any: ["software"]` returned 0 of 95 jobs. The one in-window senior role was titled
"Senior Full Stack Engineer", and the root file's `"engineer"` keyword would have matched it. The from-scratch file also lost the root `locations` and
`exclude_title` filters.

## Results

Every run saves its results. Without `-o`, they go to **`resources/<domain>_<YYYY-MM-DD_HHMMSS>.csv`**
in the project (`jobs_<timestamp>.csv` when several URLs are given). `-o path.csv|path.json` overrides
this; `JOBSEARCH_RESULTS_DIR` changes the default folder. The last line of output is `saved to <path>`.
Columns: `score, title, company, location, remote, department, posted_at, url, salary, reason, source, id, description`.

## Options

`-c/--criteria FILE` · `--from-root` · `--set KEY=VALUE` · `--add KEY=VALUE` · `--all` · `-o/--out FILE.csv|FILE.json` · `--no-llm` · `--headful` (watch the browser) ·
`--refresh` (ignore cached recipe) · `--limit N` (rows printed) · `-q` (no progress log)

## Using this tool from an AI agent

*(Humans: see [AGENT_GUIDE.md](AGENT_GUIDE.md) for the user-facing version with sample prompts.)*

**For agents (Claude Code, ChatGPT, etc.) asked by the user to find jobs.** In this mode, *you* are the
LLM: the tool does the fetching and cheap filtering, and you do the judgment (ranking, explaining fit,
debugging sites). No API key is needed. Always pass `--no-llm`.

### Division of labour

| Tool does | You (the agent) do |
|---|---|
| Find the site's job source (ATS / hidden API / page links), fetch every posting, paginate | Turn the user's request into criteria; pick the careers URL if the user only names a company |
| Cheap hard filters (keywords, location, remote, recency) | Rank the survivors against the user's profile and explain why each fits |
| Save results to `resources/` | Present a short list, point to the saved file, answer follow-ups from it |
| Cache per-site recipes | Notice when results look wrong and fix the tool (see below) |

### Workflow

1. **Check setup:** `.venv/bin/jobsearch --help` from the project root. If that fails, run the Setup steps.
2. **Gather the request:** careers URL(s) and what the user wants. If the user names only a company, find
   its official careers page and confirm it with them if there's any doubt.
3. **Criteria:**
   - Read `criteria.yaml` at the project root if it exists. Its `profile` is the user's background; use it for ranking.
   - For a one-off search, **don't overwrite the user's `criteria.yaml`** and **never write a company criteria
     file from scratch**. Let the tool copy the root file with `--from-root` (step 4), adding only the filters
     the request itself provides via `--set` / `--add`. Drop `--set` / `--add` when the request adds nothing
     beyond the root file.
   - Keep the hard filters **loose**: they're for recall, and you supply the precision.
     The root file's keywords are already broad; only add a keyword when the request needs one, and don't add `exclude_title` entries unless the user asked for exclusions.
   - Use `search_text` for very large boards (Workday or Amazon-style sites with thousands of jobs).
4. **Run** (JSON output is easiest for you to read):
   ```bash
   .venv/bin/jobsearch "<careers-url>" -c resources/criteria_<company>.yaml --from-root \
     --set posted_within_days=30 --add keywords_any=software --no-llm --limit 0 -o resources/<company>_<date>.json
   ```
   - The first run on an unknown site can take **1–5 minutes** (browser discovery and paging), so use a long
     timeout or run it in the background. Cached repeat runs take seconds.
   - Progress goes to stderr. Key lines: `criteria: …`, `fetched N jobs via ats|api|dom (…)`,
     `M pass hard filters`, `saved to …`.
5. **Rank:** read the JSON (a list of jobs with the columns above) and score each job against the profile and
   the user's request.
   - `description` may be empty for some ATSes (Workday, SmartRecruiters, page-extracted sites). For your top
     candidates, open the job `url` if you need the details.
   - Optionally write your scores and reasons back into the file (`score`, `reason` fields).
6. **Report:** give a concise table (title · location · one-line why · URL), the counts
   (fetched → passed filters → recommended), and the path to the saved file. Mention anything that looked off.

### When results look wrong

These signs mean extraction failed, not that there are no jobs:
- a `WARNING INCOMPLETE: fetched X of Y …` line. The tool prints it whenever the site's API or results page
  reports more jobs than were fetched. **Never present those results as complete.**
- a `WARNING BLOCKED: …` line. The site answered HTTP 401/403/429 to automated access, so 0 jobs does not mean
  0 openings. The tool doesn't bypass the block; try the company's own job board (Workday, Greenhouse, Lever…) URL instead.
- 0 jobs;
- far fewer jobs than the site's own "N results" count (the tool can't always read that count);
- titles that aren't jobs (tags, menu items, articles).

Then:
1. Rerun with `--refresh` (ignores the cached recipe; also needed after changing `search_text` on a site that used the `dom` tier).
2. Look at the cached recipe: `~/.jobsearch/recipes.json`, keyed by domain. The schema is `Recipe` in `jobsearch/models.py`.
   You may hand-edit it, e.g. fix `jobs_path`, `field_map`, `link_pattern` or `next_text`.
3. Investigate with a short script using `jobsearch.browser.BrowserSession`. Useful calls:
   - `goto`, `try_search`, `collect_anchors`, `next_controls`;
   - `rank_candidates(session.captured)` from `jobsearch.discovery.api_discovery`;
   - `group_anchors` from `jobsearch.discovery.dom_extract`.
4. Prefer **general fixes** in the heuristics over site-specific hacks. Add a regression test, run
   `.venv/bin/pytest` and `.venv/bin/pytest -m live`, and tell the user what you changed.
   - Past example: on careers.ford.com, a feedback widget's tag list was mistaken for jobs.
   - Past example: Ford's job URLs embed the city and title slug, so its job links weren't grouped together.
   - Past example: axon.com searches through Algolia, which hides its paging settings inside an encoded string
     (`"params": "hitsPerPage=25&page=0"`). The tool missed them and stopped at 25 of 459 jobs.
     Fixed generally: such fields are now read as `path::key` params, and a site search index that links to a
     known ATS board is swapped for that ATS's connector.
5. Rerun through the tool and confirm the counts match before reporting results.

### Rules

- **Results must come from the tool.** You may call a site's endpoints directly to *investigate* (a few
  read-only requests to the same public endpoints the site's own page calls). But don't hand the user results
  you fetched outside the tool. Fix the tool (preferred) or the cached recipe, rerun it, and report what it
  returns. That way the next run, with or without an agent, gets the same complete answer.
  If you can't fix it, report the partial count honestly.
- Don't bypass logins, CAPTCHAs or bot walls. Report them to the user instead.
- Keep the built-in rate limiting; don't parallelise requests against one site.
- The user's `profile` and resume are personal: don't send them anywhere except your own reasoning.

## Tests

```bash
.venv/bin/pytest            # offline unit tests (adapters, detection, discovery, replay, filters, DOM, CLI paths)
.venv/bin/pytest -m live -s # hits real sites: Greenhouse, Lever, Figma (vanity→Greenhouse), Amazon (API discovery), Google (DOM)
```

## Layout

```
criteria.yaml        your criteria (create from criteria.example.yaml)
resources/           saved results (default output folder)
jobsearch/
  cli.py pipeline.py models.py util.py output.py recipes.py llm.py
  detect.py browser.py
  adapters/   simple.py (Greenhouse, Lever, Ashby, SmartRecruiters, Workable, Recruitee, BambooHR)
              enterprise.py (Workday, Eightfold, Oracle)
  discovery/  api_discovery.py replay.py dom_extract.py
  match/      filters.py scorer.py
```

## Limits

- Sites behind login walls or CAPTCHAs are reported, not bypassed. Requests are rate-limited (~0.6 s/host).
- iCIMS, Phenom, SuccessFactors and Taleo have no dedicated adapter yet; they go through tiers 2–3
  (e.g. eBay's Phenom site resolves to its Workday board automatically).
- Recipes never store auth/cookie/CSRF headers; such sites are replayed inside the browser.
- `dom`-tier recipes remember the results-page URL, including any search term. Use `--refresh` after changing `search_text`.
- Add an ATS: implement `match()` + `fetch_all()` in `jobsearch/adapters/`, register it in `adapters/__init__.py`.
