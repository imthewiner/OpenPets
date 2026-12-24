# -*- coding: utf-8 -*-
"""桌宠侧的星核记忆（starmem）客户端：常驻 node 桥 + 三个接缝。

三接缝：
  1. 答前召回：recall_block(query) -> system 文本（空串表示不注入）
  2. 写完存：write_turn(user, reply) -> 一条叶子
  3. 人格读数：status() -> 给菜单/控制面看的状态

设计约束：
- 不 import 任何 JS，只按 NDJSON 行协议和子进程说话（见 pet_starmem_bridge.mjs）。
- 一进程一库。库由 kernel 自己开（WAL + busy_timeout=5000），偶发 CLI 共存无碍。
- 降级优先：任何异常只记 last_error 并返回空结果，绝不把异常抛给 Qt 主线程。
- starmem 没有 external_id 幂等，remember 重放会写重复叶子 → 用内容 hash 游标去重。
- 语义召回会冷启 Python encoder（约 10.8s），默认关闭，只走 BM25。
"""
from __future__ import print_function

import hashlib
import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
BRIDGE_PATH = os.path.join(BASE_DIR, "pet_starmem_bridge.mjs")
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

CALL_TIMEOUT = 8.0          # 单条命令上限；库内 recall 热态 4–10ms，8s 已是病态
SEMANTIC_CALL_TIMEOUT = 180.0  # 语义召回首次要冷启 Python 编码器（本机实测 27–74s），按冷启动放宽
STOP_TIMEOUT = 3.0
CURSOR_KEEP = 300           # 去重游标保留的哈希条数
BLOCK_MAX_CHARS = 400       # 注入的 system 文本上限（只给标题，不给正文）

DEFAULTS = {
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
}


# ---------------------------------------------------------------- 路径解析
def _app_dir():
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return Path(base) / "DeskPet"


def memory_home(config=None):
    """STARMEM_HOME：与 ~/.rsrs、~/.starmem 都分开，只给桌宠用。"""
    env = os.environ.get("DESKPET_STARMEM_HOME")
    if env:
        return str(Path(env).expanduser())
    cfg = config or {}
    if cfg.get("home"):
        return str(Path(cfg["home"]).expanduser())
    return str(_app_dir() / "starmem")


def cursor_path():
    env = os.environ.get("DESKPET_STARMEM_CURSOR")
    if env:
        return Path(env)
    return _app_dir() / "starmem_cursor.json"


def resolve_node(config=None):
    cfg = config or {}
    if cfg.get("node"):
        return cfg["node"]
    env = os.environ.get("DESKPET_NODE")
    if env:
        return env
    exe = shutil.which("node")
    if exe:
        return exe
    for cand in (r"C:\Program Files\nodejs\node.exe", r"C:\Program Files (x86)\nodejs\node.exe"):
        if os.path.exists(cand):
            return cand
    return None


def _kernel_candidates():
    env = os.environ.get("DESKPET_STARMEM_KERNEL")
    if env:
        yield env
    # 契约：<xxxx>gitData\deskpet\ 与 <xxxx>gitData\respire\starmem\ 同级
    git_root = os.path.dirname(os.path.dirname(BASE_DIR))
    yield os.path.join(git_root, "respire", "starmem", "kernel", "src", "index.js")
    yield os.path.join(os.path.dirname(BASE_DIR), "respire", "starmem", "kernel", "src", "index.js")
    yield os.path.join(os.path.expanduser("~"), "starmem", "kernel", "src", "index.js")


def resolve_kernel(config=None):
    cfg = config or {}
    if cfg.get("kernel"):
        return cfg["kernel"] if os.path.exists(cfg["kernel"]) else ""
    for cand in _kernel_candidates():
        if cand and os.path.exists(cand):
            return cand
    return ""


