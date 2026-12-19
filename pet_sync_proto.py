# -*- coding: utf-8 -*-
"""桌宠同步的会话层：配对码、互证握手、加密分帧。

为什么这样设计：
- 账号密码派生 PSK（见 pet_sync_account），配对码是第二因子：
  K = HMAC-SHA256(PSK, "pair|<code>")。错密码或错配对码都算不出 K，
  三方互证（hello/welcome/confirm）任一步 tag 不符即断开，不会泄漏任何记忆内容。
- 会话密钥 SK = HKDF-SHA256(K, salt=nonceA|nonceB) —— 一次一密，重放旧报文无效。
- 分帧：4 字节大端长度 + 1 字节算法 id + 12 字节 nonce + 密文(+tag)。
  AAD 里放单调计数器，抓包重排顺序会被拒。
- 默认 AES-256-GCM（装了 cryptography 就用）。没有该依赖时退到
  HMAC-SHA256 计数器密钥流 + HMAC-SHA256 认证（encrypt-then-MAC），
  收方能按算法 id 自动识别，所以两端版本不一致也能通。
"""
from __future__ import print_function

import hashlib
import hmac
import json
import os
import secrets
import socket
import struct

APP = "deskpet-sync"
PROTO_VERSION = 1
CODE_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"   # Crockford base32
CODE_LEN = 8
MAX_FRAME = 16 * 1024 * 1024
MAX_MESSAGE = 12 * 1024 * 1024
HANDSHAKE_TIMEOUT = 20.0
CIPHER_AESGCM = 1
CIPHER_HMAC = 2
NONCE_LEN = 12
TAG_LEN = 16


class ProtoError(Exception):
    def __init__(self, code, message):
        Exception.__init__(self, message)
        self.code = code
        self.message = message


# ---------------------------------------------------------------- 配对码
def normalize_code(raw):
    """Crockford base32 归一：大小写、分隔符、易混字符都收。"""
    text = str(raw or "").upper()
    out = []
    for ch in text:
        if ch in "-\u2013\u2014 _.":
            continue
        if ch in "IL":
            ch = "1"
        elif ch == "O":
            ch = "0"
        elif ch == "U":
            ch = "V"
        if ch in CODE_ALPHABET:
            out.append(ch)
    return "".join(out)


def new_code():
    return "".join(secrets.choice(CODE_ALPHABET) for _ in range(CODE_LEN))


def format_code(code):
    """展示成 XXXX-XXXX，方便手抄。"""
    code = normalize_code(code)
    if len(code) == CODE_LEN:
        return code[:4] + "-" + code[4:]
    return code


def valid_code(code):
    return len(normalize_code(code)) == CODE_LEN


# ---------------------------------------------------------------- 密钥派生
def pair_key(psk, code):
    """PSK + 配对码 → 握手密钥 K。错任一项都不同。"""
    if not psk:
        raise ProtoError("E_NO_PSK", "没有同步密钥（先登录）")
    norm = normalize_code(code)
    if len(norm) != CODE_LEN:
        raise ProtoError("E_CODE", "配对码应为 %d 位（当前 %d 位）" % (CODE_LEN, len(norm)))
    return hmac.new(psk, b"deskpet-sync/v1/pair|" + norm.encode("ascii"), hashlib.sha256).digest()


def hkdf_sha256(ikm, salt, info, length=32):
    prk = hmac.new(salt or b"\x00" * 32, ikm, hashlib.sha256).digest()
    out = b""
    block = b""
    counter = 1
    while len(out) < length:
        block = hmac.new(prk, block + info + bytes([counter]), hashlib.sha256).digest()
        out += block
        counter += 1
    return out[:length]


def session_key(k, nonce_a, nonce_b):
    return hkdf_sha256(k, nonce_a + nonce_b, b"deskpet-sync/v1/frame", 32)


def user_tag(psk, username):
    """不泄漏账号名的身份标签：账号或密码不同即不同。"""
    raw = hmac.new(psk, b"deskpet-sync/v1/user|" + str(username).encode("utf-8"),
                   hashlib.sha256).digest()
    return raw[:8].hex()


def discover_tag(k):
    """局域网信标用的标签：知道配对码的人才认得出这束广播。"""
    return hmac.new(k, b"deskpet-sync/v1/discover", hashlib.sha256).digest()[:8].hex()


