# -*- coding: utf-8 -*-
"""rsrs_watch 去重回归：同一次写入的 create+update 合并、同文案节流、游标按序裁剪。

直接跑：python tests/test_rsrs_watch_dedupe.py
（不依赖 pytest；也兼容 pytest -q 收集）
"""
from __future__ import print_function

import json
import os
import sys
import tempfile
import time as real_time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import rsrs_watch  # noqa: E402


class FakeTime(object):
    """替换模块内 time：只提供 rsrs_watch 用到的接口。"""

    def __init__(self):
        self.now = 1000.0

    def time(self):
        return self.now

    def strftime(self, fmt):
        return "00:00:00"

    def advance(self, sec):
        self.now += sec


class Recorder(object):
    def __init__(self):
        self.events = []
        self.payloads = []

    def __call__(self, payload, present=True):
        self.payloads.append(dict(payload))
        self.events.append((payload.get("text"), present))
        return {"ok": True}

    def shown(self):
        return [t for t, p in self.events if p]


def build(rows, cfg=None):
    tmp = tempfile.mkdtemp(prefix="rsrs-test-")
    os.environ["DESKPET_CURSOR"] = os.path.join(tmp, "cursor.json")
    rec = Recorder()
    w = rsrs_watch.RsrsWatcher(rec, config=cfg or {}, log=lambda *a: None)
    w._run_history = lambda limit: list(rows)
    return w, rec, tmp


def row(entry, action, ts, title, head=""):
    return {"entry_id": entry, "action": action, "ts": ts,
            "title": title, "content_head": head}


def run(w, rec, ticks, cursor=None):
    cur = cursor or {"last_ts": "", "seen": [], "baseline_done": True}
    for _ in range(ticks):
        w._poll_once(cur)
    return cur


def test_merge_create_update_same_ts():
    """同一次写入的 create+update（同 ts）只出 1 条气泡。"""
    ft = FakeTime()
    old = rsrs_watch.time
    rsrs_watch.time = ft
    try:
        rows = [row("e1", "create", "2026-12-09T07:45:27.306Z", "活动轨迹 2026-12-09"),
                row("e1", "update", "2026-12-09T07:45:27.306Z", "活动轨迹 2026-12-09")]
        w, rec, _ = build(rows)
        run(w, rec, 1)
        assert len(rec.shown()) == 1, rec.events
        ft.advance(10)
        # 第二次轮询把同样两行再喂一遍（sync 回灌），不应再出气泡
        run(w, rec, 1, cursor={"last_ts": "2026-12-09T07:45:27.306Z",
                               "seen": ["e1|2026-12-09T07:45:27.306Z"], "baseline_done": True})
        assert len(rec.shown()) == 1, rec.events
    finally:
        rsrs_watch.time = old


def test_title_repeat_throttled():
    """同一 entry 同文案 30 分钟内只出 1 条；超窗后再出。"""
    ft = FakeTime()
    old = rsrs_watch.time
    rsrs_watch.time = ft
    try:
        rows = []
        for i, ts in enumerate(["2026-12-09T07:45:27.306Z", "2026-12-09T07:48:27.822Z",
                                "2026-12-09T07:50:21.775Z", "2026-12-09T08:18:40.673Z"]):
            rows.append(row("e2", "update", ts, "活动轨迹 2026-12-09"))
        w, rec, _ = build(rows, cfg={"cooldown_sec": 0, "title_repeat_sec": 1800})
        cur = {"last_ts": "", "seen": [], "baseline_done": True}
        for i in range(len(rows)):
            w._run_history = lambda limit, n=i: [rows[n]]
            ft.advance(400)
            w._poll_once(cur)
        assert len(rec.shown()) == 1, rec.events
        assert w.status["suppressed"] == 3, w.status
        # 31 分钟后再来同文案 → 允许再出一次
        ft.advance(1900)
        w._run_history = lambda limit: [row("e2", "update", "2026-12-09T09:00:00.000Z",
                                            "活动轨迹 2026-12-09")]
        w._poll_once(cur)
        assert len(rec.shown()) == 2, rec.events
    finally:
        rsrs_watch.time = old


