# -*- coding: utf-8 -*-
"""rsrs 记忆动态监听：轮询审计流 → 去重 → 经控制面表现（气泡/表情/TTS）。

rsrs MCP 只声明 tools 能力、不推送通知，所以用官方稳定入口轮询：
    rsrs --client-only history --json --limit N
实测约 0.18s/次。按 (entry_id, ts) 去重（同一时刻的 create/update 视为同一次写入，只出一条气泡），
文本相同的重复更新在 title_repeat_sec 窗口内只出一次；游标按插入顺序裁剪，首次启动不重放历史。
本模块只在桌宠进程内由 ControlPlane 启动；所有表现经 ingest 回调（内部再排队回 Qt 主线程）。
"""
from __future__ import print_function

import json
import os
import shutil
import subprocess
import threading
import time
from pathlib import Path

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, "config", "integrations.json")
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

DEFAULTS = {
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
    "title_repeat_sec": 1800,
}

ACTION_TEXT = {
    "create": "记下啦：%s",
    "update": "记忆更新：%s",
    "delete": "忘掉一条：%s",
    "restore": "找回一条：%s",
    "purge": "清理了：%s",
}


def load_config():
    """配置走 deskpet_settings 的三层合并（仓库 → 用户），模块缺失时退回本地文件。"""
    try:
        import deskpet_settings
        return deskpet_settings.section("rsrs", DEFAULTS)
    except Exception as exc:
        print("[rsrs] 三层配置不可用，退回本地文件：%s" % exc)
    cfg = dict(DEFAULTS)
    try:
        with open(CONFIG_PATH, encoding="utf-8-sig") as f:
            data = json.load(f)
        cfg.update(data.get("rsrs") or {})
    except FileNotFoundError:
        pass
    except Exception as exc:
        print("[rsrs] 配置读取失败，用默认值：%s" % exc)
    return cfg


def resolve_rsrs():
    exe = shutil.which("rsrs")
    if exe:
        return exe
    cand = os.path.join(os.path.expanduser("~"), ".rsrs", "bin", "rsrs.exe")
    return cand if os.path.exists(cand) else None


def cursor_path():
    override = os.environ.get("DESKPET_CURSOR")
    if override:
        return Path(override)
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return Path(base) / "DeskPet" / "rsrs_cursor.json"


