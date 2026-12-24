# -*- coding: utf-8 -*-
"""DeskPet MCP 核心：工具定义 + JSON-RPC 处理 + 到控制面的 HTTP 翻译。

被两处复用：
- pet_mcp_server.py（stdio 桥，独立进程）
- deskpet_control.py 的 /mcp 端点（streamable-http，桌宠进程内）

不依赖 PyQt5/Live2D；只经 control.json 找 host/port/token，再走 HTTP。
"""
from __future__ import print_function

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path

PROTOCOL_VERSION = "2025-06-18"
SUPPORTED_VERSIONS = {"2024-11-05", "2025-03-26", "2025-06-18"}
SERVER_INFO = {"name": "deskpet", "version": "1.0.0"}
HTTP_TIMEOUT = 8.0


def log(*args):
    print("[deskpet-mcp]", *args, file=sys.stderr, flush=True)


def control_file_path():
    override = os.environ.get("DESKPET_CONTROL")
    if override:
        return Path(override)
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return Path(base) / "DeskPet" / "control.json"


class PetNotRunning(Exception):
    pass


def load_control():
    path = control_file_path()
    if not path.exists():
        raise PetNotRunning("桌宠未运行：请先双击桌面快捷方式「DeskPet 大肥鱼」启动。")
    try:
        info = json.loads(path.read_text(encoding="utf-8"))
        return info["host"], int(info["port"]), info["token"]
    except Exception as exc:
        raise PetNotRunning("control.json 读取失败（%s）：请重启桌宠。" % exc)


def http_json(method, path, payload=None):
    host, port, token = load_control()
    url = "http://%s:%d%s" % (host, port, path)
    data = None if payload is None else json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("X-DeskPet-Token", token)
    req.add_header("Content-Type", "application/json; charset=utf-8")
    try:
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            return json.loads(exc.read().decode("utf-8"))
        except Exception:
            return {"ok": False, "reason": "http-%d" % exc.code, "message": str(exc)}
    except urllib.error.URLError as exc:
        raise PetNotRunning("连不上桌宠控制面（%s）：桌宠可能已退出，请重新启动。" % exc.reason)


# ---------------------------------------------------------------- 工具定义
def _text_schema(desc, extra=None, required=None):
    props = {"text": {"type": "string", "description": desc, "maxLength": 500}}
    if extra:
        props.update(extra)
    return {"type": "object", "properties": props, "required": required or ["text"]}


TOOLS = [
    {
        "name": "pet_say",
        "description": "让桌宠大肥鱼显示一句话气泡；默认跟随语音播放开关同时 TTS 发声，传 speak=false 可只显示不出声。可附带表情/动作。",
        "inputSchema": _text_schema("要说的话（≤500 字）", {
            "speak": {"type": "boolean", "description": "是否同时 TTS 发声；不传跟随语音播放开关，显式 false 静音"},
            "expression": {"type": "string", "description": "同时设置的表情名，如 爱心眼/黑脸/流泪"},
            "motion": {"type": "object", "description": "同时播放的动作，如 {group:TapBody,index:0}"},
            "duration_ms": {"type": "integer", "description": "气泡停留毫秒（预留，当前用默认停留计时）"},
        }),
    },
    {
        "name": "pet_speak",
        "description": "只让桌宠 TTS 发声，不显示气泡。provider 链 dashscope→edge-tts→SAPI。",
        "inputSchema": _text_schema("要朗读的文本（≤500 字）", {
            "voice": {"type": "string", "description": "音色，如 zh-CN-XiaoxiaoNeural"},
            "rate": {"type": "string", "description": "语速，如 +0% / +10%"},
        }),
    },
    {
        "name": "pet_motion",
        "description": "播放一个动作。给 group+index 精确定位，或给 name 按名字找，都不给则随机。",
        "inputSchema": {"type": "object", "properties": {
            "group": {"type": "string", "description": "动作组，如 Idle/TapBody/Special"},
            "index": {"type": "integer", "description": "组内序号，从 0 开始"},
            "name": {"type": "string", "description": "动作名/词干，如 脱捕"},
            "once": {"type": "boolean", "description": "循环动作是否只播一轮后停住"},
        }},
    },
    {
        "name": "pet_expression",
        "description": "设置表情（name）或随机表情（random=true）。",
        "inputSchema": {"type": "object", "properties": {
            "name": {"type": "string", "description": "表情名，如 爱心眼/黑脸/流泪/脸红"},
            "random": {"type": "boolean", "description": "随机一个表情"},
        }},
    },
    {
        "name": "pet_effect",
        "description": "播放效果类开关表情（大肥鱼这类 key 参数模型）。name 指定开关 id，random 随机，默认随机。",
        "inputSchema": {"type": "object", "properties": {
            "name": {"type": "string", "description": "开关 id，如 key1/hand_chest"},
            "random": {"type": "boolean", "description": "随机一个效果，默认 true"},
        }},
    },
    {
        "name": "pet_skin",
        "description": "查询或切换桌宠皮肤：不传 id 返回当前皮肤与可见皮肤列表（含署名/许可/来源）；传 id 切换皮肤并整套加载该模型的动作/表情/开关。",
        "inputSchema": {"type": "object", "properties": {
            "id": {"type": "string", "description": "皮肤 id（见不传 id 时返回的 skins 列表，如 dafeiyu/mao）"},
        }},
    },
    {
        "name": "pet_status",
        "description": "查询桌宠状态：模型、皮肤、窗口、当前表情、动作/表情/开关清单、TTS 与监听器状态。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "pet_events_since",
        "description": "读取桌宠事件环形缓冲（说话/外部/rsrs 事件），供客户端拉取动态。cursor 为上次游标。",
        "inputSchema": {"type": "object", "properties": {
            "cursor": {"type": "integer", "description": "上次游标，默认 0（取缓冲内全部）"},
            "limit": {"type": "integer", "description": "最多返回条数，默认 50"},
        }},
    },
    {
        "name": "pet_watch",
        "description": "启停/查询 rsrs 记忆动态监听。监听器轮询 rsrs 审计流，有新记忆时桌宠弹气泡。",
        "inputSchema": {"type": "object", "properties": {
            "action": {"type": "string", "enum": ["start", "stop", "status"],
                       "description": "start 启动 / stop 停止 / status 查询，默认 status"},
        }},
    },
]


