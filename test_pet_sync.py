# -*- coding: utf-8 -*-
"""跨设备同步的自测：账号、加密、账本、差集合并、双库 localhost 端到端。

跑法：
    python test_pet_sync.py -v

不需要 starmem、不需要 node、不需要网络：本地用 FakeMemory 模拟记忆库，
网络用 127.0.0.1 真 socket（含握手、加密帧、双向对账）。

覆盖的三个真问题：
1. 同账号同密码的两台设备必须能算出同一个 PSK（盐绑定账号名，不能随机）。
2. 重复同步不能把记忆翻倍（内容哈希 + 差集 + 已存在即跳过）。
3. 长期未同步后重连要取并集，且「删了要不要跟着删」由策略决定。
"""
from __future__ import print_function

import os
import shutil
import socket
import tempfile
import threading
import time
import unittest

import pet_sync_account as account_mod
import pet_sync_engine as engine_mod
import pet_sync_ledger as ledger_mod
import pet_sync_peer as peer_mod
import pet_sync_proto as proto

IMPORTANCE = {"trivial": 0, "normal": 0.5, "important": 1}


class FakeMemory(object):
    """只实现同步用到的三条命令：list / remember / forget。"""

    def __init__(self, name="A"):
        self.name = name
        self.rows = []
        self.seq = 0
        self.available_flag = True
        self.calls = []

    def available(self):
        return self.available_flag

    def add(self, content, title="", occurred_at="2026-01-01T00:00:00+0000", project=None,
            importance=0.5, source="chat"):
        self.seq += 1
        row = {
            "id": "leaf-%s-%03d" % (self.name, self.seq),
            "content": content,
            "title": title,
            "occurred_at": occurred_at,
            "source": source,
            "project": project,
            "importance": importance,
            "status": "active",
            "superseded_by": None,
            "tombstoned": False,
        }
        self.rows.append(row)
        return row["id"]

    def alive(self):
        return [row for row in self.rows if not row["tombstoned"]]

    @staticmethod
    def _flags(argv):
        opts = {}
        index = 2
        while index < len(argv):
            key = str(argv[index])
            if key.startswith("--"):
                value = argv[index + 1] if index + 1 < len(argv) else ""
                opts[key[2:]] = value
                index += 2
            else:
                index += 1
        return opts

    def run(self, argv, timeout=None):
        argv = list(argv)
        self.calls.append(argv)
        cmd = argv[0]
        if cmd == "list":
            items = [dict(row) for row in self.alive() if not row.get("superseded_by")]
            return {"ok": True, "data": {"items": items}}
        if cmd == "remember":
            opts = self._flags(argv)
            self.add(argv[1], title=opts.get("title") or "",
                     occurred_at=opts.get("at") or "2026-01-01T00:00:00+0000",
                     project=opts.get("project"), source=opts.get("source") or "chat",
                     importance=IMPORTANCE.get(opts.get("importance"), 0.5))
            return {"ok": True, "data": {"id": self.rows[-1]["id"]}}
        if cmd == "forget":
            leaf_id = argv[1]
            if "--yes" not in argv:
                return {"ok": False, "error": {"code": "E_GATE", "message": "需要 --yes"}}
            for row in self.rows:
                if row["id"] == leaf_id:
                    row["tombstoned"] = True
                    return {"ok": True, "data": {"changed": True}}
            return {"ok": False, "error": {"code": "E_NOT_FOUND", "message": leaf_id}}
        return {"ok": False, "error": {"code": "E_UNKNOWN", "message": cmd}}


class TempDirMixin(object):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="deskpet-sync-")
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def path(self, name):
        return os.path.join(self.tmp, name)


