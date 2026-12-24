# -*- coding: utf-8 -*-
"""所有气泡统一跟随全局语音播放开关（tts.enabled）的回归测试。

跑法（Qt offscreen，不碰真实麦克风/扬声器）：
    python tests/test_voice_all_bubbles.py -v
"""
from __future__ import print_function

import os
import shutil
import sys
import tempfile
import threading
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

TMP_DIR = tempfile.mkdtemp(prefix="openpets-voice-bubbles-")
SETTINGS_FILE = os.path.join(TMP_DIR, "integrations.json")
os.environ["DESKPET_SETTINGS"] = SETTINGS_FILE


def tearDownModule():
    shutil.rmtree(TMP_DIR, ignore_errors=True)


class BubbleSpeechTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from PyQt5.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "deskpet_app_voice_bubbles", os.path.join(BASE_DIR, "deskpet1.2.py"))
        pet = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(pet)
        sys.modules["deskpet_app_voice_bubbles"] = pet
        cls.pet = pet
        cls.widget_cls = pet.FullBodyTrackingLive2DWidget

    def make_widget(self):
        pet = self.pet
        spoken = []
        bubbles = []

        class FakeBubble(object):
            def __init__(self, text, parent=None):
                bubbles.append(text)

            def show(self):
                pass

            def width(self):
                return 100

            def height(self):
                return 40

            def move(self, x, y):
                pass

        class FakeTimer(object):
            @staticmethod
            def singleShot(ms, cb):
                pass

        class Widget(object):
            _bubble_token = 0

            def hide_speech_bubble(self):
                pass

            def _place_bubble(self):
                pass

            def _hide_bubble_if(self, token):
                pass

            def play_tts_in_thread(self, text):
                spoken.append(text)

        Widget.show_speech_bubble = self.widget_cls.show_speech_bubble
        Widget.show_speech_bubble_segmented = self.widget_cls.show_speech_bubble_segmented

        old_bubble = pet.SpeechBubbleWindow
        old_timer = pet.QTimer
        pet.SpeechBubbleWindow = FakeBubble
        pet.QTimer = FakeTimer
        widget = Widget()
        self.addCleanup(lambda: setattr(pet, "SpeechBubbleWindow", old_bubble))
        self.addCleanup(lambda: setattr(pet, "QTimer", old_timer))
        return widget, bubbles, spoken

    def test_bubble_speaks_by_default(self):
        widget, bubbles, spoken = self.make_widget()
        self.widget_cls.show_speech_bubble_segmented(widget, "记忆更新：测试")
        self.assertEqual(bubbles, ["记忆更新：测试"])
        self.assertEqual(spoken, ["记忆更新：测试"])

    def test_bubble_speak_false_is_silent(self):
        widget, bubbles, spoken = self.make_widget()
        self.widget_cls.show_speech_bubble_segmented(widget, "试听中…", speak=False)
        self.assertEqual(bubbles, ["试听中…"])
        self.assertEqual(spoken, [])

    def test_legacy_bubble_entry_forwards_speak(self):
        widget, _bubbles, spoken = self.make_widget()
        self.widget_cls.show_speech_bubble(widget, "只出气泡", speak=False)
        self.assertEqual(spoken, [])
        self.widget_cls.show_speech_bubble(widget, "正常播报")
        self.assertEqual(spoken, ["正常播报"])

    def test_tts_disabled_switch_blocks_speech(self):
        submitted = []

        class FakeVoice(object):
            def submit(self, text):
                submitted.append(text)
                return {"ok": True}

        class Widget(object):
            voice = FakeVoice()

            def _voice_config(self, name):
                return {"enabled": False}

        self.widget_cls.play_tts_in_thread(Widget(), "不该出声")
        self.assertEqual(submitted, [])


class ControlSpeechTests(unittest.TestCase):
    def setUp(self):
        import deskpet_control
        self.control = deskpet_control

        class FakeWidget(object):
            controller = None

            def __init__(self):
                self.calls = []

            def show_speech_bubble_segmented(self, text, speak=True):
                self.calls.append((text, speak))

        class FakeBridge(object):
            def __init__(self):
                self.widget = FakeWidget()
                self.sent = []

            def call(self, payload, timeout=None):
                self.sent.append(dict(payload))
                return {"ok": True}

        self.bridge = FakeBridge()

    def _dispatch(self, msg):
        return self.control.PetControlBridge._dispatch(self.bridge, msg)

    def test_control_say_defaults_to_speaking(self):
        result = self._dispatch({"op": "say", "text": "记忆更新：默认播报"})
        self.assertTrue(result["ok"])
        self.assertTrue(result["data"]["speak"])
        self.assertEqual(self.bridge.widget.calls[-1], ("记忆更新：默认播报", True))

    def test_control_say_explicit_false_is_silent(self):
        result = self._dispatch({"op": "say", "text": "只显示", "speak": False})
        self.assertFalse(result["data"]["speak"])
        self.assertEqual(self.bridge.widget.calls[-1], ("只显示", False))

    def test_ingest_event_defaults_to_speaking(self):
        plane = object.__new__(self.control.ControlPlane)
        plane.bridge = self.bridge
        plane.events = self.control.EventStore()
        plane.dedupe = {}
        plane.dedupe_lock = threading.Lock()
        plane.ingest_event({"source": "rsrs", "type": "memory.update",
                            "title": "记忆更新", "text": "记忆更新：测试",
                            "dedupe_key": "rsrs|e1"})
        self.assertTrue(self.bridge.sent[-1]["speak"])
        plane.ingest_event({"source": "rsrs", "type": "memory.update",
                            "title": "静音", "text": "记忆更新：静音",
                            "speak": False, "dedupe_key": "rsrs|e2"})
        self.assertFalse(self.bridge.sent[-1]["speak"])

    def test_mcp_pet_say_follows_global_by_default(self):
        import pet_mcp_core
        sent = []

        def fake_http(method, path, payload=None, timeout=None):
            sent.append(dict(payload or {}))
            return {"ok": True, "data": {"shown": (payload or {}).get("text")}}

        old = pet_mcp_core.http_json
        pet_mcp_core.http_json = fake_http
        try:
            pet_mcp_core.call_tool("pet_say", {"text": "默认跟随"})
            pet_mcp_core.call_tool("pet_say", {"text": "显式静音", "speak": False})
        finally:
            pet_mcp_core.http_json = old
        self.assertTrue(sent[0]["speak"])
        self.assertFalse(sent[1]["speak"])


class RsrsSpeechTests(unittest.TestCase):
    def test_rsrs_defaults_have_no_legacy_speak_switch(self):
        import rsrs_watch
        cfg = rsrs_watch.load_config()
        self.assertNotIn("speak", cfg)
        self.assertNotIn("speak_actions", cfg)


if __name__ == "__main__":
    unittest.main(verbosity=2)
