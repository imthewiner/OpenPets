# -*- coding: utf-8 -*-
"""DeskPet 本地控制面：回环 HTTP API + Qt 主线程桥。

设计约束：
- 只绑定 127.0.0.1，所有端点都要 X-DeskPet-Token。
- HTTP 线程只做校验/限流/等待，绝不直接碰 Live2D 模型；
  所有 GUI/动作/表情调用经 PetControlBridge 的信号排队回 Qt 主线程。
- 启动时把 host/port/token 写进 %LOCALAPPDATA%\\DeskPet\\control.json，
  供 MCP 桥（pet_mcp_server.py）发现；退出时删除。

本模块只在桌宠进程内导入（依赖 PyQt5）；MCP 桥是独立进程，只走 HTTP，不导入本模块。
"""
from __future__ import print_function

import json
import os
import secrets
import sys
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse, parse_qs

from PyQt5.QtCore import QObject, pyqtSignal, Qt

DEFAULT_PORT = 17340
TOKEN_HEADER = "X-DeskPet-Token"
MAX_TEXT = 500
MAX_BODY = 64 * 1024
SAY_RATE = 10            # /say 每秒上限
EVENT_BUFFER = 200       # 事件环形缓冲容量
DEDUPE_WINDOW = 5.0      # 同一 dedupe_key 的去重时间窗（秒）
BRIDGE_TIMEOUT = 4.0     # 主线程响应超时（秒）


def control_file_path():
    """control.json 位置；可用 DESKPET_CONTROL 覆盖（便于测试）。"""
    override = os.environ.get("DESKPET_CONTROL")
    if override:
        return Path(override)
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return Path(base) / "DeskPet" / "control.json"


