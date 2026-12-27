"""Site Assistant — Streamlit app.

Paste any website's URL; the app crawls it, then answers questions grounded in that site's own
pages and shows exactly where and how to do things there (click paths, step-by-step guides).
Run locally:  streamlit run app.py
"""
from __future__ import annotations

import os
from urllib.parse import urlparse

import streamlit as st

import crawler
from agent import Assistant, friendly_error

st.set_page_config(page_title="Site Assistant", page_icon="🧭", layout="wide")


def setting(name: str, default: str | None = None) -> str | None:
    """Read from Streamlit secrets (Streamlit Cloud) first, then environment variables."""
    try:
        if name in st.secrets:
            return str(st.secrets[name])
    except Exception:  # no secrets file locally
        pass
    return os.environ.get(name, default)


BASE_URL = setting("LLM_BASE_URL", "https://openrouter.ai/api/v1")
API_KEY = setting("LLM_API_KEY") or setting("OPENROUTER_API_KEY")
MODEL = setting("LLM_MODEL", "nvidia/nemotron-3.5-super-vl:free")
ALLOW_PRIVATE = (setting("ALLOW_PRIVATE_URLS", "false") or "").lower() in ("1", "true", "yes")
APP_PASSWORD = setting("APP_PASSWORD")

ss = st.session_state
ss.setdefault("site", None)
ss.setdefault("history", [])  # model-format messages
ss.setdefault("chat", [])  # what the UI renders

# ---------------------------------------------------------------- optional password gate
if APP_PASSWORD and not ss.get("unlocked"):
    st.title("🧭 Site Assistant")
    pw = st.text_input("Password", type="password")
    if pw:
        if pw == APP_PASSWORD:
            ss.unlocked = True
            st.rerun()
        st.error("Wrong password.")
    st.stop()


@st.cache_data(ttl=3600, max_entries=20, show_spinner=False)
def crawl_cached(url: str, max_pages: int, allow_private: bool, _progress=None) -> dict:
    return crawler.crawl(url, max_pages=max_pages, allow_private=allow_private, progress=_progress)


def render_turn(m: dict) -> None:
    if m.get("text"):
        st.markdown(m["text"])
    for g in m.get("guides", []):
        with st.container(border=True):
            st.markdown(f"**🧭 {g['title']}**")
            for i, s in enumerate(g["steps"], 1):
                link = f" — [open page ↗]({s['url']})" if s.get("url") else ""
                st.markdown(f"**{i}.** {s['instruction']}{link}")
    if m.get("sources"):
        st.caption("Sources: " + " · ".join(f"[{urlparse(u).path or '/'}]({u})" for u in m["sources"]))
    if m.get("steps"):
        with st.expander("What I checked", expanded=False):
            for s in m["steps"]:
                st.markdown(f"- {s}")


# ---------------------------------------------------------------- sidebar: choose a site
with st.sidebar:
    st.header("🧭 Site Assistant")
    url = st.text_input("Website URL", placeholder="https://www.example.com", value=ss.site["start_url"] if ss.site else "")
    max_pages = st.slider("Pages to scan", 5, 100, 40, help="More pages = better answers, slower scan.")
    if st.button("Analyze website", type="primary", width="stretch", disabled=not url):
        bar = st.progress(0.0, text="Starting…")
        try:
            site = crawl_cached(url.strip(), max_pages, ALLOW_PRIVATE,
                                _progress=lambda n, total, title: bar.progress(min(n / total, 1.0), text=f"{n} pages · {title[:40]}"))
            ss.site, ss.history, ss.chat = site, [], []
            ss.assistant = None
            bar.empty()
        except crawler.CrawlError as e:
            bar.empty()
            st.error(str(e))
        except Exception as e:
            bar.empty()
            st.error(f"Couldn't scan that site: {e}")

    if ss.site:
        pages = ss.site["pages"].values()
        c1, c2 = st.columns(2)
        c1.metric("Pages", len(ss.site["pages"]))
        c2.metric("Forms", sum(len(p["forms"]) for p in pages))
        st.caption(f"Scanned {ss.site['crawled_at']}")
        if st.button("New chat", width="stretch"):
            ss.history, ss.chat = [], []
            st.rerun()

    st.divider()
    st.caption(f"Model: `{MODEL}`")
    if not API_KEY:
        st.warning("No API key configured. Add `LLM_API_KEY` to the app's secrets.")

