import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from agentmem import frontmatter, hooks, mcp_server  # noqa: E402
from agentmem.model import Entry, new_id, validate  # noqa: E402
from agentmem.prompt import render  # noqa: E402
from agentmem.query import query, search  # noqa: E402
from agentmem.store import KB  # noqa: E402

DEMO = Path(__file__).resolve().parents[1] / "examples" / "demo"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        shutil.copytree(DEMO, self.tmp / "kb")
        self.kb = KB.load(self.tmp / "kb")
        import os
        os.environ["AGENTMEM_STATE_DIR"] = str(self.tmp / "state")

    def tearDown(self):
        shutil.rmtree(self.tmp)


class TestFrontmatter(unittest.TestCase):
    def test_roundtrip(self):
        h = {"id": "M-abc123", "type": "rule", "statement": "Use: colons", "tags": ["a:b", "c:d"], "core": True,
             "source": ["chat: x · 2026-12-01", "file: a.py:3"]}
        text = frontmatter.dump(h, "body\n", ["id", "type", "statement", "tags", "core", "source"])
        back, body = frontmatter.parse(text)
        self.assertEqual(back, h)
        self.assertEqual(body.strip(), "body")

    def test_rejects_garbage(self):
        with self.assertRaises(ValueError):
            frontmatter.parse("no header")


class TestModel(Base):
    def test_demo_is_valid(self):
        self.assertEqual(self.kb.errors, {})
        for e in self.kb.entries.values():
            self.assertEqual(self.kb.problems(e), [], e.id)

    def test_validation(self):
        e = Entry(id="x", type="nope", statement="", tags=["Bad Tag"], source=[])
        p = " ".join(validate(e, set()))
        for word in ("id", "type", "statement", "tag", "source"):
            self.assertIn(word, p)

    def test_vocabulary_and_privacy(self):
        e = Entry(id=new_id("s"), type="fact", statement="Mail bob@example.com", tags=["customer:unknown"], source=["chat: t"])
        p = " ".join(self.kb.problems(e))
        self.assertIn("vocabulary", p)
        self.assertIn("privacy", p)


class TestQuery(Base):
    def test_superseded_and_expired_are_hidden(self):
        ids = {e.id for e in query(self.kb, ["action:create-ticket"])["entries"]}
        self.assertIn("M-a10009", ids)
        self.assertNotIn("M-a10008", ids)
        hist = {e.id for e in query(self.kb, ["action:create-ticket"], history=True)["entries"]}
        self.assertIn("M-a10008", hist)

    def test_complete_and_typed(self):
        res = query(self.kb, ["action:create-ticket"], ["rule"])
        self.assertEqual({e.id for e in res["entries"]}, {"M-a10001", "M-a10002", "M-a10009"})

    def test_wildcard_and_unknown(self):
        self.assertGreaterEqual(query(self.kb, ["customer:*"])["count"], 2)
        res = query(self.kb, ["customer:harbr"])
        self.assertIn("unknown_tags", res)

    def test_rules_rank_first(self):
        res = query(self.kb, ["customer:harbor", "action:replay-run"])["entries"]
        self.assertEqual(res[0].id, "M-a10004")  # matches both tags

    def test_text_ranking(self):
        res = query(self.kb, ["repo:core"], text="partner apps ERP adapters")["entries"]
        self.assertEqual(res[0].id, "M-a10011")

    def test_search(self):
        self.assertEqual(search(self.kb, "where are step results stored")["entries"][0].id, "M-a10003")


class TestPrompt(Base):
    def test_schema_core_here(self):
        text = render(self.kb, str(Path("~/work/harbor/sub").expanduser()))
        self.assertIn("customer: harbor(", text)
        self.assertIn("M-a10001", text)  # core
        self.assertIn("Here (customer:harbor)", text)
        self.assertIn("M-a10004", text)
        self.assertNotIn("M-a10008", text)

    def test_budget(self):
        text = render(self.kb, str(Path("~/work/harbor").expanduser()), budget_words=200)
        self.assertNotIn("M-a10004", text)
        self.assertIn("Tags (current entries)", text)


class TestHooks(Base):
    def test_action_once_per_session(self):
        first = hooks.action_context(self.kb, "gh issue create -t x", session="s1")
        self.assertIn("M-a10001", first)
        self.assertNotIn("M-a10008", first)
        self.assertEqual(hooks.action_context(self.kb, "gh issue create -t y", session="s1"), "")
        self.assertEqual(hooks.action_context(self.kb, "ls", session="s2"), "")


