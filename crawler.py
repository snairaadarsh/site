"""Generic website crawler + page extractor.

Discovers pages from the start URL, sitemap.xml and in-page links (same site only, robots.txt
respected) and turns each page into a site-agnostic model: title, outline, text sections with
heading paths, tables as rows, navigation menus, links (with where they sit on the page),
forms with their fields, and the footer. Nothing here knows about any particular website.
"""
from __future__ import annotations

import ipaddress
import re
import socket
import time
from concurrent.futures import ThreadPoolExecutor
from urllib import robotparser
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse

import requests
from bs4 import BeautifulSoup, NavigableString

USER_AGENT = "SiteAssistantBot/1.0 (+https://github.com)"
MAX_BYTES = 3_000_000
SKIP_EXT = re.compile(r"\.(pdf|zip|png|jpe?g|gif|webp|svg|ico|mp4|mp3|css|js|json|xml|woff2?|ttf|exe|dmg|docx?|xlsx?)$", re.I)
BLOCKS = ["h1", "h2", "h3", "h4", "h5", "h6", "p", "li", "tr", "dt", "dd", "pre", "blockquote", "address",
          "figcaption", "caption", "summary", "label", "div", "section", "article"]
HEADING = re.compile(r"^h[1-6]$")


class CrawlError(Exception):
    pass


def clean(s: str | None) -> str:
    return re.sub(r"\s+", " ", s or "").strip()


def normalise(href: str | None, base: str | None = None) -> str | None:
    if not href:
        return None
    try:
        u = urlparse(urljoin(base, href) if base else href)
    except ValueError:
        return None
    if u.scheme not in ("http", "https") or not u.netloc:
        return None
    query = urlencode([(k, v) for k, v in parse_qsl(u.query) if not re.match(r"^(utm_|fbclid|gclid)", k, re.I)])
    return urlunparse((u.scheme, u.netloc.lower(), u.path or "/", "", query, ""))


def origin_of(url: str) -> str:
    u = urlparse(url)
    return f"{u.scheme}://{u.netloc.lower()}"


def check_public(url: str, allow_private: bool) -> None:
    """Refuse URLs that resolve to private/loopback addresses (protects the host from SSRF)."""
    if allow_private:
        return
    host = urlparse(url).hostname
    if not host:
        raise CrawlError(f"Invalid URL: {url}")
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror as e:
        raise CrawlError(f"Can't resolve {host}") from e
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        if not ip.is_global:
            raise CrawlError(f"{host} points to a private or local address, which isn't allowed.")


