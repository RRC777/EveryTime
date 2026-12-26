"""No network, login, desktop records or real schedules needed for these tests."""
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

import assistant_plan as plan
import codex_client as codex
import planner
import research


def stream(obj, web=True, complete=True):
    events = [{"type": "turn.started"}]
    if web:
        events.append({"type": "item.completed", "item": {"type": "web_search", "query": "test"}})
    events.append({"type": "item.completed", "item": {
        "type": "agent_message", "text": json.dumps(obj, ensure_ascii=False)}})
    if complete:
        events.append({"type": "turn.completed"})
    return "\n".join(map(json.dumps, events)).encode()


class ConnectedTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.enterContext(patch.object(planner, "DB", Path(tmp.name) / "isolated.db"))
        planner.initialize()
        self.day = planner.today()
        planner.save_task(self.day, dict(title="不应出现在搜索词中的内部信息"))
        self.before = planner.snapshot(self.day)
        self.source = dict(title="剪辑指南", url="https://example.com/docs")
        self.answer = dict(reply="先检查素材 [1]", sources=[self.source])

    def test_no_login_never_runs_inference(self):
        with patch.object(codex, "logged_in", return_value=False), patch("subprocess.Popen") as f:
            with self.assertRaisesRegex(ValueError, "未登录"):
                codex.Codex(True).ask([])
            f.assert_not_called()

    def test_standard_command(self):
        args = codex.command("codex.exe", "s.json", True)
        for flag in ('web_search="live"', "--ephemeral", "--json", "read-only", "--ignore-user-config"):
            self.assertIn(flag, args)
        self.assertIn('web_search="disabled"', codex.command("codex.exe", "s.json", False))
        self.assertEqual(args[-1], "-")
        self.assertNotIn("--dangerously-bypass-approvals-and-sandbox", args)

    def test_schema(self):
        fields = codex.strict_schema(plan.SCHEMA, True)["properties"]
        self.assertEqual(set(fields), {"reply", "sources", "actions"})
        ops = fields["actions"]["items"]["anyOf"]
        self.assertEqual(set(v["required"][0] for v in ops), set(plan.ACTIONS))
        self.assertIn('"const"', json.dumps(plan.SCHEMA))

    def test_require_real_tool_event(self):
        for raw in [stream(self.answer, web=False), stream(self.answer, complete=False),
                    stream(dict(reply="猜测", sources=[])), stream(dict(reply="不安全", sources=[
                        dict(title="伪链接", url="file:///a")]))]:
            with self.assertRaises(ValueError):
                codex.parse_events(raw, True, False)

    def test_offline_cloud(self):
        reply, sources = codex.parse_events(stream({"reply": "中文"}, web=False), False, False)
        self.assertEqual((reply, sources), ("中文", []))

    def test_no_daily_data(self):
        fake = Mock()
        fake.ask.return_value = ("Codex", "分析")
        plan.ask(fake, self.before, "私有历史", "分析素材", False, include_day=False)
        sent = str(fake.ask.call_args)
        self.assertNotIn("内部信息", sent)
        self.assertNotIn("私有历史", sent)
        self.assertIn("分析素材", sent)
        with self.assertRaises(ValueError):
            plan.ask(fake, self.before, "", "生成", True, include_day=False)

    def test_codex_plan_preview_and_save(self):
        obj = dict(self.answer, actions=[{"budget": {"minutes": 80}}, {"add": dict(
            title="检查成片", estimate=60, priority="优先", steps=["导出", "核对"])}])
        model = codex.Codex(True)
        proc = Mock(returncode=0)
        proc.communicate.return_value = (stream(obj), b"")
        with patch.object(codex, "logged_in", return_value=True), patch.object(codex, "executable", return_value="codex.exe"), \
                patch("subprocess.Popen") as run:
            run.return_value.__enter__.return_value = proc
            reply = plan.ask(model, self.before, "", "请检查成片", True)
            self.assertNotIn("内部信息", str(run.call_args))
            self.assertIn("内部信息", proc.communicate.call_args.args[0].decode())
            self.assertEqual(reply[3]["budget"], 80)
            self.assertEqual(len(model.sources), 1)
            self.assertEqual(self.before, planner.snapshot(self.day))
            plan.process(self.before, reply[2], commit=True)
            self.assertEqual(planner.snapshot(self.day)["tasks"][0]["title"], "检查成片")

    def test_forbidden_plan(self):
        obj = dict(self.answer, actions=[dict(delete=dict(id=1))])
        raw, _ = codex.parse_events(stream(obj), True, True)
        fake = Mock()
        fake.ask.return_value = ("test", raw)
        with self.assertRaises(ValueError):
            plan.ask(fake, self.before, "", "生成", True)
        self.assertEqual(self.before, planner.snapshot(self.day))

    def test_url_validation(self):
        self.assertTrue(research.public_url("https://docs.example.com/a?b=1"))
        for url in [None, "javascript:alert()", "file:///C:/abc", "https://a@b.com",
                    "http://127.0.0.1", "http://localhost", "http://a.local", "https://a.b.com\\@bad.org"]:
            self.assertFalse(research.public_url(url))

    def test_history_uses_only_assistant_output(self):
        turns = [dict(items=[dict(type="userMessage", text="private"),
                             dict(type="agentMessage", text="最近的答复"),
                             dict(type="commandExecution", text="secret"),
                             dict(type="agentMessage", text="working", phase="commentary")])]
        with patch("codex_client.history_request", return_value=turns) as request:
            self.assertEqual(codex.last_reply("selected"), "最近的答复")
            self.assertEqual(request.call_args.args[1]["threadId"], "selected")

    def test_timeout_stops_codex(self):
        proc = Mock()
        proc.communicate.side_effect = [subprocess.TimeoutExpired("codex", 240), (b"", b"")]
        with patch.object(codex, "logged_in", return_value=True), patch.object(codex, "executable", return_value="codex.exe"), \
                patch("subprocess.Popen") as run:
            run.return_value.__enter__.return_value = proc
            with self.assertRaisesRegex(ValueError, "超时"):
                plan.ask(codex.Codex(True), self.before, "", "检查", False)
            proc.kill.assert_called_once()


if __name__ == "__main__":
    unittest.main()
