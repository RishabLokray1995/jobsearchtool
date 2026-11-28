When the user asks to find or search jobs, follow "Using this tool from an AI agent" in README.md:
run `.venv/bin/jobsearch "<url>" -c resources/criteria_<name>.yaml --from-root [--set K=V] [--add K=V] --no-llm -o resources/<name>.json`, then rank the results yourself.
Never write a company criteria file from scratch: `--from-root` copies the root `criteria.yaml`.
Results must come from the tool: if output says `WARNING INCOMPLETE` or looks wrong, fix the tool and rerun it.
Don't hand over results fetched outside the tool.