def fetch(url: str, allow_private: bool = False, timeout: int = 15, want_html: bool = True) -> tuple[str, str]:
    """GET a URL, following up to 5 redirects (each hop re-checked). Returns (final_url, text)."""
    session = requests.Session()
    current = url
    for _ in range(6):
        check_public(current, allow_private)
        r = session.get(current, headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml,*/*"},
                        timeout=timeout, allow_redirects=False, stream=True)
        if r.is_redirect or r.status_code in (301, 302, 303, 307, 308):
            nxt = normalise(r.headers.get("location"), current)
            r.close()
            if not nxt:
                raise CrawlError(f"Bad redirect from {current}")
            current = nxt
            continue
        if r.status_code >= 400:
            r.close()
            raise CrawlError(f"HTTP {r.status_code} for {current}")
        ctype = r.headers.get("content-type", "")
        if want_html and "html" not in ctype.lower():
            r.close()
            raise CrawlError(f"Not an HTML page ({ctype or 'unknown type'})")
        body = r.raw.read(MAX_BYTES + 1, decode_content=True)
        r.close()
        enc = r.encoding if "charset" in ctype.lower() else "utf-8"  # requests assumes latin-1 otherwise
        return current, body[:MAX_BYTES].decode(enc, errors="replace")
    raise CrawlError(f"Too many redirects starting at {url}")


# ---------------------------------------------------------------- extraction

def _region(el) -> str:
    for p in el.parents:
        name = getattr(p, "name", None)
        role = p.get("role") if hasattr(p, "get") else None
        if name in ("nav",) or role == "navigation":
            return clean(p.get("aria-label")) or "navigation menu"
        if name == "header" or role == "banner":
            return "top of the page (header)"
        if name == "footer" or role == "contentinfo":
            return "bottom of the page (footer)"
        if name == "aside":
            return "sidebar"
        if name == "form":
            return "form"
    return "page content"


def extract(html: str, url: str) -> dict:
    soup = BeautifulSoup(html, "html.parser")
    for t in soup(["script", "style", "noscript", "svg", "iframe", "template", "canvas"]):
        t.decompose()
    for t in soup.select("[hidden], [aria-hidden=true]"):
        t.decompose()

    title = clean(soup.title.get_text()) if soup.title else ""
    title = title or (clean(soup.h1.get_text()) if soup.h1 else "") or url
    meta = soup.find("meta", attrs={"name": "description"}) or soup.find("meta", attrs={"property": "og:description"})
    description = clean(meta.get("content")) if meta else ""

    # Links in document order, each with the heading it appears under and its page region.
    links, seen, heading = [], set(), ""
    for el in soup.find_all(True):
        if HEADING.match(el.name or ""):
            heading = clean(el.get_text(" "))
        elif el.name == "a" and el.get("href"):
            href = normalise(el["href"], url)
            text = clean(el.get_text(" ")) or clean(el.get("aria-label")) or clean(el.get("title"))
            if not text:
                img = el.find("img", alt=True)
                text = clean(img["alt"]) if img else ""
            if href and text and (href, text) not in seen:
                seen.add((href, text))
                region = _region(el)
                links.append({"text": text[:120], "href": href, "region": region,
                              "section": "" if region != "page content" else heading[:80]})

    navigation = []
    for nav in soup.select('nav, header, [role="navigation"], [role="menubar"]'):
        label = clean(nav.get("aria-label")) or ("Header" if nav.name == "header" else "Navigation")
        items, s = [], set()
        for a in nav.find_all("a", href=True):
            href, text = normalise(a["href"], url), clean(a.get_text(" ")) or clean(a.get("aria-label"))
            if href and text and (href, text) not in s:
                s.add((href, text))
                items.append({"text": text[:80], "href": href})
        if items:
            navigation.append({"label": label, "links": items[:60]})

    forms = []
    for f in soup.find_all("form"):
        fields = []
        for inp in f.find_all(["input", "select", "textarea"]):
            ftype = (inp.get("type") or inp.name).lower()
            if ftype in ("hidden", "submit", "button", "reset", "image"):
                continue
            label = ""
            if inp.get("id"):
                lab = soup.find("label", attrs={"for": inp["id"]})
                label = clean(lab.get_text(" ")) if lab else ""
            if not label and inp.find_parent("label"):
                label = clean(inp.find_parent("label").get_text(" "))
            label = label or clean(inp.get("aria-label")) or clean(inp.get("placeholder")) or clean(inp.get("name"))
            field = {"label": label[:80], "type": ftype, "required": inp.has_attr("required")}
            if inp.name == "select":
                field["options"] = [clean(o.get_text()) for o in inp.find_all("option")][:25]
            fields.append(field)
        btn = f.select_one("button[type=submit], button:not([type]), input[type=submit]")
        submit = clean(btn.get_text(" ") or btn.get("value") or btn.get("aria-label")) if btn else ""
        head = f.find(["h1", "h2", "h3", "legend"])
        name = clean(head.get_text(" ")) if head else clean(f.get("aria-label"))
        if not name and (f.get("role") == "search" or f.select_one("input[type=search]")):
            name = "Search"
        forms.append({"name": name or submit or "Form", "action": normalise(f.get("action") or url, url),
                      "method": (f.get("method") or "get").lower(), "submit": submit, "fields": fields})

    footer = soup.find_all(["footer"]) or soup.select("[role=contentinfo]")
    footer_text = clean(footer[-1].get_text(" ")) if footer else ""

    # Content sections: block text in document order under the current heading path.
    root = soup.find("main") or soup.select_one("[role=main]") or soup.body or soup
    for t in root.select("nav, header, footer, [role=navigation], [role=banner], [role=contentinfo], form[role=search]"):
        t.decompose()
    sections, path, current = [], [], {"heading": title, "path": [title], "text": []}

    def flush():
        text = "\n".join(current["text"]).strip()
        if text:
            sections.append({"heading": current["heading"], "path": current["path"], "text": text})

    for el in root.find_all(BLOCKS):
        if HEADING.match(el.name):
            flush()
            level = int(el.name[1])
            del path[level - 1:]
            path.extend([""] * (level - 1 - len(path)))
            path.append(clean(el.get_text(" ")))
            p = [x for x in path if x]
            current = {"heading": p[-1] if p else title, "path": p or [title], "text": []}
        elif el.name == "tr":
            cells = [clean(c.get_text(" ")) for c in el.find_all(["td", "th"], recursive=False)]
            if any(cells):
                current["text"].append(" | ".join(c for c in cells if c))
        elif el.find(BLOCKS):
            own = clean(" ".join(s for s in el.find_all(string=True, recursive=False) if isinstance(s, NavigableString)))
            if own:
                current["text"].append(own)
        else:
            t = clean(el.get_text(" "))
            if t:
                current["text"].append(f"• {t}" if el.name == "li" else t)
    flush()
    if footer_text:
        sections.append({"heading": "Site footer", "path": ["Site footer"], "text": footer_text[:1500]})

    outline = [("  " * (int(h.name[1]) - 1)) + clean(h.get_text(" ")) for h in soup.find_all(["h1", "h2", "h3"])]
    return {"url": url, "title": title, "description": description, "outline": [o for o in outline if o.strip()][:60],
            "sections": sections, "navigation": navigation, "links": links[:300], "forms": forms,
            "fetched_at": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())}


def fetch_page(url: str, allow_private: bool = False) -> dict:
    final, html = fetch(url, allow_private)
    return extract(html, normalise(final) or url)


def page_to_text(page: dict, max_chars: int = 12000) -> str:
    out = [f"# {page['title']}", f"URL: {page['url']}"]
    if page.get("description"):
        out.append(f"Description: {page['description']}")
    out.append(f"Fetched: {page.get('fetched_at', '')}\n")
    for s in page["sections"]:
        out += [f"## {' › '.join(s['path'])}", s["text"], ""]
    if page["forms"]:
        out.append("## Forms on this page")
        for f in page["forms"]:
            out.append(f"- {f['name']} ({f['method'].upper()} {f['action']})" + (f' — button: "{f["submit"]}"' if f["submit"] else ""))
            for fld in f["fields"]:
                opts = f" options: {', '.join(fld['options'])}" if fld.get("options") else ""
                out.append(f"    • {fld['label']} [{fld['type']}]{' (required)' if fld['required'] else ''}{opts}")
        out.append("")
    out.append("## Links on this page (text → URL, where it is)")
    for l in page["links"][:80]:
        where = l["region"] + (f', under "{l["section"]}"' if l.get("section") else "")
        out.append(f"- {l['text']} → {l['href']} ({where})")
    text = "\n".join(out)
    return text[:max_chars] + ("\n…(truncated)" if len(text) > max_chars else "")


# ---------------------------------------------------------------- crawling

def _robots(origin: str, allow_private: bool) -> tuple[robotparser.RobotFileParser, list[str]]:
    rp = robotparser.RobotFileParser()
    try:
        _, txt = fetch(origin + "/robots.txt", allow_private, timeout=6, want_html=False)
        rp.parse(txt.splitlines())
    except Exception:
        rp.parse([])
    return rp, list(rp.site_maps() or [])


def _sitemap_urls(urls: list[str], origin: str, limit: int, allow_private: bool) -> list[str]:
    found, queue, seen = [], list(urls), set()
    while queue and len(found) < limit and len(seen) < 10:
        sm = queue.pop(0)
        if sm in seen:
            continue
        seen.add(sm)
        try:
            _, xml = fetch(sm, allow_private, timeout=8, want_html=False)
        except Exception:
            continue
        for loc in re.findall(r"<loc>\s*([^<\s]+)\s*</loc>", xml, re.I):
            if re.search(r"\.xml(\.gz)?$", loc, re.I):
                queue.append(loc)
            elif loc.startswith(origin):
                found.append(loc)
    return found[:limit]


def crawl(start_url: str, max_pages: int = 40, allow_private: bool = False, progress=None) -> dict:
    start = normalise(start_url if "://" in start_url else "https://" + start_url)
    if not start:
        raise CrawlError("Please enter a valid http(s) URL.")
    # Resolve the real start (e.g. http → https, bare domain → www) before fixing the origin.
    first = fetch_page(start, allow_private)
    origins = {origin_of(start), origin_of(first["url"])}
    home = first["url"]
    rp, sitemaps = _robots(origin_of(home), allow_private)

    def allowed(u: str | None) -> bool:
        return bool(u) and origin_of(u) in origins and not SKIP_EXT.search(urlparse(u).path) and rp.can_fetch(USER_AGENT, u)

    pages = {home: first}
    seen = {start, home}
    queue = [l["href"] for l in first["links"]] + _sitemap_urls(sitemaps or [origin_of(home) + "/sitemap.xml"], origin_of(home), max_pages, allow_private)

    def one(u):
        try:
            return fetch_page(u, allow_private)
        except Exception:
            return None

    with ThreadPoolExecutor(max_workers=4) as pool:
        while queue and len(pages) < max_pages:
            batch = []
            while queue and len(batch) < 8:
                u = normalise(queue.pop(0))
                if allowed(u) and u not in seen:
                    seen.add(u)
                    batch.append(u)
            for page in pool.map(one, batch):
                if not page or page["url"] in pages or len(pages) >= max_pages:
                    continue
                pages[page["url"]] = page
                queue += [l["href"] for l in page["links"] if l["href"] not in seen]
                if progress:
                    progress(len(pages), max_pages, page["title"])
    return {"start_url": home, "origins": sorted(origins), "pages": pages,
            "crawled_at": time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime())}


def owns(site: dict, url: str) -> bool:
    try:
        return origin_of(url) in site["origins"]
    except Exception:
        return False


def click_path(site: dict, target: str) -> list[dict] | None:
    """Shortest sequence of link clicks from the home page to `target`, preferring menu links."""
    pages, start = site["pages"], site["start_url"]
    target = normalise(target, start)
    if not target:
        return None
    if target == start:
        return []
    rank = lambda l: 0 if "navigation" in l["region"] or "header" in l["region"] else (2 if "footer" in l["region"] else 1)
    prev, frontier = {start: None}, [start]
    while frontier:
        nxt = []
        for url in frontier:
            for link in sorted(pages.get(url, {}).get("links", []), key=rank):
                h = link["href"]
                if h in prev or (h not in pages and h != target):
                    continue
                prev[h] = (url, link)
                if h == target:
                    steps, cur = [], h
                    while prev[cur]:
                        frm, l = prev[cur]
                        steps.append({"on_page": pages[frm]["title"], "on_url": frm, "click": l["text"],
                                      "where": l["region"] + (f', under "{l["section"]}"' if l.get("section") else ""), "goes_to": cur})
                        cur = frm
                    return steps[::-1]
                nxt.append(h)
        frontier = nxt
    return None


def overview(site: dict, max_pages: int = 150) -> str:
    pages = sorted(site["pages"].values(), key=lambda p: p["url"])
    home = site["pages"].get(site["start_url"]) or (pages[0] if pages else None)
    lines = []
    if home and home["navigation"]:
        lines.append("Main navigation (as shown on the home page):")
        for n in home["navigation"][:4]:
            lines.append(f"- {n['label']}: " + " | ".join(f"{l['text']} ({urlparse(l['href']).path or '/'})" for l in n["links"][:25]))
        lines.append("")
    counts: dict[str, int] = {}
    for p in pages:
        for name in {f["name"] for f in p["forms"]}:
            counts[name] = counts.get(name, 0) + 1
    site_wide = {n for n, c in counts.items() if len(pages) > 3 and c / len(pages) > 0.6}
    if site_wide:
        lines += [f"Site-wide forms (on every page): {', '.join(sorted(site_wide))}", ""]
    lines.append(f"Known pages ({len(pages)}):")
    for p in pages[:max_pages]:
        u = urlparse(p["url"])
        own = [f["name"] for f in p["forms"] if f["name"] not in site_wide]
        desc = f": {p['description'][:120]}" if p["description"] else ""
        lines.append(f"- {u.path + ('?' + u.query if u.query else '')} — {p['title']}{desc}" + (f" [forms: {'; '.join(own)}]" if own else ""))
    return "\n".join(lines)
