# -*- coding: utf-8 -*-
"""桌宠同步的账号层：一个本地账号 = 一台设备上的一把同步密钥。

设计要点：
- 只有「同账号 + 同密码」的两台设备能算出同一个 PSK，握手才可能成功；
  服务器/中转不参与，P2P 直连时双方各自算一遍 PSK 做互证。
- 密码不落盘：只存随机 salt 与 verifier = HMAC(psk, "verify")，用 200k 次
  PBKDF2-HMAC-SHA256 派生。校验走常数时间比较。
- 「记住登录」打开时把 psk 存进 account.json，下次同步不用再输密码。
  这份文件的信任等级与本机 starmem 的 key 相同（同在 %LOCALAPPDATA%\\DeskPet），
  不会引入新的暴露面；关掉记住则只在内存里留 psk，退出即失。
- 一个账号可绑多台设备：device_id 首次生成后固定，同步时用来区分 peer。

文件：%LOCALAPPDATA%\\DeskPet\\account.json，DESKPET_ACCOUNT_FILE 可覆盖（测试用）。
"""
from __future__ import print_function

import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
from pathlib import Path

VERSION = 1
ITERATIONS = 200000
MIN_PASSWORD = 8
MAX_USERNAME = 64
VERIFY_INFO = b"deskpet-sync/v1/verify"


class AccountError(Exception):
    """带机器可读 code 的账号错误；调用方只展示 message。"""

    def __init__(self, code, message):
        Exception.__init__(self, message)
        self.code = code
        self.message = message

    def as_dict(self):
        return {"ok": False, "reason": self.code, "message": self.message}


# ---------------------------------------------------------------- 路径/工具
def account_path():
    override = os.environ.get("DESKPET_ACCOUNT_FILE")
    if override:
        return Path(override)
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return Path(base) / "DeskPet" / "account.json"


def _b64(raw):
    return base64.b64encode(raw).decode("ascii")


def _unb64(text):
    return base64.b64decode(str(text or "").encode("ascii"))


def _now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def derive_psk(password, username, iterations=ITERATIONS):
    """PBKDF2-HMAC-SHA256 → 32 字节预共享密钥。

    关键约束：同一账号 + 同一密码在任何设备上必须算出同一个 PSK，否则两台机
    各算各的、握手必失败。所以盐不能随机，而是由账号名确定性派生
    （sha256("deskpet-sync/v1/salt|"+username)[:16]）——每个账号一个盐，
    200k 次迭代仍然压住离线爆破；换密码等于换 PSK，旧设备必须重新登录。
    """
    name = normalize_username(username)
    salt = hashlib.sha256(b"deskpet-sync/v1/salt|" + name.encode("utf-8")).digest()[:16]
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt,
                              int(iterations), dklen=32)


def verifier_of(psk):
    return hmac.new(psk, VERIFY_INFO, hashlib.sha256).digest()


def normalize_username(raw):
    name = str(raw or "").strip()
    if not name:
        raise AccountError("E_USERNAME", "账号不能为空")
    if len(name) > MAX_USERNAME:
        raise AccountError("E_USERNAME", "账号最长 %d 个字符" % MAX_USERNAME)
    if any(ch in name for ch in "\r\n\t"):
        raise AccountError("E_USERNAME", "账号不能包含换行或制表符")
    return name


def check_password(raw):
    pwd = str(raw or "")
    if len(pwd) < MIN_PASSWORD:
        raise AccountError("E_PASSWORD", "密码至少 %d 位（同步密钥由它派生）" % MIN_PASSWORD)
    if len(pwd) > 256:
        raise AccountError("E_PASSWORD", "密码过长")
    return pwd


def default_device_name():
    name = os.environ.get("COMPUTERNAME") or os.environ.get("HOSTNAME") or ""
    return name.strip() or "deskpet"


