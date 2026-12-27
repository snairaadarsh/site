"""Dependency-free BM25 search over page sections. Every hit keeps its URL and heading path,
so answers can cite the exact place on the site."""
from __future__ import annotations

import math
import re
import unicodedata

STOP = set("a an and are as at be but by can do does for from how i if in into is it its me my of on or our so that the "
           "their them then there these this to us was we what when where which who why will with you your".split())


def _stem(t: str) -> str:
    if len(t) <= 3 or t.isdigit():
        return t
    t = re.sub(r"ies$", "y", t)
    t = re.sub(r"(?<=...)(ing|ed)$", "", t)
    return re.sub(r"([^s])s$", r"\1", t)


def tokenize(text: str) -> list[str]:
    text = unicodedata.normalize("NFKD", text.lower())
    return [_stem(t) for t in re.findall(r"[a-z0-9]+", text) if t not in STOP]


def _split(text: str, size: int) -> list[str]:
    out, buf = [], ""
    for s in re.split(r"(?<=[.!?•\n])\s+", text):
        if len(buf) + len(s) > size and buf:
            out.append(buf.strip())
            buf = buf[-150:]
        buf += " " + s
    if buf.strip():
        out.append(buf.strip())
    return out


def chunk_page(page: dict, size: int = 900) -> list[dict]:
    chunks = []
    for s in page["sections"]:
        for text in ([s["text"]] if len(s["text"]) <= size else _split(s["text"], size)):
            chunks.append({"url": page["url"], "title": page["title"], "heading": " › ".join(s["path"]), "text": text,
                           "boost": f"{page['title']} {' '.join(s['path'])}"})
    for f in page["forms"]:
        fields = ", ".join(x["label"] for x in f["fields"] if x["label"])
        chunks.append({"url": page["url"], "title": page["title"], "heading": f"Form: {f['name']}",
                       "text": f'Form "{f["name"]}"' + (f' (button "{f["submit"]}")' if f["submit"] else "") + f": fields {fields}",
                       "boost": f"{page['title']} {f['name']}"})
    if not chunks:
        chunks.append({"url": page["url"], "title": page["title"], "heading": page["title"],
                       "text": page["description"] or page["title"], "boost": page["title"]})
    return chunks


class SearchIndex:
    def __init__(self, pages: list[dict]):
        seen, self.chunks = set(), []
        for p in pages:
            for c in chunk_page(p):
                key = c["heading"].split(" › ")[-1] + "|" + c["text"]
                if key not in seen:  # site-wide blocks (footer, header search) indexed once
                    seen.add(key)
                    self.chunks.append(c)
        self.df: dict[str, int] = {}
        self.docs = []
        for c in self.chunks:
            toks = tokenize(c["text"]) + tokenize(c["boost"]) * 2  # headings count double
            tf: dict[str, int] = {}
            for t in toks:
                tf[t] = tf.get(t, 0) + 1
            for t in tf:
                self.df[t] = self.df.get(t, 0) + 1
            self.docs.append((tf, len(toks)))
        self.avg = sum(n for _, n in self.docs) / (len(self.docs) or 1)

    def search(self, query: str, k: int = 6) -> list[dict]:
        q = set(tokenize(query))
        if not q:
            return []
        n, k1, b = len(self.docs), 1.4, 0.75
        scored = []
        for i, (tf, ln) in enumerate(self.docs):
            s = 0.0
            for t in q:
                f = tf.get(t)
                if f:
                    df = self.df[t]
                    s += math.log(1 + (n - df + 0.5) / (df + 0.5)) * (f * (k1 + 1)) / (f + k1 * (1 - b + b * ln / self.avg))
            if s > 0:
                scored.append((s, i))
        scored.sort(reverse=True)
        out, per_url = [], {}
        for s, i in scored:
            c = self.chunks[i]
            if per_url.get(c["url"], 0) >= 2:  # diversify across pages
                continue
            per_url[c["url"]] = per_url.get(c["url"], 0) + 1
            out.append({**c, "score": round(s, 3)})
            if len(out) >= k:
                break
        return out