# ---------------------------------------------------------------- Qt 主线程桥
class PetControlBridge(QObject):
    """把 HTTP 线程的命令排队到 Qt 主线程执行，并同步取回结果。"""

    command = pyqtSignal(dict)

    def __init__(self, widget):
        super().__init__(widget)
        self.widget = widget
        self.command.connect(self._on_command, Qt.QueuedConnection)

    def call(self, payload, timeout=BRIDGE_TIMEOUT):
        done = threading.Event()
        box = {}
        self.command.emit(dict(payload, _done=done, _box=box))
        if not done.wait(timeout):
            return {"ok": False, "reason": "pet-timeout",
                    "message": "桌宠主线程未在时限内响应（可能在拖拽或繁忙）"}
        return box

    def _on_command(self, msg):
        done = msg.pop("_done")
        box = msg.pop("_box")
        try:
            box.update(self._dispatch(msg))
        except Exception as exc:
            box.update(ok=False, reason="internal-error", message=str(exc))
        finally:
            done.set()

    # -- 以下全部运行在 Qt 主线程 -------------------------------------
    def _dispatch(self, msg):
        op = msg.get("op")
        w = self.widget
        c = w.controller
        if op == "say":
            text = msg["text"]
            if c and msg.get("expression"):
                c.set_expression(msg["expression"])
            if c and msg.get("motion"):
                self._motion(c, msg["motion"])
            speak = msg.get("speak")
            speak = True if speak is None else bool(speak)
            w.show_speech_bubble_segmented(text, speak=speak)
            return {"ok": True, "data": {"shown": text, "speak": speak}}
        if op == "speak":
            return self._speak(msg["text"], msg.get("voice"), msg.get("rate"))
        if op == "motion":
            if not c:
                return {"ok": False, "reason": "pet-busy", "message": "模型尚未加载完成"}
            ok = self._motion(c, msg)
            return {"ok": bool(ok), "data": {"played": bool(ok)}}
        if op == "expression":
            if not c:
                return {"ok": False, "reason": "pet-busy", "message": "模型尚未加载完成"}
            if msg.get("random"):
                ok = c.random_expression()
            else:
                ok = c.set_expression(msg["name"])
            return {"ok": bool(ok), "data": {"expression": c.current_expression}}
        if op == "effect":
            if not c:
                return {"ok": False, "reason": "pet-busy", "message": "模型尚未加载完成"}
            if msg.get("name"):
                ok = c.set_switch(msg["name"], True)
            elif msg.get("random", True):
                ok = c.random_effect()
            else:
                ok = c.cycle_effect()
            return {"ok": bool(ok), "data": {"played": bool(ok)}}
        if op == "skins":
            if not hasattr(w, "skin_status"):
                return {"ok": False, "reason": "unsupported", "message": "当前桌宠版本不支持皮肤列表"}
            return {"ok": True, "data": w.skin_status()}
        if op == "skin":
            if not c:
                return {"ok": False, "reason": "pet-busy", "message": "模型尚未加载完成"}
            skin_id = msg.get("id") or msg.get("skin") or msg.get("name") or ""
            if not isinstance(skin_id, str) or not skin_id.strip():
                return {"ok": False, "reason": "bad-request", "message": "需要 id（皮肤 id 或名称）"}
            if not hasattr(w, "switch_skin"):
                return {"ok": False, "reason": "unsupported", "message": "当前桌宠版本不支持皮肤切换"}
            return w.switch_skin(skin_id.strip())
        if op == "status":
            return {"ok": True, "data": self._status()}
        return {"ok": False, "reason": "bad-request", "message": "未知操作：%s" % op}

    def _speak(self, text, voice=None, rate=None):
        v = getattr(self.widget, "voice", None)
        if v is None:
            self.widget.play_tts_in_thread(text)
            return {"ok": True, "data": {"spoken": text, "legacy": True}}
        return v.submit(text, voice, rate)

    def _motion(self, c, spec):
        if isinstance(spec, str):
            spec = {"name": spec}
        group = spec.get("group")
        index = spec.get("index")
        if group is None and spec.get("name"):
            name = str(spec["name"])
            for info in c.profile.all_motions():
                if name in (info.stem, info.label(), "%s/%d" % (info.group, info.index)):
                    group, index = info.group, info.index
                    break
        if group is None:
            return c.random_motion()
        return c.play_motion(group, int(index or 0), once=spec.get("once"))

    def _status(self):
        w = self.widget
        c = w.controller
        p = w.profile
        voice = getattr(w, "voice", None)
        if voice is not None:
            vstatus = voice.status()
            tts = {"available": bool(vstatus.get("available")),
                   "enabled": bool(vstatus.get("enabled")),
                   "provider": vstatus.get("provider"),
                   "provider_selected": vstatus.get("provider_selected"),
                   "model": vstatus.get("model"),
                   "voice": vstatus.get("voice"),
                   "state": vstatus.get("state")}
        else:
            tts = {"available": bool(w.api_key), "enabled": None,
                   "provider": "dashscope" if w.api_key else None}
        skin = None
        if hasattr(w, "skin_status"):
            try:
                skin = (w.skin_status() or {}).get("current")
            except Exception:
                skin = None
        return {
            "pid": os.getpid(),
            "model": p.json_path if p else None,
            "label": p.label if p else None,
            "skin": skin,
            "window": {"x": w.x(), "y": w.y(), "w": w.width(), "h": w.height()},
            "expression": c.current_expression if c else None,
            "motion_groups": {g: len(v) for g, v in (p.motions if p else {}).items()},
            "expressions": [e.name for e in (p.expressions if p else [])],
            "switches": [s.get("id") for s in (p.switches if p else [])],
            "tts": tts,
            "speech_bubble": bool(w.speech_bubble),
        }


# ---------------------------------------------------------------- 事件缓冲
class EventStore(object):
    """线程安全的环形缓冲，单调递增 seq 作为游标。"""

    def __init__(self, capacity=EVENT_BUFFER):
        self.capacity = capacity
        self._lock = threading.Lock()
        self._buf = deque(maxlen=capacity)
        self._seq = 0

    def append(self, event):
        with self._lock:
            self._seq += 1
            item = dict(event, seq=self._seq, ts=time.time())
            self._buf.append(item)
            return self._seq

    def since(self, cursor=0, limit=50):
        with self._lock:
            items = [e for e in self._buf if e["seq"] > cursor]
            items = items[:max(1, min(limit, self.capacity))]
            return items, self._seq

    def count(self):
        with self._lock:
            return len(self._buf)


