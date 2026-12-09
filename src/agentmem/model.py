"""Entry model and validation: the ontology lives here."""
import datetime as dt
import hashlib
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional

TYPES = ("rule", "preference", "howto", "pitfall", "fact", "measurement", "decision")
TYPE_HELP = {
    "rule": "what must be done or avoided",
    "preference": "how the user likes things",
    "howto": "where something is and how to do it",
    "pitfall": "a trap to know before acting",
    "fact": "how something is",
    "measurement": "a number with date, condition and link",
    "decision": "a past decision with reason (log)",
}
# Order used when ranking entries of equal relevance: what prevents mistakes comes first.
TYPE_PRIORITY = {"rule": 0, "pitfall": 1, "howto": 2, "preference": 3, "fact": 4, "measurement": 5, "decision": 6}
STATUSES = ("active", "disputed", "retracted")
CONFIDENCE = ("verified", "evidenced", "assumed")
CONFIDENCE_WEIGHT = {"verified": 1.2, "evidenced": 1.0, "assumed": 0.8}
STATEMENT_MAX = 200
BODY_MAX_WORDS = 80
TAG_RE = re.compile(r"^[a-z]+:[a-z0-9][a-z0-9-]*$")
ID_RE = re.compile(r"^[A-Z]-[0-9a-f]{6}$")
ORDER = ["id", "type", "statement", "tags", "status", "confidence", "core", "valid_from", "valid_until",
         "last_checked", "supersedes", "derived_from", "source", "legacy_id"]


def today() -> str:
    return dt.date.today().isoformat()


def new_id(*parts: str, prefix: str = "M") -> str:
    h = hashlib.sha1("\x1f".join(parts + (dt.datetime.now().isoformat(),)).encode()).hexdigest()[:6]
    return f"{prefix}-{h}"


@dataclass
class Entry:
    id: str
    type: str
    statement: str
    tags: List[str]
    source: List[str]
    status: str = "active"
    confidence: str = "evidenced"
    core: bool = False
    valid_from: str = ""
    valid_until: str = ""
    last_checked: str = ""
    supersedes: List[str] = field(default_factory=list)
    derived_from: List[str] = field(default_factory=list)
    body: str = ""
    legacy_id: str = ""

    def to_header(self) -> Dict:
        return {"id": self.id, "type": self.type, "statement": self.statement, "tags": self.tags,
                "status": self.status, "confidence": self.confidence, "core": True if self.core else None,
                "valid_from": self.valid_from, "valid_until": self.valid_until, "last_checked": self.last_checked,
                "supersedes": self.supersedes, "derived_from": self.derived_from, "source": self.source,
                "legacy_id": self.legacy_id}

    @classmethod
    def from_header(cls, h: Dict, body: str = "") -> "Entry":
        def lst(k):
            v = h.get(k) or []
            return [v] if isinstance(v, str) else list(v)
        return cls(id=str(h.get("id") or ""), type=str(h.get("type") or ""), statement=str(h.get("statement") or ""),
                   tags=lst("tags"), source=lst("source"), status=str(h.get("status") or "active"),
                   confidence=str(h.get("confidence") or "evidenced"), core=h.get("core") is True,
                   valid_from=str(h.get("valid_from") or ""), valid_until=str(h.get("valid_until") or ""),
                   last_checked=str(h.get("last_checked") or ""), supersedes=lst("supersedes"),
                   derived_from=lst("derived_from"), body=body.strip(), legacy_id=str(h.get("legacy_id") or ""))

    def current(self, on: Optional[str] = None) -> bool:
        on = on or today()
        if self.status == "retracted":
            return False
        if self.valid_from and self.valid_from > on:
            return False
        return not (self.valid_until and self.valid_until < on)

    def text(self) -> str:
        return self.statement + ("\n" + self.body if self.body else "")


def validate(e: Entry, vocabulary: Optional[set] = None) -> List[str]:
    """Return a list of problems; empty means valid. Validation happens on write, not on read."""
    p = []
    if not ID_RE.match(e.id):
        p.append(f"id '{e.id}' must look like M-1a2b3c")
    if e.type not in TYPES:
        p.append(f"type '{e.type}' not in {', '.join(TYPES)}")
    if not e.statement.strip():
        p.append("statement is empty")
    elif len(e.statement) > STATEMENT_MAX:
        p.append(f"statement longer than {STATEMENT_MAX} chars")
    if len(e.body.split()) > BODY_MAX_WORDS:
        p.append(f"body longer than {BODY_MAX_WORDS} words: split it into several entries")
    if not e.tags:
        p.append("at least one tag is required")
    for t in e.tags:
        if not TAG_RE.match(t):
            p.append(f"tag '{t}' must look like namespace:name")
        elif vocabulary is not None and t not in vocabulary:
            p.append(f"tag '{t}' is not in the vocabulary")
    if not e.source:
        p.append("at least one source is required")
    if e.status not in STATUSES:
        p.append(f"status '{e.status}' not in {', '.join(STATUSES)}")
    if e.confidence not in CONFIDENCE:
        p.append(f"confidence '{e.confidence}' not in {', '.join(CONFIDENCE)}")
    if e.type == "measurement" and not re.search(r"\d", e.statement):
        p.append("a measurement needs a number in its statement")
    for d in (e.valid_from, e.valid_until, e.last_checked):
        if d and not re.match(r"^\d{4}-\d{2}-\d{2}$", d):
            p.append(f"date '{d}' must be YYYY-MM-DD")
    if e.id in e.supersedes:
        p.append("an entry cannot supersede itself")
    return p
