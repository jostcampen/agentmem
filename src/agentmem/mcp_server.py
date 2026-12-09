"""MCP server over stdio (JSON-RPC 2.0, newline-delimited), stdlib only. Tools: kb_query, kb_search, kb_get, kb_propose."""
import json
import sys
from pathlib import Path

from . import __version__
from .query import fmt, query, search
from .store import KB

TOOLS = [
    {"name": "kb_query", "description": "All current knowledge entries for the given tags (from the vocabulary in your "
     "system prompt), optionally filtered by type. Complete: use it to get every rule/pitfall/howto for a customer, repo "
     "or action before acting.",
     "inputSchema": {"type": "object", "properties": {
         "tags": {"type": "array", "items": {"type": "string"}, "description": "e.g. [\"customer:acme\", \"action:create-ticket\"]; namespace wildcard \"repo:*\" allowed"},
         "types": {"type": "array", "items": {"type": "string", "enum": ["rule", "preference", "howto", "pitfall", "fact", "measurement", "decision"]}},
         "text": {"type": "string", "description": "what you are about to do or looking for, in a few words; ranks the results"},
         "history": {"type": "boolean", "description": "include superseded/expired entries"}}, "required": ["tags"]}},
    {"name": "kb_search", "description": "Text search over current entries when you do not know the tag. Also suggests tags.",
     "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}, "types": {"type": "array", "items": {"type": "string"}}},
                     "required": ["text"]}},
    {"name": "kb_get", "description": "Full entries by id, including source and relations.",
     "inputSchema": {"type": "object", "properties": {"ids": {"type": "array", "items": {"type": "string"}}}, "required": ["ids"]}},
    {"name": "kb_propose", "description": "Propose a new durable statement (a location, a pitfall, a rule the user stated). "
     "The curator validates and merges it; never edit knowledge files directly.",
     "inputSchema": {"type": "object", "properties": {
         "statement": {"type": "string", "description": "one sentence, max 200 chars"},
         "type": {"type": "string", "enum": ["rule", "preference", "howto", "pitfall", "fact", "measurement", "decision"]},
         "tags": {"type": "array", "items": {"type": "string"}},
         "source": {"type": "array", "items": {"type": "string"}, "description": "where it comes from: chat/session id, file:line, issue, PR"},
         "supersedes": {"type": "array", "items": {"type": "string"}, "description": "ids this replaces, if any"}},
         "required": ["statement", "type", "tags", "source"]}},
]


def call(root: Path, name: str, args: dict) -> str:
    kb = KB.load(root)
    if name == "kb_query":
        text = args.get("text") or ""
        r = query(kb, args.get("tags"), args.get("types"), history=bool(args.get("history")), limit=10 if text else 15,
                  text=text, related=5 if text else 0)
        lines = [fmt(e, detail=True) for e in r["entries"]]
        if r.get("related"):
            lines.append("Related (other tags):")
            lines += [fmt(e, detail=True) for e in r["related"]]
        if r["count"] > len(r["entries"]):
            lines.append(f"… {r['count'] - len(r['entries'])} more: narrow with more specific tags or types, or kb_get(id) for detail")
        if r.get("unknown_tags"):
            lines.append(f"unknown tags {r['unknown_tags']}; did you mean {r['did_you_mean']}?")
        return "\n".join(lines) or "no current entries for these tags"
    if name == "kb_search":
        r = search(kb, args.get("text", ""), args.get("types"), limit=8)
        lines = [fmt(e, detail=True) for e in r["entries"]]
        if r.get("suggested_tags"):
            lines.append("tags to query: " + " ".join(r["suggested_tags"]))
        return "\n".join(lines) or "nothing found"
    if name == "kb_get":
        return json.dumps([kb.entries[i].__dict__ for i in args.get("ids", []) if i in kb.entries], ensure_ascii=False, indent=1)
    if name == "kb_propose":
        path = kb.propose(args)
        return f"proposed as {path.stem}; the nightly curator validates and merges it"
    raise ValueError(f"unknown tool {name}")


def serve(root: Path) -> int:
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        mid, method = msg.get("id"), msg.get("method")
        if mid is None:
            continue  # notification
        try:
            if method == "initialize":
                res = {"protocolVersion": msg.get("params", {}).get("protocolVersion", "2025-06-18"),
                       "capabilities": {"tools": {}}, "serverInfo": {"name": "agentmem", "version": __version__}}
            elif method == "tools/list":
                res = {"tools": TOOLS}
            elif method == "tools/call":
                p = msg.get("params", {})
                res = {"content": [{"type": "text", "text": call(root, p.get("name"), p.get("arguments") or {})}]}
            elif method == "ping":
                res = {}
            else:
                raise LookupError(method)
            out = {"jsonrpc": "2.0", "id": mid, "result": res}
        except LookupError as e:
            out = {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": f"method not found: {e}"}}
        except Exception as e:  # noqa: BLE001
            out = {"jsonrpc": "2.0", "id": mid, "result": {"content": [{"type": "text", "text": f"error: {e}"}], "isError": True}}
        sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
        sys.stdout.flush()
    return 0