# ---------------------------------------------------------------- HTTP 处理
class _Handler(BaseHTTPRequestHandler):
    server_version = "DeskPetControl/1.0"
    protocol_version = "HTTP/1.1"

    # -- 工具 ----------------------------------------------------------
    def log_message(self, fmt, *args):
        print("[控制面] %s - %s" % (self.address_string(), fmt % args))

    def _send(self, status, obj, headers=None):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _authorized(self):
        token = self.headers.get(TOKEN_HEADER, "")
        return secrets.compare_digest(token, self.server.token)

    def _read_json(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        if length > MAX_BODY:
            raise ValueError("请求体超过 %d 字节上限" % MAX_BODY)
        raw = self.rfile.read(length)
        if not raw:
            return {}
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("请求体必须是 JSON 对象")
        return data

    @staticmethod
    def _clean_text(value):
        if not isinstance(value, str):
            raise ValueError("text 必须是字符串")
        text = value.strip()
        if not text:
            raise ValueError("text 不能为空")
        if len(text) > MAX_TEXT:
            raise ValueError("text 超过 %d 字符上限" % MAX_TEXT)
        return text

    # -- GET -----------------------------------------------------------
    def do_GET(self):
        if not self._authorized():
            return self._send(401, {"ok": False, "reason": "unauthorized",
                                    "message": "缺少或错误的 %s" % TOKEN_HEADER})
        parsed = urlparse(self.path)
        path = parsed.path.rstrip("/") or "/"
        query = parse_qs(parsed.query)
        plane = self.server.plane
        if path == "/health":
            return self._send(200, {"ok": True, "data": {
                "pid": os.getpid(), "model": plane.model_hint,
                "uptime_sec": round(time.time() - plane.started, 1)}})
        if path == "/status":
            r = plane.bridge.call({"op": "status"})
            if r.get("ok"):
                r["data"]["watcher"] = plane.watcher_status()
                r["data"]["voice"] = plane.voice_status()
                r["data"]["memory"] = plane.memory_status()
                r["data"]["sync"] = plane.sync_status()
            return self._send(200, r)
        if path == "/skin":
            r = plane.bridge.call({"op": "skins"})
            return self._send(200, r)
        if path == "/watch":
            return self._send(200, {"ok": True, "data": plane.watcher_status()})
        if path == "/events":
            cursor = int((query.get("since") or query.get("cursor") or ["0"])[0])
            limit = int((query.get("limit") or ["50"])[0])
            items, head = plane.events.since(cursor, limit)
            return self._send(200, {"ok": True, "data": {
                "events": items, "cursor": head, "count": plane.events.count()}})
        if path == "/mcp":
            return self._send(405, {"ok": False, "reason": "method-not-allowed",
                                    "message": "本端点不提供 SSE 流，请用 POST 发送 JSON-RPC"})
        return self._send(404, {"ok": False, "reason": "not-found", "message": path})

    def do_DELETE(self):
        if not self._authorized():
            return self._send(401, {"ok": False, "reason": "unauthorized",
                                    "message": "缺少或错误的 %s" % TOKEN_HEADER})
        path = urlparse(self.path).path.rstrip("/") or "/"
        if path == "/mcp":
            self.server.plane.drop_session(self.headers.get("Mcp-Session-Id", ""))
            return self._send(200, {"ok": True})
        return self._send(404, {"ok": False, "reason": "not-found", "message": path})

    # -- POST ----------------------------------------------------------
    def do_POST(self):
        if not self._authorized():
            return self._send(401, {"ok": False, "reason": "unauthorized",
                                    "message": "缺少或错误的 %s" % TOKEN_HEADER})
        path = urlparse(self.path).path.rstrip("/") or "/"
        plane = self.server.plane
        if path == "/mcp":
            return self._mcp(plane)
        try:
            payload = self._read_json()
        except ValueError as exc:
            return self._send(400, {"ok": False, "reason": "bad-request", "message": str(exc)})
        except json.JSONDecodeError as exc:
            return self._send(400, {"ok": False, "reason": "bad-request", "message": "JSON 解析失败：%s" % exc})

        try:
            if path == "/say":
                return self._say(plane, payload)
            if path == "/speak":
                text = self._clean_text(payload.get("text"))
                result = plane.bridge.call({"op": "speak", "text": text})
                return self._send(200, result)
            if path == "/motion":
                result = plane.bridge.call(dict(payload, op="motion"))
                return self._send(200, result)
            if path == "/expression":
                if not payload.get("random") and not payload.get("name"):
                    raise ValueError("需要 name 或 random=true")
                result = plane.bridge.call(dict(payload, op="expression"))
                return self._send(200, result)
            if path == "/effect":
                result = plane.bridge.call(dict(payload, op="effect"))
                return self._send(200, result)
            if path == "/skin":
                skin_id = payload.get("id") or payload.get("skin") or payload.get("name")
                if not isinstance(skin_id, str) or not skin_id.strip():
                    raise ValueError("需要 id（皮肤 id 或名称）")
                result = plane.bridge.call({"op": "skin", "id": skin_id.strip()})
                return self._send(200, result)
            if path == "/event":
                return self._event(plane, payload)
            if path == "/watch":
                action = payload.get("action", "status")
                if action == "start":
                    plane.start_watcher()
                elif action == "stop":
                    plane.stop_watcher()
                return self._send(200, {"ok": True, "data": plane.watcher_status()})
            if path == "/memory":
                return self._memory(plane, payload)
            if path == "/sync":
                return self._sync(plane, payload)
        except ValueError as exc:
            return self._send(400, {"ok": False, "reason": "bad-request", "message": str(exc)})
        return self._send(404, {"ok": False, "reason": "not-found", "message": path})

    def _say(self, plane, payload):
        text = self._clean_text(payload.get("text"))
        if not plane.allow_say():
            return self._send(429, {"ok": False, "reason": "rate-limited",
                                    "message": "/say 每秒最多 %d 次" % SAY_RATE})
        speak = payload.get("speak")
        speak = True if speak is None else bool(speak)
        cmd = {"op": "say", "text": text, "speak": speak,
               "expression": payload.get("expression"), "motion": payload.get("motion")}
        result = plane.bridge.call(cmd)
        if result.get("ok"):
            plane.events.append({"source": "http", "type": "say", "title": text})
        return self._send(200, result)

    def _event(self, plane, payload):
        data = plane.ingest_event(payload)
        return self._send(200, {"ok": True, "data": data})

    def _memory(self, plane, payload):
        """星核记忆的统一入口：start/stop/status 管进程，recall/write 走接缝。"""
        action = str(payload.get("action") or "status")
        if action == "start":
            return self._send(200, {"ok": True, "data": plane.start_memory()})
        if action == "stop":
            return self._send(200, {"ok": True, "data": plane.stop_memory()})
        if action == "recall":
            text = self._clean_text(payload.get("text"))
            return self._send(200, {"ok": True, "data": {"block": plane.memory_recall(text)}})
        if action == "write":
            user_text = payload.get("user") or payload.get("user_text") or ""
            reply = payload.get("reply") or ""
            return self._send(200, {"ok": True, "data": plane.memory_write(user_text, reply)})
        if action == "run":
            argv = payload.get("argv")
            if not isinstance(argv, list) or not argv:
                raise ValueError("argv 必须是非空数组")
            return self._send(200, plane.memory_run([str(item) for item in argv]))
        return self._send(200, {"ok": True, "data": plane.memory_status()})

    def _sync(self, plane, payload):
        """跨设备同步入口：账号、开房、进门、状态。真正的传输在后台线程。"""
        action = str(payload.get("action") or "status")
        if action == "status":
            return self._send(200, {"ok": True, "data": plane.sync_status()})
        if action in ("register", "login"):
            account = plane.sync_account()
            username = str(payload.get("username") or "")
            password = str(payload.get("password") or "")
            remember = bool(payload.get("remember", True))
            try:
                if action == "register":
                    data = account.register(username, password, remember=remember)
                else:
                    data = account.login(username, password, remember=remember)
            except Exception as exc:
                code = getattr(exc, "code", "E_ACCOUNT")
                message = getattr(exc, "message", str(exc))
                return self._send(200, {"ok": False, "reason": code, "message": message,
                                        "data": plane.sync_status()})
            return self._send(200, {"ok": True, "data": dict(data, sync=plane.sync_status())})
        if action == "logout":
            try:
                plane.sync_cancel()
                data = plane.sync_account().logout()
            except Exception as exc:
                return self._send(200, {"ok": False, "reason": "E_LOGOUT", "message": str(exc)})
            return self._send(200, {"ok": True, "data": dict(data, sync=plane.sync_status())})
        if action in ("host", "join"):
            ready = plane.ensure_memory_ready()
            if not ready.get("ready"):
                return self._send(200, {"ok": False, "reason": "E_MEMORY",
                                        "message": "星核记忆没就绪：%s"
                                                   % (ready.get("last_error") or "先在设置里启用"),
                                        "data": plane.sync_status()})
            peer = plane.sync_peer()
            if action == "host":
                result = peer.start_host(payload.get("code"))
            else:
                result = peer.join(str(payload.get("code") or ""), payload.get("address"))
            if not result.get("ok"):
                return self._send(200, dict(result, data=plane.sync_status()))
            return self._send(200, {"ok": True, "data": dict(result, sync=plane.sync_status())})
        if action == "cancel":
            plane.sync_cancel()
            return self._send(200, {"ok": True, "data": plane.sync_status()})
        if action == "set":
            values = payload.get("values")
            if not isinstance(values, dict):
                raise ValueError("values 必须是对象")
            allowed = {"delete_policy", "enabled", "port", "discover_port", "scope_project"}
            unknown = [k for k in values if k not in allowed]
            if unknown:
                raise ValueError("不认识的同步配置项：%s" % ",".join(unknown))
            try:
                import deskpet_settings
                deskpet_settings.save_section("sync", values)
            except Exception as exc:
                return self._send(200, {"ok": False, "reason": "E_CONFIG", "message": str(exc)})
            plane.sync_reload()
            return self._send(200, {"ok": True, "data": plane.sync_status()})
        if action == "open_dir":
            return self._send(200, {"ok": True, "data": {"path": plane.sync_dir()}})
        return self._send(400, {"ok": False, "reason": "bad-request",
                                "message": "未知同步动作：%s" % action})

    def _mcp(self, plane):
        """MCP streamable-http：POST JSON-RPC，initialize 发放 Mcp-Session-Id，回应 application/json。"""
        import pet_mcp_core as core
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_BODY:
            return self._send(400, {"ok": False, "reason": "bad-request", "message": "请求体过大"})
        raw = self.rfile.read(length) if length > 0 else b""
        try:
            msg = json.loads(raw.decode("utf-8")) if raw else None
        except json.JSONDecodeError as exc:
            return self._send(200, core.error(None, -32700, "JSON 解析失败：%s" % exc))
        session = self.headers.get("Mcp-Session-Id", "")
        msgs = msg if isinstance(msg, list) else [msg]
        responses = []
        new_session = None
        for m in msgs:
            if not isinstance(m, dict):
                responses.append(core.error(None, -32600, "无效请求"))
                continue
            if m.get("method") == "initialize":
                new_session = plane.new_session()
            elif not plane.valid_session(session):
                return self._send(400, {"ok": False, "reason": "bad-session",
                                        "message": "缺少或无效的 Mcp-Session-Id，请先 initialize"})
            r = core.handle(m)
            if r is not None:
                responses.append(r)
        if not responses:
            self.send_response(202)
            self.send_header("Content-Length", "0")
            if new_session:
                self.send_header("Mcp-Session-Id", new_session)
            self.end_headers()
            return
        body = responses[0] if len(responses) == 1 else responses
        headers = {"Mcp-Session-Id": new_session} if new_session else None
        return self._send(200, body, headers)


class _ControlHTTPServer(ThreadingHTTPServer):
    """客户端提前断开（keep-alive 连接被重置）属正常现象，别在控制台刷 traceback。"""

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, ConnectionAbortedError, BrokenPipeError)):
            return
        ThreadingHTTPServer.handle_error(self, request, client_address)


