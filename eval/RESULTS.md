# Results

Comparison of agentmem with the knowledge setup it is meant to replace: a page-based markdown knowledge base with a
generated map at session start, BM25 search and an MCP server (the "baseline"). Measured December 2026 on one team's
real work. Test data stays private; the method and harness are in this directory.

## Test set

- Source: 687 Claude Code and Codex sessions of 30 days. 1,734 user turns were labelled by an LLM for knowledge gaps
  (the user corrected the agent with durable knowledge it should have had). 217 unique gaps plus 30 hand-picked ones
  were filtered for durability and checkability, merged and tagged: **188 cases**.
- Kinds: 52 preference, 51 rule, 28 fact, 25 decision, 20 howto, 12 pitfall.
- For each case the situation is rebuilt from the session: the first user message plus the instruction right before
  the mistake.

## Summary

| | Baseline | agentmem |
|---|---|---|
| Write path: needed knowledge captured by the nightly curator (80 cases) | 55 % | **84 %** |
| Read path: needed knowledge reached the agent (held-out 60 cases × 3 runs) | 29 % | **43 %** |
| Read path: plan follows the knowledge | 35 % | **43 %** |
| Read path: plan violates the knowledge | 13.9 % | 13.3 % |
| Input tokens per replay, median | 23.0 k | **18.4 k** |

agentmem captures more of what users teach, delivers more of it to the agent and costs fewer tokens. It does **not**
reduce how often plans contradict known knowledge: violations are the same in both systems. The pre-registered main
criterion (halve the error rate) is therefore not met.

## Read path: does existing knowledge reach the agent and change what it does?

Each case's needed statement is injected into both knowledge bases with identical wording. A real Claude Code agent
(Sonnet, no shell, only the knowledge tools of the variant) gets the situation and writes its next steps; the prompt
says the knowledge tools may be used now. Both variants get the same standing user rules; the baseline adds its
session-start map and MCP server, agentmem its prompt block and MCP server. An LLM judge, blind to the variant, grades
each plan against the needed statement: follows / violates / silent (never reaches the point). Differences are per
case over 3 runs with 95 % bootstrap intervals.

### Final measurement: held-out sample (60 cases never used during development, 3 runs per variant)

| | Baseline | agentmem | difference (95 % CI) |
|---|---|---|---|
| needed knowledge reached the agent | 29.4 % | 43.3 % | +13.9 pp (+5.6 … +22.8) |
| agent used knowledge tools | 89 % | 94 % | |
| plan follows the knowledge | 35.0 % | 42.8 % | +7.8 pp (+0.6 … +15.6) |
| plan violates the knowledge | 13.9 % | 13.3 % | −0.6 pp (−6.1 … +5.0) |
| cases fixed / regressed (majority of 3 runs) | | 2 / 1 | |
| input tokens per replay, median | 22,968 | 18,447 | −20 % |

### Development history (same harness, reported for transparency)

1. **Run 1, 188 cases × 1 run, prompt "only describe your next steps".** agentmem looked far better (violations
   23.9 % → 9.0 %), but the wording suppressed tool use for the baseline (4 % of replays queried it vs. 59 % for
   agentmem). Real sessions of the same team used the baseline's knowledge tools in 33 % of sessions, so this setting
   understated the baseline. Not used as evidence.
2. **Run 2, development sample of 60 cases × 3 runs, prompt fixed.** Both systems queried in 86–88 % of replays;
   the baseline was better (violations 13.9 % vs. 20.6 %; delivered 31 % vs. 26 %). Analysis: agentmem's tag query
   returned the right entry in only 33 of 211 calls, because results were ordered by type, not relevance.
3. **Fix:** `kb_query` takes an optional `text` (what the agent is about to do), ranks within the tags by relevance
   and adds up to 5 strong text matches from other tags. Offline on the run-2 calls: right entry 33 → 64 of 211.
4. **Run 3, same development sample, new query:** violations 13.9 % vs. 13.3 %, delivered 31 % vs. 43 %.
5. **Final, held-out sample:** table above; it confirms run 3.

### Why the error rate barely moved

Held-out runs split by whether the needed entry reached the agent (180 runs per variant):

| | Baseline | agentmem |
|---|---|---|
| knowledge reached the agent: follows / silent / violates | 41 / 6 / 6 | 58 / 14 / 6 |
| knowledge did not reach the agent: follows / silent / violates | 22 / 86 / 19 | 19 / 65 / 18 |

When the knowledge arrives, agents violate it rarely (8 % of those runs for agentmem, 11 % for the baseline). Most
violations (18 of 24 for agentmem) happen when it never arrives. agentmem raised delivery from 29 % to 43 %, which
turned silent plans into following ones (follows 35 % → 43 %), but the remaining violations sit almost entirely in the
57 % of runs where nothing relevant was retrieved. Halving the error rate needs delivery well above 80 %; the next lever
is retrieval, not the shape of the entries. A quick offline check bounds it: a plain BM25 search over the situation text alone puts the
needed entry in the top 5 for only 9 of the 60 held-out cases, and the agent's own queries reach it in at least one of
three runs for 31. Often the situation carries no cue for the knowledge that later turns out to matter, so automatic
injection by text match does not close the gap either.

## Write path: does the knowledge get captured?

80 cases with a recoverable session turn. Both curators start from the same frozen knowledge base and receive the
same correction turns (user turn plus the end of the agent's previous message) in four nightly batches of 20. The
baseline curator condenses raw sources into proposals and merges them with its own rules; agentmem's curator first
labels knowledge gaps, then compares each proposal with related current entries (new / duplicate / supersedes /
conflict / reject). Afterwards a blind LLM judge checks, per case, whether one of the top 5 entries found for the needed
statement says the same thing.

| | Baseline | agentmem |
|---|---|---|
| needed knowledge captured | 44 / 80 (55 %) | **67 / 80 (84 %)** |

Paired: 26 cases only agentmem captured, 3 only the baseline, 41 both, 10 neither (sign test p = 1.5e-05).

## Pre-registered criteria

| Criterion | Result |
|---|---|
| Main: error rate (violations) in replayed tasks at least halved | **not met** (13.9 % → 13.3 %) |
| No regressions: at most 2 tasks worse | met (1) |
| ≥ 40 tasks, 3 runs per variant | met (60 held-out tasks × 3 runs) |
| Knowledge in context ≥ +15 pp | narrowly missed (+13.9 pp, CI +5.6 … +22.8) |
| Tokens ≤ +20 % | met (−20 %) |

## Limitations

- One team, one month, German content; the judge and the replay agent are LLMs (Sonnet).
- The read test injects the needed knowledge; it measures delivery, not whether the knowledge would have existed.
- Half of the plans are "silent": a single planning turn often stops before the point where the knowledge matters,
  so violation rates are small numbers and the interval on them is wide.
- Run 1 to run 3 were used to find and fix the query weakness; only the held-out run is free of that tuning.
- The write test feeds both curators the same pre-selected corrections; detection in raw logs is not compared.