class RsrsWatcher(object):
    def __init__(self, ingest, config=None, log=print):
        self.ingest = ingest          # callable(payload, present=True) -> dict
        self.cfg = dict(DEFAULTS, **(config or {}))
        self.log = log
        self._stop = threading.Event()
        self._thread = None
        self._last_emit = 0.0
        self._title_emit = {}
        self.status = {
            "running": False, "last_poll": None, "last_error": None,
            "emitted": 0, "suppressed": 0, "baseline_done": False,
            "interval_sec": self.cfg["interval_sec"], "actions": self.cfg["actions"],
        }

    # -- 生命周期 ------------------------------------------------------
    def start(self):
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="rsrs-watch", daemon=True)
        self._thread.start()
        self.log("[rsrs] 监听已启动（每 %ss 轮询，动作 %s）" % (
            self.cfg["interval_sec"], ",".join(self.cfg["actions"])))

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=3)
            self._thread = None
        self.status["running"] = False

    # -- 游标 ----------------------------------------------------------
    def _load_cursor(self):
        try:
            return json.loads(cursor_path().read_text(encoding="utf-8"))
        except Exception:
            return {}

    def _save_cursor(self, cursor):
        path = cursor_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cursor, ensure_ascii=False), encoding="utf-8")
        os.replace(str(tmp), str(path))

    @staticmethod
    def _key(row):
        # 同一次写入常同时落 create+update 两行（时间戳相同），按 ts 合并成同一个键
        return "%s|%s" % (row.get("entry_id"), row.get("ts"))

    # -- 轮询 ----------------------------------------------------------
    def _run_history(self, limit):
        exe = resolve_rsrs()
        if not exe:
            raise RuntimeError("找不到 rsrs 可执行文件")
        proc = subprocess.run(
            [exe, "--client-only", "history", "--json", "--limit", str(limit)],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            encoding="utf-8", timeout=20, creationflags=CREATE_NO_WINDOW)
        out = proc.stdout or ""
        idx = out.find("{")
        if idx < 0:
            raise RuntimeError("history 无 JSON：%s" % ((proc.stderr or out)[:160]))
        data, _ = json.JSONDecoder().raw_decode(out[idx:])
        return data.get("details") or []

    def _loop(self):
        self.status["running"] = True
        try:
            cursor = self._load_cursor()
            if not cursor.get("baseline_done"):
                try:
                    rows = self._run_history(self.cfg["limit"])
                    newest = max((r.get("ts", "") for r in rows), default="")
                    cursor = {"last_ts": newest,
                              "seen": [self._key(r) for r in rows][-200:],
                              "baseline_done": True}
                    self._save_cursor(cursor)
                    self.status["baseline_done"] = True
                    self.log("[rsrs] 基线已建立，跳过 %d 条历史（不重放）" % len(rows))
                except Exception as exc:
                    self.status["last_error"] = str(exc)
                    self.log("[rsrs] 基线建立失败：%s" % exc)
            while not self._stop.is_set():
                try:
                    self._poll_once(cursor)
                    self.status["last_error"] = None
                except Exception as exc:
                    self.status["last_error"] = str(exc)
                    self.log("[rsrs] 轮询失败：%s" % exc)
                self.status["last_poll"] = time.strftime("%H:%M:%S")
                self._stop.wait(self.cfg["interval_sec"])
        finally:
            self.status["running"] = False

    def _poll_once(self, cursor):
        rows = self._run_history(self.cfg["limit"])
        last_ts = cursor.get("last_ts", "")
        seen_list = [str(k) for k in (cursor.get("seen") or [])]
        seen = set(seen_list)          # 只用于查重，保序交给 seen_list
        actions = set(self.cfg["actions"])
        new = []
        for r in rows:
            ts = r.get("ts", "")
            key = self._key(r)
            if ts < last_ts or key in seen:
                continue
            seen.add(key)
            seen_list.append(key)
            if r.get("action") in actions:
                new.append(r)
        all_ts = [r.get("ts", "") for r in rows if r.get("ts")]
        if all_ts:
            cursor["last_ts"] = max(max(all_ts), last_ts)
        cursor["seen"] = seen_list[-200:]
        cursor["baseline_done"] = True
        self._save_cursor(cursor)
        if new:
            new.sort(key=lambda r: r.get("ts", ""))
            self._present(new)

    # -- 表现策略 ------------------------------------------------------
    def _present(self, new):
        cfg = self.cfg
        max_tick = int(cfg["max_events_per_tick"])
        if len(new) > max_tick:
            title = "记忆库有 %d 条新动态" % len(new)
            bucket = int(time.time() // max(1, cfg["aggregate_window_sec"]))
            self.ingest({"source": "rsrs", "type": "memory.aggregate", "title": title,
                         "text": title, "speak": False,
                         "dedupe_key": "rsrs|aggregate|%d" % bucket}, present=True)
            self.status["emitted"] += 1
            return
        repeat_sec = float(cfg.get("title_repeat_sec") or 0)
        now = time.time()
        for r in new[:max_tick]:
            action = r.get("action")
            title = (r.get("title") or "").strip()
            if not title:
                title = (r.get("entry_id") or "")[:8] or "一条记忆"
            if cfg["privacy"] != "title_only":
                head = (r.get("content_head") or "").strip().replace("\n", " ")
                if head:
                    title = "%s｜%s" % (title, head[:80])
            text = ACTION_TEXT.get(action, "%s") % title
            speak = bool(cfg["speak"]) and action in cfg["speak_actions"]
            # 活动轨迹这类条目会被反复 update、标题不变：同一条记忆的相同文案在窗口内只出一次
            rkey = "%s|%s" % (r.get("entry_id"), text)
            last = self._title_emit.get(rkey)
            repeat = repeat_sec > 0 and last is not None and (now - last) < repeat_sec
            present = (not repeat) and (now - self._last_emit) >= cfg["cooldown_sec"]
            self.ingest({"source": "rsrs", "type": "memory.%s" % action, "title": title,
                         "text": text, "speak": speak,
                         "dedupe_key": "rsrs|%s" % self._key(r)}, present=present)
            if present:
                self._title_emit[rkey] = now
                self._last_emit = now
                self.status["emitted"] += 1
            else:
                self.status["suppressed"] = self.status.get("suppressed", 0) + 1
        if len(self._title_emit) > 400:
            keep = {k: v for k, v in self._title_emit.items() if now - v < repeat_sec}
            self._title_emit = keep