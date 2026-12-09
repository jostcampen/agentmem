"""Minimal LLM adapter for evaluation tooling: Claude Code CLI in print mode with structured output."""
import json
import subprocess


def claude_json(prompt: str, schema: dict, model: str = "sonnet", timeout: int = 900, attempts: int = 4) -> dict:
    """Retries transient failures (network, overload) with backoff; usage limits are raised at once."""
    import time
    for n in range(attempts):
        try:
            return _claude_json(prompt, schema, model, timeout)
        except RuntimeError as exc:
            if "limit" in str(exc).lower() or n == attempts - 1:
                raise
            time.sleep(30 * (n + 1))


def _claude_json(prompt: str, schema: dict, model: str, timeout: int) -> dict:
    argv = ["claude", "-p", "--model", model, "--output-format", "json", "--json-schema", json.dumps(schema),
            "--no-session-persistence", "--tools", ""]
    res = subprocess.run(argv, input=prompt, capture_output=True, text=True, timeout=timeout)
    if res.returncode != 0:
        raise RuntimeError(res.stderr[-500:] or res.stdout[-500:])
    out = json.loads(res.stdout)
    if isinstance(out, dict) and out.get("is_error"):
        raise RuntimeError(str(out.get("result") or out.get("api_error") or "error")[:300])
    if isinstance(out, dict) and "structured_output" in out:
        return out["structured_output"]
    if isinstance(out, dict) and "result" in out:
        r = out["result"]
        return json.loads(r) if isinstance(r, str) else r
    return out
