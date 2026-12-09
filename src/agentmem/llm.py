"""LLM adapters returning structured JSON. Configure in agentmem.json: {"llm": {"adapter": "claude-cli", "model": "sonnet"}}.

claude-cli     Claude Code in print mode (uses the local login; no API key needed)
anthropic-api  Anthropic Messages API via ANTHROPIC_API_KEY (stdlib urllib, tool-forced JSON)
"""
import json
import os
import subprocess
import urllib.request
from typing import Callable, Dict


def claude_cli(model: str = "sonnet", timeout: int = 1200) -> Callable[[str, Dict], Dict]:
    def call(prompt: str, schema: Dict) -> Dict:
        # No user settings (hooks, CLAUDE.md) and no MCP servers: the curator must not trigger session hooks.
        argv = ["claude", "-p", "--model", model, "--output-format", "json", "--json-schema", json.dumps(schema),
                "--no-session-persistence", "--tools", "", "--setting-sources", "", "--strict-mcp-config"]
        res = subprocess.run(argv, input=prompt, capture_output=True, text=True, timeout=timeout)
        if res.returncode != 0:
            raise RuntimeError((res.stderr or res.stdout)[-500:])
        out = json.loads(res.stdout)
        if isinstance(out, dict) and out.get("is_error"):
            raise RuntimeError(str(out.get("result") or out.get("api_error") or "error")[:300])
        if isinstance(out, dict) and out.get("structured_output") is not None:
            return out["structured_output"]
        r = out.get("result") if isinstance(out, dict) else out
        return json.loads(r) if isinstance(r, str) else r
    return call


def anthropic_api(model: str = "claude-sonnet-5-5", timeout: int = 600) -> Callable[[str, Dict], Dict]:
    def call(prompt: str, schema: Dict) -> Dict:
        body = {"model": model, "max_tokens": 16000, "messages": [{"role": "user", "content": prompt}],
                "tools": [{"name": "answer", "description": "Return the answer.", "input_schema": schema}],
                "tool_choice": {"type": "tool", "name": "answer"}}
        req = urllib.request.Request("https://api.anthropic.com/v1/messages", data=json.dumps(body).encode(), headers={
            "x-api-key": os.environ["ANTHROPIC_API_KEY"], "anthropic-version": "2023-06-01", "content-type": "application/json"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read())
        return next(c["input"] for c in data["content"] if c.get("type") == "tool_use")
    return call


def from_config(cfg: Dict) -> Callable[[str, Dict], Dict]:
    c = cfg.get("llm", {})
    adapter = c.get("adapter", "claude-cli")
    if adapter == "claude-cli":
        return claude_cli(c.get("model", "sonnet"))
    if adapter == "anthropic-api":
        return anthropic_api(c.get("model", "claude-sonnet-5-5"))
    raise ValueError(f"unknown llm adapter {adapter}")
