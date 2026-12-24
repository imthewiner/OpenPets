# -*- coding: utf-8 -*-
"""语音设置自测：配置三层合并、ASR/TTS 配置解析、右键菜单构建与保存。

跑法（不碰真实麦克风/扬声器，菜单用 Qt offscreen 平台）：
    python test_voice_settings.py -v
需要 %LOCALAPPDATA% 可写；测试用临时 DESKPET_SETTINGS，不改本机真实配置。
"""
from __future__ import print_function

import json
import os
import shutil
import sys
import tempfile
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

TMP_DIR = tempfile.mkdtemp(prefix="deskpet-voice-settings-")
SETTINGS_FILE = os.path.join(TMP_DIR, "integrations.json")
os.environ["DESKPET_SETTINGS"] = SETTINGS_FILE


def tearDownModule():
    shutil.rmtree(TMP_DIR, ignore_errors=True)


def read_settings():
    if not os.path.exists(SETTINGS_FILE):
        return {}
    with open(SETTINGS_FILE, encoding="utf-8") as handle:
        return json.load(handle)


class SettingsMergeTests(unittest.TestCase):
    def setUp(self):
        if os.path.exists(SETTINGS_FILE):
            os.remove(SETTINGS_FILE)
        import deskpet_settings
        self.settings = deskpet_settings

    def test_builtin_has_voice_sections(self):
        cfg = self.settings.load_all()
        self.assertIn("asr", cfg)
        self.assertIn("tts", cfg)
        self.assertTrue(cfg["asr"]["enabled"])
        self.assertTrue(cfg["tts"]["enabled"])
        self.assertEqual(cfg["asr"]["model"], "paraformer-realtime-v2")
        self.assertEqual(cfg["tts"]["model"], "cosyvoice-v2")

    def test_user_layer_overrides_and_isolated(self):
        self.settings.save_section("asr", {"enabled": False, "model": "paraformer-realtime-v1"})
        self.settings.save_section("tts", {"voice": "longwan_v2", "volume": 40})
        asr = self.settings.section("asr")
        tts = self.settings.section("tts")
        self.assertFalse(asr["enabled"])
        self.assertEqual(asr["model"], "paraformer-realtime-v1")
        self.assertEqual(tts["voice"], "longwan_v2")
        self.assertEqual(tts["volume"], 40)
        # 只写用户层，仓库文件不动
        data = read_settings()
        self.assertFalse(data["asr"]["enabled"])
        self.assertEqual(data["tts"]["voice"], "longwan_v2")

    def test_saving_one_key_keeps_others(self):
        self.settings.save_section("tts", {"voice": "longyue_v2"})
        self.settings.save_section("tts", {"rate": "+10%"})
        tts = self.settings.section("tts")
        self.assertEqual(tts["voice"], "longyue_v2")
        self.assertEqual(tts["rate"], "+10%")
        self.assertEqual(tts["volume"], 90)


class AsrConfigTests(unittest.TestCase):
    def setUp(self):
        if os.path.exists(SETTINGS_FILE):
            os.remove(SETTINGS_FILE)
        import deskpet_settings
        self.settings = deskpet_settings
        import chart.asr2 as asr2
        self.asr2 = asr2
        self._saved_key = os.environ.pop("ALIBABA_CLOUD_ACCESS_KEY_ID", None)
        self._saved_alt = os.environ.pop("DASHSCOPE_API_KEY", None)

    def tearDown(self):
        if self._saved_key is not None:
            os.environ["ALIBABA_CLOUD_ACCESS_KEY_ID"] = self._saved_key
        if self._saved_alt is not None:
            os.environ["DASHSCOPE_API_KEY"] = self._saved_alt

    def test_defaults_and_override(self):
        cfg = self.asr2.load_asr_config({"model": "paraformer-realtime-v1"})
        self.assertEqual(cfg["model"], "paraformer-realtime-v1")
        self.assertAlmostEqual(cfg["silence_timeout"], 1.2)
        self.assertIn("paraformer-realtime-v2", [m for m, _ in self.asr2.ASR_MODELS])

    def test_settings_layer_reaches_asr(self):
        self.settings.save_section("asr", {"silence_timeout": 2.0, "auto_submit": False})
        cfg = self.asr2.load_asr_config()
        self.assertAlmostEqual(cfg["silence_timeout"], 2.0)
        self.assertFalse(cfg["auto_submit"])

    def test_ready_requires_key_and_enabled(self):
        ready, detail = self.asr2.asr_ready({"enabled": False})
        self.assertFalse(ready)
        self.assertEqual(detail, "已关闭")
        ready, detail = self.asr2.asr_ready({"enabled": True,
                                             "api_key_env": "DESKPET_TEST_MISSING_KEY"})
        self.assertFalse(ready)
        self.assertIn("未配置", detail)
        os.environ["DESKPET_TEST_MISSING_KEY"] = "sk-test"
        try:
            ready, detail = self.asr2.asr_ready({"enabled": True,
                                                 "api_key_env": "DESKPET_TEST_MISSING_KEY"})
            self.assertTrue(ready)
            self.assertIn("paraformer", detail)
        finally:
            os.environ.pop("DESKPET_TEST_MISSING_KEY", None)

    def test_disabled_asr_skips_microphone(self):
        # 关掉时直接返回，不该打开音频设备（这里没有麦克风也不该报错）
        self.assertIsNone(self.asr2.speech_to_text(config={"enabled": False}))
        self.assertIsNone(self.asr2.speech_to_text(
            config={"enabled": True, "api_key_env": "DESKPET_TEST_MISSING_KEY"}))


