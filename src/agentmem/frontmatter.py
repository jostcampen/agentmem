"""A small, strict YAML subset for entry headers (stdlib only).

Supported: `key: scalar`, `key: [a, b]`, `key:` followed by `- item` lines. Scalars are strings, `true`/`false`, or empty.
"""
from typing import Dict, List, Tuple, Union

Value = Union[str, bool, List[str], None]


def _scalar(raw: str) -> Value:
    raw = raw.strip()
    if raw == "":
        return None
    if raw in ("true", "false"):
        return raw == "true"
    if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
        return raw[1:-1]
    return raw


def _inline_list(raw: str) -> List[str]:
    inner = raw.strip()[1:-1].strip()
    return [p.strip().strip("\"'") for p in inner.split(",") if p.strip()] if inner else []


def parse(text: str) -> Tuple[Dict[str, Value], str]:
    """Split `---` header from body. Raises ValueError on malformed headers."""
    if not text.startswith("---\n"):
        raise ValueError("missing front matter")
    end = text.find("\n---\n", 4)
    if end < 0:
        end = text.find("\n---", 4)
        if end < 0 or text[end + 4:].strip():
            raise ValueError("unterminated front matter")
    head, body = text[4:end], text[end + 5:]
    data: Dict[str, Value] = {}
    key = None
    for n, line in enumerate(head.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line.startswith("  - ") or line.startswith("- "):
            if key is None or not isinstance(data.get(key), list):
                raise ValueError(f"line {n}: list item without list key")
            data[key].append(line.split("- ", 1)[1].strip().strip("\"'"))
            continue
        if ":" not in line:
            raise ValueError(f"line {n}: expected 'key: value'")
        key, raw = line.split(":", 1)
        key = key.strip()
        raw = raw.strip()
        if raw.startswith("["):
            data[key] = _inline_list(raw)
        elif raw == "":
            data[key] = []
        else:
            data[key] = _scalar(raw)
    for k, v in list(data.items()):
        if v == []:
            data[k] = []
    return data, body


def _fmt(v: Value) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    s = str(v)
    return f'"{s}"' if (s != s.strip() or s.startswith(("[", "-", "\"", "'")) or ": " in s or s.endswith(":")) else s


def dump(data: Dict[str, Value], body: str, order: List[str]) -> str:
    keys = [k for k in order if k in data] + sorted(k for k in data if k not in order)
    lines = ["---"]
    for k in keys:
        v = data[k]
        if isinstance(v, list):
            if not v:
                continue
            if all(len(str(x)) < 40 and "," not in str(x) for x in v) and sum(len(str(x)) for x in v) < 90:
                lines.append(f"{k}: [{', '.join(str(x) for x in v)}]")
            else:
                lines.append(f"{k}:")
                lines.extend(f"  - {x}" for x in v)
        elif v is None or v == "":
            continue
        else:
            lines.append(f"{k}: {_fmt(v)}")
    lines.append("---")
    return "\n".join(lines) + "\n" + body.lstrip("\n")
