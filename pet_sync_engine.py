# -*- coding: utf-8 -*-
"""同步引擎：本地快照 → 差集计划 → 应用（纯逻辑，不碰网络）。

记录身份
--------
identity = sha256("v1|" + content)。只认正文，不认 leaf id，也不认标题：
- leaf id 每台设备各自生成，永远对不上；
- 标题可能为空或由 summary 兜底，掺进哈希会让同一件事在两端算出不同指纹，
  于是每次同步都重写一遍 —— 这正是「重复膨胀」的来源。
内容相同即同一条，因此本模块天然幂等：同步十次和同步一次的结果一致。

删与不删
--------
starmem 的 forget 是破坏性动作（要 --yes 直接执行）。默认策略 keep：
谁的库里有就留着，宁可复活也不误删。只有显式配置 delete_policy=propagate
时，才把「对方已删」的哈希映射回本地 leaf id 并 forget 掉。

网络部分在 pet_sync_peer.py，本模块只依赖一个带 run(argv) 的记忆客户端
（pet_starmem.StarmemMemory），测试里用内存假库替换。
"""
from __future__ import print_function

import hashlib
import time

RECORD_LIMIT = 50000        # starmem list 的上限
CHUNK_RECORDS = 200         # 每次 payload 报文最多带的记录数
CHUNK_BYTES = 512 * 1024    # 每次 payload 报文的大致字节上限
APPLY_TIMEOUT = 20.0


def record_hash(content):
    return hashlib.sha256(b"v1|" + (content or "").encode("utf-8")).hexdigest()


