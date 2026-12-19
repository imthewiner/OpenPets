# -*- coding: utf-8 -*-
"""P2P 同步会话：一台开房等连、一台凭配对码进门，然后双向对账。

会话流程（主机先说话，禁止任何一方同时写，避免死锁）：
  1. 双方各自算本地快照 → 发 manifest（全部内容哈希 + 墓碑）
  2. 双方算差集 → 发 want（我要哪些哈希）
  3. 主机把对方要的记录分块发过去 → 对方写入后回 applied
  4. 对方把自己要的记录分块发过来 → 主机写入后回 applied
  5. 双方告别关闭

为什么是差集而不是「谁的库新就盖谁」：两台设备可能各自离线写了几百条，
任何单向覆盖都会丢数据。集合求并集是唯一不丢的合并方式；重复问题由
「内容哈希去重」解决，删不删由 delete_policy 决定（默认 keep）。

发现：主机的 UDP 信标带 HMAC(K,"discover") 标签，只有知道配对码的人认得出。
跨 NAT 不做穿透 —— 需要公网时自己映射 TCP 端口，然后手动填 host:port。
"""
from __future__ import print_function

import socket
import threading
import time

import pet_sync_proto as proto

MAX_SESSION_RECORDS = 50000
MAX_SESSION_BYTES = 96 * 1024 * 1024
ACCEPT_TIMEOUT = 3600.0     # 开房最多等一小时
CONNECT_TIMEOUT = 12.0
IDLE_TIMEOUT = 120.0        # 单条报文之间最长等待


def _now():
    return time.time()