class TtsConfigTests(unittest.TestCase):
    def setUp(self):
        if os.path.exists(SETTINGS_FILE):
            os.remove(SETTINGS_FILE)
        import deskpet_voice as voice
        self.voice = voice

    def test_defaults(self):
        cfg = self.voice.load_tts_config()
        self.assertTrue(cfg["enabled"])
        self.assertEqual(cfg["provider"], "auto")
        self.assertEqual(cfg["model"], "cosyvoice-v2")
        self.assertEqual(cfg["volume"], 90)

    def test_user_layer_overrides(self):
        import deskpet_settings
        deskpet_settings.save_section("tts", {"provider": "sapi", "voice": "longwan_v2",
                                              "volume": 50, "lip_sync": False})
        cfg = self.voice.load_tts_config()
        self.assertEqual(cfg["provider"], "sapi")
        self.assertEqual(cfg["voice"], "longwan_v2")
        self.assertEqual(cfg["volume"], 50)
        self.assertFalse(cfg["lip_sync"])

    def test_provider_chain_selection(self):
        chain = self.voice.provider_chain({"provider": "auto"})
        self.assertEqual([p.name for p in chain], ["dashscope", "edge-tts", "sapi"])
        chain = self.voice.provider_chain({"provider": "sapi", "sapi_voice": "Huihui"})
        self.assertEqual([p.name for p in chain], ["sapi"])
        self.assertEqual(chain[0].default_voice, "Huihui")
        chain = self.voice.provider_chain({"provider": "edge-tts",
                                           "edge_voice": "zh-CN-YunxiNeural"})
        self.assertEqual([p.name for p in chain], ["edge-tts"])
        self.assertEqual(chain[0].default_voice, "zh-CN-YunxiNeural")

    def test_model_and_voice_reach_dashscope(self):
        chain = self.voice.provider_chain({"provider": "dashscope",
                                           "model": "cosyvoice-v2",
                                           "voice": "longyue_v2"})
        self.assertEqual(chain[0].model, "cosyvoice-v2")
        self.assertEqual(chain[0].default_voice, "longyue_v2")

    def test_option_tables_are_non_empty(self):
        self.assertTrue(self.voice.COSYVOICE_VOICES)
        self.assertTrue(self.voice.EDGE_VOICES)
        self.assertIn("auto", self.voice.PROVIDER_LABELS)
        rates = [value for value, _ in self.voice.RATE_CHOICES]
        self.assertIn("+0%", rates)

    def test_edge_proxy_candidates_read_env_and_no_proxy(self):
        names = ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy",
                 "ALL_PROXY", "all_proxy", "NO_PROXY", "no_proxy")
        saved = {name: os.environ.get(name) for name in names}
        try:
            for name in names:
                os.environ.pop(name, None)
            os.environ["HTTPS_PROXY"] = "http://127.0.0.1:7890"
            os.environ["NO_PROXY"] = "localhost,*.aliyuncs.com"
            self.assertEqual(self.voice.edge_proxy_candidates(),
                             ["http://127.0.0.1:7890", None])
            os.environ["NO_PROXY"] = ".bing.com"
            self.assertEqual(self.voice.edge_proxy_candidates(), [None])
            os.environ.pop("NO_PROXY", None)
            os.environ["HTTPS_PROXY"] = "127.0.0.1:7890"
            self.assertEqual(self.voice.edge_proxy_candidates(),
                             ["http://127.0.0.1:7890", None])
        finally:
            for name, value in saved.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value

    def test_edge_provider_retries_with_proxy(self):
        import types
        calls = []

        class FakeCommunicate(object):
            def __init__(self, text, voice, rate=None, proxy=None):
                self.proxy = proxy
                calls.append(proxy)

            async def save(self, path):
                if len(calls) == 1:
                    raise RuntimeError("NoAudioReceived")
                with open(path, "wb") as handle:
                    handle.write(b"ID3fake")

        fake = types.ModuleType("edge_tts")
        fake.Communicate = FakeCommunicate
        old_module = sys.modules.get("edge_tts")
        old_proxy = os.environ.get("HTTPS_PROXY")
        sys.modules["edge_tts"] = fake
        os.environ["HTTPS_PROXY"] = "http://127.0.0.1:7890"
        path = os.path.join(TMP_DIR, "edge_fake.mp3")
        try:
            if os.path.exists(path):
                os.remove(path)
            self.voice.EdgeProvider().synthesize(
                "测试", "zh-CN-XiaoxiaoNeural", "+0%", path)
            self.assertEqual(calls, ["http://127.0.0.1:7890", None])
            self.assertGreater(os.path.getsize(path), 0)
        finally:
            if old_module is None:
                sys.modules.pop("edge_tts", None)
            else:
                sys.modules["edge_tts"] = old_module
            if old_proxy is None:
                os.environ.pop("HTTPS_PROXY", None)
            else:
                os.environ["HTTPS_PROXY"] = old_proxy
            if os.path.exists(path):
                os.remove(path)


