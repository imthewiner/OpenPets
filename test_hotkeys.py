# -*- coding: utf-8 -*-
"""快捷键自测：配置合并、组合键归一化、动态注册、设置菜单与对话窗口聚焦。

跑法（不安装真实键盘钩子，菜单/窗口用 Qt offscreen）：
    python test_hotkeys.py -v
测试用临时 DESKPET_SETTINGS，不改本机真实配置。
"""
from __future__ import print_function

import json
import os
import shutil
import sys
import tempfile
import time
import unittest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

TMP_DIR = tempfile.mkdtemp(prefix="deskpet-hotkeys-")
SETTINGS_FILE = os.path.join(TMP_DIR, "integrations.json")
os.environ["DESKPET_SETTINGS"] = SETTINGS_FILE


def tearDownModule():
    shutil.rmtree(TMP_DIR, ignore_errors=True)


def reset_settings():
    if os.path.exists(SETTINGS_FILE):
        os.remove(SETTINGS_FILE)


def read_settings():
    if not os.path.exists(SETTINGS_FILE):
        return {}
    with open(SETTINGS_FILE, encoding="utf-8") as handle:
        return json.load(handle)


class FakeKeyboard(object):
    """只记录注册/注销，不装系统钩子。"""

    def __init__(self):
        self.added = []
        self.fail = set()

    def add_hotkey(self, combo, callback, suppress=False, **kwargs):
        if combo in self.fail:
            raise RuntimeError("权限不足")
        record = {"combo": combo, "callback": callback,
                  "suppress": suppress, "active": True}
        self.added.append(record)

        def remove():
            record["active"] = False

        return remove

    def active_combos(self):
        return [r["combo"] for r in self.added if r["active"]]

    def fire(self, combo):
        for record in list(self.added):
            if record["active"] and record["combo"] == combo:
                record["callback"]()


class SettingsMergeTests(unittest.TestCase):
    def setUp(self):
        reset_settings()
        import deskpet_settings
        import deskpet_hotkeys
        self.settings = deskpet_settings
        self.hotkeys = deskpet_hotkeys

    def test_builtin_has_hotkey_defaults(self):
        cfg = self.settings.load_all()
        self.assertIn("hotkeys", cfg)
        hk = cfg["hotkeys"]
        self.assertTrue(hk["enabled"])
        self.assertEqual(hk["open_chat"], "ctrl+space")
        self.assertEqual(hk["toggle_chat"], "ctrl+shift+space")
        self.assertEqual(hk["open_menu"], "ctrl+alt+m")

    def test_builtin_matches_action_table(self):
        hk = self.settings.section("hotkeys")
        for action, _label, default in self.hotkeys.ACTIONS:
            self.assertIn(action, hk)
            self.assertEqual(hk[action], default)

    def test_user_layer_overrides_and_keeps_others(self):
        self.settings.save_section("hotkeys", {"open_chat": "ctrl+alt+space"})
        hk = self.settings.section("hotkeys")
        self.assertEqual(hk["open_chat"], "ctrl+alt+space")
        self.assertEqual(hk["toggle_chat"], "ctrl+shift+space")
        self.assertEqual(hk["open_menu"], "ctrl+alt+m")
        self.assertEqual(read_settings()["hotkeys"]["open_chat"], "ctrl+alt+space")