def importance_keyword(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number >= 0.75:
        return "important"
    if number <= 0.25:
        return "trivial"
    return "normal"


def chunk(records):
    """按条数与字节数双上限切块，避免单帧过大把对端读缓冲撑爆。"""
    batch = []
    size = 0
    for record in records:
        cost = len(record.get("content") or "") + len(record.get("title") or "") + 96
        if batch and (len(batch) >= CHUNK_RECORDS or size + cost > CHUNK_BYTES):
            yield batch
            batch, size = [], 0
        batch.append(record)
        size += cost
    if batch:
        yield batch


class SyncEngine(object):
    def __init__(self, memory, cfg=None, log=print):
        self.memory = memory
        self.cfg = dict(cfg or {})
        self.log = log
        self.delete_policy = str(self.cfg.get("delete_policy") or "keep")
        self.project = str(self.cfg.get("project") or "").strip()

    # -- 快照 ----------------------------------------------------------
    def available(self):
        return self.memory is not None and getattr(self.memory, "available", lambda: False)()

    def snapshot(self):
        """读全量 active 记忆。返回 {hash: record}，记录里带 leaf_id 供删除用。"""
        if self.memory is None:
            raise RuntimeError("星核记忆未启动（先在设置里启用）")
        argv = ["list", "--limit", str(RECORD_LIMIT)]
        if self.project and self.cfg.get("scope_project"):
            argv.extend(["--project", self.project])
        res = self.memory.run(argv, timeout=max(APPLY_TIMEOUT, 60.0))
        if not res.get("ok"):
            err = res.get("error") or {}
            raise RuntimeError("读本地记忆失败：%s %s" % (err.get("code"), err.get("message")))
        items = ((res.get("data") or {}).get("items") or [])
        records = {}
        for item in items:
            if not isinstance(item, dict):
                continue
            if item.get("superseded_by"):
                continue
            content = item.get("content") or ""
            if not content.strip():
                continue
            digest = record_hash(content)
            if digest in records:
                continue
            records[digest] = {
                "hash": digest,
                "content": content,
                "title": str(item.get("title") or "")[:120],
                "occurred_at": item.get("occurred_at"),
                "source": item.get("source"),
                "project": item.get("project"),
                "importance": item.get("importance"),
                "leaf_id": item.get("id"),
            }
        return records

    @staticmethod
    def manifest(records):
        """只带指纹与小元信息；正文等对方点名要了再传。"""
        return [{"hash": digest,
                 "title": (record.get("title") or "")[:120],
                 "occurred_at": record.get("occurred_at")}
                for digest, record in records.items()]

    # -- 计划 ----------------------------------------------------------
    def plan(self, local, peer_hashes, peer_tombstones=(), local_tombstones=()):
        """双向差集。want=要向对方要的，offer=能给对方，delete_local=按策略要删的。"""
        local_hashes = set(local)
        peer_hashes = set(peer_hashes or ())
        peer_tomb = set(peer_tombstones or ())
        local_tomb = set(local_tombstones or ())
        propagate = self.delete_policy == "propagate"

        want = peer_hashes - local_hashes
        if propagate:
            # 我方删过的不复活
            want -= local_tomb
        offer = local_hashes - peer_hashes
        if propagate:
            # 对方删过的不再推回去
            offer -= peer_tomb
        delete_local = (peer_tomb & local_hashes) if propagate else set()
        return {
            "want": sorted(want),
            "offer": sorted(offer),
            "delete_local": sorted(delete_local),
            "policy": self.delete_policy,
        }

    # -- 应用 ----------------------------------------------------------
    def payload(self, records, hashes):
        return [records[digest] for digest in hashes if digest in records]

    def apply(self, records, local_hashes=()):
        """把对方给的记录写成自己的。已存在的按内容哈希跳过，绝不再写一遍。"""
        existing = set(local_hashes or ())
        stats = {"applied": 0, "skipped": 0, "failed": 0, "errors": [], "hashes": []}
        for record in records or []:
            content = record.get("content") or ""
            digest = record.get("hash") or record_hash(content)
            if digest in existing:
                stats["skipped"] += 1
                continue
            if not content.strip():
                stats["skipped"] += 1
                continue
            argv = ["remember", content, "--source", "sync"]
            title = str(record.get("title") or "").strip()
            if title:
                argv.extend(["--title", title[:60]])
            occurred = str(record.get("occurred_at") or "").strip()
            if occurred:
                argv.extend(["--at", occurred])
            project = str(record.get("project") or self.project or "").strip()
            if project:
                argv.extend(["--project", project])
            importance = importance_keyword(record.get("importance"))
            if importance:
                argv.extend(["--importance", importance])
            res = self.memory.run(argv, timeout=APPLY_TIMEOUT)
            if res.get("ok"):
                stats["applied"] += 1
                stats["hashes"].append(digest)
                existing.add(digest)
            else:
                err = res.get("error") or {}
                stats["failed"] += 1
                if len(stats["errors"]) < 5:
                    stats["errors"].append("%s %s" % (err.get("code"), err.get("message")))
                self.log("[同步] 写入失败（跳过该条）：%s" % (err.get("message") or err.get("code")))
        return stats

    def delete_local(self, hashes, local):
        """把哈希映射回 leaf id 后 forget。仅在 delete_policy=propagate 时被调用。"""
        stats = {"deleted": 0, "failed": 0, "errors": []}
        for digest in hashes or []:
            record = (local or {}).get(digest)
            leaf_id = (record or {}).get("leaf_id")
            if not leaf_id:
                stats["failed"] += 1
                continue
            res = self.memory.run(["forget", str(leaf_id), "--yes"], timeout=APPLY_TIMEOUT)
            if res.get("ok"):
                stats["deleted"] += 1
            else:
                err = res.get("error") or {}
                stats["failed"] += 1
                if len(stats["errors"]) < 5:
                    stats["errors"].append("%s %s" % (err.get("code"), err.get("message")))
        return stats

    # -- 一次性对账（给菜单「立即同步」的本地部分用） --------------------
    def local_summary(self):
        started = time.time()
        records = self.snapshot()
        return {"count": len(records), "took_sec": round(time.time() - started, 2),
                "records": records}