# ---------------------------------------------------------------- main area
if not ss.site:
    st.title("Ask any website for help")
    st.markdown(
        "Paste a website's address in the sidebar and click **Analyze website**. The assistant reads the site, "
        "then answers your questions **using only that site's own pages**, tells you **exactly where to click**, "
        "and gives **step-by-step guides** for tasks.\n\n"
        "**Good questions to try:** *How do I contact support?* · *Where do I find the pricing?* · "
        "*Walk me through signing up* · *What's the return policy?*"
    )
    with st.expander("How it works"):
        st.markdown(
            "1. **Understands the site:** crawls pages (respecting robots.txt), mapping navigation menus, sections, forms and links.\n"
            "2. **Finds accurate answers:** searches the crawled content and re-reads the live page before quoting details, with links to sources.\n"
            "3. **Shows the way:** works out the click path from the home page and turns tasks into step-by-step guides."
        )
    st.stop()

if not API_KEY:
    st.error("This app needs an API key. Add `LLM_API_KEY` in Streamlit Cloud → App settings → Secrets.")
    st.stop()

if not ss.get("assistant"):
    ss.assistant = Assistant(ss.site, base_url=BASE_URL, api_key=API_KEY, model=MODEL, allow_private=ALLOW_PRIVATE)

home = ss.site["pages"][ss.site["start_url"]]
st.title(home["title"][:80])
st.caption(ss.site["start_url"])

chat_tab, map_tab = st.tabs(["💬 Assistant", "🗺️ Site map"])

with map_tab:
    for nav in home["navigation"][:4]:
        st.markdown(f"**{nav['label']}:** " + " · ".join(f"[{l['text']}]({l['href']})" for l in nav["links"][:30]))
    rows = [{"Page": urlparse(p["url"]).path + (f"?{urlparse(p['url']).query}" if urlparse(p["url"]).query else ""),
             "Title": p["title"], "Forms": ", ".join(f["name"] for f in p["forms"])} for p in sorted(ss.site["pages"].values(), key=lambda p: p["url"])]
    st.dataframe(rows, width="stretch", hide_index=True)

with chat_tab:
    if not ss.chat:
        st.info("Ask a question about this website, or pick one below.")
        cols = st.columns(3)
        for col, q in zip(cols, ["What can I do on this site?", "How do I contact them?", "Give me a quick tour of the main sections"]):
            if col.button(q, width="stretch"):
                ss.pending = q
                st.rerun()
    for m in ss.chat:
        with st.chat_message(m["role"]):
            render_turn(m) if m["role"] == "assistant" else st.markdown(m["text"])

prompt = st.chat_input("Ask about this website…")
prompt = prompt or ss.pop("pending", None)
if prompt:
    with chat_tab:
        with st.chat_message("user"):
            st.markdown(prompt)
        with st.chat_message("assistant"):
            status = st.status("Looking through the site…", expanded=False)
            try:
                turn, history = ss.assistant.answer(ss.history, prompt, on_step=lambda s: status.write(s))
                status.update(label="Done", state="complete")
                m = {"role": "assistant", "text": turn.text, "guides": turn.guides, "sources": turn.sources, "steps": turn.steps}
                render_turn(m)
                ss.history = history
                ss.chat += [{"role": "user", "text": prompt}, m]
                st.rerun()  # redraw from saved chat (clears the starter suggestions)
            except Exception as e:
                status.update(label="Failed", state="error")
                st.error(friendly_error(e))
