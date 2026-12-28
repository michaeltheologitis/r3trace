
<h1>
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/michaeltheologitis/r3trace/main/docs/wordmark-dark.svg">
    <img src="https://raw.githubusercontent.com/michaeltheologitis/r3trace/main/docs/wordmark-light.svg" alt="R3Trace" height="48">
  </picture>
</h1>

![Python](https://img.shields.io/badge/python-%3E%3D3.11-blue)
[![arXiv](https://img.shields.io/badge/arXiv-2612.18709-b31b1b.svg)](https://arxiv.org/abs/2612.18709)
[![License](https://img.shields.io/badge/license-MIT-green)](https://github.com/michaeltheologitis/r3trace/blob/main/LICENSE)

**Inspectable long-context reasoning with evidence attribution.**

Ask questions over very large document collections and see how the answers came to be.
R3Trace finds, organizes, and connects information across your documents, tracing each answer
back to the original source passages.

Use R3Trace from Python or simply upload your documents to the interactive workspace, ask
questions, and visually explore the evidence. No technical expertise needed!

![R3Trace's Mac app, in real time: a folder holding a spreadsheet, three PDFs and a Word file is dropped on the panel and shows as a file tree, then a loose inspection schedule is dropped beside it; a run asks which site logged the most equipment incidents, who maintains it and when its next inspection is, and the answer lights its trail through the tree; once its sentences are linked to their evidence, hovering each sentence draws its own path in blue over the lit trail, clicking the second lists its three quotes from three documents, and a quote opens the Riverside PDF with it marked](https://raw.githubusercontent.com/michaeltheologitis/r3trace/main/docs/demo.webp)

## App

### Mac (Apple silicon)

#### Direct

[Download R3Trace](https://github.com/michaeltheologitis/r3trace/releases/latest/download/R3Trace.dmg), double-click it, and drag R3Trace to Applications.

<img src="https://raw.githubusercontent.com/michaeltheologitis/r3trace/main/docs/install.png" width="240" alt="The R3Trace disk image window: drag R3Trace onto the Applications folder">


#### Brew

```bash
brew install michaeltheologitis/r3trace/r3trace
```

Either way, R3Trace updates itself: **R3Trace → Check for Updates…**

### Windows (10, 11)

[Download R3Trace](https://github.com/michaeltheologitis/r3trace/releases/latest/download/R3Trace.msi), double-click it, and follow the setup.

<img src="https://raw.githubusercontent.com/michaeltheologitis/r3trace/main/docs/install-windows.png" width="240" alt="The R3Trace Setup window on Windows: Welcome to the R3Trace Setup Wizard, with a Next button">

R3Trace updates itself: **Help → Check for Updates…**

### Any computer

First install uv:

```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

Run R3Trace in your browser:

```bash
uv tool install --python 3.15 "r3trace[app]"
```

```bash
r3trace app
```

## Library

### Install

```bash
pip install r3trace
```

Or `uv add r3trace`.

Set the API key(s) for the AI provider(s) you use:

```bash
export OPENAI_API_KEY=sk-...
export ANTHROPIC_API_KEY=sk-ant-...
```

You can also put them in a `.env` file in your working directory.

### Command line

Ask a question about documents in a folder:

```bash
r3trace run "Which supplier missed the most delivery windows?" ./reports \
  --model openai/gpt-6-luna
```

`./reports` is the folder containing your documents. `--model` selects the AI
model to use.

You can use any model supported by [LiteLLM](https://docs.litellm.ai/docs/providers),
for example:

```
anthropic/claude-sonnet-5-6
gemini/gemini-4-hydrogen
hosted_vllm/Qwen/Qwen3.5-35B-A3B
```

The default is `openai/gpt-6-luna`.

You can read an entire folder, select files using glob patterns, or specify
individual files. A glob pattern uses `*` to match filenames and `**` to
include subfolders.

```bash
# All supported files in reports and its subfolders
r3trace run "Who approved the Q3 overspend?" ./reports

# Only PDF files directly inside reports
r3trace run "Who approved the Q3 overspend?" "./reports/*.pdf"

# PDF files inside reports and its subfolders
r3trace run "Who approved the Q3 overspend?" "./reports/**/*.pdf"

# Only these three files
r3trace run "Who approved the Q3 overspend?" q1.md q2.md q3.md
```

Keep glob patterns in quotes, as shown above. When reading a folder or using
a glob pattern, R3Trace skips links to files outside the selected folder.
Individual files can be specified directly.

Add `--evidence-level document` to skip quoting sentences: the answer's
provenance then lists only its documents.

#### Carry On a Stopped Run

If a run fails or you stop it partway, it prints the command that carries it on:

```bash
r3trace resume logs/20261105T173546Z_bb4f0c37 ./reports
```

Give it the same sources the run read, in the same order. It reuses what the run
finished and only does the rest.

### Python

Load documents from a folder, glob pattern, or list of files:

```python
from r3trace import r3trace

docs = r3trace.read_documents("./reports")
result = r3trace.run(
    "Which supplier missed the most delivery windows?",
    docs,
)
print(result)  # "Ardent Logistics missed the most delivery windows: 8 in total."
```

`read_documents` supports PDF, Word (`.docx`), `.txt`, `.md`, `.csv`, `.json`,
`.html`, `.htm`, and `.xml` files; Word files and web pages are read as Markdown, a
web page under the title, author, dates and address its metadata gives. It skips
hidden files and folders when reading directories or using glob patterns.

It returns each document's text along with its filename. If a file is inside
a subfolder, its name includes that subfolder. For example, a file at `reports/q3/ardent.pdf` is named `q3/ardent.pdf`.
Here, `q3` is simply the subfolder name, and `ardent.pdf` is the filename.

If your documents are already stored as text in Python, pass them directly
without reading files:

```python
result = r3trace.run(
    "Which supplier missed the most delivery windows?",
    [doc_a, doc_b, doc_c],
)
```

You can provide documents as a list:

```python
documents = [doc_a, doc_b, doc_c]
```

Or give them names:

```python
documents = {
    "report_a": doc_a,
    "report_b": doc_b,
    "report_c": doc_c,
}
```

To skip quoting, run at the document level:

```python
result = r3trace.run(
    "Which supplier missed the most delivery windows?",
    docs,
    evidence_level="document",
)
```

R3Trace then doesn't ask the model for quotes, so the provenance lists only
documents (`result.provenance["relevant_trail"]["documents"]`), not their
sentences.

#### Re-use Representation

To ask another question without repeating the earlier processing, use
`r3trace.ask`:

```python
other = r3trace.ask(result, "Which supplier delivered on time most often?")
print(other)
```

This reuses the information organized during the first run and only
repeats the final reasoning step. The follow-up is told the question the
representation was built for, and when the representation doesn't cover the
new question, the answer says so and advises starting a new run for this
question.

#### Resume a Run

If a run fails or is stopped partway, for example by a rate limit or a lost
connection, `r3trace.resume` carries it on from where it was, in the same folder.
Give it the run's folder (the error names it) and the same documents:

```python
result = r3trace.resume("logs/20261105T173546Z_bb4f0c37", docs)
```

It checks that the documents are the run's, reuses each result the run had
saved, document by document, and computes only what is missing, then the final
reasoning step.

#### Provenance

`result.provenance` has three parts: the relevant trail, the claims, and the
evidence trail.

`result.provenance["relevant_trail"]` is the answer's citations traced back.
`cited` holds what the answer cites: the IDs of relevance summaries
(`summary_ids`) and of documents whose parsed records it used (`parse_ids`).
`documents` lists the documents behind those summaries, directly or through the
parsed records it cites, each with its `document` ID and `name`.

Its `quotes` list the sentences the answer is based on. Each has the
document's `name`, `text` as the AI model quoted it, and
`document_text`, the document's own words, from its `start` to its `end`
character in that document. The two differ when the model changed the
wording. `match` says how the sentence was found: `exact`, `normalized`
(only spacing, case, quotation marks, dashes or markup differ), `elided` (the
model wrote `...` for words it left out) or `fuzzy` (some words differ), and a
`fuzzy` one has a `score` out of 100:

```python
quote = result.provenance["relevant_trail"]["quotes"][0]
print(quote["name"], quote["match"], quote["score"])  # q3/ardent.pdf fuzzy 94.1
print(quote["text"])  # Ardent missed 8 delivery windows, mainly in August.
print(quote["document_text"])  # Ardent missed 8 delivery windows, mostly in August.
```

With `evidence_level="document"`, `quotes` is empty.

`result.provenance["claims"]` splits the answer into its claims (each
sentence, clause, list item or table row), then links each one to the quotes
that directly support it. Each claim has its `text`, from its `start` to its
`end` character in `result.answer`, the `documents` behind it by ID, and the
`quotes` behind it, each by its `document`, `start` and `end`, as in the
relevant trail's `quotes`:

```python
for claim in result.provenance["claims"]:
    print(claim["text"], claim["documents"])
```

Finding the claims takes one more call to the AI model, after the answer, and
linking them one call per claim, made in parallel. With
`evidence_level="document"`, the one call does both, and a claim lists only its
documents. To skip these calls, pass `claims=False`.

`result.provenance["evidence_trail"]` is the part of the relevant trail the
claims rest on: the `documents` and `quotes` they cite, in the same form. When
no claim cites anything, for example with `claims=False`, it is the whole
relevant trail. Its `from` says which: `"claims"` or `"trail"`.

```python
evidence = result.provenance["evidence_trail"]
print(evidence["from"], [document["name"] for document in evidence["documents"]])
```

[`examples/provenance.ipynb`](https://github.com/michaeltheologitis/r3trace/blob/main/examples/provenance.ipynb)
shows the rest of the provenance.

## Notebooks

The examples use five short memos, with the information spread across them
so no single document contains the complete answer:

- [`examples/quickstart.ipynb`](https://github.com/michaeltheologitis/r3trace/blob/main/examples/quickstart.ipynb) — a complete example of using R3Trace.
- [`examples/provenance.ipynb`](https://github.com/michaeltheologitis/r3trace/blob/main/examples/provenance.ipynb) — checking the original sentences, summaries, and records behind an answer.
- [`examples/options.ipynb`](https://github.com/michaeltheologitis/r3trace/blob/main/examples/options.ipynb) — configuring models, summary rounds, reasoning, generation settings, custom connections, and saved files.
- [`examples/vllm.ipynb`](https://github.com/michaeltheologitis/r3trace/blob/main/examples/vllm.ipynb) — using an AI model hosted on your own vLLM server.

## Output

`r3trace.run(...)` returns the answer and the information created during the run:

```python
result.answer  # Final answer
result.relevant_context  # Relevant text found in the documents
result.structured_context  # Information extracted and organized from the documents
result.provenance  # What the answer is based on (see Provenance above)
result.run_dir  # Folder where this run's files are saved
result.skipped  # What the run skipped, and why
```

When the AI model's reply for one document stays unusable after its retries
(cut off at its output limit, not fitting the requested format, or empty),
the run skips that document's relevance note or parsed records and carries on
rather than failing. `result.skipped` lists each skip, `r3trace run` prints a
line about them after the answer, and the run folder's `skipped.json` has
the details.

## Run artifacts

Every run saves its results and processing records in a folder under `./logs`.

```text
logs/<timestamp>_<hex>/          <- result.run_dir
├── ids.json                     <- each document's ID
├── names.json                   <- each document's filename
├── documents.json               <- each document's SHA-256 (UTF-8, lone surrogates passed through)
├── events.jsonl                 <- when each processing step started and finished
├── skipped.json                 <- notes and parses skipped, and why
├── splits.json                  <- how documents were split, if necessary
├── relevance/
│   ├── result.json              <- relevant text and supporting quotes
│   └── calls.json               <- AI requests made during relevance checking
├── structuring/
│   ├── schema/
│   │   ├── result.json          <- structure created for organizing information
│   │   ├── calls.json           <- AI requests
│   │   └── transcript.yaml      <- record of the process
│   └── parsing/
│       ├── result.json          <- information extracted from documents
│       └── calls.json           <- AI requests
├── reasoning/
│   ├── result.json              <- final answer
│   ├── calls.json               <- AI requests
│   └── transcript.yaml          <- record of the reasoning process
├── claims/
│   ├── result.json              <- the answer's claims and its evidence trail
│   ├── calls.json               <- AI requests
│   └── transcript.yaml          <- record of the request
└── asks/<folder>/               <- saved results for each additional question
```

## Evaluation

For benchmark results, comparisons with other methods, and evaluation code,
see [r3con-evaluation](https://github.com/michaeltheologitis/r3con-evaluation).

## Acknowledgments

R3Trace extends the method of [R3Con](https://github.com/michaeltheologitis/r3con)
([arXiv:2609.27173](https://arxiv.org/abs/2609.27173)).

## License

MIT — see [LICENSE](https://github.com/michaeltheologitis/r3trace/blob/main/LICENSE).

`src/r3trace/runtime/python_executor.py` includes modified code from
[smolagents](https://github.com/huggingface/smolagents), licensed under
Apache-2.0 and © HuggingFace Inc.

See [THIRD-PARTY-NOTICES](https://github.com/michaeltheologitis/r3trace/blob/main/THIRD-PARTY-NOTICES).