# ---------------------------------------------------------------- 账号存储
class AccountStore(object):
    """account.json 的读写与登录态。线程安全（同步会话会在后台线程里读）。"""

    def __init__(self, path=None, log=print):
        self.path = Path(path) if path else account_path()
        self.log = log
        self._lock = threading.RLock()
        self._cache = None
        # 记住登录=False 时，PSK 只活在进程内存里：退出即失效，磁盘上不留。
        self._session_psk = None

    # -- 磁盘 ----------------------------------------------------------
    def load(self):
        with self._lock:
            if self._cache is not None:
                return self._cache
            data = {}
            try:
                with open(str(self.path), encoding="utf-8-sig") as handle:
                    data = json.load(handle)
                if not isinstance(data, dict):
                    data = {}
            except FileNotFoundError:
                data = {}
            except Exception as exc:
                self.log("[同步] 账号文件读取失败，按未登录处理：%s" % exc)
                data = {}
            self._cache = data
            return data

    def _save(self, data):
        with self._lock:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(str(tmp), str(self.path))
            self._cache = data
            return self.path

    def exists(self):
        return bool(self.load().get("username"))

    # -- 注册/登录 -----------------------------------------------------
    def register(self, username, password, remember=True, force=False):
        """首次使用：写 salt + verifier + psk。已有账号时默认拒绝，force 才覆盖。"""
        name = normalize_username(username)
        pwd = check_password(password)
        with self._lock:
            current = self.load()
            if current.get("username") and not force:
                raise AccountError("E_EXISTS",
                                   "本机已有账号「%s」；换账号请先退出登录" % current.get("username"))
            iterations = ITERATIONS
            psk = derive_psk(pwd, name, iterations)
            data = {
                "version": VERSION,
                "username": name,
                "kdf": {"algo": "pbkdf2-hmac-sha256", "salt": "username", "iterations": iterations},
                "iterations": iterations,
                "verifier": _b64(verifier_of(psk)),
                "device_id": current.get("device_id") or secrets.token_hex(8),
                "device_name": current.get("device_name") or default_device_name(),
                "created_at": current.get("created_at") or _now_iso(),
                "last_login": _now_iso(),
                "remember": bool(remember),
                "psk": _b64(psk) if remember else None,
            }
            self._session_psk = psk
            self._save(data)
            return self.status()

    def login(self, username, password, remember=None):
        """校验密码并（按记住策略）把 psk 留在本机。密码不会写进任何文件。"""
        name = normalize_username(username)
        pwd = str(password or "")
        with self._lock:
            data = self.load()
            if not data.get("username"):
                raise AccountError("E_NO_ACCOUNT", "本机还没有账号，请先注册")
            if data.get("username") != name:
                raise AccountError("E_MISMATCH",
                                   "本机账号是「%s」，不是「%s」" % (data.get("username"), name))
            try:
                iterations = int(data.get("iterations") or ITERATIONS)
                expect = _unb64(data.get("verifier"))
            except Exception:
                raise AccountError("E_CORRUPT", "账号文件损坏，请重新注册")
            psk = derive_psk(pwd, name, iterations)
            if not hmac.compare_digest(verifier_of(psk), expect):
                raise AccountError("E_AUTH", "密码不对（同步密钥派生失败）")
            if remember is not None:
                data["remember"] = bool(remember)
            data["last_login"] = _now_iso()
            self._session_psk = psk
            data["psk"] = _b64(psk) if data.get("remember") else None
            self._save(data)
            return self.status()

    def logout(self):
        """退出登录：清掉本机缓存的 psk，账号名与 verifier 保留（下次输密码即可）。"""
        with self._lock:
            data = self.load()
            if not data.get("username"):
                return self.status()
            self._session_psk = None
            data["psk"] = None
            data["remember"] = False
            self._save(data)
            return self.status()

    def rename_device(self, device_name):
        with self._lock:
            data = self.load()
            if not data.get("username"):
                raise AccountError("E_NO_ACCOUNT", "本机还没有账号")
            data["device_name"] = str(device_name or "").strip()[:40] or default_device_name()
            self._save(data)
            return self.status()

    # -- 读 ------------------------------------------------------------
    def psk(self):
        """已登录时返回 32 字节 PSK，否则 None（需要重新输密码）。"""
        if self._session_psk is not None:
            return self._session_psk
        data = self.load()
        raw = data.get("psk")
        if not raw:
            return None
        try:
            return _unb64(raw)
        except Exception:
            return None

    def logged_in(self):
        return self.psk() is not None

    def identity(self):
        """同步用的身份信息（不含任何密钥）。"""
        data = self.load()
        return {
            "username": data.get("username") or "",
            "device_id": data.get("device_id") or "",
            "device_name": data.get("device_name") or default_device_name(),
        }

    def status(self):
        data = self.load()
        return {
            "ok": True,
            "configured": bool(data.get("username")),
            "logged_in": self.psk() is not None,
            "remember": bool(data.get("remember")),
            "username": data.get("username") or "",
            "device_id": data.get("device_id") or "",
            "device_name": data.get("device_name") or default_device_name(),
            "last_login": data.get("last_login"),
            "path": str(self.path),
        }