# ---------------------------------------------------------------- 控制面装配
class ControlPlane(object):
    def __init__(self, widget, port=DEFAULT_PORT, model_hint=None):
        self.widget = widget
        self.bridge = PetControlBridge(widget)
        self.token = secrets.token_hex(32)
        self.events = EventStore()
        self.started = time.time()
        self.model_hint = model_hint
        self.dedupe = {}
        self.dedupe_lock = threading.Lock()
        self._say_times = deque()
        self._say_lock = threading.Lock()
        self._stopped = False
        self.httpd = self._bind(port)
        self.port = self.httpd.server_address[1]
        self.httpd.token = self.token
        self.httpd.plane = self
        self.httpd.daemon_threads = True
        self._thread = None
        self.watcher = None
        self.memory = None
        self.memory_lock = threading.Lock()
        self.memory_error = None
        self.account = None
        self.ledger = None
        self.sync = None
        self.sync_lock = threading.RLock()
        self.mcp_sessions = {}
        self.mcp_lock = threading.Lock()

    def _bind(self, port):
        if port == 0:
            candidates = [0]
        else:
            candidates = [port] + [p for p in range(DEFAULT_PORT, DEFAULT_PORT + 10) if p != port]
        last_exc = None
        for p in candidates:
            try:
                return _ControlHTTPServer(("127.0.0.1", p), _Handler)
            except OSError as exc:
                last_exc = exc
        raise RuntimeError("无法绑定控制端口（尝试 %s）：%s" % (candidates, last_exc))

    def allow_say(self):
        now = time.time()
        with self._say_lock:
            while self._say_times and now - self._say_times[0] > 1.0:
                self._say_times.popleft()
            if len(self._say_times) >= SAY_RATE:
                return False
            self._say_times.append(now)
            return True

    def ingest_event(self, payload, present=True):
        """统一事件入口：去重 + 入环形缓冲 + （可选）经主线程表现。HTTP /event 与 rsrs 监听共用。"""
        source = str(payload.get("source") or "manual")
        etype = str(payload.get("type") or "custom")
        title = str(payload.get("title") or payload.get("text") or "")[:MAX_TEXT]
        key = payload.get("dedupe_key") or "%s|%s|%s" % (source, etype, title)
        now = time.time()
        with self.dedupe_lock:
            last = self.dedupe.get(key)
            dup = last is not None and (now - last) < DEDUPE_WINDOW
            self.dedupe[key] = now
            if len(self.dedupe) > 500:
                self.dedupe.clear()
        seq = self.events.append({"source": source, "type": etype, "title": title,
                                  "importance": payload.get("importance"), "deduped": dup})
        if dup or not present:
            return {"seq": seq, "deduped": dup, "presented": False}
        text = str(payload.get("text") or title).strip()[:MAX_TEXT]
        if text:
            speak = payload.get("speak")
            speak = True if speak is None else bool(speak)
            self.bridge.call({"op": "say", "text": text,
                              "speak": speak,
                              "expression": payload.get("expression"),
                              "motion": payload.get("motion")})
        return {"seq": seq, "deduped": False, "presented": bool(text)}

    def start_watcher(self):
        import rsrs_watch
        cfg = rsrs_watch.load_config()
        self.watcher = rsrs_watch.RsrsWatcher(self.ingest_event, cfg)
        self.watcher.start()

    def stop_watcher(self):
        if self.watcher is not None:
            self.watcher.stop()
            self.watcher = None

    def watcher_status(self):
        if self.watcher is None:
            return {"enabled": False, "running": False}
        return dict(self.watcher.status, enabled=True)

    def voice_status(self):
        if getattr(self, "voice", None) is None:
            return {"available": False, "provider": None}
        return self.voice.status()

    # -- 星核记忆（starmem） --------------------------------------------
    def _memory_config(self):
        try:
            import deskpet_settings
            return deskpet_settings.section("starmem")
        except Exception as exc:
            print("[记忆] 配置读取失败：%s" % exc)
            return {}

    def start_memory(self):
        """起常驻桥。线程安全，可重复调用；失败只记 memory_error，不抛。"""
        with self.memory_lock:
            if self.memory is not None:
                if self.memory.available():
                    return self.memory_status()
                self._stop_memory_locked()
            try:
                import pet_starmem
                cfg = self._memory_config()
            except Exception as exc:
                self.memory_error = "星核记忆不可用：%s" % exc
                return self.memory_status()
            client = pet_starmem.StarmemMemory(cfg)
            client.start()
            self.memory = client
            self.memory_error = None if client.available() else (
                client.status().get("last_error") or "启动失败")
            return self.memory_status()

    def stop_memory(self):
        with self.memory_lock:
            self.sync_cancel()
            self._stop_memory_locked()
        return self.memory_status()

    def _stop_memory_locked(self):
        client = self.memory
        self.memory = None
        if client is not None:
            try:
                client.stop()
            except Exception as exc:
                print("[记忆] 停止失败：%s" % exc)

    def memory_status(self):
        client = self.memory
        if client is None:
            cfg = self._memory_config()
            return {
                "enabled": bool(cfg.get("enabled")),
                "running": False,
                "ready": False,
                "starting": False,
                "semantic": bool(cfg.get("semantic")),
                "write_turns": bool(cfg.get("write_turns")),
                "persona": cfg.get("persona"),
                "home": None,
                "last_error": self.memory_error,
            }
        data = client.status()
        data["enabled"] = bool(self._memory_config().get("enabled"))
        return data

    def memory_recall(self, query):
        """答前召回：返回可直接塞进 system 的文本，失败给空串。"""
        client = self.memory
        if client is None or not client.available():
            return ""
        try:
            return client.recall_block(query)
        except Exception as exc:
            print("[记忆] 召回失败（忽略）：%s" % exc)
            return ""

    def memory_write(self, user_text, reply):
        """写完存：一轮问答落一条叶子，失败只打印。"""
        client = self.memory
        if client is None or not client.available():
            return {"ok": False, "skipped": True}
        try:
            return client.write_turn(user_text, reply)
        except Exception as exc:
            print("[记忆] 写入失败（忽略）：%s" % exc)
            return {"ok": False, "error": {"code": "E_INTERNAL", "message": str(exc)}}

    def memory_run(self, argv, timeout=8.0):
        """给控制面/调试用的透传入口（命令仍受桥的白名单约束）。"""
        client = self.memory
        if client is None:
            return {"ok": False, "error": {"code": "E_OFF", "message": "星核记忆未开启"}}
        return client.run(argv, timeout=timeout)

    # -- 跨设备同步（账号 + P2P） ---------------------------------------
    def _sync_config(self):
        try:
            import deskpet_settings
            cfg = dict(deskpet_settings.section("sync") or {})
        except Exception as exc:
            print("[同步] 配置读取失败：%s" % exc)
            return {}
        # sync 段没单列 project 时跟着记忆的 project 走：scope_project 才有意义，
        # 拉过来的记录也能落到同一个 project 里（谓词过滤仍由 scope_project 决定）。
        if not str(cfg.get("project") or "").strip():
            try:
                cfg["project"] = str(deskpet_settings.section("starmem").get("project") or "")
            except Exception:
                cfg["project"] = ""
        return cfg

    def sync_account(self):
        with self.sync_lock:
            if self.account is None:
                import pet_sync_account
                self.account = pet_sync_account.AccountStore()
            return self.account

    def sync_ledger(self):
        with self.sync_lock:
            if self.ledger is None:
                import pet_sync_ledger
                self.ledger = pet_sync_ledger.SyncLedger()
            return self.ledger

    def sync_peer(self):
        """惰性建一次 peer；之后只换 memory/config，保住状态与回调。"""
        with self.sync_lock:
            import pet_sync_peer
            if self.sync is None:
                self.sync = pet_sync_peer.SyncPeer(
                    self.memory, self.sync_ledger(), self.sync_account(),
                    self._sync_config(), on_event=self._sync_event)
            else:
                self.sync.memory = self.memory
                self.sync.cfg = self._sync_config()
            return self.sync

    def _sync_event(self, payload):
        """同步进度统一走事件通道：控制台 + 气泡（主线程由 ingest 排队）。"""
        text = str(payload.get("text") or "").strip()
        if not text:
            return
        state = str(payload.get("state") or "sync")
        self.ingest_event({"source": "sync", "type": "sync.%s" % state,
                           "title": "同步", "text": text, "speak": True,
                           "dedupe_key": "sync|%s|%s" % (state, text[:40])})

    def ensure_memory_ready(self):
        """同步必须先有可读的本地库；没起就按配置拉起来。"""
        if self.memory is not None and self.memory.available():
            return self.memory_status()
        if not self._memory_config().get("enabled"):
            data = dict(self.memory_status())
            data["ready"] = False
            data["last_error"] = "星核记忆未启用（设置 → 启用星核记忆）"
            return data
        return self.start_memory()

    def sync_cancel(self):
        peer = self.sync
        if peer is None:
            return
        try:
            peer.cancel()
        except Exception as exc:
            print("[同步] 取消失败：%s" % exc)

    def sync_reload(self):
        peer = self.sync
        if peer is not None:
            peer.cfg = self._sync_config()

    def sync_dir(self):
        return str(self.sync_account().path.parent)

    def sync_status(self):
        cfg = self._sync_config()
        peer = self.sync
        if peer is None:
            return {
                "enabled": bool(cfg.get("enabled")),
                "state": "idle",
                "busy": False,
                "account": self.sync_account().status(),
                "ledger": self.sync_ledger().status(),
                "config": cfg,
                "memory": self.memory_status(),
            }
        data = peer.status()
        data["enabled"] = bool(cfg.get("enabled"))
        data["config"] = cfg
        data["memory"] = self.memory_status()
        return data

    def new_session(self):
        sid = secrets.token_hex(16)
        now = time.time()
        with self.mcp_lock:
            for k in list(self.mcp_sessions):
                if now - self.mcp_sessions[k] > 3600:
                    del self.mcp_sessions[k]
            self.mcp_sessions[sid] = now
        return sid

    def valid_session(self, sid):
        with self.mcp_lock:
            return sid in self.mcp_sessions

    def drop_session(self, sid):
        with self.mcp_lock:
            return self.mcp_sessions.pop(sid, None) is not None

    def start(self):
        self._thread = threading.Thread(target=self.httpd.serve_forever,
                                        name="deskpet-control", daemon=True)
        self._thread.start()
        self._write_control_file()
        print("[控制面] 已启动 http://127.0.0.1:%d  token=%s…  发现文件=%s" % (
            self.port, self.token[:8], control_file_path()))
        try:
            import rsrs_watch
            if rsrs_watch.load_config().get("enabled", True):
                self.start_watcher()
        except Exception as exc:
            print("[控制面] rsrs 监听启动失败（不影响桌宠）：%s" % exc)
        # 星核记忆：默认关闭，配置里勾了才起；起进程约 0.5–1s，放后台线程别拖慢启动
        try:
            if self._memory_config().get("enabled"):
                threading.Thread(target=self.start_memory, name="starmem-boot", daemon=True).start()
        except Exception as exc:
            print("[控制面] 星核记忆启动失败（不影响桌宠）：%s" % exc)

    def _write_control_file(self):
        path = control_file_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        info = {
            "pid": os.getpid(),
            "host": "127.0.0.1",
            "port": self.port,
            "token": self.token,
            "model": self.model_hint,
            "started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        }
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(str(tmp), str(path))

    def set_model_hint(self, model_path):
        """换肤后同步控制面里记录的当前模型路径。"""
        self.model_hint = model_path
        try:
            self._write_control_file()
        except Exception as exc:
            print("[控制面] 更新 control.json 失败：%s" % exc)

    def stop(self):
        if self._stopped:
            return
        self._stopped = True
        try:
            self.sync_cancel()
        except Exception as exc:
            print("[控制面] 停止同步异常：%s" % exc)
        try:
            self.stop_watcher()
        except Exception as exc:
            print("[控制面] 停止监听异常：%s" % exc)
        try:
            self.stop_memory()
        except Exception as exc:
            print("[控制面] 停止星核记忆异常：%s" % exc)
        try:
            self.httpd.shutdown()
            self.httpd.server_close()
        except Exception as exc:
            print("[控制面] 关闭异常：%s" % exc)
        try:
            path = control_file_path()
            if path.exists():
                info = json.loads(path.read_text(encoding="utf-8"))
                if info.get("pid") == os.getpid():
                    path.unlink()
        except Exception:
            pass
        print("[控制面] 已停止")