def call_tool(name, args):
    """返回 (human_text, structured_dict, is_error)。"""
    args = args or {}
    if name == "pet_say":
        text = (args.get("text") or "").strip()
        if not text:
            return "text 不能为空", {"ok": False, "reason": "bad-request"}, True
        speak = args.get("speak")
        payload = {"text": text, "speak": True if speak is None else bool(speak)}
        for k in ("expression", "motion", "duration_ms"):
            if args.get(k) is not None:
                payload[k] = args[k]
        r = http_json("POST", "/say", payload)
        if r.get("ok"):
            return "已显示：%s" % text, r, False
        return r.get("message", "失败"), r, True
    if name == "pet_speak":
        text = (args.get("text") or "").strip()
        if not text:
            return "text 不能为空", {"ok": False, "reason": "bad-request"}, True
        payload = {"text": text}
        for k in ("voice", "rate"):
            if args.get(k) is not None:
                payload[k] = args[k]
        r = http_json("POST", "/speak", payload)
        if r.get("ok"):
            return "已尝试发声：%s" % text, r, False
        return r.get("message", "失败"), r, True
    if name == "pet_motion":
        r = http_json("POST", "/motion", args)
        return ("已播放动作" if r.get("ok") else r.get("message", "失败")), r, not r.get("ok")
    if name == "pet_expression":
        if not args.get("name") and not args.get("random"):
            args = dict(args, random=True)
        r = http_json("POST", "/expression", args)
        return ("表情：%s" % r.get("data", {}).get("expression") if r.get("ok")
                else r.get("message", "失败")), r, not r.get("ok")
    if name == "pet_effect":
        r = http_json("POST", "/effect", args)
        return ("已播放效果" if r.get("ok") else r.get("message", "失败")), r, not r.get("ok")
    if name == "pet_skin":
        skin_id = str(args.get("id") or args.get("skin") or args.get("name") or "").strip()
        if not skin_id:
            r = http_json("GET", "/skin")
            if r.get("ok"):
                return json.dumps(r["data"], ensure_ascii=False), r, False
            return r.get("message", "失败"), r, True
        r = http_json("POST", "/skin", {"id": skin_id})
        if r.get("ok"):
            data = r.get("data") or {}
            skin = data.get("skin") or {}
            label = skin.get("label") or skin_id
            return ("已切换皮肤：%s" % label if data.get("changed", True)
                    else "当前已是：%s" % label), r, False
        return r.get("message", "失败"), r, True
    if name == "pet_status":
        r = http_json("GET", "/status")
        if r.get("ok"):
            return json.dumps(r["data"], ensure_ascii=False), r, False
        return r.get("message", "失败"), r, True
    if name == "pet_events_since":
        cursor = int(args.get("cursor") or 0)
        limit = int(args.get("limit") or 50)
        r = http_json("GET", "/events?since=%d&limit=%d" % (cursor, limit))
        if r.get("ok"):
            return json.dumps(r["data"], ensure_ascii=False), r, False
        return r.get("message", "失败"), r, True
    if name == "pet_watch":
        action = args.get("action") or "status"
        r = http_json("POST", "/watch", {"action": action})
        if r.get("ok"):
            return json.dumps(r["data"], ensure_ascii=False), r, False
        return r.get("message", "失败"), r, True
    raise KeyError(name)


# ---------------------------------------------------------------- JSON-RPC
def result(req_id, payload):
    return {"jsonrpc": "2.0", "id": req_id, "result": payload}


def error(req_id, code, message):
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


def handle(msg):
    """处理一条 JSON-RPC 请求；通知（无 id）返回 None。"""
    method = msg.get("method")
    req_id = msg.get("id")
    params = msg.get("params") or {}
    is_notification = "id" not in msg

    if method == "initialize":
        version = params.get("protocolVersion")
        if version not in SUPPORTED_VERSIONS:
            version = PROTOCOL_VERSION
        return result(req_id, {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": SERVER_INFO,
        })
    if method in ("notifications/initialized", "initialized"):
        return None
    if method == "ping":
        return result(req_id, {})
    if method == "tools/list":
        return result(req_id, {"tools": TOOLS})
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        try:
            text, structured, is_error = call_tool(name, args)
        except KeyError:
            return error(req_id, -32602, "未知工具：%s" % name)
        except PetNotRunning as exc:
            text, structured, is_error = str(exc), {"ok": False, "reason": "pet-not-running"}, True
        except Exception as exc:
            log("tools/call 异常：%s" % exc)
            text, structured, is_error = "内部错误：%s" % exc, {"ok": False, "reason": "internal-error"}, True
        payload = {"content": [{"type": "text", "text": text}]}
        if not is_error:
            payload["structuredContent"] = structured
        else:
            payload["isError"] = True
        return result(req_id, payload)

    if is_notification:
        return None
    return error(req_id, -32601, "未知方法：%s" % method)