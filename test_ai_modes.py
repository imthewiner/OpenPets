# -*- coding: utf-8 -*-
"""AI 双模式 / 固定兜底语 / 记忆指令 的回归测试。

运行（不需要真实麦克风/扬声器，不需要联网）：
    .venv\\Scripts\\python.exe test_ai_modes.py -v
"""
from __future__ import print_function

import json
import os
import shutil
import sys
import tempfile
import textwrap
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

TMP_DIR = tempfile.mkdtemp(prefix="openpets-ai-modes-")
SETTINGS_FILE = os.path.join(TMP_DIR, "integrations.json")
os.environ["DESKPET_SETTINGS"] = SETTINGS_FILE

import pet_ai  # noqa: E402
import pet_tools  # noqa: E402
import pet_starmem  # noqa: E402
import chart.qwen as qwen_mod  # noqa: E402


def tearDownModule():
    shutil.rmtree(TMP_DIR, ignore_errors=True)


def reset_settings():
    if os.path.exists(SETTINGS_FILE):
        os.remove(SETTINGS_FILE)


class PureAiTests(unittest.TestCase):
    def setUp(self):
        reset_settings()
        self._saved = {k: os.environ.get(k) for k in
                       ("ALIBABA_CLOUD_ACCESS_KEY_ID", "DASHSCOPE_API_KEY")}
        os.environ.pop("ALIBABA_CLOUD_ACCESS_KEY_ID", None)
        os.environ.pop("DASHSCOPE_API_KEY", None)

    def tearDown(self):
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_default_configs_present(self):
        cfg = pet_ai.load_ai_config()
        self.assertEqual(cfg["mode"], "api_key")
        self.assertTrue(cfg["fallback_replies"])
        head = pet_ai.load_headless_config()
        self.assertEqual(head["kind"], "opencode")
        self.assertEqual(head["timeout_secs"], 120)

    def test_resolve_api_key_config_then_env(self):
        cfg = dict(pet_ai.DEFAULT_AI_CONFIG, api_key="")
        self.assertEqual(pet_ai.resolve_api_key(cfg), "")
        os.environ["ALIBABA_CLOUD_ACCESS_KEY_ID"] = "env-key"
        self.assertEqual(pet_ai.resolve_api_key(cfg), "env-key")
        cfg["api_key"] = "config-key"
        self.assertEqual(pet_ai.resolve_api_key(cfg), "config-key")

    def test_resolve_backend_modes(self):
        ai = dict(pet_ai.DEFAULT_AI_CONFIG, mode="api_key", api_key="")
        backend = pet_ai.resolve_backend(ai, {})
        self.assertEqual(backend["kind"], "fallback")
        self.assertIn("未填写", backend["reason"])

        ai["api_key"] = "sk-test"
        backend = pet_ai.resolve_backend(ai, {})
        self.assertEqual(backend["kind"], "dashscope")
        self.assertEqual(backend["api_key"], "sk-test")

        ai["mode"] = "headless"
        backend = pet_ai.resolve_backend(ai, {"kind": "custom", "bin": ""})
        self.assertEqual(backend["kind"], "fallback")

        # auto：有 Key 走 Key，没 Key 且 headless 不可用也走固定兜底
        ai = dict(pet_ai.DEFAULT_AI_CONFIG, mode="auto", api_key="")
        self.assertEqual(pet_ai.resolve_backend(ai, {"kind": "custom", "bin": ""})["kind"],
                         "fallback")

    def test_fallback_reply_is_in_default_list(self):
        cfg = pet_ai.load_ai_config()
        reply = pet_ai.pick_fallback_reply(cfg)
        self.assertIn(reply, cfg["fallback_replies"])
        self.assertIn("没有大米饭了", cfg["fallback_replies"][0])

    def test_parse_memory_command(self):
        self.assertEqual(pet_ai.parse_memory_command("记住明天开会"),
                         ("remember", "明天开会"))
        self.assertEqual(pet_ai.parse_memory_command("想想 上次的会议"),
                         ("recall", "上次的会议"))
        self.assertEqual(pet_ai.parse_memory_command("记住：买牛奶"),
                         ("remember", "买牛奶"))
        self.assertEqual(pet_ai.parse_memory_command("想想，我的生日"),
                         ("recall", "我的生日"))
        self.assertEqual(pet_ai.parse_memory_command("记住"), ("remember", ""))
        self.assertEqual(pet_ai.parse_memory_command("想想"), ("recall", ""))
        self.assertIsNone(pet_ai.parse_memory_command("你好"))
        self.assertIsNone(pet_ai.parse_memory_command(""))

    def test_build_args_opencode_qoder_custom(self):
        cfg = {"kind": "opencode", "model": "opencode-go/deepseek-v4.1-flash",
               "agent": "chat", "auto": True, "extra_args": ["--standalone"]}
        args = pet_ai.build_args(cfg, "hello", session="ses_1")
        self.assertEqual(args[:3], ["run", "--format", "json"])
        self.assertIn("--auto", args)
        self.assertIn("-m", args)
        self.assertIn("opencode-go/deepseek-v4.1-flash", args)
        self.assertIn("--agent", args)
        self.assertIn("--session", args)
        self.assertEqual(args[-1], "hello")

        qargs = pet_ai.build_args(
            {"kind": "qoder", "max_turns": 2, "model": "auto",
             "disallowed_tools": "Bash,Edit"}, "hi")
        self.assertEqual(qargs[:5], ["-p", "hi", "-f", "json", "-q"])
        self.assertIn("--max-turns", qargs)
        self.assertIn("--disallowed-tools", qargs)

        cargs = pet_ai.build_args(
            {"kind": "custom", "args": ["run", "--model", "{model}", "{prompt}", "{session}"],
             "model": "m1"}, "hi", session="s1")
        self.assertEqual(cargs, ["run", "--model", "m1", "hi", "s1"])

        sargs = pet_ai.build_args(
            {"kind": "opencode", "model": "m", "standalone": True}, "hi")
        self.assertIn("--standalone", sargs)

    def test_allowed_tools_parsing_and_workspace_permissions(self):
        self.assertEqual(pet_ai.allowed_tools({}), [])
        self.assertEqual(pet_ai.allowed_tools({"allow_tools": "webfetch, websearch, webfetch"}),
                         ["webfetch", "websearch"])
        default_tools = pet_ai.allowed_tools(pet_ai.DEFAULT_HEADLESS_CONFIG)
        self.assertIn("webfetch", default_tools)
        self.assertIn("websearch", default_tools)

        work = os.path.join(TMP_DIR, "agent-work")
        os.makedirs(work, exist_ok=True)
        conf = os.path.join(work, "opencode.json")
        # 旧版应用写出的全拒配置会被升级为“全拒 + 放行只读联网工具”
        with open(conf, "w", encoding="utf-8") as f:
            json.dump({"$schema": "https://opencode.ai/config.json",
                       "permissions": [{"action": "*", "resource": "*",
                                        "effect": "deny"}]}, f)
        pet_ai._workspace_dir({"workdir": work, "allow_tools": ["webfetch"]}, "opencode")
        with open(conf, encoding="utf-8") as handle:
            saved = json.load(handle)
        pairs = [(p["action"], p["effect"]) for p in saved["permissions"]]
        self.assertIn(("*", "deny"), pairs)
        self.assertIn(("webfetch", "allow"), pairs)
        self.assertNotIn(("shell", "allow"), pairs)

        # 用户自定义配置（含其他字段）不被覆盖
        custom = {"$schema": "https://opencode.ai/config.json",
                  "permissions": [{"action": "*", "resource": "*", "effect": "deny"}],
                  "model": "custom/model"}
        with open(conf, "w", encoding="utf-8") as f:
            json.dump(custom, f)
        pet_ai._workspace_dir({"workdir": work, "allow_tools": []}, "opencode")
        with open(conf, encoding="utf-8") as handle:
            self.assertEqual(json.load(handle), custom)

    def test_bypass_unreachable_proxy(self):
        env = {"HTTPS_PROXY": "http://127.0.0.1:1"}
        self.assertEqual(pet_ai._proxy_host_port(env), ("127.0.0.1", 1))
        self.assertTrue(pet_ai._bypass_unreachable_proxy(env))
        self.assertEqual(env.get("NO_PROXY"), "*")
        self.assertEqual(env.get("no_proxy"), "*")

    def test_weather_tool_formats_and_failure(self):
        def fake_get(url, params=None, timeout=None):
            if "geocoding" in url:
                return {"results": [{"name": "北京", "country": "中国", "admin1": "北京市",
                                     "latitude": 39.9, "longitude": 116.4}]}
            return {
                "current": {"temperature_2m": -2.7, "apparent_temperature": -6.5,
                            "relative_humidity_2m": 42, "weather_code": 3,
                            "wind_speed_10m": 2.2, "time": "2026-12-24T10:00"},
                "daily": {"temperature_2m_max": [3.1], "temperature_2m_min": [-5.2],
                          "weather_code": [3]},
            }
        old_http = pet_tools._http_get_json
        pet_tools._http_get_json = fake_get
        try:
            ok, text = pet_tools.query_weather("北京")
        finally:
            pet_tools._http_get_json = old_http
        self.assertTrue(ok)
        self.assertIn("北京", text)
        self.assertIn("阴", text)
        self.assertIn("-2.7°C", text)
        self.assertIn("3.1°C", text)

        def boom_get(url, params=None, timeout=None):
            raise RuntimeError("网络请求失败：proxy down")
        pet_tools._http_get_json = boom_get
        try:
            ok2, text2 = pet_tools.query_weather("北京")
            tool_text = pet_tools.execute_tool("get_weather", {"city": "北京"})
        finally:
            pet_tools._http_get_json = old_http
        self.assertFalse(ok2)
        self.assertIn("天气查询失败", text2)
        self.assertIn("没查到实时天气", tool_text)
        self.assertIn("未知工具", pet_tools.execute_tool("nope", {}))

    def test_chat_with_qwen_tool_call_loop_and_fallback(self):
        requests_seen = []

        class FakeResponse(object):
            def __init__(self, payload):
                self.payload = payload

            def raise_for_status(self):
                return None

            def json(self):
                return self.payload

        def tool_payload():
            return {"output": {"choices": [{"message": {
                "role": "assistant", "content": "",
                "tool_calls": [{"id": "call_1", "type": "function",
                                "function": {"name": "get_weather",
                                             "arguments": '{"city": "北京"}'}}],
            }}]}}

        def text_payload(text):
            return {"output": {"choices": [{"message": {
                "role": "assistant", "content": text}}]}}

        old_post = qwen_mod.requests.post
        try:
            payloads = [tool_payload(), text_payload("北京现在阴天，-2.7°C。")]
            qwen_mod.requests.post = lambda url, headers=None, json=None, timeout=None: (
                requests_seen.append(json) or FakeResponse(payloads.pop(0)))
            called = []

            def runner(name, args):
                called.append((name, args))
                return "北京：当前阴，气温 -2.7°C"

            history = []
            reply, updated = qwen_mod.chat_with_qwen(
                "key", "北京天气怎么样", history=history, system="人设",
                tools=pet_tools.TOOL_SCHEMAS, tool_runner=runner)
            self.assertEqual(reply, "北京现在阴天，-2.7°C。")
            self.assertEqual(called, [("get_weather", {"city": "北京"})])
            self.assertEqual(len(requests_seen), 2)
            first = requests_seen[0]
            self.assertEqual(first["parameters"]["tools"], pet_tools.TOOL_SCHEMAS)
            self.assertEqual(first["input"]["messages"][0]["role"], "system")
            second_msgs = requests_seen[1]["input"]["messages"]
            self.assertEqual(second_msgs[0]["role"], "system")
            self.assertEqual(second_msgs[2]["role"], "assistant")
            self.assertEqual(second_msgs[2]["tool_calls"][0]["id"], "call_1")
            self.assertEqual(second_msgs[3], {
                "role": "tool", "name": "get_weather",
                "content": "北京：当前阴，气温 -2.7°C", "tool_call_id": "call_1"})
            self.assertEqual([m["role"] for m in updated], ["user", "assistant"])
            self.assertEqual(updated[-1]["content"], "北京现在阴天，-2.7°C。")
            self.assertEqual(history, updated)

            # 工具执行异常交回模型，模型仍能给出兜底回复
            payloads = [tool_payload(), text_payload("没查到实时天气，北京冬天通常很冷。")]
            requests_seen = []
            qwen_mod.requests.post = lambda url, headers=None, json=None, timeout=None: (
                requests_seen.append(json) or FakeResponse(payloads.pop(0)))

            def bad_runner(name, args):
                raise RuntimeError("boom")

            reply2, _ = qwen_mod.chat_with_qwen(
                "key", "北京天气", tools=pet_tools.TOOL_SCHEMAS, tool_runner=bad_runner)
            self.assertIn("没查到实时天气", reply2)
            tool_msg = requests_seen[1]["input"]["messages"][-1]
            self.assertIn("工具执行失败", tool_msg["content"])
        finally:
            qwen_mod.requests.post = old_post

    def test_parse_output_variants(self):
        ndjson = "\n".join([
            json.dumps({"type": "step_start", "sessionID": "ses_a",
                        "part": {"sessionID": "ses_a"}}),
            json.dumps({"type": "text", "sessionID": "ses_a",
                        "part": {"messageID": "m1", "text": "你"}}),
            json.dumps({"type": "text", "sessionID": "ses_a",
                        "part": {"messageID": "m1", "text": "好"}}),
        ])
        self.assertEqual(pet_ai.parse_output("opencode", ndjson), "你好")
        self.assertEqual(pet_ai._parse_session(ndjson), "ses_a")
        self.assertEqual(pet_ai.parse_output("qoder", json.dumps({"type": "result", "result": "ok"})), "ok")
        self.assertEqual(pet_ai.parse_output("custom", json.dumps({"result": "ok2"}), "json"), "ok2")
        self.assertEqual(pet_ai.parse_output("custom", "plain text", "text"), "plain text")

    def test_ask_agent_custom_cli_and_timeout(self):
        script = os.path.join(TMP_DIR, "fake_cli.py")
        with open(script, "w", encoding="utf-8") as f:
            f.write(textwrap.dedent("""
                import json, sys, time
                if len(sys.argv) > 1 and sys.argv[1] == "sleep":
                    time.sleep(3)
                print(json.dumps({"type": "step_start", "sessionID": "ses_test"}))
                print(json.dumps({"type": "text", "sessionID": "ses_test",
                                  "part": {"messageID": "m1", "text": "hello " + sys.argv[-1]}}))
            """))
        work = os.path.join(TMP_DIR, "work")
        cfg = {"kind": "custom", "bin": sys.executable,
               "args": [script, "{prompt}"], "output": "opencode-json",
               "workdir": work, "timeout_secs": 20}
        result = pet_ai.ask_agent(cfg, "world")
        self.assertEqual(result["text"], "hello world")
        self.assertEqual(result["session"], "ses_test")
        self.assertTrue(os.path.isdir(work))

        cfg["args"] = [script, "sleep", "{prompt}"]
        with self.assertRaises(RuntimeError) as ctx:
            pet_ai.ask_agent(cfg, "x", timeout=0.3)
        self.assertIn("超时", str(ctx.exception))