class VoiceMenuTests(unittest.TestCase):
    """右键菜单真的建得出来，点开关真的落到用户配置。"""

    @classmethod
    def setUpClass(cls):
        from PyQt5.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication([])
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "deskpet_app", os.path.join(BASE_DIR, "deskpet1.2.py"))
        pet = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(pet)
        sys.modules["deskpet_app"] = pet
        cls.pet = pet

        class Stub(object):
            voice = None

            def __init__(self):
                self.bubbles = []

            def show_speech_bubble_segmented(self, text, speak=True):
                self.bubbles.append(text)

        Stub._add_action = pet.FullBodyTrackingLive2DWidget._add_action
        Stub._build_voice_menu = pet.FullBodyTrackingLive2DWidget._build_voice_menu
        Stub._build_asr_menu = pet.FullBodyTrackingLive2DWidget._build_asr_menu
        Stub._build_tts_menu = pet.FullBodyTrackingLive2DWidget._build_tts_menu
        Stub._voice_config = pet.FullBodyTrackingLive2DWidget._voice_config
        Stub._save_voice_options = pet.FullBodyTrackingLive2DWidget._save_voice_options
        Stub._toggle_asr = pet.FullBodyTrackingLive2DWidget._toggle_asr
        Stub._toggle_tts = pet.FullBodyTrackingLive2DWidget._toggle_tts
        Stub._stop_voice_recognition = lambda self: None
        Stub._set_asr_option = pet.FullBodyTrackingLive2DWidget._set_asr_option
        Stub._fill_sapi_voices = pet.FullBodyTrackingLive2DWidget._fill_sapi_voices
        Stub._test_tts = pet.FullBodyTrackingLive2DWidget._test_tts
        cls.Stub = Stub

    def setUp(self):
        if os.path.exists(SETTINGS_FILE):
            os.remove(SETTINGS_FILE)
        from PyQt5.QtWidgets import QMenu
        self.stub = self.Stub()
        self.menu = QMenu()
        self.stub._build_voice_menu(self.menu)

    def _walk(self, menu):
        for action in menu.actions():
            yield action
            sub = action.menu()
            if sub is not None:
                for item in self._walk(sub):
                    yield item

    def _texts(self):
        return [action.text() for action in self._walk(self.menu)]

    def _find(self, text):
        for action in self._walk(self.menu):
            if action.text() == text:
                return action
        raise AssertionError("菜单里没有：%s（现有：%s）" % (text, self._texts()[:40]))

    def test_menu_has_both_groups(self):
        texts = self._texts()
        for expected in ("语音识别", "语音播放", "启用语音识别", "启用语音播放",
                         "识别模型", "播放引擎", "语音模型", "音色", "语速", "音量"):
            self.assertIn(expected, texts)

    def test_asr_switch_writes_user_config(self):
        action = self._find("启用语音识别")
        self.assertTrue(action.isChecked())
        action.trigger()
        self.assertFalse(read_settings()["asr"]["enabled"])
        self.assertFalse(self.stub._voice_config("asr")["enabled"])

    def test_tts_switch_writes_user_config(self):
        action = self._find("启用语音播放")
        action.trigger()
        self.assertFalse(read_settings()["tts"]["enabled"])

    def test_model_choice_writes_config(self):
        menu_action = self._find("识别模型")
        target = None
        for child in menu_action.menu().actions():
            if "paraformer-realtime-v1" in child.text():
                target = child
                break
        self.assertIsNotNone(target)
        target.trigger()
        self.assertEqual(read_settings()["asr"]["model"], "paraformer-realtime-v1")

    def test_engine_choice_writes_config(self):
        menu_action = self._find("播放引擎")
        target = None
        for child in menu_action.menu().actions():
            if "Windows SAPI" in child.text():
                target = child
                break
        self.assertIsNotNone(target)
        target.trigger()
        self.assertEqual(read_settings()["tts"]["provider"], "sapi")

    def test_volume_choice_writes_config(self):
        menu_action = self._find("音量")
        target = None
        for child in menu_action.menu().actions():
            if child.text() == "50%":
                target = child
                break
        self.assertIsNotNone(target)
        target.trigger()
        self.assertEqual(read_settings()["tts"]["volume"], 50)


if __name__ == "__main__":
    unittest.main(verbosity=2)