class TestMCP(Base):
    def test_roundtrip(self):
        msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "kb_query", "arguments": {"tags": ["action:deploy"]}}},
                {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "kb_propose", "arguments": {
                    "statement": "x", "type": "fact", "tags": ["repo:core"], "source": ["chat: t"]}}}]
        stdin, stdout = sys.stdin, sys.stdout
        sys.stdin, sys.stdout = io.StringIO("\n".join(json.dumps(m) for m in msgs)), io.StringIO()
        try:
            mcp_server.serve(self.kb.root)
            out = [json.loads(l) for l in sys.stdout.getvalue().splitlines()]
        finally:
            sys.stdin, sys.stdout = stdin, stdout
        self.assertEqual([o["id"] for o in out], [1, 2, 3, 4])
        self.assertEqual(len(out[1]["result"]["tools"]), 4)
        self.assertIn("M-a10005", out[2]["result"]["content"][0]["text"])
        self.assertEqual(len(list((self.kb.root / "inbox").glob("*.json"))), 1)


class TestCurator(Base):
    def test_apply_rules(self):
        from agentmem import curator

        def fake_llm(prompt, schema):
            return {"items": [
                {"pid": "p0", "action": "new", "target": "", "reason": "", "statement": "Harbor needs VAT ids on invoices.",
                 "type": "fact", "tags": ["customer:harbor"], "body": ""},
                {"pid": "p1", "action": "supersedes", "target": "M-a10005", "reason": "", "type": "rule", "body": "",
                 "statement": "Deploy to staging first; production after smoke test and a second review.", "tags": ["action:deploy"]},
                {"pid": "p2", "action": "duplicate", "target": "M-a10007", "reason": "", "statement": "x", "type": "fact", "tags": [], "body": ""},
                {"pid": "p3", "action": "reject", "target": "", "reason": "one-off", "statement": "x", "type": "fact", "tags": [], "body": ""},
                {"pid": "p4", "action": "new", "target": "", "reason": "", "statement": "Call bob@example.com", "type": "fact",
                 "tags": ["customer:harbor"], "body": ""}]}
        props = [{"statement": f"s{i}", "type": "fact", "tags": ["customer:harbor"], "source": [f"chat: t{i}"],
                  "origin": "user-correction"} for i in range(5)]
        rep = curator.run(self.kb, llm=fake_llm, proposals=props)
        a = rep["apply"]
        self.assertEqual((len(a["new"]), len(a["supersedes"]), len(a["duplicate"]), len(a["reject"]), len(a["invalid"])), (1, 1, 1, 1, 1))
        kb = KB.load(self.kb.root)
        deploy = {e.id for e in query(kb, ["action:deploy"])["entries"]}
        self.assertNotIn("M-a10005", deploy)
        self.assertIn("chat: t2", kb.entries["M-a10007"].source)
        self.assertTrue(list((kb.root / "reports").glob("*.md")))


class TestInstall(Base):
    def test_hooks_roundtrip(self):
        import os
        from agentmem import install
        home = self.tmp / "home"
        (home / ".claude").mkdir(parents=True)
        (home / ".claude" / "settings.json").write_text(json.dumps({"hooks": {"SessionStart": [
            {"hooks": [{"type": "command", "command": "other-hook"}]}]}, "model": "x"}))
        old = os.environ.get("HOME")
        os.environ["HOME"] = str(home)
        try:
            install.install(self.kb.root, codex=False, hooks_only=True)
            install.install(self.kb.root, codex=False, hooks_only=True)  # idempotent
            data = json.loads((home / ".claude" / "settings.json").read_text())
            cmds = [h["command"] for g in data["hooks"]["SessionStart"] for h in g["hooks"]]
            self.assertEqual(len(cmds), 2)
            self.assertIn("other-hook", cmds)
            self.assertIn("PreToolUse", data["hooks"])
            install.uninstall(codex=False, hooks_only=True)
            data = json.loads((home / ".claude" / "settings.json").read_text())
            self.assertEqual([h["command"] for g in data["hooks"]["SessionStart"] for h in g["hooks"]], ["other-hook"])
            self.assertNotIn("PreToolUse", data["hooks"])
            self.assertEqual(data["model"], "x")
        finally:
            os.environ["HOME"] = old


if __name__ == "__main__":
    unittest.main()


class ReportTest(unittest.TestCase):
    def test_reports_are_never_overwritten(self):
        from agentmem import curator
        tmp = Path(tempfile.mkdtemp())
        try:
            kb = KB(root=tmp)
            rep = {"apply": {"conflict": [{"id": "M-a", "against": "M-b"}]}, "maintenance": {}}
            first = curator.write_report(kb, rep)
            second = curator.write_report(kb, {"apply": {}, "maintenance": {}})
            self.assertNotEqual(first, second)
            self.assertIn("M-b", first.read_text())
        finally:
            shutil.rmtree(tmp)
