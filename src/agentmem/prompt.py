"""The system-prompt block: how to use the knowledge base, its schema (types + tag vocabulary), core entries and
what applies to the current working directory. Small, stable, and does not grow with the content."""
from collections import Counter
from typing import List

from .model import TYPE_HELP, TYPE_PRIORITY, TYPES, Entry
from .query import fmt, query
from .store import KB

USAGE = (
    "Shared team knowledge, one sourced statement per entry. Look things up instead of guessing, exploring at length "
    "or asking the user.\n"
    "Query BEFORE: creating tickets/PRs, deploying, writing to production, touching customer data or a customer "
    "setup, and before exploring where data/code lives for more than a few steps. Also when the user implies you "
    "should already know something.\n"
    "How: pick tags from the vocabulary below → `kb_query(tags=[...], text=\"what you are about to do\")` returns the "
    "current entries for them, most relevant first; `kb_search(\"words\")` when no tag fits; `kb_get(id)`. Without MCP: "
    "`agentmem query --tag T --text \"...\"`, `agentmem search \"words\"`.\n"
    "Learned something durable (a location, a pitfall, a rule the user stated)? `kb_propose` it with a source."
)


def _words(s: str) -> int:
    return len(s.split())


def tag_lines(kb: KB, current: List[Entry]) -> List[str]:
    counts = Counter(t for e in current for t in e.tags)
    by_ns = {}
    for tag in sorted(kb.vocabulary or counts):
        ns, name = tag.split(":", 1)
        if counts.get(tag, 0) == 0:
            continue
        by_ns.setdefault(ns, []).append(f"{name}({counts[tag]})")
    return [f"  {ns}: {' '.join(items)}" for ns, items in by_ns.items()]


def core_entries(kb: KB, current: List[Entry], limit: int) -> List[Entry]:
    core = [e for e in current if e.core]
    core.sort(key=lambda e: (TYPE_PRIORITY.get(e.type, 9), e.id))
    return core[:limit]


def here_entries(kb: KB, cwd: str, limit: int, exclude: set) -> (List[str], List[Entry]):
    tags = kb.tags_for_cwd(cwd)
    if not tags:
        return [], []
    res = query(kb, tags=tags, types=["rule", "pitfall", "howto", "preference"])["entries"]
    return tags, [e for e in res if e.id not in exclude and not e.derived_from][:limit]


def render(kb: KB, cwd: str = "", budget_words: int = 0) -> str:
    p = kb.config.get("prompt", {})
    budget = budget_words or p.get("budget_words", 450)
    current = kb.current()
    core = core_entries(kb, current, p.get("core_limit", 10))
    tags, here = here_entries(kb, cwd, p.get("here_limit", 8), {e.id for e in core})
    text = _build(kb, current, core, tags, here)
    # Enforce the budget by dropping "here" entries first, then core entries; the schema always stays.
    while _words(text) > budget and (here or core):
        (here or core).pop()
        text = _build(kb, current, core, tags, here)
    return text


def _build(kb, current, core, tags, here) -> str:
    parts = [f"## Knowledge base: {kb.config.get('name', 'agentmem')} (agentmem)", USAGE,
             "Types: " + " · ".join(f"{t} ({TYPE_HELP[t]})" for t in TYPES),
             "Tags (current entries):", *tag_lines(kb, current)]
    if core:
        parts += ["Always applies:", *(fmt(e) for e in core)]
    if here:
        parts += [f"Here ({', '.join(tags)}), more via kb_query:", *(fmt(e) for e in here)]
    return "\n".join(parts)