class NormalizeTests(unittest.TestCase):
    def setUp(self):
        import deskpet_hotkeys
        self.hotkeys = deskpet_hotkeys

    def test_valid_combinations_are_canonical(self):
        cases = {
            " Ctrl + Space ": "ctrl+space",
            "space+ctrl": "ctrl+space",
            "Control+Shift+SPACE": "ctrl+shift+space",
            "win+a": "windows+a",
            "ctrl+ctrl+space": "ctrl+space",
            "shift+alt+ctrl+del": "ctrl+shift+alt+delete",
            "ctrl+pgup": "ctrl+page up",
            "f8": "f8",
            "F24": "f24",
            "": "",
            "   ": "",
        }
        for raw, expected in cases.items():
            self.assertEqual(self.hotkeys.normalize_hotkey(raw), expected, raw)

    def test_invalid_combinations_rejected(self):
        for raw in ("a", "space", "ctrl", "ctrl+", "+space",
                    "ctrl+a+b", "ctrl+foo", "shift", "f25"):
            with self.assertRaises(ValueError, msg=raw):
                self.hotkeys.normalize_hotkey(raw)

    def test_bare_letter_without_modifier_rejected(self):
        with self.assertRaises(ValueError) as ctx:
            self.hotkeys.normalize_hotkey("a")
        self.assertIn("修饰键", str(ctx.exception))

    def test_resolve_bindings_defaults(self):
        bindings, errors = self.hotkeys.resolve_bindings(self.hotkeys.DEFAULTS)
        self.assertEqual(errors, [])
        self.assertEqual(bindings, {
            "open_chat": "ctrl+space",
            "toggle_chat": "ctrl+shift+space",
            "open_menu": "ctrl+alt+m",
        })

    def test_resolve_bindings_reports_conflict_and_invalid(self):
        bindings, errors = self.hotkeys.resolve_bindings({
            "open_chat": "ctrl+space",
            "toggle_chat": "a",
            "open_menu": "ctrl+space",
            "random_motion": "ctrl+alt+j",
        })
        self.assertEqual(bindings, {
            "open_chat": "ctrl+space",
            "random_motion": "ctrl+alt+j",
        })
        self.assertEqual(len(errors), 2)
        joined = "\n".join(errors)
        self.assertIn("切换对话窗口", joined)
        self.assertIn("冲突", joined)
        self.assertIn("打开操作菜单", joined)


class RegistryTests(unittest.TestCase):
    def setUp(self):
        import deskpet_hotkeys
        self.hotkeys = deskpet_hotkeys
        self.fake = FakeKeyboard()
        self.registry = self.hotkeys.HotkeyRegistry(self.fake)

    def test_apply_registers_and_callbacks_fire(self):
        seen = []
        errors = self.registry.apply(
            {"open_chat": "ctrl+space", "open_menu": "ctrl+alt+m"},
            seen.append)
        self.assertEqual(errors, [])
        self.assertEqual(self.fake.active_combos(), ["ctrl+space", "ctrl+alt+m"])
        self.assertTrue(all(r["suppress"] for r in self.fake.added))
        self.fake.fire("ctrl+space")
        self.fake.fire("ctrl+alt+m")
        self.assertEqual(seen, ["open_chat", "open_menu"])

    def test_reapply_clears_old_bindings(self):
        self.registry.apply({"open_chat": "ctrl+space"}, lambda a: None)
        self.registry.apply({"open_chat": "ctrl+alt+space"}, lambda a: None)
        self.assertEqual(self.fake.active_combos(), ["ctrl+alt+space"])
        self.registry.clear()
        self.assertEqual(self.fake.active_combos(), [])

    def test_one_failure_does_not_block_others(self):
        self.fake.fail.add("ctrl+space")
        errors = self.registry.apply(
            {"open_chat": "ctrl+space", "open_menu": "ctrl+alt+m"},
            lambda a: None)
        self.assertEqual(len(errors), 1)
        self.assertIn("快速对话", errors[0])
        self.assertIn("权限不足", errors[0])
        self.assertEqual(self.fake.active_combos(), ["ctrl+alt+m"])

    def test_callback_exception_is_contained(self):
        def bad(_action):
            raise RuntimeError("boom")
        self.registry.apply({"open_chat": "ctrl+space"}, bad)
        self.fake.fire("ctrl+space")