def local_ip():
    """取本机在局域网里的地址（不发包，只让内核选出口）。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        try:
            sock.close()
        except Exception:
            pass


class SyncPeer(object):
    """一次同步的状态机；同一时刻只允许一个会话（hoster 或 joiner）。"""

    def __init__(self, memory, ledger, account, cfg=None, on_event=None, log=print):
        self.memory = memory
        self.ledger = ledger
        self.account = account
        self.cfg = dict(cfg or {})
        self.on_event = on_event
        self.log = log
        self._lock = threading.RLock()
        self._thread = None
        self._stop = threading.Event()
        self._server = None
        self._state = "idle"
        self._code = ""
        self._port = int(self.cfg.get("port") or proto.TCP_BASE_PORT)
        self._peer = {}
        self._error = None
        self._last_result = None
        self._started_at = None

    # -- 对外 ----------------------------------------------------------
    def status(self):
        with self._lock:
            engine = self._engine()
            return {
                "state": self._state,
                "busy": self._state in ("hosting", "joining", "syncing"),
                "code": self._code,
                "port": self._port,
                "peer": dict(self._peer),
                "address": local_ip(),
                "error": self._error,
                "last_result": self._last_result,
                "started_at": self._started_at,
                "account": self.account.status(),
                "ledger": self.ledger.status(),
                "policy": engine.delete_policy,
                "memory_ready": bool(engine.available()),
            }

    def cancel(self):
        self._stop.set()
        self._close_server()
        with self._lock:
            if self._state in ("hosting", "joining", "syncing"):
                self._state = "cancelled"

    def start_host(self, code=None, timeout=ACCEPT_TIMEOUT):
        """开房：生成（或用给定的）配对码，等一台设备连进来。"""
        if self._busy():
            return {"ok": False, "reason": "busy", "message": "已有同步在进行"}
        if not self.account.logged_in():
            return {"ok": False, "reason": "E_LOGIN", "message": "先登录账号"}
        code = proto.normalize_code(code or proto.new_code())
        if not proto.valid_code(code):
            return {"ok": False, "reason": "E_CODE", "message": "配对码必须是 %d 位" % proto.CODE_LEN}
        self._reset()
        self._code = code
        self._state = "hosting"
        self._started_at = _now()
        self._thread = threading.Thread(target=self._host_loop, args=(timeout,),
                                        name="sync-host", daemon=True)
        self._thread.start()
        return {"ok": True, "code": code, "display": proto.format_code(code),
                "port": self._port, "address": local_ip()}

    def join(self, code, address=None, timeout=120.0):
        """进门：有地址就直连，没地址就等对方的局域网信标。"""
        if self._busy():
            return {"ok": False, "reason": "busy", "message": "已有同步在进行"}
        if not self.account.logged_in():
            return {"ok": False, "reason": "E_LOGIN", "message": "先登录账号"}
        code = proto.normalize_code(code)
        if not proto.valid_code(code):
            return {"ok": False, "reason": "E_CODE", "message": "配对码必须是 %d 位" % proto.CODE_LEN}
        target = None
        raw_address = str(address or "").strip()
        if raw_address:
            target = self._parse_address(raw_address)
            if target is None:
                return {"ok": False, "reason": "E_ADDRESS",
                        "message": "地址应形如 192.168.1.5:37021"}
        self._reset()
        self._code = code
        self._state = "joining"
        self._started_at = _now()
        self._thread = threading.Thread(target=self._join_loop, args=(code, target, timeout),
                                        name="sync-join", daemon=True)
        self._thread.start()
        return {"ok": True, "code": code, "address": address or "(自动发现)", "timeout": timeout}

    # -- 内部 ----------------------------------------------------------
    def _busy(self):
        with self._lock:
            return self._state in ("hosting", "joining", "syncing") and (
                self._thread is not None and self._thread.is_alive())

    def _engine(self):
        import pet_sync_engine
        return pet_sync_engine.SyncEngine(self.memory, self.cfg, log=self.log)

    def _reset(self):
        self._stop.clear()
        self._peer = {}
        self._error = None
        self._last_result = None

    def _set(self, state, error=None):
        with self._lock:
            self._state = state
            if error is not None:
                self._error = error

    def _emit(self, text, **extra):
        payload = dict(extra, text=text, ts=_now())
        self.log("[同步] %s" % text)
        if self.on_event is not None:
            try:
                self.on_event(payload)
            except Exception as exc:
                self.log("[同步] 事件回调异常：%s" % exc)

    @staticmethod
    def _parse_address(address):
        if not address:
            return None
        text = str(address).strip()
        if not text:
            return None
        if text.isdigit():
            return ("", int(text))
        host, _, port = text.rpartition(":")
        if not host:
            return (text, proto.TCP_BASE_PORT)
        try:
            return (host, int(port) if port else proto.TCP_BASE_PORT)
        except ValueError:
            return None

    def _psk(self):
        psk = self.account.psk()
        if psk is None:
            raise proto.ProtoError("E_LOGIN", "登录已失效，请重新登录账号")
        return psk

    # -- 开房 ----------------------------------------------------------
    def _open_server(self):
        last = None
        for offset in range(proto.PORT_TRIES):
            port = int(self.cfg.get("port") or proto.TCP_BASE_PORT) + offset
            server = None
            try:
                server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                server.bind(("0.0.0.0", port))
                server.listen(1)
                self._port = server.getsockname()[1]
                return server
            except OSError as exc:
                last = exc
                if server is not None:
                    try:
                        server.close()
                    except Exception:
                        pass
        raise proto.ProtoError("E_PORT", "本机没有可用端口（%d–%d）：%s"
                               % (proto.TCP_BASE_PORT, proto.TCP_BASE_PORT + proto.PORT_TRIES - 1, last))

    def _close_server(self):
        server = self._server
        self._server = None
        if server is not None:
            try:
                server.close()
            except Exception:
                pass

    def _host_loop(self, timeout):
        beacon = None
        try:
            psk = self._psk()
            k = proto.pair_key(psk, self._code)
            server = self._open_server()
            self._server = server
            identity = self.account.identity()
            tag = proto.discover_tag(k)
            payload = proto.beacon_payload(tag, self._port, identity.get("device_name"))
            beacon = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            beacon.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            server.settimeout(1.0)
            self._emit("已开房，配对码 %s（端口 %d）。等另一台设备输入配对码…"
                       % (proto.format_code(self._code), self._port),
                       state="hosting", code=proto.format_code(self._code), port=self._port)
            deadline = _now() + float(timeout)
            conn = None
            while _now() < deadline and not self._stop.is_set():
                proto.broadcast_beacon(beacon, payload, int(self.cfg.get("discover_port")
                                                            or proto.BEACON_PORT))
                try:
                    conn, addr = server.accept()
                    break
                except socket.timeout:
                    continue
            if conn is None:
                self._set("idle")
                self._emit("没有设备连进来，已停止等待")
                return
            conn.settimeout(IDLE_TIMEOUT)
            self._set("syncing")
            self._emit("有设备接入：%s，开始握手" % (addr[0],))
            try:
                cipher, peer = proto.server_handshake(
                    conn, psk, self._code,
                    username_tag=proto.user_tag(psk, identity.get("username")), timeout=20.0,
                    device=identity.get("device_name"), device_id=identity.get("device_id"))
                peer["address"] = addr[0]
                self._finish_session(conn, cipher, "host", peer)
            finally:
                try:
                    conn.close()
                except Exception:
                    pass
        except proto.ProtoError as exc:
            self._set("error", exc.message)
            self._emit("同步失败：%s" % exc.message, state="error", reason=exc.code)
        except Exception as exc:
            self._set("error", str(exc))
            self._emit("同步异常：%s" % exc, state="error")
        finally:
            if beacon is not None:
                try:
                    beacon.close()
                except Exception:
                    pass
            self._close_server()

    # -- 进门 ----------------------------------------------------------
    def _join_loop(self, code, target, timeout):
        try:
            psk = self._psk()
            k = proto.pair_key(psk, code)
            address = target
            if not address or not address[0]:
                self._set("joining")
                self._emit("正在局域网里找配对码 %s 对应的设备…" % proto.format_code(code),
                           state="joining")
                found = proto.listen_beacon(float(timeout), proto.discover_tag(k),
                                            port=int(self.cfg.get("discover_port") or proto.BEACON_PORT),
                                            stop=self._stop)
                if not found:
                    self._set("error", "没找到设备")
                    self._emit("没在局域网里找到配对码对应的设备；可以改填对方的 IP:端口",
                               state="error", reason="E_DISCOVER")
                    return
                address = found
            host, port = address
            self._emit("正在连接 %s:%d …" % (host or "127.0.0.1", port), state="joining")
            conn = socket.create_connection((host or "127.0.0.1", int(port)),
                                            timeout=CONNECT_TIMEOUT)
            conn.settimeout(IDLE_TIMEOUT)
            self._set("syncing")
            identity = self.account.identity()
            try:
                cipher, _peer = proto.client_handshake(
                    conn, psk, code,
                    username_tag=proto.user_tag(psk, identity.get("username")),
                    device=identity.get("device_name"), device_id=identity.get("device_id"))
                _peer["address"] = "%s:%d" % (host, port)
                self._finish_session(conn, cipher, "guest", _peer)
            finally:
                try:
                    conn.close()
                except Exception:
                    pass
        except proto.ProtoError as exc:
            self._set("error", exc.message)
            self._emit("同步失败：%s" % exc.message, state="error", reason=exc.code)
        except OSError as exc:
            self._set("error", str(exc))
            self._emit("连不上对方：%s（检查 IP/端口、Windows 防火墙）" % exc, state="error")
        except Exception as exc:
            self._set("error", str(exc))
            self._emit("同步异常：%s" % exc, state="error")

    # -- 会话主体 ------------------------------------------------------
    def _finish_session(self, conn, cipher, role, peer):
        engine = self._engine()
        started = _now()
        try:
            local = engine.snapshot()
        except Exception as exc:
            raise proto.ProtoError("E_MEMORY", str(exc))
        if not local and not engine.available():
            raise proto.ProtoError("E_MEMORY", "星核记忆没就绪，先启用记忆再同步")
        self.ledger.note_local(list(local.values()))
        self.ledger.reconcile(set(local), engine.delete_policy)

        # 1) manifest
        proto.send_msg(conn, cipher, {
            "t": "manifest", "count": len(local),
            "records": engine.manifest(local),
            "tombstones": sorted(self.ledger.tombstones())[:MAX_SESSION_RECORDS],
        })
        peer_manifest = proto.recv_msg(conn, cipher) or {}
        if peer_manifest.get("t") != "manifest":
            raise proto.ProtoError("E_PROTO", "对端没有发 manifest")
        peer_records = [r for r in (peer_manifest.get("records") or []) if isinstance(r, dict)]
        peer_hashes = [str(r.get("hash")) for r in peer_records if r.get("hash")]
        if len(peer_hashes) > MAX_SESSION_RECORDS:
            raise proto.ProtoError("E_LIMIT", "对端记录数超过 %d" % MAX_SESSION_RECORDS)
        plan = engine.plan(local, peer_hashes, peer_manifest.get("tombstones") or [],
                           self.ledger.tombstones())

        # 2) want
        proto.send_msg(conn, cipher, {"t": "want", "hashes": plan["want"]})
        peer_want = proto.recv_msg(conn, cipher) or {}
        if peer_want.get("t") != "want":
            raise proto.ProtoError("E_PROTO", "对端没有发 want")
        wanted = set(str(h) for h in (peer_want.get("hashes") or []))
        to_send_hashes = [h for h in plan["offer"] if h in wanted]
        to_send = engine.payload(local, to_send_hashes)
        self._emit("对账完成：本地 %d 条，对方 %d 条，要收 %d 条，要发 %d 条"
                   % (len(local), len(peer_hashes), len(plan["want"]), len(to_send)),
                   state="syncing")

        stats = {"sent": 0, "received": 0, "applied": 0, "skipped": 0,
                 "deleted": 0, "failed": 0}
        if role == "host":
            # 3) 主机先发
            stats["sent"] = self._send_payload(conn, cipher, to_send)
            applied = proto.recv_msg(conn, cipher) or {}
            if applied.get("t") != "applied":
                raise proto.ProtoError("E_PROTO", "对端没有回 applied")
            # 4) 收对方的数据
            incoming = self._recv_payload(conn, cipher)
            stats["received"] = len(incoming)
            result = engine.apply(incoming, set(local))
            stats["applied"] = result["applied"]
            stats["skipped"] = result["skipped"]
            stats["failed"] = result["failed"]
            if result["hashes"]:
                self.ledger.note_local([{"hash": h} for h in result["hashes"]])
            if engine.delete_policy == "propagate" and plan["delete_local"]:
                gone = engine.delete_local(plan["delete_local"], local)
                stats["deleted"] = gone["deleted"]
                self.ledger.mark_tombstone(plan["delete_local"])
            proto.send_msg(conn, cipher, {"t": "applied", "count": result["applied"]})
        else:
            # 3) 客机先收
            incoming = self._recv_payload(conn, cipher)
            stats["received"] = len(incoming)
            result = engine.apply(incoming, set(local))
            stats["applied"] = result["applied"]
            stats["skipped"] = result["skipped"]
            stats["failed"] = result["failed"]
            if result["hashes"]:
                self.ledger.note_local([{"hash": h} for h in result["hashes"]])
            if engine.delete_policy == "propagate" and plan["delete_local"]:
                gone = engine.delete_local(plan["delete_local"], local)
                stats["deleted"] = gone["deleted"]
                self.ledger.mark_tombstone(plan["delete_local"])
            proto.send_msg(conn, cipher, {"t": "applied", "count": result["applied"]})
            # 4) 再发自己的
            stats["sent"] = self._send_payload(conn, cipher, to_send)
            applied = proto.recv_msg(conn, cipher) or {}
            if applied.get("t") != "applied":
                raise proto.ProtoError("E_PROTO", "对端没有回 applied")

        try:
            proto.send_msg(conn, cipher, {"t": "bye"})
        except Exception:
            pass
        took = round(_now() - started, 2)
        result = dict(stats, took_sec=took, peer_device=peer.get("device_name") or "",
                      peer_address=peer.get("address") or "", role=role)
        self.ledger.note_peer({"device_id": peer.get("device_id") or peer.get("address"),
                               "device_name": peer.get("device_name") or "另一台设备",
                               "address": peer.get("address")}, result)
        with self._lock:
            self._peer = dict(peer, device_name=peer.get("device_name") or "另一台设备")
            self._last_result = result
            self._state = "done"
            self._error = None
        self._emit("同步完成：收 %d 条（新增 %d），发 %d 条，跳过重复 %d，删 %d，用时 %.1fs"
                   % (stats["received"], stats["applied"], stats["sent"],
                      stats["skipped"], stats["deleted"], took),
                   state="done", result=result)

    def _send_payload(self, conn, cipher, records):
        sent = 0
        total_bytes = 0
        for batch in _chunks(records):
            cost = sum(len(r.get("content") or "") for r in batch)
            total_bytes += cost
            if total_bytes > MAX_SESSION_BYTES:
                raise proto.ProtoError("E_LIMIT", "本次数据超过 %d MB 上限" % (MAX_SESSION_BYTES // 1048576))
            proto.send_msg(conn, cipher, {"t": "payload", "records": batch, "done": False})
            sent += len(batch)
        proto.send_msg(conn, cipher, {"t": "payload", "records": [], "done": True})
        return sent

    def _recv_payload(self, conn, cipher):
        collected = []
        total_bytes = 0
        while True:
            msg = proto.recv_msg(conn, cipher)
            if msg is None:
                raise proto.ProtoError("E_CLOSED", "对端提前断开")
            if msg.get("t") != "payload":
                raise proto.ProtoError("E_PROTO", "期望 payload，收到 %s" % msg.get("t"))
            batch = [r for r in (msg.get("records") or []) if isinstance(r, dict)]
            for record in batch:
                total_bytes += len(record.get("content") or "")
            if total_bytes > MAX_SESSION_BYTES:
                raise proto.ProtoError("E_LIMIT", "对方数据超过 %d MB 上限" % (MAX_SESSION_BYTES // 1048576))
            collected.extend(batch)
            if len(collected) > MAX_SESSION_RECORDS:
                raise proto.ProtoError("E_LIMIT", "对方记录数超过 %d" % MAX_SESSION_RECORDS)
            if msg.get("done"):
                return collected


def _chunks(records):
    import pet_sync_engine
    return pet_sync_engine.chunk(records)
