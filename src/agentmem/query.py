"""Structured queries (tags x types) and a text fallback, both over current entries only."""
import re
import sqlite3
from typing import Dict, Iterable, List, Optional

from .model import CONFIDENCE_WEIGHT, TYPE_PRIORITY, Entry
from .store import KB


def _tag_match(entry_tags: Iterable[str], wanted: List[str]) -> int:
    n = 0
    for w in wanted:
        if w.endswith(":*"):
            n += any(t.startswith(w[:-1]) for t in entry_tags)
        else:
            n += w in entry_tags
    return n


def _rank(e: Entry, matched: int) -> tuple:
    return (-matched, TYPE_PRIORITY.get(e.type, 9), -CONFIDENCE_WEIGHT.get(e.confidence, 1.0), e.valid_from and -int(e.valid_from.replace("-", "")) or 0)


def _bm25_scores(entries: List[Entry], text: str) -> Dict[str, float]:
    terms = _terms(text)
    if not terms or not entries:
        return {}
    db = sqlite3.connect(":memory:")
    db.execute("CREATE VIRTUAL TABLE fts USING fts5(id UNINDEXED, statement, body, tags, tokenize='unicode61 remove_diacritics 2')")
    db.executemany("INSERT INTO fts VALUES (?,?,?,?)",
                   [(e.id, e.statement, e.body, " ".join(t.replace(":", " ").replace("-", " ") for t in e.tags)) for e in entries])
    q = " OR ".join(f'"{t[:5]}"*' for t in terms)
    return {i: -r for i, r in db.execute("SELECT id, bm25(fts, 0, 4.0, 1.0, 2.0) FROM fts WHERE fts MATCH ?", (q,))}


def query(kb: KB, tags: Optional[List[str]] = None, types: Optional[List[str]] = None, history: bool = False,
          limit: int = 50, text: str = "", related: int = 0) -> Dict:
    """All current entries carrying any of `tags` (namespace wildcards like `customer:*` allowed), filtered by type.
    Complete by construction: nothing is cut by wording. With `text`, entries are ranked by relevance to it (BM25)
    after the number of matching tags; without, by type priority. `history=True` adds superseded and expired entries."""
    tags = [t.strip() for t in (tags or []) if t.strip()]
    types = [t.strip() for t in (types or []) if t.strip()]
    pool = list(kb.entries.values()) if history else kb.current()
    hits = []
    for e in pool:
        if types and e.type not in types:
            continue
        m = _tag_match(e.tags, tags) if tags else 1
        if m:
            hits.append((e, m))
    rel = _bm25_scores([e for e, _ in hits], text) if text else {}
    if rel:
        hits.sort(key=lambda x: (-(rel.get(x[0].id, 0.0) + 2.0 * x[1]), TYPE_PRIORITY.get(x[0].type, 9)))
    else:
        hits.sort(key=lambda x: _rank(*x))
    unknown = [t for t in tags if not t.endswith(":*") and kb.vocabulary and t not in kb.vocabulary]
    out = {"count": len(hits), "entries": [e for e, _ in hits[:limit]]}
    if text and related:
        # Strong text matches outside the chosen tags: a wrong tag choice should not hide the right entry.
        seen = {e.id for e in out["entries"]}
        rest = [e for e in pool if e.id not in seen and (not types or e.type in types)]
        scores = _bm25_scores(rest, text)
        by_id = {e.id: e for e in rest}
        out["related"] = [by_id[i] for i, _ in sorted(scores.items(), key=lambda x: -x[1])[:related]]
    if unknown:
        out["unknown_tags"] = unknown
        out["did_you_mean"] = suggest_tags(kb, " ".join(unknown))
    return out


_WORD = re.compile(r"[\wäöüß]+", re.I)


def _terms(text: str) -> List[str]:
    return sorted({w.lower() for w in _WORD.findall(text) if len(w) >= 3})


def suggest_tags(kb: KB, text: str, limit: int = 5) -> List[str]:
    words = _terms(text)
    scored = []
    for tag, desc in kb.vocabulary.items():
        hay = (tag.replace("-", " ").replace(":", " ") + " " + (desc or "")).lower()
        s = sum(1 for w in words if w[:5] in hay)
        if s:
            scored.append((-s, tag))
    return [t for _, t in sorted(scored)[:limit]]


def search(kb: KB, text: str, types: Optional[List[str]] = None, limit: int = 10) -> Dict:
    """BM25 over statement, body and tags (prefix match on 5-char stems), current entries only."""
    pool = kb.current()
    db = sqlite3.connect(":memory:")
    db.execute("CREATE VIRTUAL TABLE fts USING fts5(id UNINDEXED, statement, body, tags, tokenize='unicode61 remove_diacritics 2')")
    db.executemany("INSERT INTO fts VALUES (?,?,?,?)",
                   [(e.id, e.statement, e.body, " ".join(t.replace(":", " ").replace("-", " ") for t in e.tags)) for e in pool])
    terms = _terms(text)
    if not terms:
        return {"count": 0, "entries": []}
    q = " OR ".join(f'"{t[:5]}"*' for t in terms)
    rows = db.execute("SELECT id, bm25(fts, 0, 4.0, 1.0, 2.0) FROM fts WHERE fts MATCH ? ORDER BY 2 LIMIT 200", (q,)).fetchall()
    by_id = {e.id: e for e in pool}
    hits = [by_id[i] for i, _ in rows if i in by_id and (not types or by_id[i].type in types)]
    return {"count": len(hits), "entries": hits[:limit], "suggested_tags": suggest_tags(kb, text)}


def fmt(e: Entry, detail: bool = False) -> str:
    s = f"- [{e.type}] {e.statement} ({e.id})"
    if detail and e.body and len(e.body.split()) <= 30:
        s += " " + " ".join(e.body.split())
    return s