def _tag(k, label, *parts):
    mac = hmac.new(k, b"deskpet-sync/v1/" + label, hashlib.sha256)
    for part in parts:
        mac.update(part if isinstance(part, bytes) else str(part).encode("ascii"))
        mac.update(b"|")
    return mac.digest()


# ---------------------------------------------------------------- 加密
def _aesgcm_available():
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM  # noqa: F401
        return True
    except Exception:
        return False


_HAS_AESGCM = _aesgcm_available()


class Cipher(object):
    """有状态帧密码器：每条报文一个 nonce，AAD 绑单调计数器。"""

    def __init__(self, key, prefer_aesgcm=None):
        if len(key) != 32:
            raise ProtoError("E_KEY", "会话密钥必须是 32 字节")
        self.key = key
        self._send_counter = 0
        self._recv_counter = 0
        if prefer_aesgcm is None:
            prefer_aesgcm = _HAS_AESGCM
        self.send_alg = CIPHER_AESGCM if prefer_aesgcm else CIPHER_HMAC
        self._enc_key, self._mac_key = self._fallback_keys()

    def _fallback_keys(self):
        raw = hkdf_sha256(self.key, b"deskpet-sync/v1/hmac", b"keys", 64)
        return raw[:32], raw[32:]

    # -- 加/解密 -------------------------------------------------------
    def _aad(self, counter):
        return struct.pack(">Q", counter)

    def _keystream(self, nonce, length):
        out = bytearray()
        counter = 0
        while len(out) < length:
            out += hmac.new(self._enc_key, nonce + struct.pack(">I", counter),
                            hashlib.sha256).digest()
            counter += 1
        return bytes(out[:length])

    def encrypt(self, plaintext):
        if not isinstance(plaintext, (bytes, bytearray)):
            raise ProtoError("E_TYPE", "明文必须是 bytes")
        self._send_counter += 1
        aad = self._aad(self._send_counter)
        nonce = secrets.token_bytes(NONCE_LEN)
        if self.send_alg == CIPHER_AESGCM:
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
            blob = AESGCM(self.key).encrypt(nonce, bytes(plaintext), aad)
        else:
            ct = bytes(a ^ b for a, b in zip(plaintext, self._keystream(nonce, len(plaintext))))
            mac = hmac.new(self._mac_key, nonce + aad + ct, hashlib.sha256).digest()[:TAG_LEN]
            blob = ct + mac
        return bytes([self.send_alg]) + nonce + blob

    def decrypt(self, blob):
        if len(blob) < 1 + NONCE_LEN + TAG_LEN:
            raise ProtoError("E_FRAME", "报文太短")
        alg = blob[0]
        nonce = blob[1:1 + NONCE_LEN]
        body = blob[1 + NONCE_LEN:]
        self._recv_counter += 1
        aad = self._aad(self._recv_counter)
        if alg == CIPHER_AESGCM:
            if not _HAS_AESGCM:
                raise ProtoError("E_CIPHER", "对端用了 AES-GCM，本机缺少 cryptography 依赖")
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
            from cryptography.exceptions import InvalidTag
            try:
                return AESGCM(self.key).decrypt(nonce, body, aad)
            except InvalidTag:
                raise ProtoError("E_TAG", "报文认证失败（密钥不一致或被篡改）")
        if alg != CIPHER_HMAC:
            raise ProtoError("E_CIPHER", "未知加密算法 id：%s" % alg)
        ct, mac = body[:-TAG_LEN], body[-TAG_LEN:]
        want = hmac.new(self._mac_key, nonce + aad + ct, hashlib.sha256).digest()[:TAG_LEN]
        if not hmac.compare_digest(mac, want):
            raise ProtoError("E_TAG", "报文认证失败（密钥不一致或被篡改）")
        return bytes(a ^ b for a, b in zip(ct, self._keystream(nonce, len(ct))))


# ---------------------------------------------------------------- 分帧
def _read_exact(sock, size):
    chunks = []
    remaining = size
    while remaining > 0:
        chunk = sock.recv(remaining)
        if not chunk:
            if chunks:
                raise ProtoError("E_CLOSED", "对端在半条报文处断开")
            return None
        chunks.append(chunk)
        remaining -= len(chunk)
    return b"".join(chunks)