# ---------------------------------------------------------------- 账号
class AccountTests(TempDirMixin, unittest.TestCase):
    def test_register_login_and_wrong_password(self):
        store = account_mod.AccountStore(self.path("account.json"))
        status = store.register("alice", "correct-horse")
        self.assertEqual(status["username"], "alice")
        self.assertTrue(status["logged_in"])
        self.assertTrue(store.logged_in())

        store.logout()
        self.assertFalse(store.logged_in())
        self.assertIsNone(store.psk())

        with self.assertRaises(account_mod.AccountError) as ctx:
            store.login("alice", "wrong-horse")
        self.assertEqual(ctx.exception.code, "E_AUTH")
        self.assertFalse(store.logged_in())

        again = store.login("alice", "correct-horse")
        self.assertTrue(again["logged_in"])

    def test_short_password_rejected(self):
        store = account_mod.AccountStore(self.path("a.json"))
        with self.assertRaises(account_mod.AccountError) as ctx:
            store.register("alice", "123")
        self.assertEqual(ctx.exception.code, "E_PASSWORD")

    def test_same_credentials_same_psk_on_any_device(self):
        """关键不变量：两台设备各自注册，PSK 必须一致，否则永远握不上手。"""
        a = account_mod.AccountStore(self.path("a.json"))
        b = account_mod.AccountStore(self.path("b.json"))
        a.register("alice", "correct-horse")
        b.register("alice", "correct-horse")
        self.assertEqual(a.psk(), b.psk())
        self.assertNotEqual(a.identity()["device_id"], b.identity()["device_id"])

        c = account_mod.AccountStore(self.path("c.json"))
        c.register("alice", "another-horse")
        self.assertNotEqual(a.psk(), c.psk())

        d = account_mod.AccountStore(self.path("d.json"))
        d.register("other", "correct-horse")
        self.assertNotEqual(a.psk(), d.psk())

    def test_no_plaintext_password_on_disk(self):
        path = self.path("account.json")
        store = account_mod.AccountStore(path)
        store.register("alice", "correct-horse")
        raw = open(path, encoding="utf-8").read()
        self.assertNotIn("correct-horse", raw)


