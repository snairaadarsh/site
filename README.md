# Site Assistant (Streamlit)

An AI assistant that works on **any website**, with nothing hardcoded per site. Paste a site's address, and it:

1. **Understands the site.** It crawls the site's pages (same site only, `robots.txt` respected) and maps the navigation menus, page sections, tables, forms and their fields, and every link with where it sits on the page.
2. **Answers from the site's own content.** It searches the crawled pages and re-reads the live page before quoting details. Answers link to their sources, and it says so when the site doesn't cover something.
3. **Shows where and how.** It works out the click path from the home page ("In the top navigation, click 'Pay a Bill', then…") and turns tasks into step-by-step guide cards, with a link to the page for each step.

## Deploy on Streamlit Community Cloud

1. Push this folder to a GitHub repository. These files go in it:
   ```
   app.py  agent.py  crawler.py  search.py  requirements.txt  README.md  .gitignore
   .streamlit/config.toml  .streamlit/secrets.toml.example  tests/
   ```
   Do not commit `.streamlit/secrets.toml`, `.venv/` or `.env`. The `.gitignore` already excludes them.
2. On https://share.streamlit.io choose **Create app → Deploy a public app from GitHub**. Then pick the repository and branch, and set **Main file path** to `app.py`.
3. Open **Advanced settings → Secrets** (or, after deploying, **App settings → Secrets**) and paste:
   ```toml
   LLM_API_KEY = "sk-or-v1-..."
   LLM_MODEL = "nvidia/nemotron-3.5-super-vl:free"
   # APP_PASSWORD = "something"   # optional: stops strangers using up your free quota
   ```
4. Click **Deploy**.

Any OpenAI-compatible API works. Set `LLM_BASE_URL` (default `https://openrouter.ai/api/v1`) and `LLM_MODEL`. The model must support tool calling.

## Run locally

```bash
python -m venv .venv
.venv\Scripts\activate            # macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
copy .streamlit\secrets.toml.example .streamlit\secrets.toml   # then put your key in it
streamlit run app.py
```

Local-only options in `secrets.toml`:
- `ALLOW_PRIVATE_URLS = "true"` lets you scan `localhost` sites. It's blocked by default so a public deployment can't be used to probe private networks.
- `LLM_BASE_URL = "http://localhost:11434/v1"` with `LLM_MODEL = "qwen3.5:4b"` and `LLM_API_KEY = "ollama"` uses a local Ollama model.

## Tests

```bash
python -m unittest discover -s tests -t .
```

## Files

| File | What it does |
|---|---|
| `app.py` | Streamlit UI: scan a site, chat, guide cards, site map tab |
| `agent.py` | Tool-calling loop and system prompt (grounding rules) |
| `crawler.py` | Crawler, page extraction, click-path finder, private-address protection |
| `search.py` | BM25 search over page sections |

## Limits

- **Free models are rate limited.** OpenRouter's free tier allows about 20 requests a minute and 50 a day (1,000 a day after a $10 top-up). One question uses 2–6 requests.
- **It can't click or type for you.** A Streamlit page can't control another website, so the assistant tells you where to click instead.
- **Some sites won't scan well.** Pages built entirely by JavaScript, or behind a login, can't be crawled. Some sites also block bots.
- **Scans are cached for an hour** per URL and page count.
