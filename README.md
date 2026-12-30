# RepoLens

An AI teammate for GitHub. RepoLens reads a repository's git history and code to show risky files, who has worked on them, and what tends to change together. It can also review diffs, triage issues and answer questions about the code.

## Setup

You need Python 3 (tested with 3.12) and git. Keep the folder name `repolens`: Python imports it as a package.

```bash
git clone https://github.com/SaiThirmal/repolens.git
python3 -m venv repolens/.venv
repolens/.venv/bin/pip install -r repolens/requirements.txt
```

## Run the dashboard

Run this from the folder that **contains** `repolens`, not from inside it:

```bash
repolens/.venv/bin/python -m repolens.cli serve
```

Open http://127.0.0.1:8080 and add a GitHub repository, such as `pallets/flask`. Press `Ctrl+C` to stop.

To open a local git repository at startup, add `--repo /full/path/to/repo`. Use `--port` to change the port.

## Command line

```bash
repolens/.venv/bin/python -m repolens.cli --help
```

| Command | What it does |
| --- | --- |
| `ingest` | Read a repository's git history into the database |
| `hotspots` | List the riskiest files (run `ingest` first) |
| `review` | Review a diff or a GitHub pull request |
| `ask` | Ask a question about a local repository |

## Configuration

Settings are environment variables. You can run the dashboard on your own computer without any of these. Without a model key, RepoLens uses fixed rules, code search and git statistics, with no AI-written answers.

| Variable | Purpose |
| --- | --- |
| `ANTHROPIC_API_KEY`, `GEMINI_API_KEY` or `GROQ_API_KEY` | Use that provider's model |
| `REPOLENS_LLM_PROVIDER` | Choose the provider: `anthropic`, `gemini`, `groq`, `openrouter`, `openai` or `ollama` |
| `REPOLENS_MODEL` | Override the default model (required for `openrouter` and `openai`) |
| `GITHUB_TOKEN` | Access the GitHub API, for example to review pull requests |

AI providers have not been tested with real keys yet. Run `llm-check` to test yours:

```bash
repolens/.venv/bin/python -m repolens.cli llm-check
```

See `config.py` for the rest. Never commit keys to the repository.