class MemoryCommandTests(unittest.TestCase):
    class FakeMemory(object):
        def __init__(self, remember_result=None, items=None, ready=True):
            self.ready = ready
            self.remember_result = remember_result or {"ok": True}
            self.items = items or []
            self.remembered = []
            self.queries = []

        def available(self):
            return self.ready

        def remember(self, text, title=None, source="chat"):
            self.remembered.append((text, title, source))
            return self.remember_result

        def recall_items(self, query):
            self.queries.append(query)
            return self.items

    class FakePlane(object):
        def __init__(self, memory=None, state=None):
            self.memory = memory
            self.state = state or {"ready": True}

        def ensure_memory_ready(self):
            return dict(self.state)

    def test_remember_writes_starmem(self):
        mem = self.FakeMemory()
        reply = pet_ai.execute_memory_command(self.FakePlane(mem), "remember", "明天要交报告")
        self.assertIn("记住啦", reply)
        self.assertEqual(mem.remembered[0][0], "明天要交报告")
        self.assertEqual(mem.remembered[0][2], "chat")

    def test_remember_duplicate_and_error(self):
        mem = self.FakeMemory(remember_result={"ok": True, "skipped": True})
        reply = pet_ai.execute_memory_command(self.FakePlane(mem), "remember", "同一件事")
        self.assertIn("记住过", reply)
        mem = self.FakeMemory(remember_result={"ok": False, "error": {"message": "写满"}})
        reply = pet_ai.execute_memory_command(self.FakePlane(mem), "remember", "x")
        self.assertIn("没记住", reply)
        self.assertIn("写满", reply)

    def test_recall_formats_items(self):
        mem = self.FakeMemory(items=[
            {"title": "买牛奶", "summary": "周五买了牛奶", "occurred_at": "2026-12-23T10:00:00"},
            {"title": "开会", "summary": "明天开会", "occurred_at": "2026-12-22"},
        ])
        reply = pet_ai.execute_memory_command(self.FakePlane(mem), "recall", "牛奶")
        self.assertIn("买牛奶", reply)
        self.assertIn("周五买了牛奶", reply)
        self.assertEqual(mem.queries, ["牛奶"])
        mem2 = self.FakeMemory(items=[])
        reply2 = pet_ai.execute_memory_command(self.FakePlane(mem2), "recall", "不存在")
        self.assertIn("没找到", reply2)

    def test_memory_unavailable_and_empty_content(self):
        self.assertIn("写上内容", pet_ai.execute_memory_command(None, "remember", ""))
        self.assertIn("写上关键词", pet_ai.execute_memory_command(None, "recall", " "))
        self.assertIn("控制面", pet_ai.execute_memory_command(None, "remember", "x"))
        plane = self.FakePlane(memory=None, state={"ready": False, "last_error": "未启用"})
        self.assertIn("还没准备好", pet_ai.execute_memory_command(plane, "recall", "x"))

    def test_starmem_recall_items_uses_brief_projection(self):
        mem = object.__new__(pet_starmem.StarmemMemory)
        mem.cfg = {"semantic": False, "recall_limit": 5}
        mem._counters = {"recalls": 0, "empty_recalls": 0}
        mem.available = lambda: True
        calls = []

        def fake_call(payload, timeout=8.0):
            calls.append(payload)
            return {"ok": True, "data": {"results": [
                {"id": "1", "title": "T", "summary": "S",
                 "occurred_at": "2026-12-23T00:00:00"}]}}

        mem._call = fake_call
        items = mem.recall_items("query")
        self.assertEqual(items[0]["title"], "T")
        self.assertIn("--brief", calls[0]["argv"])
        self.assertIn("--lexical", calls[0]["argv"])


class UiIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PyQt5.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "deskpet_app_ai", os.path.join(BASE_DIR, "deskpet1.2.py"))
        pet = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(pet)
        sys.modules["deskpet_app_ai"] = pet
        cls.pet = pet

    def setUp(self):
        reset_settings()

    def test_settings_menu_has_ai_entries_and_saves_mode(self):
        from PyQt5.QtWidgets import QMenu
        pet = self.pet
        widget_cls = pet.FullBodyTrackingLive2DWidget

        class Stub(object):
            api_key = ""

            def __init__(self):
                self.messages = []

            def show_speech_bubble_segmented(self, text, speak=True):
                self.messages.append(text)

        for name in ("_add_action", "_ai_config", "_headless_config",
                     "_save_ai_options", "_save_headless_options",
                     "_set_ai_mode", "_set_headless_kind", "_show_headless_status",
                     "_prompt_ai_api_key", "_prompt_headless_value",
                     "_build_ai_menu"):
            setattr(Stub, name, getattr(widget_cls, name))
        stub = Stub()
        menu = QMenu()
        stub._build_ai_menu(menu)
        texts = [a.text() for a in menu.actions()]
        self.assertIn("API Key（百炼）", texts)
        self.assertIn("Headless Agent（本地）", texts)
        self.assertIn("填写 API Key…", texts)
        headherents = [a.text() for a in menu.actions() if a.menu() is not None][0]
        self.assertEqual(headherents, "Headless 设置")

        action = next(a for a in menu.actions() if a.text() == "Headless Agent（本地）")
        action.trigger()
        with open(SETTINGS_FILE, encoding="utf-8") as f:
            saved = json.load(f)
        self.assertEqual(saved["ai"]["mode"], "headless")

    def test_dialog_window_has_ai_config_button_and_signal(self):
        from PyQt5.QtWidgets import QPushButton
        pet = self.pet
        dialog = pet.DialogWindow()
        buttons = [b.text() for b in dialog.findChildren(QPushButton)]
        self.assertIn("AI 配置", buttons)
        dialog.set_ai_status("AI：Headless 模式")
        self.assertIn("Headless", dialog.ai_status_label.text())
        fired = []
        dialog.ai_config_requested.connect(lambda: fired.append(True))
        button = next(b for b in dialog.findChildren(QPushButton)
                      if b.text() == "AI 配置")
        button.click()
        self.assertEqual(fired, [True])

    def test_ai_status_text_reports_mode(self):
        pet = self.pet
        widget_cls = pet.FullBodyTrackingLive2DWidget

        class Stub(object):
            pass

        stub = Stub()
        stub._ai_status_text = widget_cls._ai_status_text.__get__(stub, Stub)
        old = pet.pet_ai.resolve_backend
        try:
            pet.pet_ai.resolve_backend = lambda *a, **k: {
                "kind": "fallback", "reason": "未填写 DashScope API Key"}
            self.assertIn("固定回复", stub._ai_status_text())
            self.assertIn("AI 配置", stub._ai_status_text())
            pet.pet_ai.resolve_backend = lambda *a, **k: {
                "kind": "headless", "config": {"kind": "opencode"}}
            self.assertIn("Headless", stub._ai_status_text())
            pet.pet_ai.resolve_backend = lambda *a, **k: {"kind": "dashscope"}
            self.assertIn("API Key", stub._ai_status_text())
        finally:
            pet.pet_ai.resolve_backend = old

    def test_qwen_thread_api_key_passes_tools(self):
        pet = self.pet
        captured = {}

        def fake_chat(api_key, message, **kwargs):
            captured["api_key"] = api_key
            captured["message"] = message
            captured.update(kwargs)
            return "查到了，今天晴。", list(kwargs.get("history") or []) + [
                {"role": "user", "content": message},
                {"role": "assistant", "content": "查到了，今天晴。"}]

        old = pet.qwen.chat_with_qwen
        pet.qwen.chat_with_qwen = fake_chat
        try:
            thread = pet.QwenResponseThread("key-1", "北京天气怎么样", [],
                                            backend="dashscope")
            got = []
            thread.response_ready.connect(lambda u, r, h: got.append((u, r, h)))
            thread.run()
        finally:
            pet.qwen.chat_with_qwen = old
        self.assertEqual(got[0][1], "查到了，今天晴。")
        self.assertEqual(captured["tools"], pet_tools.TOOL_SCHEMAS)
        self.assertTrue(callable(captured["tool_runner"]))
        self.assertIn(pet_tools.TOOL_PROMPT_HINT, captured["system"])
        self.assertEqual(captured["max_tool_rounds"], 3)

    def test_headless_thread_adds_tool_hint_when_allowed(self):
        pet = self.pet
        captured = {}

        def fake_ask(cfg, prompt, session=""):
            captured["prompt"] = prompt
            return {"text": "我查一下", "session": "ses_x"}

        old = pet.pet_ai.ask_agent
        pet.pet_ai.ask_agent = fake_ask
        try:
            thread = pet.QwenResponseThread(
                "", "北京天气", [], persona="人设", backend="headless",
                agent_config={"kind": "opencode", "allow_tools": ["webfetch"]})
            thread.run()
        finally:
            pet.pet_ai.ask_agent = old
        self.assertIn("wttr.in", captured["prompt"])
        self.assertIn("人设", captured["prompt"])
        self.assertIn("北京天气", captured["prompt"])

    def test_process_dialog_no_key_uses_fallback(self):
        pet = self.pet
        widget_cls = pet.FullBodyTrackingLive2DWidget

        class Stub(object):
            def __init__(self):
                self.bubbles = []
                self.tts = []
                self.control_plane = None
                self.api_key = ""
                self.conversation_history = []
                self.qwen_thread = None

            def show_speech_bubble_segmented(self, text, speak=True):
                self.bubbles.append(text)
                if speak:
                    self.play_tts_in_thread(text)

            def play_tts_in_thread(self, text):
                self.tts.append(text)

        for name in ("process_dialog_text", "memory_context_provider"):
            setattr(Stub, name, getattr(widget_cls, name))
        stub = Stub()
        saved = {k: os.environ.pop(k, None) for k in
                 ("ALIBABA_CLOUD_ACCESS_KEY_ID", "DASHSCOPE_API_KEY")}
        try:
            pet_ai.resolve_backend(dict(pet_ai.DEFAULT_AI_CONFIG), {})
            old_resolve = pet.pet_ai.resolve_backend
            old_pick = pet.pet_ai.pick_fallback_reply
            pet.pet_ai.resolve_backend = lambda *a, **k: {"kind": "fallback", "reason": "test"}
            try:
                stub.process_dialog_text("你好")
            finally:
                pet.pet_ai.resolve_backend = old_resolve
                pet.pet_ai.pick_fallback_reply = old_pick
        finally:
            for k, v in saved.items():
                if v is not None:
                    os.environ[k] = v
        self.assertEqual(len(stub.bubbles), 1)
        self.assertIn(stub.bubbles[0], pet_ai.DEFAULT_FALLBACK_REPLIES)
        self.assertEqual(stub.tts, stub.bubbles)
        self.assertIsNone(stub.qwen_thread)

    def test_qwen_thread_headless_calls_agent_and_saves_session(self):
        pet = self.pet
        captured = {}

        def fake_ask(cfg, prompt, session=""):
            captured["cfg"] = cfg
            captured["prompt"] = prompt
            captured["session"] = session
            return {"text": "你好呀", "session": "ses_new"}

        old = pet.pet_ai.ask_agent
        pet.pet_ai.ask_agent = fake_ask
        try:
            thread = pet.QwenResponseThread(
                "", "在吗", [], persona="桌宠人设", backend="headless",
                agent_config={"kind": "custom", "bin": "x"}, agent_session="ses_old")
            got = []
            thread.response_ready.connect(lambda u, r, h: got.append((u, r, h)))
            thread.run()
        finally:
            pet.pet_ai.ask_agent = old
        self.assertEqual(got[0][1], "你好呀")
        self.assertEqual(thread.agent_session, "ses_new")
        self.assertEqual(captured["session"], "ses_old")
        self.assertIn("桌宠人设", captured["prompt"])
        self.assertIn("在吗", captured["prompt"])
        self.assertEqual(got[0][2][-1], {"role": "assistant", "content": "你好呀"})

    def test_process_dialog_memory_command_bypasses_ai(self):
        pet = self.pet
        widget_cls = pet.FullBodyTrackingLive2DWidget
        captured = {}

        class FakeThread(object):
            def __init__(self, plane, action, content, parent=None):
                captured.update(action=action, content=content)
                self.plane = plane

            def reply_ready(self):
                pass

            class _Signal(object):
                def connect(self, cb):
                    pass

            reply_ready = property(lambda self: FakeThread._Signal())
            started = False

            def start(self):
                FakeThread.started = True

        old_thread = pet.MemoryCommandThread
        pet.MemoryCommandThread = FakeThread
        try:
            class Stub(object):
                control_plane = None
                api_key = ""
                conversation_history = []
                qwen_thread = None

                def show_speech_bubble_segmented(self, text, speak=True):
                    pass

                def play_tts_in_thread(self, text):
                    pass

                def on_memory_command_reply(self, reply):
                    pass

            widget_cls.process_dialog_text(Stub(), "记住 明天要交报告")
            self.assertEqual(captured["action"], "remember")
            self.assertEqual(captured["content"], "明天要交报告")
            self.assertTrue(FakeThread.started)
            widget_cls.process_dialog_text(Stub(), "想想 报告")
            self.assertEqual(captured["action"], "recall")
        finally:
            pet.MemoryCommandThread = old_thread


if __name__ == "__main__":
    unittest.main(verbosity=2)