# ---------------------------------------------------------------- 客户端
class StarmemMemory(object):
    """常驻桥客户端。线程安全；start/stop 可反复调用。"""

    def __init__(self, config=None, log=print):
        self.cfg = dict(DEFAULTS, **(config or {}))
        self.log = log
        self.node = resolve_node(self.cfg)
        self.kernel = resolve_kernel(self.cfg)
        self.home = memory_home(self.cfg)
        self.cursor = cursor_path()
        self.persona_name = str(self.cfg.get("persona") or "deskpet")

        self._proc = None
        self._seq = 0
        self._pending = {}
        self._pending_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._cursor_lock = threading.Lock()
        self._lifecycle_lock = threading.Lock()
        self._reader_thread = None
        self._stderr_thread = None
        self._ready = False
        self._starting = False
        self._last_error = None
        self._counters = {"recalls": 0, "writes": 0, "errors": 0, "empty_recalls": 0}

    # -- 生命周期 ------------------------------------------------------
    def start(self):
        """拉起桥、确认 persona 存在。成功返回 True；失败只记 last_error。"""
        with self._lifecycle_lock:
            if self._proc is not None and self._proc.poll() is None and self._ready:
                return True
            self._starting = True
            try:
                self._spawn()
                self._ensure_persona()
                self._last_error = None
                self._ready = True
                self.log("[记忆] 星核记忆就绪：home=%s persona=%s" % (self.home, self.persona_name))
            except Exception as exc:
                self._last_error = str(exc)
                self._ready = False
                self.log("[记忆] 启动失败：%s" % exc)
                self._shutdown()
            finally:
                self._starting = False
            return self._ready

    def _spawn(self):
        if not self.node:
            raise RuntimeError("找不到 node 可执行文件（需要 Node >= 22.5）")
        if not os.path.exists(BRIDGE_PATH):
            raise RuntimeError("找不到桥脚本：%s" % BRIDGE_PATH)
        if not self.kernel:
            raise RuntimeError("找不到 starmem kernel/src/index.js（可用 DESKPET_STARMEM_KERNEL 指定）")
        # cwd 不能设在 PyInstaller 的 _internal：外部编码器 Python 在 -c 下会把 cwd 放进
        # sys.path[0]，_internal 里的打包扩展会遮蔽/干扰 torch/transformers 导入（子进程秒退 1）。
        Path(self.home).mkdir(parents=True, exist_ok=True)
        env = dict(os.environ)
        env["DESKPET_STARMEM_KERNEL"] = self.kernel
        env["STARMEM_HOME"] = self.home
        env.setdefault("PYTHONIOENCODING", "utf-8")
        cmd = [self.node, BRIDGE_PATH, "--kernel", self.kernel, "--home", self.home]
        self._proc = subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            cwd=self.home, env=env, bufsize=0, creationflags=CREATE_NO_WINDOW)
        self._reader_thread = threading.Thread(target=self._read_loop, name="starmem-out", daemon=True)
        self._reader_thread.start()
        self._stderr_thread = threading.Thread(target=self._err_loop, name="starmem-err", daemon=True)
        self._stderr_thread.start()
        pong = self._call({"op": "ping"}, timeout=10.0, quiet=True)
        if not pong.get("ok"):
            raise RuntimeError("桥无应答：%s" % ((pong.get("error") or {}).get("message") or "超时"))

    def _ensure_persona(self):
        res = self._call({"argv": ["init", "--name", self.persona_name]}, timeout=15.0)
        if not res.get("ok"):
            err = res.get("error") or {}
            raise RuntimeError("init 失败：%s %s" % (err.get("code"), err.get("message")))

    def stop(self):
        with self._lifecycle_lock:
            self._ready = False
            proc = self._proc
            self._shutdown(proc)

    def _shutdown(self, proc=None):
        proc = proc or self._proc
        self._proc = None
        self._ready = False
        if proc is None:
            return
        try:
            if proc.poll() is None and proc.stdin is not None:
                proc.stdin.write(json.dumps({"op": "shutdown"}).encode("utf-8") + b"\n")
                proc.stdin.flush()
                proc.wait(timeout=STOP_TIMEOUT)
        except Exception:
            pass
        try:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=STOP_TIMEOUT)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            try:
                if stream is not None:
                    stream.close()
            except Exception:
                pass
        self._fail_pending("桥已关闭")

    # -- 进程 I/O ------------------------------------------------------
    def _read_loop(self):
        proc = self._proc
        if proc is None or proc.stdout is None:
            return
        stream = proc.stdout
        buffer = b""
        while True:
            try:
                chunk = stream.readline()
            except Exception:
                break
            if not chunk:
                break
            buffer += chunk
            if not buffer.endswith(b"\n"):
                continue
            line = buffer.decode("utf-8", "replace").strip()
            buffer = b""
            if not line:
                continue
            try:
                msg = json.loads(line)
            except Exception:
                self.log("[记忆] 桥输出无法解析，已丢弃：%s" % line[:160])
                continue
            req_id = msg.get("id")
            if req_id is None:
                # 没有 id 的只可能是启动级错误（kernel 找不到、导入失败）或 shutdown 回执
                if msg.get("ok") is False:
                    err = msg.get("error") or {}
                    self._last_error = str(err.get("message") or line[:160])
                continue
            with self._pending_lock:
                slot = self._pending.pop(req_id, None)
            if slot is not None:
                event, box = slot
                box["value"] = msg
                event.set()
        self._fail_pending("桥进程退出")

    def _err_loop(self):
        proc = self._proc
        if proc is None or proc.stderr is None:
            return
        try:
            for raw in proc.stderr:
                text = raw.decode("utf-8", "replace").rstrip()
                if text:
                    self.log("[记忆:node] %s" % text[:400])
        except Exception:
            pass

    def _fail_pending(self, reason):
        with self._pending_lock:
            slots = list(self._pending.values())
            self._pending.clear()
        for event, box in slots:
            box["value"] = {"ok": False, "error": {"code": "E_BRIDGE_DOWN", "message": reason}}
            event.set()

    def _call(self, payload, timeout=CALL_TIMEOUT, quiet=False):
        """发一条请求并等应答。返回 {"ok": bool, "data":..., "error":...}。"""
        proc = self._proc
        if proc is None or proc.poll() is not None or proc.stdin is None:
            if not quiet:
                self._counters["errors"] += 1
                self._last_error = "桥未运行"
            return {"ok": False, "error": {"code": "E_BRIDGE_DOWN", "message": "桥未运行"}}

        with self._pending_lock:
            self._seq += 1
            req_id = self._seq
            event = threading.Event()
            box = {}
            self._pending[req_id] = (event, box)
        request = dict(payload, id=req_id)
        try:
            line = json.dumps(request, ensure_ascii=False).encode("utf-8") + b"\n"
            with self._write_lock:
                proc.stdin.write(line)
                proc.stdin.flush()
        except Exception as exc:
            with self._pending_lock:
                self._pending.pop(req_id, None)
            if not quiet:
                self._counters["errors"] += 1
                self._last_error = "写桥失败：%s" % exc
            return {"ok": False, "error": {"code": "E_BRIDGE_WRITE", "message": str(exc)}}

        if not event.wait(timeout):
            with self._pending_lock:
                self._pending.pop(req_id, None)
            self._last_error = "命令超时（%.0fs）" % timeout
            self._counters["errors"] += 1
            self.log("[记忆] 命令超时，重启桥：%s" % str(payload.get("argv") or payload)[:120])
            self._shutdown()
            return {"ok": False, "error": {"code": "E_BRIDGE_TIMEOUT", "message": self._last_error}}

        value = box.get("value") or {"ok": False, "error": {"code": "E_INTERNAL", "message": "空应答"}}
        value = {k: v for k, v in value.items() if k != "id"}
        if not value.get("ok") and not quiet:
            self._counters["errors"] += 1
            err = value.get("error") or {}
            self._last_error = "%s %s" % (err.get("code"), err.get("message"))
        return value

    def run(self, argv, timeout=CALL_TIMEOUT):
        """直接跑一条 starmem 命令（只对桥的允许列表内命令有效）。"""
        if not self.available():
            return {"ok": False, "error": {"code": "E_BRIDGE_DOWN", "message": "桥未运行"}}
        return self._call({"argv": list(argv)}, timeout=timeout)

    # -- 接缝 1：答前召回 ----------------------------------------------
    def recall_items(self, query, limit=None, semantic=None):
        """返回 starmem recall --brief 的条目列表；桥异常抛 RuntimeError。"""
        if not self.available():
            raise RuntimeError("星核记忆未就绪")
        query = (query or "").strip()
        if not query:
            return []
        want = self.cfg.get("semantic") if semantic is None else bool(semantic)
        argv = ["recall", query, "--brief",
                "--limit", str(int(limit or self.cfg.get("recall_limit") or 5)),
                "--as", "owner"]
        if not want:
            argv.append("--lexical")
        res = self._call({"argv": argv}, timeout=SEMANTIC_CALL_TIMEOUT if want else CALL_TIMEOUT)
        self._counters["recalls"] += 1
        if not res.get("ok"):
            err = res.get("error") or {}
            raise RuntimeError(err.get("message") or "召回失败")
        items = ((res.get("data") or {}).get("results") or [])
        return list(items) if isinstance(items, list) else []

    def recall_block(self, query, limit=None, semantic=None):
        """把召回结果压成一段 system 文本；只给标题，正文留给模型自己判断。

        故意不注入摘要/正文：把原文铺进 prompt 会让模型照着念，听起来像在
        翻档案。只给"我可能记得这几件事"的线索，说不说、怎么说交给模型。
        """
        if not self.available():
            return ""
        if not (query or "").strip():
            return ""
        try:
            items = self.recall_items(query, limit=limit, semantic=semantic)
        except Exception:
            return ""
        lines = []
        for index, item in enumerate(items, 1):
            title = str(item.get("title") or "").strip().replace("\n", " ")
            if not title:
                continue
            day = str(item.get("occurred_at") or "")[:10] or "-"
            lines.append("%d. [%s] %s" % (index, day, title[:50]))
        if not lines:
            self._counters["empty_recalls"] += 1
            return ""
        header = ("以下是你可能记得的几条旧事（只有标题，正文没核对过）。"
                  "只有标题的字面内容确实接得上时才顺口提一句，而且只能用标题里写出来的信息，"
                  "不许补时间、次数、地点、原因这类细节；接不上就完全别提。"
                  "别当成清单照念。")
        return "\n".join([header] + lines)[:BLOCK_MAX_CHARS]

    # -- 接缝 2：写完存 --------------------------------------------------
    def remember(self, text, title=None, source="chat", project=None, importance=None):
        if not self.available():
            return {"ok": False, "error": {"code": "E_BRIDGE_DOWN", "message": "桥未运行"}}
        body = (text or "").strip()
        if not body:
            return {"ok": False, "error": {"code": "E_EMPTY", "message": "正文为空"}}
        digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
        # 判重必须和写入同锁：两轮对话各自开线程时，只读不算重，会写两次
        with self._cursor_lock:
            seen = self._load_cursor()
            if digest in seen:
                return {"ok": True, "skipped": True, "data": {"skipped": "duplicate"}}
            argv = ["remember", body, "--source", source or "chat"]
            if title:
                argv.extend(["--title", str(title)[:60]])
            scope = project if project is not None else self.cfg.get("project")
            if scope:
                argv.extend(["--project", str(scope)])
            if importance:
                argv.extend(["--importance", str(importance)])
            res = self._call({"argv": argv})
            if res.get("ok"):
                self._counters["writes"] += 1
                self._save_cursor(seen, digest)
        return res

    def write_turn(self, user_text, reply):
        """一轮问答写成一条记忆。开关/空输入/错误提示都不写。"""
        if not self.available() or not self.cfg.get("write_turns", True):
            return {"ok": False, "skipped": True}
        user_text = (user_text or "").strip()
        reply = (reply or "").strip()
        if len(user_text) < int(self.cfg.get("min_chars") or 1) or not reply:
            return {"ok": False, "skipped": True}
        body = "用户：%s\n桌宠：%s" % (user_text, reply)
        body = body[:int(self.cfg.get("max_write_chars") or 1200)]
        return self.remember(body, title=user_text[:40], source="chat")

    # -- 去重游标 ------------------------------------------------------
    def _load_cursor(self):
        try:
            data = json.loads(self.cursor.read_text(encoding="utf-8"))
            return list(data.get("hashes") or [])
        except Exception:
            return []

    def _save_cursor(self, seen, digest):
        seen = (seen + [digest])[-CURSOR_KEEP:]
        try:
            self.cursor.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.cursor.with_suffix(".json.tmp")
            tmp.write_text(json.dumps({"hashes": seen}, ensure_ascii=False), encoding="utf-8")
            os.replace(str(tmp), str(self.cursor))
        except Exception as exc:
            self.log("[记忆] 游标写入失败：%s" % exc)

    # -- 状态 ----------------------------------------------------------
    def available(self):
        proc = self._proc
        return bool(self._ready and proc is not None and proc.poll() is None)

    def status(self):
        proc = self._proc
        return {
            "enabled": bool(self.cfg.get("enabled")),
            "running": proc is not None and proc.poll() is None,
            "ready": self.available(),
            "starting": self._starting,
            "home": self.home,
            "kernel": self.kernel,
            "persona": self.persona_name,
            "semantic": bool(self.cfg.get("semantic")),
            "write_turns": bool(self.cfg.get("write_turns")),
            "last_error": self._last_error,
            "counters": dict(self._counters),
        }