def test_different_entries_same_title_kept():
    """不同 entry 的同名标题互不影响。"""
    ft = FakeTime()
    old = rsrs_watch.time
    rsrs_watch.time = ft
    try:
        rows = [row("a1", "update", "2026-12-09T07:45:27.306Z", "同标题"),
                row("a2", "update", "2026-12-09T07:45:28.306Z", "同标题")]
        w, rec, _ = build(rows, cfg={"cooldown_sec": 0})
        run(w, rec, 1)
        assert len(rec.shown()) == 2, rec.events
    finally:
        rsrs_watch.time = old


def test_seen_keeps_order_and_trims():
    """seen 保序裁剪：超 200 后丢最旧，保留最新的。"""
    rows = [row("e%d" % i, "create", "2026-12-09T07:%02d:00.000Z" % i, "t%d" % i)
            for i in range(210)]
    ft = FakeTime()
    old = rsrs_watch.time
    rsrs_watch.time = ft
    try:
        w, rec, _ = build(rows, cfg={"cooldown_sec": 0, "max_events_per_tick": 250,
                                     "title_repeat_sec": 0})
        cur = run(w, rec, 1)
        assert len(cur["seen"]) == 200, len(cur["seen"])
        assert cur["seen"][-1] == "e209|2026-12-09T07:%02d:00.000Z" % 209
        assert cur["seen"][0] != "e0|2026-12-09T07:00:00.000Z"
    finally:
        rsrs_watch.time = old


def test_all_memory_actions_request_speech():
    """create/update/delete/restore 及聚合事件都请求播报，由全局 tts.enabled 决定是否出声。"""
    ft = FakeTime()
    old = rsrs_watch.time
    rsrs_watch.time = ft
    try:
        actions = ["create", "update", "delete", "restore"]
        rows = [row("s%d" % i, action, "2026-12-09T07:45:%02d.000Z" % i, "标题-%s" % action)
                for i, action in enumerate(actions)]
        w, rec, _ = build(rows, cfg={"cooldown_sec": 0, "max_events_per_tick": 10})
        run(w, rec, 1)
        speaks = [p["speak"] for p in rec.payloads]
        assert speaks == [True, True, True, True], rec.payloads
        assert "speak_actions" not in w.cfg
        assert "speak" not in w.cfg
    finally:
        rsrs_watch.time = old


def test_aggregate_event_requests_speech():
    """超过 max_events_per_tick 聚合成一条时也请求播报。"""
    ft = FakeTime()
    old = rsrs_watch.time
    rsrs_watch.time = ft
    try:
        rows = [row("a%d" % i, "update", "2026-12-09T07:45:%02d.000Z" % i, "记忆%d" % i)
                for i in range(5)]
        w, rec, _ = build(rows, cfg={"cooldown_sec": 0, "max_events_per_tick": 3})
        run(w, rec, 1)
        assert len(rec.payloads) == 1, rec.payloads
        assert rec.payloads[0]["type"] == "memory.aggregate", rec.payloads
        assert rec.payloads[0]["speak"] is True, rec.payloads
    finally:
        rsrs_watch.time = old


def main():
    tests = [test_merge_create_update_same_ts, test_title_repeat_throttled,
             test_different_entries_same_title_kept, test_seen_keeps_order_and_trims,
             test_all_memory_actions_request_speech, test_aggregate_event_requests_speech]
    ok = 0
    for t in tests:
        try:
            t()
            print("PASS  %s" % t.__name__)
            ok += 1
        except AssertionError as exc:
            print("FAIL  %s：%s" % (t.__name__, exc))
        except Exception as exc:  # noqa: BLE001
            print("ERROR %s：%r" % (t.__name__, exc))
    print("\n%d/%d 通过" % (ok, len(tests)))
    return 0 if ok == len(tests) else 1


if __name__ == "__main__":
    sys.exit(main())
