When the user asks to find or search jobs, follow "Using this tool from an AI agent" in README.md:
run `.venv/bin/jobsearch "<url>" -c <criteria> --no-llm -o resources/<name>.json`, then rank the results yourself.
Results must come from the tool: if output says `WARNING INCOMPLETE` or looks wrong, fix the tool and rerun it.
Don't hand over results fetched outside the tool.
