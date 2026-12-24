# -*- coding: utf-8 -*-
"""OpenPets 全局快捷键：动作表、配置归一化与注册器。

配置写在 integrations.json 的 hotkeys 段：
  enabled      总开关
  动作 id      组合键字符串（留空 = 未绑定）

组合键语法与 keyboard 库一致，例如 ctrl+space、ctrl+shift+space。
全局快捷键至少需要一个修饰键（ctrl/alt/shift/windows），或使用 F1-F24，
避免裸字母/空格把日常输入全部吞掉。
"""
from __future__ import print_function

# (动作 id, 菜单标签, 默认组合键) —— 顺序即设置菜单顺序
ACTIONS = [
    ("open_chat", "快速对话", "ctrl+space"),
    ("toggle_chat", "切换对话窗口", "ctrl+shift+space"),
    ("open_menu", "打开操作菜单", "ctrl+alt+m"),
    ("random_motion", "随机动作", ""),
    ("random_effect", "随机效果", ""),
    ("toggle_pet", "隐藏/显示宠物", ""),
    ("toggle_passthrough", "切换点击穿透", ""),
    ("stop_action", "停止动作并回到待机", ""),
]
ACTION_ORDER = [item[0] for item in ACTIONS]
ACTION_LABELS = {item[0]: item[1] for item in ACTIONS}
DEFAULTS = {item[0]: item[2] for item in ACTIONS}

_MODIFIER_ORDER = ["ctrl", "shift", "alt", "windows"]
_MODIFIER_ALIASES = {
    "ctrl": "ctrl",
    "control": "ctrl",
    "ctl": "ctrl",
    "shift": "shift",
    "alt": "alt",
    "windows": "windows",
    "win": "windows",
    "super": "windows",
    "meta": "windows",
    "cmd": "windows",
}
_KEY_ALIASES = {
    "esc": "escape",
    "return": "enter",
    "del": "delete",
    "ins": "insert",
    "pgup": "page up",
    "pgdn": "page down",
    "spacebar": "space",
}
_NAMED_KEYS = {
    "space", "enter", "tab", "backspace", "delete", "insert",
    "home", "end", "page up", "page down", "up", "down", "left", "right",
    "escape", "caps lock", "print screen", "pause", "menu",
    "num lock", "scroll lock",
}
_FUNCTION_KEYS = {"f%d" % i for i in range(1, 25)}


def normalize_hotkey(raw):
    """归一化组合键字符串；空串表示未绑定；非法格式抛 ValueError。"""
    text = str(raw or "").strip()
    if not text:
        return ""
    parts = [part.strip().lower() for part in text.split("+")]
    if any(not part for part in parts):
        raise ValueError("格式不对，示例：ctrl+space")

    modifiers = set()
    keys = []
    for part in parts:
        canonical = _MODIFIER_ALIASES.get(part, part)
        if canonical in _MODIFIER_ORDER:
            modifiers.add(canonical)
            continue
        key = _KEY_ALIASES.get(canonical, canonical)
        keys.append(key)

    if len(keys) != 1:
        raise ValueError("需要且只能有一个非修饰键，示例：ctrl+space")
    key = keys[0]
    if len(key) == 1:
        if not key.isprintable() or key.isspace():
            raise ValueError("不支持的按键：%s" % key)
    elif key not in _NAMED_KEYS and key not in _FUNCTION_KEYS:
        raise ValueError("不支持的按键：%s" % key)

    if not modifiers and key not in _FUNCTION_KEYS:
        raise ValueError("全局快捷键至少需要一个修饰键（ctrl/alt/shift/windows），或使用 F1-F24")

    ordered = [mod for mod in _MODIFIER_ORDER if mod in modifiers]
    ordered.append(key)
    return "+".join(ordered)


def resolve_bindings(section):
    """从 hotkeys 配置段解析可注册的绑定；返回 (bindings, errors)。"""
    section = section if isinstance(section, dict) else {}
    bindings = {}
    errors = []
    seen = {}
    for action in ACTION_ORDER:
        label = ACTION_LABELS.get(action, action)
        raw = section.get(action, DEFAULTS.get(action, ""))
        try:
            combo = normalize_hotkey(raw)
        except ValueError as exc:
            errors.append("%s：%s" % (label, exc))
            continue
        if not combo:
            continue
        if combo in seen:
            other = ACTION_LABELS.get(seen[combo], seen[combo])
            errors.append("%s 与 %s 冲突：都绑定了 %s，已忽略后者" % (label, other, combo))
            continue
        seen[combo] = action
        bindings[action] = combo
    return bindings, errors


class HotkeyRegistry(object):
    """动态注册/注销全局快捷键；注册失败只收集错误，不抛给菜单。"""

    def __init__(self, keyboard_module=None):
        self._keyboard = keyboard_module
        self._handles = []

    def _module(self):
        if self._keyboard is not None:
            return self._keyboard
        import keyboard
        return keyboard

    def clear(self):
        handles, self._handles = self._handles, []
        for handle in handles:
            try:
                handle()
            except Exception as exc:
                print("[快捷键] 注销失败（忽略）：%s" % exc)

    def apply(self, bindings, callback):
        self.clear()
        errors = []
        try:
            kb = self._module()
        except Exception as exc:
            return ["keyboard 模块不可用：%s" % exc]
        for action, combo in (bindings or {}).items():
            if not combo:
                continue
            label = ACTION_LABELS.get(action, action)
            try:
                def fire(a=action):
                    try:
                        callback(a)
                    except Exception as exc:
                        print("[快捷键] 回调异常（%s）：%s" % (a, exc))
                handle = kb.add_hotkey(combo, fire, suppress=True)
                if handle is None:
                    raise RuntimeError("注册未返回句柄")
                self._handles.append(handle)
                print("[快捷键] %s = %s" % (label, combo))
            except Exception as exc:
                errors.append("%s（%s）注册失败：%s" % (label, combo, exc))
        return errors
