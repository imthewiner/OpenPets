# -*- coding: utf-8 -*-
"""桌宠集成配置：三层合并 + 原子写入。

合并顺序（后者覆盖前者）：
  1. 本模块的 BUILTIN 默认值
  2. 仓库内 config/integrations.json（随包发布，只读）
  3. %LOCALAPPDATA%\\DeskPet\\integrations.json（用户/菜单写入，唯一写目标）

所以右键菜单改开关只碰第三层，不动仓库文件，也不会因为 git pull 丢设置。
"""
from __future__ import print_function

import json
import os
from pathlib import Path

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
REPO_CONFIG = os.path.join(BASE_DIR, "config", "integrations.json")

BUILTIN = {
    "rsrs": {
        "enabled": True,
        "interval_sec": 3,
        "limit": 20,
        "actions": ["create", "update", "delete", "restore"],
        "baseline": "skip",
        "privacy": "title_only",
        "speak": False,
        "speak_actions": ["create"],
        "max_events_per_tick": 3,
        "aggregate_window_sec": 10,
        "cooldown_sec": 5,
    },
    "starmem": {
        "enabled": False,
        "semantic": False,
        "write_turns": True,
        "recall_limit": 5,
        "min_chars": 4,
        "max_write_chars": 1200,
        "persona": "deskpet",
        "project": "deskpet",
        "node": "",
        "kernel": "",
        "home": "",
    },
    "sync": {
        "enabled": True,
        "port": 37021,
        "discover_port": 37021,
        "delete_policy": "keep",
        "scope_project": False,
    },
    # 外观：当前皮肤 id + 在右键/MCP 列表中隐藏的皮肤 id 列表
    "appearance": {
        "skin": "",
        "hidden_skins": [],
    },
    # 全局快捷键：enabled 总开关 + 各动作的组合键（留空 = 未绑定）
    "hotkeys": {
        "enabled": True,
        "open_chat": "ctrl+space",
        "toggle_chat": "ctrl+shift+space",
        "open_menu": "ctrl+alt+m",
        "random_motion": "",
        "random_effect": "",
        "toggle_pet": "",
        "toggle_passthrough": "",
        "stop_action": "",
    },
    # 语音识别（ASR）：dashscope paraformer 实时识别
    "asr": {
        "enabled": True,
        "provider": "dashscope",
        "model": "paraformer-realtime-v2",
        "api_key_env": "ALIBABA_CLOUD_ACCESS_KEY_ID",
        "sample_rate": 16000,
        "silence_timeout": 1.2,
        "first_wait_timeout": 20,
        "total_timeout": 60,
        "auto_submit": True,
    },
    # 语音播放（TTS）：dashscope cosyvoice / edge-tts / Windows SAPI
    "tts": {
        "enabled": True,
        "provider": "auto",
        "model": "cosyvoice-v2",
        "voice": "longxiaochun_v2",
        "edge_voice": "zh-CN-XiaoxiaoNeural",
        "sapi_voice": "",
        "rate": "+0%",
        "volume": 90,
        "lip_sync": True,
    },
    # AI 对话：两种模式（api_key 百炼 Key / headless 本地 agent CLI）
    "ai": {
        "mode": "api_key",
        "api_key": "",
        "api_key_env": "ALIBABA_CLOUD_ACCESS_KEY_ID",
        "fallback_replies": [
            "没有大米饭了，脑子转不动了……主人，帮我配个AI吧。",
            "我还没有接上AI……主人，给我填个API Key或者开个headless吧。",
            "脑子空空的，转不动啦……先陪我发会儿呆吧。",
        ],
    },
    # headless agent 配置（参考 respire-memtool 的 agent 配置字段）
    "headless": {
        "kind": "opencode",
        "bin": "",
        "model": "opencode-go/deepseek-v4.1-flash",
        "agent": "",
        "timeout_secs": 120,
        "workdir": "",
        "auto": False,
        "max_turns": 0,
        "allowed_tools": "",
        "disallowed_tools": "",
        "extra_args": [],
        "token": "",
        "token_env": "",
        "args": [],
        "env": [],
        "models": [],
        "output": "",
    },
}


def user_config_path():
    """用户层配置位置；DESKPET_SETTINGS 可覆盖（测试用）。"""
    override = os.environ.get("DESKPET_SETTINGS")
    if override:
        return Path(override)
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return Path(base) / "DeskPet" / "integrations.json"


def _read_json(path, label):
    try:
        with open(str(path), encoding="utf-8-sig") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception as exc:
        print("[设置] %s 读取失败，按空处理：%s" % (label, exc))
        return {}


def load_all():
    """完整的三层合并结果。"""
    merged = {name: dict(values) for name, values in BUILTIN.items()}
    for path, label in ((REPO_CONFIG, "仓库配置"), (user_config_path(), "用户配置")):
        data = _read_json(path, label)
        for name, values in data.items():
            if isinstance(values, dict):
                merged.setdefault(name, {}).update(values)
            else:
                merged[name] = values
    return merged


def section(name, defaults=None):
    """取一段配置：BUILTIN → 调用方默认 → 仓库 → 用户。"""
    merged = dict(BUILTIN.get(name) or {})
    if isinstance(defaults, dict):
        merged.update(defaults)
    for path, label in ((REPO_CONFIG, "仓库配置"), (user_config_path(), "用户配置")):
        data = _read_json(path, label).get(name)
        if isinstance(data, dict):
            merged.update(data)
    return merged


def save_section(name, values):
    """把若干键写进用户层对应段落，其余键原样保留。"""
    path = user_config_path()
    data = _read_json(path, "用户配置")
    block = data.get(name)
    if not isinstance(block, dict):
        block = {}
    block.update({str(k): v for k, v in (values or {}).items()})
    data[name] = block
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(str(tmp), str(path))
    return path