def write_frame(sock, blob):
    if len(blob) > MAX_FRAME:
        raise ProtoError("E_FRAME", "报文超过 %d 字节上限" % MAX_FRAME)
    sock.sendall(struct.pack(">I", len(blob)) + blob)


def read_frame(sock):
    try:
        head = _read_exact(sock, 4)
    except socket.timeout:
        raise ProtoError("E_TIMEOUT", "等待对端超时")
    if head is None:
        return None
    (size,) = struct.unpack(">I", head)
    if size == 0:
        return b""
    if size > MAX_FRAME:
        raise ProtoError("E_FRAME", "对端报文声称 %d 字节，超过上限" % size)
    try:
        return _read_exact(sock, size)
    except socket.timeout:
        raise ProtoError("E_TIMEOUT", "等待对端超时")


def send_msg(sock, cipher, obj):
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(raw) > MAX_MESSAGE:
        raise ProtoError("E_MESSAGE", "消息体过大（%d 字节）" % len(raw))
    write_frame(sock, cipher.encrypt(raw))


def recv_msg(sock, cipher):
    blob = read_frame(sock)
    if blob is None:
        return None
    if not blob:
        return {}
    try:
        raw = cipher.decrypt(blob)
    except ProtoError:
        raise
    except Exception as exc:
        raise ProtoError("E_TAG", "报文解密失败：%s" % exc)
    try:
        msg = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise ProtoError("E_JSON", "对端消息不是合法 JSON：%s" % exc)
    if not isinstance(msg, dict):
        raise ProtoError("E_JSON", "对端消息必须是 JSON 对象")
    return msg


# ---------------------------------------------------------------- 握手
def _expect(actual, expected, what):
    if not hmac.compare_digest(actual, expected):
        raise ProtoError("E_AUTH",
                         "%s 校验失败：账号、密码或配对码不一致" % what)


def _hello_fields(k, role, username_tag, nonce):
    return {
        "t": "hello",
        "app": APP,
        "v": PROTO_VERSION,
        "role": role,
        "user": username_tag,
        "nonce": nonce.hex(),
        "tag": _tag(k, b"hello", nonce).hex(),
    }


def server_handshake(sock, psk, code, username_tag="", timeout=HANDSHAKE_TIMEOUT,
                     device="", device_id=""):
    """主机侧：先收 hello、回 welcome、再发 confirm。成功返回 (Cipher, 对端信息)。"""
    k = pair_key(psk, code)
    old = sock.gettimeout()
    sock.settimeout(timeout)
    try:
        plain = Cipher(hkdf_sha256(k, b"deskpet-sync/v1/handshake", b"plain", 32))
        msg = recv_msg(sock, plain)
        if not msg or msg.get("t") != "hello":
            raise ProtoError("E_PROTO", "对端没有按协议打招呼")
        if msg.get("app") != APP:
            raise ProtoError("E_PROTO", "对端不是桌宠同步客户端")
        if int(msg.get("v") or 0) != PROTO_VERSION:
            raise ProtoError("E_VERSION", "协议版本不一致：对端 %s，本机 %s"
                             % (msg.get("v"), PROTO_VERSION))
        nonce_a = bytes.fromhex(str(msg.get("nonce") or ""))
        _expect(str(msg.get("tag") or ""), _tag(k, b"hello", nonce_a).hex(), "对端 hello")
        if username_tag:
            _expect(str(msg.get("user") or ""), username_tag, "对端账号")
        nonce_b = secrets.token_bytes(16)
        send_msg(sock, plain, {
            "t": "welcome",
            "nonce": nonce_b.hex(),
            "tag": _tag(k, b"welcome", nonce_b, nonce_a).hex(),
            "user": username_tag,
            "device": str(device or "")[:40],
            "device_id": str(device_id or "")[:32],
        })
        send_msg(sock, plain, {"t": "confirm", "tag": _tag(k, b"confirm", nonce_a, nonce_b).hex()})
        peer = {"role": msg.get("role"), "user": msg.get("user"),
                "device_id": str(msg.get("device_id") or "")[:32],
                "device_name": str(msg.get("device") or "")[:40]}
        cipher = Cipher(session_key(k, nonce_a, nonce_b))
        sock.settimeout(None)
        return cipher, peer
    except socket.timeout:
        raise ProtoError("E_TIMEOUT", "握手超时：对方没应答（配对码或端口不对）")
    finally:
        if sock.gettimeout() != old:
            sock.settimeout(old)