# ---------------------------------------------------------------- 加密
class ProtoTests(unittest.TestCase):
    def test_code_normalization(self):
        self.assertEqual(proto.normalize_code("abcd-efgh"), "ABCDEFGH")
        self.assertEqual(proto.normalize_code(" o0il "), "0011")
        self.assertTrue(proto.valid_code("2345-6789"))
        self.assertFalse(proto.valid_code("123"))
        self.assertEqual(len(proto.new_code()), proto.CODE_LEN)
        self.assertIn("-", proto.format_code("abcdefgh"))

    def test_cipher_roundtrip_and_tamper(self):
        key = bytes(range(32))
        for prefer_aes in (True, False):
            enc = proto.Cipher(key, prefer_aesgcm=prefer_aes)
            dec = proto.Cipher(key, prefer_aesgcm=prefer_aes)
            for text in (b"", b"hello", os.urandom(4000)):
                blob = enc.encrypt(text)
                self.assertEqual(dec.decrypt(blob), text)

        # 篡改密文必须被发现
        enc = proto.Cipher(key)
        dec = proto.Cipher(key)
        blob = bytearray(enc.encrypt(b"secret"))
        blob[-1] ^= 0xFF
        with self.assertRaises(proto.ProtoError):
            dec.decrypt(bytes(blob))

        # 重放（计数器与 AAD 不匹配）必须被发现
        enc = proto.Cipher(key)
        dec = proto.Cipher(key)
        first = enc.encrypt(b"one")
        second = enc.encrypt(b"two")
        self.assertEqual(dec.decrypt(first), b"one")
        self.assertEqual(dec.decrypt(second), b"two")
        with self.assertRaises(proto.ProtoError):
            dec.decrypt(first)

    def test_mixed_cipher_interop(self):
        """一端有 cryptography、一端没有，也必须能通（收方按算法 id 解）。"""
        key = os.urandom(32)
        sender = proto.Cipher(key, prefer_aesgcm=True)
        receiver = proto.Cipher(key, prefer_aesgcm=False)
        self.assertEqual(receiver.decrypt(sender.encrypt(b"hi")), b"hi")
        sender2 = proto.Cipher(key, prefer_aesgcm=False)
        receiver2 = proto.Cipher(key, prefer_aesgcm=True)
        self.assertEqual(receiver2.decrypt(sender2.encrypt(b"ho")), b"ho")

    def test_handshake_needs_same_password_and_code(self):
        psk = account_mod.derive_psk("correct-horse", "alice")
        wrong = account_mod.derive_psk("wrong-horse", "alice")
        code = "ABCD2345"
        tag = proto.user_tag(psk, "alice")

        for label, host_psk, host_code, guest_psk, guest_code, expect_ok in (
            ("same", psk, code, psk, code, True),
            ("bad-code", psk, code, psk, "WXYZ6789", False),
            ("bad-password", psk, code, wrong, code, False),
        ):
            left, right = socket.socketpair()
            box = {}

            def server():
                try:
                    cipher, peer = proto.server_handshake(left, host_psk, host_code, username_tag=tag)
                    proto.send_msg(left, cipher, {"t": "ping", "from": "host"})
                    box["server"] = proto.recv_msg(left, cipher)
                except Exception as exc:
                    box["server_error"] = exc
                finally:
                    left.close()

            thread = threading.Thread(target=server)
            thread.start()
            try:
                cipher, peer = proto.client_handshake(right, guest_psk, guest_code, username_tag=tag)
                proto.send_msg(right, cipher, {"t": "pong", "from": "guest"})
                box["client"] = proto.recv_msg(right, cipher)
            except proto.ProtoError as exc:
                box["client_error"] = exc
            finally:
                right.close()
                thread.join(5)

            if expect_ok:
                self.assertEqual(box.get("client", {}).get("from"), "host", label)
                self.assertEqual(box.get("server", {}).get("from"), "guest", label)
            else:
                self.assertIn("client_error", box, label)
                self.assertIn(box["client_error"].code,
                              ("E_AUTH", "E_PROTO", "E_CLOSED", "E_TIMEOUT"), label)

    def test_beacon_discovery(self):
        key = os.urandom(32)
        tag = proto.discover_tag(key)
        port = 37000 + (os.getpid() % 500)
        payload = proto.beacon_payload(tag, 45678, "测试机")
        result = {}

        def listen():
            result["found"] = proto.listen_beacon(3.0, tag, port=port)

        thread = threading.Thread(target=listen)
        thread.start()
        time.sleep(0.4)
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            for _ in range(3):
                proto.broadcast_beacon(sock, payload, port)
                time.sleep(0.2)
        finally:
            sock.close()
        thread.join(6)
        self.assertIsNotNone(result.get("found"))
        self.assertEqual(result["found"][1], 45678)


