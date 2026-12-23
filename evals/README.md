# evals

A small regression check for r3trace, not the paper's evaluation: it runs `r3trace.run` with
the default config, claims off, on 75 pinned tasks, judges each answer, and writes one
line of scores to [`results.jsonl`](results.jsonl), so the numbers can be compared commit
to commit.

- **Loong**: 40 tasks drawn from all 1,600 (English and Chinese; financial, paper and
  legal; every task type and length set). Each answer is rated 1–100 against the gold:
  `avg_score` is the mean rating and `perfect_rate` the share rated 100.
- **CorpusQA**, 128k tier: 35 tasks drawn from all 329. Each answer is judged equivalent to
  the gold or not: `accuracy` is the share judged equivalent.

The judge is `openai/gpt-6-luna` on default settings. The loaders, judge rubrics and task
adapters are ported from [r3con-evaluation](https://github.com/michaeltheologitis/r3con-evaluation)
(commit `d71a54a`); each module's docstring says what changed.

## Cost and time

About **$3 a run** on Luna (the first full run, on 2026-10-28, cost $2.99): the sample
holds 7.3M document tokens, r3trace sends about 3.2 times that as input, and output and
judging are small. The cost is litellm's price
for each call r3trace and the judge made, as recorded in their `calls.json`, cached input
included, but not the asks over a task's r3trace run (its `asks/`); it is `null` when
litellm could not price a call.

A task takes one to two minutes, and a run does 32 at a time by default (`--workers`),
each fanning out over its own documents; the first full run took about three minutes.
Rate-limited calls are resent with backoff by r3trace itself.

## Running it

From the repo root, with `OPENAI_API_KEY` set:

```bash
uv run python -m evals                       # the full run; writes its line to results.jsonl
uv run python -m evals --fail-on-errors      # report scores, then fail on recorded errors
uv run python -m evals --limit 1             # one task per benchmark, to try it out
uv run python -m evals --evidence-level document   # skip quoting sentences
uv run python -m evals --resume evals/runs/<folder>
uv run python -m evals --ask-over evals/runs/<folder> --model <model>   # see below
```

The first run downloads the data (about 150 MB) into `evals/.cache/`. The loader checks
each download's SHA-256 before use, including cached files. A mismatch in the cache
triggers a warning and a fresh download. Only a verified copy replaces the cached file.

Each run writes `run.json` under `evals/runs/<UTC time>_<hex>/` with its commit and run
label. Credentials in config parameters are masked in saved and printed labels. Each
`<benchmark>/<task id>/` holds r3trace's run folder and the judge's `judge/calls.json`.
Both `answer.json` and `record.json` include the answer or error. When r3trace answers,
they also include `skipped` (the number of skipped notes and parses) and `fallback` (why
reasoning switched from direct to coding, or `null`). The record adds the score, the
judge's rationale, tokens and cost. Git ignores the cache and run folders.

A task has no record if loading or judging fails, the provider refuses the key, access,
quota or model, or retries run out after a connection failure, server error, timeout or
rate limit. The run logs the failure, exits non-zero and writes no results line.
`--resume` retries unfinished tasks and reuses any saved answer for judging.

Other application errors count toward the benchmark's `errors` and score worst (Loong 1,
CorpusQA 0). By default a completed run still exits successfully. With `--fail-on-errors`,
a run or comparison exits non-zero if any benchmark recorded an error, after writing the
full run's line and printing the scores. Skips and reasoning fallbacks alone do not count
as errors. To retry a recorded task, delete its task folder and resume.

The manual CI `eval` job uses `--fail-on-errors`. Even when a recorded error fails the job,
the job summary shows the new line and the `eval-run` artifact (kept 90 days) holds the
run folder and `results.jsonl`.

`--resume` requires an existing run folder containing `run.json`. Retry instructions keep
the original `--limit` and `--workers` settings. A run resumes only from the commit and
run label it started with. Tracked files in `src/` and `evals/` (except `results.jsonl`)
must be clean at both start and resume. Ctrl-C cancels queued tasks and waits for
calls already in progress to finish.

Only a full run (no `--limit`) writes a line. Before starting any task, a full run checks
that every nonblank line of `results.jsonl` is a JSON object. To save, it locks
`results.jsonl.lock`, rereads the latest results, replaces its own previous line or appends
a new one, then atomically replaces the file. Concurrent runs keep each other's lines.

## Comparing answering models

`--ask-over` answers a finished run's tasks again with another model, over the same
representations: per task, `r3trace.ask` reruns only reasoning over the task's r3trace run
folder, with the run's question, and the answer is judged as in a run.

```bash
uv run python -m evals --ask-over evals/runs/<folder> --model anthropic/claude-sonnet-5-5
```

It writes to `<folder>/asks/<model>-<hash>/` (`/` and other punctuation in the model as
`-`, then a hash of the exact model string), laid out as a run folder; each
`answer.json` names, relative to `<folder>`, the task's r3trace run (`run_dir`) and where
r3trace wrote the ask (`ask_dir`, in that run's `asks/`). A model whose provider litellm
does not know stops the comparison before any call. Errors are kept as in a run, and a
task whose r3trace run never finished parsing cannot be asked, so it is recorded with that
error. Every task asked over needs a record in the run. Running the command again
finishes the comparison; it resumes only from the commit it started with and a clean
tree, and to start it over, delete its folder. `--limit` and `--workers` work as for a
run.

Redoing a task of the run (`--resume` after deleting its answer) rebuilds its r3trace run,
so the comparisons over it are stale and must be redone. An ask that raises a temporary
error and is retried leaves its partial ask folder, whose calls the comparison's `usd`
does not count.

The asks run this checkout's reasoning over what the run built, from its commit or, when
`ask_of.dirty`, from uncommitted changes to it, so the line names both commits. On Luna,
the comparison over the $3.06 run of 2026-10-28 (`c6c8e60`) cost $0.068, about 2% of the
run ($0.057 of asks and $0.011 of judging), and took 30 seconds; on another model, it is
that model's price for about 340k input and 30k output tokens.

## Reading `results.jsonl`

One JSON object per full run, and one per full comparison:

| Field | Meaning |
| --- | --- |
| `date`, `commit`, `dirty` | When the run or comparison started (UTC), its commit, and whether tracked files under `src/` or `evals/` (other than `results.jsonl`) had uncommitted changes |
| `r3trace_version`, `label` | The package version (`r3con_version` in lines before 0.6.51), and the run label: the config name, model, summary rounds, reasoning path, evidence level when `document`, generation params when set, and the version of every prompt it reads. A comparison has no `label` |
| `ask_of`, `answer_model` | A comparison's only: the run it asked over (its `run` folder, `commit`, `dirty` and `label`), and the model that answered |
| `judge_model` | The judge |
| `benchmarks.loong` | `n`, `errors`, `avg_score` (1–100), `perfect_rate` (0–1) |
| `benchmarks.corpusqa` | `n`, `errors`, `accuracy` (0–1) |
| `usd` | What the run's calls cost, or a comparison's asks and judging; `null` if litellm could not price one |
| `run` | The folder under `evals/runs/`, on the machine that ran it: `<run>` or `<run>/asks/<model>` |

With 40 and 35 tasks, a difference of a few points is noise; look for large moves.

## The sample

The tasks in [`tasks.json`](tasks.json) are random, not hand-picked:
`random.Random(20261028).sample(sorted(all_ids), n)` for each benchmark, with n = 40 and
35. Never edit the list by hand; `uv run python -m evals --draw` draws it again, and
`git diff evals/tasks.json` should then show nothing.