def client_handshake(sock, psk, code, username_tag="", device="", device_id="",
                     timeout=HANDSHAKE_TIMEOUT):
    """加入侧：发 hello、验 welcome、验 confirm。成功返回 (Cipher, 对端信息)。"""
    k = pair_key(psk, code)
    old = sock.gettimeout()
    sock.settimeout(timeout)
    try:
        plain = Cipher(hkdf_sha256(k, b"deskpet-sync/v1/handshake", b"plain", 32))
        nonce_a = secrets.token_bytes(16)
        send_msg(sock, plain, dict(_hello_fields(k, "guest", username_tag, nonce_a),
                                   device=device, device_id=device_id))
        welcome = recv_msg(sock, plain)
        if not welcome or welcome.get("t") != "welcome":
            raise ProtoError("E_PROTO", "对端没有回应 welcome")
        nonce_b = bytes.fromhex(str(welcome.get("nonce") or ""))
        _expect(str(welcome.get("tag") or ""), _tag(k, b"welcome", nonce_b, nonce_a).hex(),
                "对端 welcome")
        confirm = recv_msg(sock, plain)
        if not confirm or confirm.get("t") != "confirm":
            raise ProtoError("E_PROTO", "对端没有发 confirm")
        _expect(str(confirm.get("tag") or ""), _tag(k, b"confirm", nonce_a, nonce_b).hex(),
                "对端 confirm")
        cipher = Cipher(session_key(k, nonce_a, nonce_b))
        sock.settimeout(None)
        return cipher, {"role": "host",
                        "user": welcome.get("user"),
                        "device_id": str(welcome.get("device_id") or "")[:32],
                        "device_name": str(welcome.get("device") or "")[:40]}
    except socket.timeout:
        raise ProtoError("E_TIMEOUT", "握手超时：对方没应答（配对码或端口不对）")
    finally:
        if sock.gettimeout() != old:
            sock.settimeout(old)


# ---------------------------------------------------------------- 局域网信标
BEACON_PORT = 37021
TCP_BASE_PORT = 37021
PORT_TRIES = 10


def beacon_payload(tag, port, device):
    return json.dumps({"app": APP, "v": PROTO_VERSION, "tag": tag,
                       "port": int(port), "device": str(device or "")[:40],
                       "nonce": secrets.token_hex(4)},
                      ensure_ascii=False, separators=(",", ":")).encode("utf-8")


def broadcast_beacon(sock, payload, port=BEACON_PORT):
    try:
        sock.sendto(payload, ("255.255.255.255", port))
    except OSError:
        pass
    try:
        sock.sendto(payload, ("127.0.0.1", port))
    except OSError:
        pass


def send_beacon_once(payload, port=BEACON_PORT):
    """一次性广播（不持有监听 socket 的简化路径，测试里也用得上）。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        broadcast_beacon(sock, payload, port)
    finally:
        try:
            sock.close()
        except Exception:
            pass


def listen_beacon(timeout, want_tag, port=BEACON_PORT, stop=None):
    """在 UDP 上等一束与配对码匹配的信标，返回 (ip, port) 或 None。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        except OSError:
            pass
        sock.bind(("", port))
        sock.settimeout(0.4)
        deadline = _monotonic() + float(timeout)
        while _monotonic() < deadline:
            if stop is not None and stop.is_set():
                return None
            try:
                raw, addr = sock.recvfrom(4096)
            except socket.timeout:
                continue
            except OSError:
                return None
            try:
                msg = json.loads(raw.decode("utf-8"))
            except Exception:
                continue
            if not isinstance(msg, dict) or msg.get("app") != APP:
                continue
            if str(msg.get("tag") or "") != want_tag:
                continue
            return (addr[0], int(msg.get("port") or 0))
        return None
    finally:
        try:
            sock.close()
        except Exception:
            pass


def _monotonic():
    import time
    return time.monotonic()
