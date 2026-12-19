# -*- coding: utf-8 -*-
"""同步账本：记下「这条记录我见过」「这条我删了」，用来扛长期不同步。

为什么需要账本：
- 同步的基本单位是内容哈希（sha256("v1|"+title+"\\n"+content)），不是 starmem
  的 leaf id。两台设备各自 remember 出来的 id 不同，只有内容哈希能对上。
- 长期不同步后重连，靠「我方哈希集合 vs 对方哈希集合」求差集即可，账本只用于
  两件事：① 记录首次见到的时间（给仪表盘看）② 记录墓碑（本地曾有过、现在没了），
  以便按策略决定「跟着删」还是「留着别复活」。
- 没有账本也能同步（纯集合差），所以账本丢了只是丢历史，不会丢记忆。

文件：%LOCALAPPDATA%\\DeskPet\\sync_state.json，DESKPET_SYNC_STATE 可覆盖。
写法：整文件原子替换（tmp + os.replace），单锁串行，避免半截文件。
"""
from __future__ import print_function

import json
import os
import threading
import time
from pathlib import Path

VERSION = 1
HISTORY_KEEP = 30


def state_path():
    override = os.environ.get("DESKPET_SYNC_STATE")
    if override:
        return Path(override)
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return Path(base) / "DeskPet" / "sync_state.json"


def _now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


class SyncLedger(object):
    """线程安全的同步账本。所有写入立即落盘（量小，几十 KB 级）。"""

    def __init__(self, path=None, log=print):
        self.path = Path(path) if path else state_path()
        self.log = log
        self._lock = threading.RLock()
        self._data = None

    # -- 磁盘 ----------------------------------------------------------
    def load(self):
        with self._lock:
            if self._data is not None:
                return self._data
            data = {}
            try:
                with open(str(self.path), encoding="utf-8-sig") as handle:
                    data = json.load(handle)
            except FileNotFoundError:
                data = {}
            except Exception as exc:
                self.log("[同步] 账本读取失败，按空处理：%s" % exc)
                data = {}
            if not isinstance(data, dict):
                data = {}
            data.setdefault("version", VERSION)
            data.setdefault("records", {})
            data.setdefault("tombstones", {})
            data.setdefault("peers", {})
            data.setdefault("history", [])
            if not isinstance(data["records"], dict):
                data["records"] = {}
            if not isinstance(data["tombstones"], dict):
                data["tombstones"] = {}
            if not isinstance(data["peers"], dict):
                data["peers"] = {}
            if not isinstance(data["history"], list):
                data["history"] = []
            self._data = data
            return data

    def save(self):
        with self._lock:
            data = self.load()
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")),
                           encoding="utf-8")
            os.replace(str(tmp), str(self.path))
            return self.path

    # -- 读 ------------------------------------------------------------
    def known(self):
        return set(self.load().get("records") or {})

    def tombstones(self):
        return set(self.load().get("tombstones") or {})

    def record_meta(self, digest):
        return (self.load().get("records") or {}).get(digest)

    # -- 写 ------------------------------------------------------------
    def note_local(self, records):
        """把本地快照里的哈希记进账本；已存在的保留 first_seen，只补标题。"""
        with self._lock:
            data = self.load()
            known = data["records"]
            stamp = _now_iso()
            added = 0
            for record in records:
                digest = record.get("hash")
                if not digest:
                    continue
                if digest in data["tombstones"]:
                    # 又出现了 = 被同步或手工恢复，墓碑作废
                    del data["tombstones"][digest]
                slot = known.get(digest)
                if slot is None:
                    known[digest] = {"first_seen": stamp,
                                     "title": str(record.get("title") or "")[:120],
                                     "occurred_at": record.get("occurred_at")}
                    added += 1
                else:
                    slot["seen"] = stamp
                    if not slot.get("title"):
                        slot["title"] = str(record.get("title") or "")[:120]
            if added:
                self.save()
            return added

    def reconcile(self, local_hashes, delete_policy="keep"):
        """本地快照 vs 账本：账本有、本地没有 = 这条被删了（或库被重置）。

        返回新打上的墓碑哈希列表。

        安全阀：如果本地库是空的、或一次「消失」的比例过半（且量大），更可能是
        库被重置/换机/搬目录，而不是用户一条条删的。这种情况下不打墓碑——
        否则 delete_policy=propagate 会把对端的记忆也一起清空，属于不可逆事故。
        """
        with self._lock:
            data = self.load()
            known = set(data["records"])
            local = set(local_hashes)
            gone = known - local
            if not gone:
                return []
            if not local:
                self.log("[同步] 本地记忆为空但账本有 %d 条：按库被重置处理，不传播删除" % len(known))
                return []
            if len(gone) > max(3, int(len(known) * 0.25)):
                self.log("[同步] 本次消失 %d/%d 条，疑似库被重置，不传播删除" % (len(gone), len(known)))
                return []
            fresh = []
            stamp = _now_iso()
            for digest in gone:
                if digest in data["tombstones"]:
                    continue
                data["tombstones"][digest] = {"at": stamp, "policy": delete_policy}
                fresh.append(digest)
            if fresh:
                self.save()
            return fresh

    def mark_tombstone(self, digests):
        with self._lock:
            data = self.load()
            stamp = _now_iso()
            count = 0
            for digest in digests or []:
                if digest and digest not in data["tombstones"]:
                    data["tombstones"][digest] = {"at": stamp, "policy": "peer"}
                    count += 1
            if count:
                self.save()
            return count

    def note_peer(self, peer, result):
        """记一次成功同步：peer 用 device_id 区分，同名设备也算两台。"""
        with self._lock:
            data = self.load()
            key = str(peer.get("device_id") or peer.get("device_name") or peer.get("address") or "unknown")
            stamp = _now_iso()
            slot = data["peers"].get(key) or {"first_sync": stamp, "runs": 0}
            slot.update({
                "device_name": str(peer.get("device_name") or "")[:40],
                "address": str(peer.get("address") or "")[:60],
                "last_sync": stamp,
                "runs": int(slot.get("runs") or 0) + 1,
                "last_result": {k: result.get(k) for k in
                                ("sent", "received", "applied", "skipped", "deleted", "error")},
            })
            data["peers"][key] = slot
            entry = dict(slot.get("last_result") or {}, at=stamp,
                         device=slot.get("device_name"), address=slot.get("address"))
            data["history"].append(entry)
            data["history"] = data["history"][-HISTORY_KEEP:]
            data["last_sync"] = stamp
            self.save()
            return key

    # -- 状态 ----------------------------------------------------------
    def status(self):
        data = self.load()
        peers = data.get("peers") or {}
        last = data.get("last_sync")
        return {
            "records_known": len(data.get("records") or {}),
            "tombstones": len(data.get("tombstones") or {}),
            "peers": [dict(key=key, **slot) for key, slot in peers.items()],
            "last_sync": last,
            "history": list(data.get("history") or [])[-10:],
            "path": str(self.path),
        }
