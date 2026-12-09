# agentmem

Typed, tagged team knowledge for coding agents (Claude Code, Codex, MCP clients).

Agents fail less from missing intelligence than from missing context: where the data lives, which convention applies
to a ticket, which trap bit the team last week. agentmem keeps that knowledge as short sourced statements and gets it
to the agent at the moment it matters.

- **Short entries.** One statement per entry (max 200 chars), optional detail, at least one source.
- **Small ontology.** Seven types: `rule`, `preference`, `howto`, `pitfall`, `fact`, `measurement`, `decision`.
  Three relations: `supersedes`, `derived_from`, and tags (`about`).
- **Controlled tags.** A vocabulary of namespaced tags (`customer:acme`, `repo:core`, `action:create-ticket`,
  `place:prod-storage`, `topic:matching`). Pages are just queries over tags.
- **Schema in the system prompt.** Every session starts with a small block: when to look things up, the types, the
  tag vocabulary, the few core rules, and what applies to the current working directory. It does not grow with the
  content.
- **Structured queries.** `kb_query(tags, types, text)` returns the current entries for those tags, ranked by
  relevance to what the agent is about to do, plus a few strong text matches from other tags, so a wrong tag choice
  does not hide the right entry. Text search is a fallback that also suggests tags.
- **Supersession, not contradiction.** A new entry can supersede an old one; superseded and expired entries drop out
  of every current view.
- **Action hooks.** Before a matching shell command (e.g. `gh issue create`), the rules, pitfalls and howtos for that
  action are injected, once per session.
- **Nightly curator.** Agents only propose. The curator learns from proposals and from user corrections in session
  logs, decides new / duplicate / supersedes / conflict / reject with an LLM, and writes with validation on write.
- **Plain files.** One Markdown file per entry with a small YAML header, in a git repository. No database server, no
  embeddings, Python 3.9 standard library only.

## Quick start

```sh
git clone <this repo> && cd agentmem
bin/agentmem --dir examples/demo prompt --cwd ~/work/harbor      # the system-prompt block
bin/agentmem --dir examples/demo query --tag action:create-ticket  # all current rules for an action
bin/agentmem --dir examples/demo search "where are step results"
bin/agentmem --dir /path/to/your-kb install                        # hooks + MCP in Claude Code and Codex
```

## Knowledge base layout

```
your-kb/
  agentmem.json        name, language, tag vocabulary, places (cwd -> tags), actions (command -> tag), prompt budget
  entries/M-1a2b3c.md  one entry per file
  inbox/               proposals from agents (kb_propose), merged by the curator
  reports/             curator reports
```

An entry:

```markdown
---
id: M-a10004
type: pitfall
statement: The current order history already contains the order under test; replays need the snapshot from the day before.
tags: [action:replay-run, customer:harbor]
status: active
confidence: verified
valid_from: 2026-11-01
source: [chat: demo-4]
---
Otherwise the replay looks better than production.
```

## Commands

| Command | Purpose |
|---|---|
| `prompt --cwd DIR` | render the system-prompt block |
| `query --tag T [--type X] [--history]` | all current entries for tags |
| `search WORDS` | text fallback, suggests tags |
| `get ID` | full entry |
| `propose STATEMENT --type --tag --source` | drop a proposal into the inbox |
| `validate` | check every entry against schema, vocabulary and privacy patterns |
| `curate [--dry-run]` | run the curator |
| `hook session-start\|pre-tool` | hook entry points (stdin: hook JSON) |
| `mcp` | MCP server over stdio (`kb_query`, `kb_search`, `kb_get`, `kb_propose`) |
| `install [--remove]` | register hooks and MCP server in Claude Code and Codex |

## Evaluation

agentmem ships the harness used to decide whether it beats an existing knowledge setup (`eval/`):

1. Mine real knowledge gaps from session logs: user turns where the agent should have known something.
2. **Read path:** inject each needed statement into both systems with identical wording, replay the original
   situation with a real Claude Code agent (each system's start context and MCP server), and judge blind whether the
   plan follows or violates the knowledge.
3. **Write path:** feed the same corrections to both curators and check whether the knowledge ends up in the base.

Results on one team's real work (December 2026, details and limitations in [`eval/RESULTS.md`](eval/RESULTS.md)),
against a page-based markdown knowledge base with search and MCP:

| | Baseline | agentmem |
|---|---|---|
| curator captured the knowledge the user taught | 55 % | 84 % |
| needed knowledge reached the agent (held-out cases) | 29 % | 43 % |
| plan follows the knowledge | 35 % | 43 % |
| plan violates the knowledge | 13.9 % | 13.3 % |
| input tokens per task, median | 23.0 k | 18.4 k |

agentmem captures and delivers more for fewer tokens; it does not yet make agents contradict known knowledge less often.

## License

Apache-2.0