# ---------------------------------------------------------------- 账本
class LedgerTests(TempDirMixin, unittest.TestCase):
    def test_records_and_tombstones(self):
        led = ledger_mod.SyncLedger(self.path("state.json"))
        self.assertEqual(led.note_local([{"hash": "h1"}, {"hash": "h2"}]), 2)
        self.assertEqual(led.known(), {"h1", "h2"})
        fresh = led.reconcile({"h1"}, "keep")
        self.assertEqual(fresh, ["h2"])
        self.assertIn("h2", led.tombstones())

        # 重新落盘后仍在
        again = ledger_mod.SyncLedger(self.path("state.json"))
        self.assertEqual(again.known(), {"h1", "h2"})
        self.assertIn("h2", again.tombstones())

        # 又出现 = 墓碑作废
        again.note_local([{"hash": "h2", "title": "又回来了"}])
        self.assertNotIn("h2", again.tombstones())

    def test_note_peer_and_status(self):
        led = ledger_mod.SyncLedger(self.path("state.json"))
        led.note_peer({"device_id": "dev-b", "device_name": "B机", "address": "1.2.3.4"},
                      {"sent": 2, "received": 3, "applied": 3, "skipped": 0, "deleted": 0})
        status = led.status()
        self.assertEqual(len(status["peers"]), 1)
        self.assertEqual(status["peers"][0]["runs"], 1)
        self.assertEqual(status["peers"][0]["last_result"]["applied"], 3)
        self.assertTrue(status["last_sync"])

    def test_reset_library_does_not_tombstone(self):
        """库被清空/换机时不能把「消失」当删除，否则 propagate 会清空对端。"""
        led = ledger_mod.SyncLedger(self.path("state.json"))
        led.note_local([{"hash": "h%d" % i} for i in range(6)])
        self.assertEqual(led.reconcile(set(), "propagate"), [])
        self.assertEqual(led.tombstones(), set())

    def test_mass_vanish_does_not_tombstone(self):
        led = ledger_mod.SyncLedger(self.path("state.json"))
        led.note_local([{"hash": "h%02d" % i} for i in range(40)])
        staying = {"h%02d" % i for i in range(4)}
        self.assertEqual(led.reconcile(staying, "propagate"), [])
        self.assertEqual(led.tombstones(), set())

    def test_small_deletion_is_tombstoned(self):
        led = ledger_mod.SyncLedger(self.path("state.json"))
        led.note_local([{"hash": "h%d" % i} for i in range(6)])
        gone = led.reconcile({"h0", "h1", "h2", "h3", "h4"}, "propagate")
        self.assertEqual(gone, ["h5"])
        self.assertEqual(led.tombstones(), {"h5"})


# ---------------------------------------------------------------- 引擎
class EngineTests(TempDirMixin, unittest.TestCase):
    def setUp(self):
        TempDirMixin.setUp(self)
        self.memory = FakeMemory("A")
        self.engine = engine_mod.SyncEngine(self.memory)

    def test_snapshot_and_hash_is_content_only(self):
        self.memory.add("用户：你好\n桌宠：在", title="你好")
        self.memory.add("   ", title="空白")
        records = self.engine.snapshot()
        self.assertEqual(len(records), 1)
        digest = list(records)[0]
        self.assertEqual(digest, engine_mod.record_hash("用户：你好\n桌宠：在"))

    def test_apply_is_idempotent(self):
        record = {"hash": engine_mod.record_hash("x"), "content": "x", "title": "t",
                  "occurred_at": "2026-02-02T00:00:00+0000"}
        first = self.engine.apply([record], set())
        self.assertEqual(first["applied"], 1)
        self.assertEqual(len(self.memory.alive()), 1)
        local = self.engine.snapshot()
        second = self.engine.apply([record], set(local))
        self.assertEqual(second["applied"], 0)
        self.assertEqual(second["skipped"], 1)
        self.assertEqual(len(self.memory.alive()), 1)

    def test_plan_keep_resurrects_and_propagate_deletes(self):
        # 墓碑只可能是「账本里有、本地没有」的哈希，所以 local_tomb 不放进 local 里
        keep = engine_mod.SyncEngine(self.memory, {"delete_policy": "keep"})
        plan = keep.plan({"a": {}, "b": {}}, ["b", "c"], peer_tombstones=["b"], local_tombstones=["x"])
        self.assertEqual(plan["want"], ["c"])      # 对方删过的 c 想要回来
        self.assertEqual(plan["offer"], ["a"])     # 本地独有的照推
        self.assertEqual(plan["delete_local"], [])  # keep：绝不跟着删

        prop = engine_mod.SyncEngine(self.memory, {"delete_policy": "propagate"})
        plan = prop.plan({"a": {}, "b": {}}, ["b", "c"], peer_tombstones=["a", "b"],
                         local_tombstones=["c"])
        self.assertEqual(plan["want"], [])          # 自己删过的 c 不复活
        self.assertEqual(plan["offer"], [])         # 对方删过的 a 不再推回
        self.assertEqual(plan["delete_local"], ["a", "b"])  # 对方删了且本地还有 → 跟着删

    def test_delete_local_uses_forget_yes(self):
        leaf = self.memory.add("要删的", title="删")
        local = self.engine.snapshot()
        stats = self.engine.delete_local(list(local), local)
        self.assertEqual(stats["deleted"], 1)
        self.assertEqual(self.memory.alive(), [])
        self.assertIn("forget", self.memory.calls[-1][0])


