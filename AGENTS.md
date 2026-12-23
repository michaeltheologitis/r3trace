## Commands

- `uv sync --locked`
- `uv run --locked ruff check`
- `uv run --locked ruff format --check`
- `uv run --locked pyright`
- `uv run --locked pytest`
- On Windows, first set `CUSTOM_TIKTOKEN_CACHE_DIR` to the LF copies made by `.github/windows/lf_tokenizers.py`.
- `npx --yes --package typescript@7.0.2 tsc -p tsconfig.json`
- `NODE_PATH=$(npm root -g) node tests/app/check.mjs` with Playwright and Chromium installed.

Run paid commands only with explicit authorization.

- `uv run --locked pytest -m "live and not experiment"`
- `uv run --locked pytest -m experiment`
- `uv run --locked python -m evals`

## Invariants

- No LLM call reads raw text from more than one document at a time.
- Merged `src/r3trace/prompts/<stage>/vN.yaml` files are immutable. Add `vN+1.yaml` and bump `src/r3trace/configs/default.yaml`. Never reuse reverted numbers.
- Installed package data is read-only. Write artifacts outside the package.
- Preserve existing bundle, credential-service, installer GUID, updater key, localStorage (`r3con-proto-*`), and saved-tab (`r3con-tab`) identities.
- Never reword the README headings `### Mac (Apple silicon)` or `### Windows (10, 11)`. The paper links to their anchors.
- Keep edits to vendored `src/r3trace/runtime/python_executor.py` minimal and document each in its header.
- Keep diffs tightly scoped. Never weaken, skip, or fake tests.
