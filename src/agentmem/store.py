"""Knowledge base on disk: `agentmem.json` (config + tag vocabulary), `entries/*.md`, `inbox/*.json`."""
import json
import os
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

from . import frontmatter
from .model import ORDER, Entry, validate

CONFIG = "agentmem.json"
DEFAULT_CONFIG = {
    "name": "Team knowledge",
    "language": "en",
    "tags": {},
    "places": [],
    "actions": {},
    "prompt": {"budget_words": 450, "core_limit": 10, "here_limit": 8},
    "privacy": {"deny_patterns": [r"[\w.+-]+@[\w-]+\.[\w.]+", r"\+?\d[\d /-]{8,}\d"]},
}


def find_root(start: Optional[str] = None) -> Path:
    env = os.environ.get("AGENTMEM_DIR")
    if env:
        return Path(env).expanduser()
    p = Path(start or os.getcwd()).resolve()
    for q in [p, *p.parents]:
        if (q / CONFIG).is_file():
            return q
    return Path("~/.agentmem").expanduser()


@dataclass
class KB:
    root: Path
    config: Dict = field(default_factory=dict)
    entries: Dict[str, Entry] = field(default_factory=dict)
    errors: Dict[str, str] = field(default_factory=dict)

    @classmethod
    def load(cls, root: Optional[Path] = None) -> "KB":
        root = Path(root) if root else find_root()
        cfg = dict(DEFAULT_CONFIG)
        if (root / CONFIG).is_file():
            cfg.update(json.loads((root / CONFIG).read_text(encoding="utf-8")))
        kb = cls(root=root, config=cfg)
        for f in sorted((root / "entries").glob("*.md")) if (root / "entries").is_dir() else []:
            try:
                head, body = frontmatter.parse(f.read_text(encoding="utf-8"))
                e = Entry.from_header(head, body)
                kb.entries[e.id] = e
            except (ValueError, OSError) as exc:
                kb.errors[f.name] = str(exc)
        return kb

    # ---------------------------------------------------------------- vocabulary
    @property
    def vocabulary(self) -> Dict[str, str]:
        return self.config.get("tags", {})

    def tags_for_cwd(self, cwd: str) -> List[str]:
        """Tags of the working directory, from explicit `places` rules (no name guessing)."""
        cwd = str(Path(cwd).expanduser()) if cwd else ""
        out: List[str] = []
        for rule in self.config.get("places", []):
            pat = str(Path(rule["match"]).expanduser())
            if cwd == pat or cwd.startswith(pat.rstrip("/") + "/") or (rule.get("prefix") and cwd.startswith(pat)):
                out += [t for t in rule.get("tags", []) if t not in out]
        return out

    def actions_for_command(self, command: str) -> List[str]:
        return [tag for tag, pats in self.config.get("actions", {}).items()
                if any(re.search(p, command) for p in pats)]

    # ---------------------------------------------------------------- current view
    def superseded_ids(self) -> set:
        out = set()
        for e in self.entries.values():
            if e.current():
                out.update(e.supersedes)
        return out

    def current(self) -> List[Entry]:
        gone = self.superseded_ids()
        return [e for e in self.entries.values() if e.current() and e.id not in gone]

    # ---------------------------------------------------------------- writing
    def problems(self, e: Entry) -> List[str]:
        p = validate(e, set(self.vocabulary) if self.vocabulary else None)
        for pat in self.config.get("privacy", {}).get("deny_patterns", []):
            if re.search(pat, e.text()):
                p.append(f"privacy pattern matched: {pat}")
        for ref in e.supersedes + e.derived_from:
            if ref not in self.entries:
                p.append(f"unknown reference {ref}")
        return p

    def write(self, e: Entry, force: bool = False) -> List[str]:
        problems = self.problems(e)
        if problems and not force:
            return problems
        d = self.root / "entries"
        d.mkdir(parents=True, exist_ok=True)
        text = frontmatter.dump(e.to_header(), (e.body + "\n") if e.body else "", ORDER)
        fd, tmp = tempfile.mkstemp(dir=str(d), suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, d / f"{e.id}.md")
        self.entries[e.id] = e
        return []

    def propose(self, proposal: Dict) -> Path:
        """Agents never write entries directly: they drop proposals that the curator merges."""
        d = self.root / "inbox"
        d.mkdir(parents=True, exist_ok=True)
        from .model import new_id
        pid = new_id(proposal.get("statement", ""), prefix="P")
        path = d / f"{pid}.json"
        path.write_text(json.dumps(dict(proposal, id=pid), ensure_ascii=False, indent=1), encoding="utf-8")
        return path