# ---------------------------------------------------------------- 端到端
class EndToEndTests(TempDirMixin, unittest.TestCase):
    def make_node(self, name):
        memory = FakeMemory(name)
        account = account_mod.AccountStore(self.path("account-%s.json" % name))
        account.register("alice", "correct-horse")
        led = ledger_mod.SyncLedger(self.path("state-%s.json" % name))
        return {"memory": memory, "account": account, "ledger": led, "name": name}

    def make_peer(self, node, on_event=None, **cfg):
        cfg.setdefault("port", 0)
        return peer_mod.SyncPeer(node["memory"], node["ledger"], node["account"], cfg,
                                 on_event=on_event)

    @staticmethod
    def wait(predicate, timeout=25.0, label="条件"):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if predicate():
                return True
            time.sleep(0.02)
        raise AssertionError("等待超时：%s" % label)

    def sync_once(self, a, b, code="ABCD2345"):
        host = self.make_peer(a)
        guest = self.make_peer(b)
        started = host.start_host(code)
        self.assertTrue(started.get("ok"), started)
        self.wait(lambda: host.status()["port"] > 0, label="主机端口")
        port = host.status()["port"]
        self.assertTrue(guest.join(code, "127.0.0.1:%d" % port).get("ok"))
        self.wait(lambda: host.status()["state"] in ("done", "error"), label="主机完成")
        self.wait(lambda: guest.status()["state"] in ("done", "error"), label="客机完成")
        host_state, guest_state = host.status(), guest.status()
        self.assertEqual(host_state["state"], "done", host_state.get("error"))
        self.assertEqual(guest_state["state"], "done", guest_state.get("error"))
        return host_state["last_result"], guest_state["last_result"]

    def contents(self, memory):
        return sorted(row["content"] for row in memory.alive())

    def test_first_sync_merges_both_ways_and_is_idempotent(self):
        a, b = self.make_node("A"), self.make_node("B")
        a["memory"].add("A1 只有A有", title="A1")
        a["memory"].add("共同", title="同")
        b["memory"].add("B1 只有B有", title="B1")
        b["memory"].add("共同", title="同")

        first_host, first_guest = self.sync_once(a, b)
        self.assertEqual(a["memory"].alive().__len__(), 3)
        self.assertEqual(self.contents(a["memory"]), self.contents(b["memory"]))
        self.assertGreaterEqual(first_host["sent"], 1)
        self.assertGreaterEqual(first_host["received"], 1)

        # 再同步一次：谁都不该再写
        second_host, second_guest = self.sync_once(a, b)
        self.assertEqual(second_host["applied"], 0)
        self.assertEqual(second_guest["applied"], 0)
        self.assertEqual(a["memory"].alive().__len__(), 3)
        self.assertEqual(b["memory"].alive().__len__(), 3)

    def test_long_offline_divergence_then_converge_without_growth(self):
        a, b = self.make_node("A"), self.make_node("B")
        a["memory"].add("共同 1")
        self.sync_once(a, b)

        # 双方长期各自离线写
        for index in range(5):
            a["memory"].add("A 离线 %d" % index, title="A%d" % index)
            b["memory"].add("B 离线 %d" % index, title="B%d" % index)
        # 期间还各自重复同步过一次（制造同一批数据的重复机会）
        self.sync_once(a, b)
        self.assertEqual(self.contents(a["memory"]), self.contents(b["memory"]))
        total = len(a["memory"].alive())
        self.assertEqual(total, 11)

        # 再来一轮，确认没有任何膨胀
        for _ in range(3):
            self.sync_once(a, b)
        self.assertEqual(len(a["memory"].alive()), 11)
        self.assertEqual(len(b["memory"].alive()), 11)
        self.assertEqual(self.contents(a["memory"]), self.contents(b["memory"]))

    def test_keep_policy_preserves_data_when_one_side_deletes(self):
        a, b = self.make_node("A"), self.make_node("B")
        a["memory"].add("会被删的")
        a["memory"].add("留着的")
        self.sync_once(a, b)

        victim = [row for row in b["memory"].alive() if row["content"] == "会被删的"][0]
        b["memory"].run(["forget", victim["id"], "--yes"])
        self.sync_once(a, b)
        # keep：A 不跟着删，且把这条又推回 B —— 数据不丢
        self.assertIn("会被删的", self.contents(a["memory"]))
        self.assertIn("会被删的", self.contents(b["memory"]))

    def test_propagate_policy_deletes_on_both(self):
        a, b = self.make_node("A"), self.make_node("B")
        a["memory"].add("会被删的")
        a["memory"].add("留着的")
        self.sync_once(a, b)

        victim = [row for row in b["memory"].alive() if row["content"] == "会被删的"][0]
        b["memory"].run(["forget", victim["id"], "--yes"])
        host = self.make_peer(a, delete_policy="propagate")
        guest = self.make_peer(b, delete_policy="propagate")
        self.assertTrue(host.start_host("ABCD2345").get("ok"))
        self.wait(lambda: host.status()["port"] > 0)
        self.assertTrue(guest.join("ABCD2345", "127.0.0.1:%d" % host.status()["port"]).get("ok"))
        self.wait(lambda: host.status()["state"] in ("done", "error"))
        self.wait(lambda: guest.status()["state"] in ("done", "error"))
        self.assertEqual(host.status()["state"], "done", host.status().get("error"))
        self.assertEqual(guest.status()["state"], "done", guest.status().get("error"))
        self.assertNotIn("会被删的", self.contents(a["memory"]))
        self.assertEqual(self.contents(a["memory"]), self.contents(b["memory"]))

    def test_wrong_password_cannot_sync(self):
        a, b = self.make_node("A"), self.make_node("B")
        b["account"].register("alice", "different-horse", force=True)
        a["memory"].add("秘密内容")
        events = []
        host = self.make_peer(a, on_event=events.append)
        guest = self.make_peer(b)
        self.assertTrue(host.start_host("ABCD2345").get("ok"))
        self.wait(lambda: host.status()["port"] > 0)
        guest.join("ABCD2345", "127.0.0.1:%d" % host.status()["port"])
        self.wait(lambda: guest.status()["state"] in ("done", "error"), label="客机结束")
        self.assertEqual(guest.status()["state"], "error")
        self.assertEqual(host.status()["state"], "error")
        # B 一条都没收到
        self.assertEqual(b["memory"].alive(), [])

    def test_wrong_pair_code_cannot_sync(self):
        a, b = self.make_node("A"), self.make_node("B")
        a["memory"].add("秘密内容")
        host = self.make_peer(a)
        guest = self.make_peer(b)
        self.assertTrue(host.start_host("ABCD2345").get("ok"))
        self.wait(lambda: host.status()["port"] > 0)
        guest.join("WXYZ6789", "127.0.0.1:%d" % host.status()["port"])
        self.wait(lambda: guest.status()["state"] in ("done", "error"), label="客机结束")
        self.assertEqual(guest.status()["state"], "error")
        self.assertEqual(b["memory"].alive(), [])

    def test_status_exposes_account_ledger_and_policy(self):
        a = self.make_node("A")
        peer = self.make_peer(a, delete_policy="keep")
        status = peer.status()
        self.assertTrue(status["account"]["logged_in"])
        self.assertEqual(status["policy"], "keep")
        self.assertIn("records_known", status["ledger"])
        self.assertFalse(status["busy"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
