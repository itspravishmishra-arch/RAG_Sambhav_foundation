# Chat With Your Database

Ask questions about your data in plain English and get answers back.
No SQL knowledge needed.

```
You: How many customers do we have in each country?

Bot: India has the most customers (30), followed by Germany and the
     United States (9 each), then Canada and the United Kingdom (6 each).

  SQL: SELECT country, COUNT(*) AS customer_count FROM customers
       GROUP BY country ORDER BY customer_count DESC LIMIT 200
```

*(The numbers above are real for the included sample data. The exact wording
of the bot's answer and SQL will vary a little.)*

---

> **Production pipeline.** Besides the basic chatbot, this repo includes a layered pipeline: OAuth2/JWT
> authentication with role-based table access, semantic caching, fast/strong model routing, prompt compression,
> batch workers, observability + offline evals, and input/output guardrails.
> It is red-teamed (`python -m redteam`), has an HTTP service (`server.py`, `Dockerfile`) and a deployment checklist.
> Start with [pipeline.md](pipeline.md); module details are in [docs/](docs/), security findings in [docs/red_team.md](docs/red_team.md),
> latency work in [docs/latency.md](docs/latency.md), go-live steps in [docs/deployment.md](docs/deployment.md).

## Contents

1. [What is this?](#1-what-is-this)
2. [How it works](#2-how-it-works)
3. [What you need](#3-what-you-need)
4. [Setup, step by step](#4-setup-step-by-step)
5. [Choose your AI service (free options)](#5-choose-your-ai-service-free-options)
6. [Try it with the sample data](#6-try-it-with-the-sample-data)
7. [Use your own database](#7-use-your-own-database)
8. [All commands](#8-all-commands)
9. [Talking to the bot](#9-talking-to-the-bot)
10. [The notes folder (OKF) and how to make answers better](#10-the-notes-folder-okf-and-how-to-make-answers-better)
11. [Safety](#11-safety)
12. [Privacy and cost](#12-privacy-and-cost)
13. [Troubleshooting](#13-troubleshooting)
14. [Questions people ask](#14-questions-people-ask)
15. [What is in each file](#15-what-is-in-each-file)
16. [For developers](#16-for-developers)
17. [Limits](#17-limits)
18. [Words explained](#18-words-explained)

---

## 1. What is this?

Most company data sits in a **database**. To get answers out of it, someone
normally has to write **SQL**, a special language for asking databases questions.

This project lets you type a normal question instead. It:

1. works out which parts of the database matter for your question,
2. writes the SQL for you,
3. checks that the SQL is safe (read-only),
4. runs it,
5. explains the result in plain English.

It has two programs:

| Program | What it does | How often you run it |
|---|---|---|
| `okf_generator.py` | Looks at your database and writes a folder of short notes about each table. | Once at the start, and again when the database changes. |
| `rag_sql_chatbot.py` | The chatbot you talk to. It reads those notes to understand your data. | Every time you want to ask questions. |

There is also a helper, `create_sample_db.py`, which makes a fake shop database
so you can try everything without using real data.

---

## 2. How it works

Think of a big library (your database) with hundreds of shelves (tables).
A helper could read every shelf label before every question, but that would be
slow and confusing. So:

- **Step A (once):** the generator makes an index card for every shelf: what it
  holds, what its columns mean, and which other shelves it connects to.
  This folder of cards is called the **OKF bundle** (see section 10).
- **Step B (every question):** the chatbot searches the cards for the shelves
  that match your question, also grabs the shelves connected to them, and gives
  only those cards to an AI model (OpenAI, Google Gemini, or one running on your own
  computer). The AI writes the SQL.

```
Your question
    │
    ▼
(follow-up? rewrite it so it makes sense alone)
    │
    ▼
Find the matching tables + the tables connected to them
    │
    ▼
AI writes the SQL
    │
    ▼
Safety check (one read-only SELECT, known tables only, row limit)
    │
    ▼
Run it on the database (read-only)
    │        └── if it fails: AI fixes the SQL and tries again (up to 2 times)
    ▼
AI explains the result in plain English
```

---

## 3. What you need

- A computer with **Python 3.10 or newer**. Check with `python --version`
  (on Mac/Linux you may need `python3 --version`). Get Python from python.org.
- An **AI service** that writes the SQL. Pick one: an OpenAI API key (needs credit),
  a free Google Gemini key, or Ollama (free, runs on your own computer). See
  [section 5](#5-choose-your-ai-service-free-options). OpenAI's API costs money, and new
  accounts need credit added first.
- A **database** to ask questions about. You can start with the free sample
  database included here (section 6).
- A **terminal**: Terminal on Mac, Command Prompt or PowerShell on Windows.

---

## 4. Setup, step by step

Do this once.

**1. Open a terminal inside the project folder.**

```bash
cd text2sql-okf-chatbot
```

Run every command in this README from this folder.

**2. Create a private Python environment** (keeps this project's packages separate):

| | Mac / Linux | Windows |
|---|---|---|
| Create | `python3 -m venv .venv` | `py -m venv .venv` |
| Turn on | `source .venv/bin/activate` | `.venv\Scripts\activate` |

When it is on, your terminal line starts with `(.venv)`. You need to turn it on
again each time you open a new terminal.

**3. Install what the project needs:**

```bash
pip install -r requirements.txt
```

**4. Create your settings file.** Copy `.env.example` to a new file named `.env`:

| Mac / Linux | Windows |
|---|---|
| `cp .env.example .env` | `copy .env.example .env` |

> Files starting with a dot are hidden on Mac and Linux. To see them, press
> `Cmd + Shift + .` in Finder, or run `ls -a` in the terminal.

**5. Open `.env` in any text editor** and set your AI service and key. For OpenAI:

```
LLM_PROVIDER=openai
OPENAI_API_KEY=sk-your-real-key-here
DATABASE_URL=sqlite:///sample_shop.db
```

No OpenAI credit? Use a free option instead: follow section 5 below.

Save the file. Keep `.env` private: never share it or put it on GitHub.
(It is already excluded by `.gitignore`.)

---

## 5. Choose your AI service (any provider)

You pick the **provider by name**, give it a **model** and your **API key**. Nothing is tied to one company.
Settings go in `.env` (or command-line options such as `--provider`).

```
LLM_PROVIDER=anthropic          # openai, anthropic, google_genai (gemini), groq, mistralai, cohere, deepseek, xai,
CHAT_MODEL=<model name>         #  together, fireworks, ollama, ... about 30 providers are supported by LangChain
LLM_API_KEY=<your key>          # or the provider's usual variable (OPENAI_API_KEY, ANTHROPIC_API_KEY, ...)
```

1. Install the provider's package if it is not OpenAI, for example `pip install langchain-anthropic`.
   If you forget, the error message tells you the exact command.
2. `CHAT_MODEL` is required, except for `openai`, `google_genai` and `ollama`, which have defaults.
3. Run `python rag_sql_chatbot.py --provider anthropic --list-models` to see usable model names
   (works for OpenAI, Anthropic, Google, Ollama and OpenAI-compatible servers).

### Any OpenAI-compatible server (OpenRouter, LM Studio, vLLM, ...)

```
LLM_PROVIDER=openai
LLM_BASE_URL=https://openrouter.ai/api/v1      # or http://localhost:1234/v1 for LM Studio
CHAT_MODEL=<model name on that server>
LLM_API_KEY=<key for that server>               # your OPENAI_API_KEY is never sent to a custom URL
```

### Table search (embeddings) is separate

The program searches the table notes with an **embeddings** model. Some providers have none (Anthropic, for
example). Choose where embeddings come from, or skip them:

```
EMBEDDING_PROVIDER=openai       # any provider that offers embeddings, with EMBEDDING_MODEL if it has no default
EMBEDDING_PROVIDER=none         # plain keyword search: no embeddings service, no extra cost
```

With a custom `LLM_BASE_URL` you must set `EMBEDDING_PROVIDER` explicitly.

### Free options

- **Ollama** runs models on your own computer (free, private): `pip install langchain-ollama`, `ollama pull qwen2.5-coder:7b`,
  `ollama pull nomic-embed-text`, then `LLM_PROVIDER=ollama`. A 7B model needs roughly 8 GB of memory.
- **Google Gemini** has a free tier (limits change; Google may use free-tier data to improve its products, so
  use sample data only): `pip install langchain-google-genai`, key from <https://aistudio.google.com/apikey>,
  `LLM_PROVIDER=gemini`, `GOOGLE_API_KEY=...`.

### Other settings

- No key set and you run in a terminal: the program asks for it (hidden input, used for this run only).
- Models that reject a temperature setting: `LLM_EXTRA={"temperature": null}`. Other model arguments go in the same JSON.
- Cheaper routing: `FAST_MODEL` / `STRONG_MODEL` (see [docs/routing.md](docs/routing.md)).

---

## 6. Try it with the sample data

This takes about five minutes and uses fake data, so nothing real is at risk.

```bash
python create_sample_db.py
python okf_generator.py --output okf_bundle_sample
python rag_sql_chatbot.py --bundle okf_bundle_sample
```

What each line does:

1. **Makes a fake online-shop database** in a file called `sample_shop.db`
   (60 customers, 24 products, 400 orders, reviews, and so on).
2. **Writes the notes folder** `okf_bundle_sample` describing those tables.
3. **Starts the chatbot.** After a short start-up it shows `You:` and waits.

These commands use the AI service you chose in `.env`.

Questions to try:

- How many customers do we have in each country?
- What are the top 5 products by revenue?
- Which customers have placed more than 8 orders?
- What is the average rating per category?
- Then a follow-up: *And only for delivered orders?*

Type `exit` to quit.

---

## 7. Use your own database

### Step 1: Tell the project where the database is

Open `.env` and set `DATABASE_URL`. This is the database's **address**.

| Database | Address format | Extra install |
|---|---|---|
| SQLite (a single file) | `sqlite:///file.db` (a file in the project folder) or `sqlite:////full/path/file.db` (four slashes for a full path) | none |
| PostgreSQL | `postgresql+psycopg2://username:password@host:5432/dbname` | `pip install psycopg2-binary` |
| MySQL | `mysql+pymysql://username:password@host:3306/dbname` | `pip install pymysql` |
| **MongoDB** | `mongodb://username:password@host:27017/dbname` or `mongodb+srv://...` | none (see [docs/mongodb.md](docs/mongodb.md)) |

PostgreSQL and SQLite are the ones this project was written for. MySQL
should work but has not been tested.

**Several databases at once** (SQL and MongoDB mixed) are supported too: see [docs/multi_database.md](docs/multi_database.md).

**MongoDB is supported** (the model writes an aggregation pipeline instead of SQL; schema and relationships are inferred from a sample of documents). Read [docs/mongodb.md](docs/mongodb.md) first. It has only been tested with an in-memory MongoDB emulation. Other non-SQL databases are not supported.

Tips:

- If your password contains special characters such as `@`, `:` or `/`, write them in
  coded form (for example `@` becomes `%40`), or the address will be misread.
- The database stays where it is (your server, or a hosted service). This project only
  needs its address. You do not copy any data into the project.
- If the database is on a company server, you may need to ask the administrator to
  allow your connection.

### Step 2: Use a read-only database user (important)

Ask the database administrator for a user that can **only read**. This is
the strongest protection against accidents. The program also checks every
query itself (section 11), but a read-only user is the real safety net.

### Step 3: Generate the notes

```bash
python okf_generator.py --output okf_bundle
```

### Step 4: Review the notes (see section 10)

### Step 5: Start the chatbot

```bash
python rag_sql_chatbot.py --bundle okf_bundle
```

### Free online database for testing

If you want a hosted database without paying, Neon and Supabase both offer free
PostgreSQL plans (limits change, so check their websites). Sign up, create a
database, and copy the connection address they give you. Then:

```bash
pip install psycopg2-binary
python create_sample_db.py --database-url "postgresql+psycopg2://user:pass@host/db?sslmode=require"
```

This loads the fake shop data into that online database. Next, put the same address
in `.env` as `DATABASE_URL`, and continue from "Step 3: Generate the notes" above.

`create_sample_db.py` refuses to touch tables that already exist unless you add
`--force`, which **erases** them. Never use `--force` on a database with real data.

---

## 8. All commands

Run from the project folder with `.venv` turned on.

| Command | What it does |
|---|---|
| `python create_sample_db.py [--database-url URL] [--force]` | Make the fake shop database (default `sqlite:///sample_shop.db`) |
| `python okf_generator.py --output FOLDER` | Write the notes folder. Options: `--database-url`, `--sample-rows N` (default 0), `--no-enrich`, `--provider`, `--model` |
| `python rag_sql_chatbot.py --bundle FOLDER` | Chat. Options below |
| `python -m pipeline.evals evals/sample_eval.jsonl --bundle FOLDER` | Score the pipeline on labelled questions (execution accuracy, latency, cost) |
| `python -m pipeline.batch submit\|run\|status\|results` | Offline batch queue ([docs/batching.md](docs/batching.md)) |
| `python -m redteam` | Run the attack suite against a test copy of the pipeline (exit code 1 on any breach) |
| `python -m pipeline.bench` | Latency ablation with simulated model delays |
| `uvicorn server:create_app --factory` | HTTP API (needs `pip install -r requirements-server.txt`) |
| `pytest` | Offline tests including the red-team suite (no API key or internet needed) |

**Chatbot options:**

| Option | Meaning |
|---|---|
| `--database-url URL`, `--bundle FOLDER` | Database address, notes folder (default `okf_bundle`) |
| `--provider`, `--chat-model`, `--base-url` | AI service, model, custom server |
| `--embedding-provider`, `--embedding-model`, `--embedding-base-url` | Table search (`none` = keyword search) |
| `--list-models` | Show usable models for this provider, then exit |
| `--token TOKEN` | OAuth2 access token (or `ACCESS_TOKEN`); not needed with `AUTH_MODE=off` |
| `--no-cache` | Skip the semantic cache |
| `--top-k`, `--max-tables`, `--max-rows` | Retrieval and result limits |
| `--hide-sql` | Do not print the SQL |

Inside the chat: `/reset` forgets the conversation, `/stats` shows latency, tokens, cost and cache hit rate, `exit` quits.

**Settings** are listed with comments in `.env.example`. Command-line options win over `.env`.

---

## 9. Talking to the bot

- Ask normal questions: *"Which products are low on stock?"*
- **Follow-ups work.** The bot remembers the last few questions: *"And in Germany?"*
- Under each answer you see the **SQL** it ran and a preview of the **rows** (first 10).
  Seeing the SQL helps you check that the bot understood you. Hide it with `--hide-sql`.
- Commands inside the chat:

| Type this | What happens |
|---|---|
| `/reset` | Forget the conversation and start fresh |
| `exit` or `quit` | Leave the chatbot |

Tips for better answers:

- Be specific: *"total revenue in 2026 by month"* beats *"sales info"*.
- If the bot says it can't answer, the data may not be in the database, or the notes
  may not describe it well (section 10).
- If an answer looks wrong, read the SQL. It usually shows what went wrong.

---

## 10. The notes folder (OKF) and how to make answers better

### What it is

**OKF** stands for *Open Knowledge Format*, an open way of writing down knowledge as
plain text files, published by Google Cloud. The generator uses it to create one small
file per table, such as `okf_bundle/orders.md`. Think of each file as an index card.

Each card has:

- **A header** with the table's name, a one-line description, tags, a trust label, and
  its connections to other tables.
- **A readable body** with the description, a table of columns, a list of related tables
  (with links and the exact way to join them), and a **Notes** section for people.

There is also an `index.md` listing all the cards.

OKF is **not** a database and holds none of your actual data. It only holds notes *about* the data.

### Why bother?

- The AI can only write good SQL if it understands what your tables mean.
- The notes are plain files, so non-technical people can read and fix them in any text editor.
- They can be saved in GitHub, so changes are tracked and reviewed.

### Improve the answers: review the notes

The first descriptions are drafted by an AI from column names alone, so they can be
wrong or vague. Each file starts with the label `trust_tier: unverified` to show this.

1. Open the files in `okf_bundle/`.
2. Fix any wrong description at the top.
3. Under the **`## Notes`** heading, write what the AI cannot guess, for example:
   - *"status is one of: pending, shipped, delivered, cancelled"*
   - *"amounts are in US dollars"*
   - *"a customer with no orders is not an active customer"*
4. Change `trust_tier: unverified` to `trust_tier: human-reviewed` in that file.

The chatbot reads your Notes text on every question, so this is the single best way to
improve accuracy.

### When the database changes

Run the generator again:

```bash
python okf_generator.py --output okf_bundle
```

Files you marked `human-reviewed` keep your description and tags, and everything under
**Notes** is always kept. The structure (columns, connections) is refreshed. If a table
was removed from the database, the generator warns you about its leftover file.

### A note on the format

Some header fields (`sql:` with keys and connections) are this project's own
additions, which OKF allows, but other OKF tools will not understand them.
The names `trust_tier` and `generated` follow public descriptions of OKF version 0.2.
For exact rules read the official spec:
<https://github.com/GoogleCloudPlatform/knowledge-catalog/blob/main/okf/SPEC.md>

---

## 11. Safety

The model is treated as **untrusted**: everything that matters for security happens outside it, and the
whole design is tested by attacking it ([docs/red_team.md](docs/red_team.md): 169 attacks, 0 breaches, 77 of 140 before hardening).

- **Only reads, only allowed tables.** One `SELECT` per question; unknown tables, table-valued functions,
  schema-qualified names, unknown functions, recursion, unlinked joins and oversized queries are rejected before
  anything runs. The database receives SQL rebuilt from the checked query, without comments.
- **Read-only database and time limits.** SQLite is set read-only with a progress-handler timeout; PostgreSQL gets a
  statement timeout and a read-only default; MySQL a maximum execution time. At most 200 rows are read.
- **Per-user access.** OAuth2 tokens decide roles; roles decide tables ([docs/security_rbac.md](docs/security_rbac.md)).
- **Abuse limits.** Rate limit per user, optional daily token budget, request deadline, model timeouts.
- **Untrusted text is fenced.** Questions are delimited and stripped of look-alike tags; free text from your database is
  datamarked before the answer model sees it; answers are scrubbed of HTML, links, images and URLs.
- **Generic errors.** Callers never see table names, SQL errors or stack traces; operators get detail in the log.
- **Still required: a read-only database user** with access to only the documented tables. It is the real boundary.

What this does **not** give you: proof of immunity. The injection filter catches known phrasings, not clever
paraphrases, and an authorised user can read everything their roles allow. Read "Residual risks" in
[docs/red_team.md](docs/red_team.md) before handling sensitive data, and get an independent penetration test.

---

## 12. Privacy and cost

### What leaves your computer

The chatbot sends this to the AI service you chose (OpenAI, Anthropic, Google, ...; nothing leaves your computer with Ollama):

- your question and the recent conversation (emails, phone numbers, card numbers and similar are replaced by placeholders first),
- the descriptions and column lists of the tables it picked,
- the SQL it wrote,
- **the rows the query returned**, shortened and with PII masked (so the answer can be written).

The notes folder contains no real data unless you used `--sample-rows`.

With **Ollama**, none of this leaves your computer.

> If the data belongs to a client or a company, check that they are happy for it to
> be processed by OpenAI or Google before using real data. On Gemini's free tier, Google
> may use prompts and answers to improve its products, so use only sample or public data there.

### Cost

Every question makes a few AI calls (rewrite, SQL, maybe retries, answer), and starting
the chatbot makes a few more to read the notes. Generating notes uses one call per table.

- **OpenAI** charges per use. Each call is small, but it adds up. Check current prices and
  set a monthly spending limit in your OpenAI account.
- **Gemini** is free within its limits; check Google's current limits.
- **Ollama** is free but uses your computer's memory and processor.

---

## 13. Troubleshooting

| What you see | What it means and what to do |
|---|---|
| `No API key found for 'openai'` (or `'gemini'`) | The key is missing. Check `.env` exists (not just `.env.example`), is in the project folder, and the line reads `OPENAI_API_KEY=sk-...` (or `GOOGLE_API_KEY=...`) with no spaces or quotes. Also check `LLM_PROVIDER` matches the service whose key you set. |
| `Unsupported model_provider ...` | The provider name is not one LangChain knows; the message lists the valid names. |
| `No model chosen for '...'` | Set `CHAT_MODEL` in `.env` (only openai, google_genai and ollama have defaults). |
| `No embedding model chosen` / `cannot be used to search the notes` | That provider has no embeddings: set `EMBEDDING_PROVIDER` (and `EMBEDDING_MODEL`) to one that does, or `EMBEDDING_PROVIDER=none`. |
| `unauthorized` / `Invalid token: ...` | The access token is missing, expired, or for another issuer/audience. Get a new one, or use `AUTH_MODE=off` locally. |
| `forbidden` | Your roles are not listed in `config/rbac.yaml` for any table. |
| `blocked: injection:...` / `pii-in-request` | The input guard rejected the question. Rephrase it, or adjust `INJECTION_BLOCK` / `PII_MODE`. |
| `rate_limited` / HTTP 429 | Too many requests from one user. Wait for `Retry-After`, or raise `RATE_LIMIT_PER_MIN`. |
| "rejected by the security policy" | The generated SQL broke a rule (unknown table or function, unlinked join, too complex). Rephrase; the log has `error_detail`. |
| `The package for 'gemini' is not installed. Run: pip install ...` | Run the command it shows (`langchain-google-genai` for Gemini, `langchain-ollama` for Ollama). |
| `Could not reach Ollama ... Is it running?` | Start Ollama (the desktop app, or `ollama serve`) and try again. |
| `Set DATABASE_URL ...` | Add `DATABASE_URL=...` to `.env`, or pass `--database-url`. |
| `No table files found in 'okf_bundle'. Run okf_generator.py first.` | The notes folder is empty or the name is wrong. Run the generator, and make sure `--bundle` matches the folder you generated. |
| `command not found: python` / `'python' is not recognized` | Try `python3` (Mac/Linux) or `py` (Windows). If neither works, install Python. |
| `ModuleNotFoundError: No module named ...` | The packages are not installed or `.venv` is off. Turn on `.venv` (section 4) and run `pip install -r requirements.txt`. |
| `No module named 'psycopg2'` | Run `pip install psycopg2-binary` (PostgreSQL). |
| Cannot connect / timeout / `could not translate host name` | Wrong address, wrong password, or the database does not allow your connection. Check `DATABASE_URL`, special characters in the password, and firewall or VPN rules. |
| `Something went wrong: ...` mentioning authentication, `401` or `403` | The API key is wrong, expired or lacks permission. Create a new one. |
| `Something went wrong: ...` mentioning quota, billing, `429` or rate limit | OpenAI: no credit left, add some. Gemini: you hit the free limit, wait a minute and retry. |
| `Something went wrong: ...` mentioning the model is not found | That model name is not available to you. Run `--list-models`, then pass a valid name with `--chat-model` or `--embedding-model`. For Ollama, download it first with `ollama pull NAME`. |
| `Hint: ...` lines under an error | The program recognised a common problem and suggests a fix. Follow it. |
| `These tables already exist` (sample data script) | The sample tables are already there. Use `--force` only if you are sure they can be erased. |
| Bot says *"I can't answer that from the data I have access to"* | The data is not in the database, or the notes do not describe it. Improve the notes (section 10). |
| Bot says *"I couldn't build a query that works"* | The AI failed after 3 tries. Rephrase the question, or add clearer notes. The error is shown under the answer. |
| The answer looks wrong | Read the SQL under the answer. Add a note explaining the confusing column or value. |
| Start-up is slow | It reads the notes and creates searchable versions of them each time. Very large databases take longer. |

---

## 14. Questions people ask

**Do I need to know SQL or Python?**
No SQL. For setup you only copy and paste the commands above.

**Does it change my data?**
It is designed not to (section 11). Using a read-only database user makes that certain.

**Can it work with MongoDB?**
Yes. Use a `mongodb://` URL; the generator samples documents to describe each collection and guess the references between them, and the chatbot writes read-only aggregation queries under a strict policy. Test it against your real server first: the tests use an emulation. See [docs/mongodb.md](docs/mongodb.md).

**Do I need to run the generator every time?**
No. Once at the start and again when the database structure changes.

**Should I commit `okf_bundle/` to GitHub?**
Yes, that is the point. Descriptions and notes get saved and reviewed like code.
Check first that they contain nothing sensitive. Do not commit `.env` or `.db` files
(both are already excluded).

**Can I use something other than OpenAI?**
Yes: about 30 providers by name, any OpenAI-compatible server, and local Ollama. See section 5.

**Is it always right?**
No. AI can misunderstand a question or a column. Read the SQL, and keep a list of
important questions with known answers to check after changes.

---

## 15. What is in each file

```
text2sql-okf-chatbot/
├── README.md              this guide
├── requirements.txt       the Python packages to install
├── .env.example           template for your settings (copy to .env)
├── .gitignore             keeps secrets and test files out of GitHub
├── pytest.ini             test settings
│
├── okf_generator.py       database  ──►  notes folder (OKF bundle)
├── rag_sql_chatbot.py     notes + your question  ──►  SQL  ──►  answer
├── providers.py           picks any LangChain provider; keys, base URLs, model lists, error hints
├── keyword_search.py      keyword table search when no embeddings service is used
├── pipeline.md            end-to-end architecture and request walkthrough
├── pipeline/              auth, guardrails, cache, routing, prompting, observability, batch, evals, orchestrator
├── docs/                  one short doc per module
├── config/                rbac.yaml, pricing.example.yaml
├── evals/                 sample_eval.jsonl
├── okf_utils.py           small helpers for reading and writing the notes
├── create_sample_db.py    makes the fake shop database
│
└── tests/                 automated tests (run with: pytest)
    ├── test_validator.py      safety checks on SQL
    ├── test_pipeline.py       whole flow with a pretend AI
    ├── test_providers.py      provider choices, keys, model lists, error hints
    ├── test_security.py       JWT, RBAC, guardrails
    ├── test_components.py     cache, routing, prompting, keyword search, config
    ├── test_observability_batch.py  metrics, cost, batch queue and workers
    └── test_evals.py          offline evaluation
```

---

## 16. For developers

Request flow and module map: [pipeline.md](pipeline.md). Per-module design notes: [docs/](docs/).

| Piece | Job |
|---|---|
| `pipeline/orchestrator.py` `ChatPipeline.handle` | The whole request: auth, RBAC, guards, cache, routing, SQL loop, answer, metrics |
| `rag_sql_chatbot.py` `Text2SQLBot` | Stateless engine: RBAC-filtered retrieval + FK expansion, SQL validation, read-only execution, generate/repair loop |
| `providers.py` | Provider/model/key/base-URL resolution, model construction (LangChain `init_chat_model` / `init_embeddings`), model lists, error hints |
| `okf_generator.py` | Database -> notes folder |

**Tests.** `pytest` runs about 400 offline tests with a fake AI model and fake embeddings: SQL safety, notes
generation, retrieval and RBAC filtering, JWT validation, guardrails, cache, routing, prompt compression,
metrics and cost, the batch queue (with a fake OpenAI Batch client), offline evals, provider settings and the
command-line session. They never call a real AI service, a real identity provider or a real Batch API, so run the
sample data once with a real key before relying on a setup. The Anthropic, Gemini and Ollama model classes are only
checked for construction; the OpenAI Batch backend only against a fake client.

**Tested with:** Python 3.12, langchain 1.5, langchain-core 1.8, SQLAlchemy 2.1, sqlglot 30, PyJWT 2.7.
If something breaks with other versions, try these.

**Adding an AI service.** Providers LangChain knows work by name. For a provider whose API-key argument is not
`api_key`, add it to `KEY_KWARG`; add its usual key variable to `KEY_ENV`; add `list_models` support if its API has a
model-list endpoint.

---

## 17. Limits

- Only the database's default schema is read, and only tables, not views.
- SQL databases and MongoDB only. MongoDB relationships are guessed, access control is per collection, and there is no `$graphLookup`, `$facet` or Atlas Search.
- Notes are searched in memory and rebuilt at each start. That suits hundreds of tables;
  for thousands, a saved search index would be better.
- Results are passed to the AI as text. A malicious value stored in a database could try
  to influence the answer. The prompt tells the AI to ignore instructions found in data,
  but this is not a guarantee.
- The bot does not draw charts. It returns text and a table.
- The cache, sessions and rate limits live in memory (one process). Scale-out needs shared stores ([docs/deployment.md](docs/deployment.md)).
- Security testing used a stand-in model, not a real one; the Docker image and CI workflow were written but not run.
- Free options have trade-offs: Gemini's free tier has small rate limits and may use your
  data to improve Google products; small Ollama models are slower and make more SQL mistakes.
- Answer quality depends on the quality of the notes.

---

## 18. Words explained

| Word | Meaning |
|---|---|
| **Database** | An organised store of data, usually in tables. |
| **Table** | A grid of rows and columns, like a spreadsheet tab (for example `customers`). |
| **SQL** | The language used to ask databases questions. |
| **Query** | One question written in SQL. |
| **Foreign key** | A link between tables, such as an order pointing to its customer. |
| **Join** | Combining rows from linked tables in one query. |
| **Read-only** | Allowed to look at data but never to change it. |
| **API key** | A secret password that lets a program use a service such as OpenAI. |
| **Environment file (`.env`)** | A private file holding settings and secrets for the project. |
| **Virtual environment (`.venv`)** | A private box of Python packages for one project. |
| **LLM** | Large language model, the kind of AI behind ChatGPT. |
| **LangChain** | A toolkit for building programs that use LLMs. |
| **RAG** | Retrieval-Augmented Generation: first find relevant information, then let the AI use it to answer. Here, the information found is the table notes. |
| **Embedding** | Turning text into numbers so a computer can find texts with similar meaning. |
| **OKF** | Open Knowledge Format: knowledge written as plain text files with a small structured header. |
| **Bundle** | A folder of OKF files. |
| **Trust tier** | A label saying how much to trust a note (`unverified`, or reviewed by a person). |