class MenuAndDispatchTests(unittest.TestCase):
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
        cls.widget_cls = pet.FullBodyTrackingLive2DWidget

    def setUp(self):
        reset_settings()
        self._old_keyboard = self.pet.keyboard
        self._old_force = self.pet._force_foreground_window
        self.fake_keyboard = FakeKeyboard()
        self.pet.keyboard = self.fake_keyboard
        self.pet._force_foreground_window = lambda hwnd: False

    def tearDown(self):
        self.pet.keyboard = self._old_keyboard
        self.pet._force_foreground_window = self._old_force

    def make_stub(self):
        widget_cls = self.widget_cls

        class Signal(object):
            def __init__(self, owner):
                self.owner = owner

            def emit(self, action):
                self.owner.emitted.append(action)

        class Stub(object):
            def __init__(self):
                self.bubbles = []
                self.emitted = []
                self.hotkey_errors = []
                self.hotkey_registry = None
                self.hotkey_triggered = Signal(self)

            def show_speech_bubble_segmented(self, text, speak=True):
                self.bubbles.append(text)

        for name in ("_add_action", "_build_hotkeys_menu", "_hotkey_config",
                     "_save_hotkey_options", "_apply_hotkeys", "_hotkey_notice",
                     "_set_hotkeys_enabled", "_set_hotkey", "_reset_hotkeys",
                     "_on_hotkey_triggered"):
            setattr(Stub, name, getattr(widget_cls, name))
        return Stub()

    def walk(self, menu):
        for action in menu.actions():
            yield action
            sub = action.menu()
            if sub is not None:
                for item in self.walk(sub):
                    yield item

    def build_menu(self, stub):
        from PyQt5.QtWidgets import QMenu
        menu = QMenu()
        stub._build_hotkeys_menu(menu)
        actions = list(self.walk(menu))
        texts = [a.text() for a in actions]
        lookup = {}
        for action in actions:
            lookup.setdefault(action.text(), action)
        return menu, texts, lookup

    def test_menu_lists_defaults(self):
        stub = self.make_stub()
        _menu, texts, lookup = self.build_menu(stub)
        for expected in ("启用全局快捷键", "快速对话：ctrl+space",
                         "切换对话窗口：ctrl+shift+space",
                         "打开操作菜单：ctrl+alt+m", "随机动作：未设置",
                         "恢复默认快捷键"):
            self.assertIn(expected, texts)
        self.assertTrue(lookup["启用全局快捷键"].isCheckable())
        self.assertTrue(lookup["启用全局快捷键"].isChecked())
        self.assertIn("点一项修改；留空清除（如 ctrl+space）", texts)

    def test_toggle_enabled_writes_config_and_clears_bindings(self):
        stub = self.make_stub()
        _menu, _texts, lookup = self.build_menu(stub)
        stub._apply_hotkeys()
        self.assertEqual(self.fake_keyboard.active_combos(),
                         ["ctrl+space", "ctrl+shift+space", "ctrl+alt+m"])
        lookup["启用全局快捷键"].trigger()
        self.assertFalse(read_settings()["hotkeys"]["enabled"])
        self.assertEqual(self.fake_keyboard.active_combos(), [])
        self.assertIn("关闭", stub.bubbles[-1])
        stub._set_hotkeys_enabled(True)
        self.assertTrue(read_settings()["hotkeys"]["enabled"])
        self.assertEqual(len(self.fake_keyboard.active_combos()), 3)
        self.assertIn("开启", stub.bubbles[-1])

    def test_set_hotkey_normalizes_saves_and_reapplies(self):
        stub = self.make_stub()
        self.assertTrue(stub._set_hotkey("open_chat", " Ctrl + Alt + Space "))
        saved = read_settings()["hotkeys"]
        self.assertEqual(saved["open_chat"], "ctrl+alt+space")
        active = self.fake_keyboard.active_combos()
        self.assertIn("ctrl+alt+space", active)
        self.assertNotIn("ctrl+space", active)
        self.assertIn("ctrl+shift+space", active)
        self.assertIn("快速对话：ctrl+alt+space", stub.bubbles[-1])

    def test_set_hotkey_rejects_conflict(self):
        stub = self.make_stub()
        self.assertFalse(stub._set_hotkey("random_motion", "ctrl+space"))
        self.assertIn("冲突", stub.bubbles[-1])
        self.assertFalse(os.path.exists(SETTINGS_FILE))

    def test_set_hotkey_rejects_invalid(self):
        stub = self.make_stub()
        self.assertFalse(stub._set_hotkey("random_motion", "a"))
        self.assertIn("快捷键无效", stub.bubbles[-1])
        self.assertFalse(os.path.exists(SETTINGS_FILE))

    def test_clear_hotkey_unregisters_it(self):
        stub = self.make_stub()
        self.assertTrue(stub._set_hotkey("open_chat", ""))
        self.assertEqual(read_settings()["hotkeys"]["open_chat"], "")
        active = self.fake_keyboard.active_combos()
        self.assertNotIn("ctrl+space", active)
        self.assertIn("ctrl+shift+space", active)
        self.assertIn("已清除快捷键", stub.bubbles[-1])

    def test_registration_failure_is_reported(self):
        self.fake_keyboard.fail.add("ctrl+space")
        stub = self.make_stub()
        self.assertTrue(stub._set_hotkey("open_chat", "ctrl+space"))
        self.assertEqual(len(stub.hotkey_errors), 1)
        self.assertIn("未生效", stub.bubbles[-1])
        self.assertNotIn("ctrl+space", self.fake_keyboard.active_combos())
        _menu, texts, _lookup = self.build_menu(stub)
        self.assertTrue(any(t.startswith("注册提示：") for t in texts))

    def test_reset_defaults(self):
        stub = self.make_stub()
        stub._set_hotkey("open_chat", "ctrl+alt+space")
        stub._set_hotkey("random_motion", "ctrl+alt+j")
        stub._reset_hotkeys()
        saved = read_settings()["hotkeys"]
        self.assertEqual(saved["open_chat"], "ctrl+space")
        self.assertEqual(saved["random_motion"], "")
        self.assertTrue(saved["enabled"])
        self.assertEqual(sorted(self.fake_keyboard.active_combos()),
                         sorted(["ctrl+space", "ctrl+shift+space", "ctrl+alt+m"]))
        self.assertIn("已恢复默认快捷键", stub.bubbles[-1])

    def test_hotkey_signal_reaches_dispatch(self):
        stub = self.make_stub()
        stub.model = object()
        stub.show_dialog_calls = []

        def show_dialog(toggle=True):
            stub.show_dialog_calls.append(toggle)

        stub.show_dialog = show_dialog
        stub._apply_hotkeys()
        self.fake_keyboard.fire("ctrl+space")
        self.fake_keyboard.fire("ctrl+shift+space")
        self.assertEqual(stub.emitted, ["open_chat", "toggle_chat"])
        stub._on_hotkey_triggered("open_chat")
        stub._on_hotkey_triggered("toggle_chat")
        self.assertEqual(stub.show_dialog_calls, [True, True])

    def test_dispatch_actions(self):
        class FakeController(object):
            def __init__(self):
                self.calls = []

            def random_motion(self):
                self.calls.append("random_motion")

            def random_effect(self):
                self.calls.append("random_effect")

            def stop_all(self):
                self.calls.append("stop_all")

        class Host(object):
            def __init__(self):
                self.calls = []
                self.controller = FakeController()
                self.visible = True

            def show_dialog(self, toggle=True):
                self.calls.append(("show_dialog", toggle))

            def open_control_menu(self):
                self.calls.append("open_menu")

            def isVisible(self):
                return self.visible

            def isMinimized(self):
                return False

            def hide_to_tray(self):
                self.calls.append("hide_to_tray")
                self.visible = False

            def show_from_tray(self):
                self.calls.append("show_from_tray")
                self.visible = True

            def toggle_passthrough(self):
                self.calls.append("toggle_passthrough")

        host = Host()
        dispatch = self.widget_cls._on_hotkey_triggered.__get__(host, Host)
        dispatch("open_chat")
        dispatch("toggle_chat")
        dispatch("open_menu")
        dispatch("random_motion")
        dispatch("random_effect")
        dispatch("stop_action")
        dispatch("toggle_pet")
        dispatch("toggle_pet")
        dispatch("toggle_passthrough")
        dispatch("unknown_action")
        self.assertEqual(host.calls, [
            ("show_dialog", True), ("show_dialog", True), "open_menu",
            "hide_to_tray", "show_from_tray", "toggle_passthrough"])
        self.assertEqual(host.controller.calls,
                         ["random_motion", "random_effect", "stop_all"])
        host.controller = None
        dispatch("random_motion")

    def test_show_dialog_focus_does_not_toggle_existing_window(self):
        from PyQt5.QtWidgets import QWidget
        pet = self.pet
        widget_cls = self.widget_cls

        class Host(QWidget):
            show_dialog = widget_cls.show_dialog
            _show_dialog_ui = widget_cls._show_dialog_ui
            _focus_dialog_window = widget_cls._focus_dialog_window
            hide_dialog = widget_cls.hide_dialog

            def __init__(self):
                super(Host, self).__init__()
                self.model = object()
                self.dialog_window = None
                self.voice_starts = 0

            def _ai_status_text(self):
                return "AI：测试"

            def start_voice_recognition(self):
                self.voice_starts += 1

            def _stop_voice_recognition(self):
                pass

            def open_ai_menu(self):
                pass

            def _on_dialog_finished(self, result):
                self.dialog_window = None

        host = Host()
        host.show()
        try:
            host._show_dialog_ui(toggle=False)
            first = host.dialog_window
            self.assertIsNotNone(first)
            self.assertTrue(first.isVisible())
            self.assertEqual(first.text_edit.focusPolicy(), pet.Qt.StrongFocus)
            for _ in range(5):
                self.app.processEvents()
                time.sleep(0.01)
            host._show_dialog_ui(toggle=False)
            self.assertIs(host.dialog_window, first)
            self.assertTrue(first.isVisible())
            self.assertEqual(host.voice_starts, 1)
            host._show_dialog_ui(toggle=True)
            self.assertIsNone(host.dialog_window)
        finally:
            if host.dialog_window is not None:
                host.dialog_window.close()
            host.close()

    def test_show_dialog_via_timer_opens_and_focuses_input(self):
        from PyQt5.QtWidgets import QWidget
        pet = self.pet
        widget_cls = self.widget_cls

        class Host(QWidget):
            show_dialog = widget_cls.show_dialog
            _show_dialog_ui = widget_cls._show_dialog_ui
            _focus_dialog_window = widget_cls._focus_dialog_window
            hide_dialog = widget_cls.hide_dialog

            def __init__(self):
                super(Host, self).__init__()
                self.model = object()
                self.dialog_window = None

            def _ai_status_text(self):
                return "AI：测试"

            def start_voice_recognition(self):
                pass

            def _stop_voice_recognition(self):
                pass

            def open_ai_menu(self):
                pass

            def _on_dialog_finished(self, result):
                self.dialog_window = None

        host = Host()
        host.show()
        try:
            host.show_dialog(toggle=False)
            for _ in range(10):
                self.app.processEvents()
                time.sleep(0.01)
            dialog = host.dialog_window
            self.assertIsNotNone(dialog)
            self.assertTrue(dialog.isVisible())
            self.assertEqual(dialog.text_edit.focusPolicy(), pet.Qt.StrongFocus)
        finally:
            if host.dialog_window is not None:
                host.dialog_window.close()
            host.close()

    def test_open_chat_hotkey_toggles_dialog(self):
        from PyQt5.QtWidgets import QWidget
        pet = self.pet
        widget_cls = self.widget_cls

        class Host(QWidget):
            show_dialog = widget_cls.show_dialog
            _show_dialog_ui = widget_cls._show_dialog_ui
            _focus_dialog_window = widget_cls._focus_dialog_window
            hide_dialog = widget_cls.hide_dialog
            _on_hotkey_triggered = widget_cls._on_hotkey_triggered

            def __init__(self):
                super(Host, self).__init__()
                self.model = object()
                self.dialog_window = None

            def _ai_status_text(self):
                return "AI：测试"

            def start_voice_recognition(self):
                pass

            def _stop_voice_recognition(self):
                pass

            def open_ai_menu(self):
                pass

            def _on_dialog_finished(self, result):
                self.dialog_window = None

        host = Host()
        host.show()
        try:
            host._on_hotkey_triggered("open_chat")
            for _ in range(10):
                self.app.processEvents()
                time.sleep(0.01)
            first = host.dialog_window
            self.assertIsNotNone(first)
            self.assertTrue(first.isVisible())
            self.assertEqual(first.text_edit.focusPolicy(), pet.Qt.StrongFocus)
            host._on_hotkey_triggered("open_chat")
            for _ in range(10):
                self.app.processEvents()
                time.sleep(0.01)
            self.assertIsNone(host.dialog_window)
            self.assertFalse(first.isVisible())
        finally:
            if host.dialog_window is not None:
                host.dialog_window.close()
            host.close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
