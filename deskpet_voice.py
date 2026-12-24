# -*- coding: utf-8 -*-
"""统一 TTS 服务：provider 链 + 队列 + 缓存 + 主线程播放 + 口型同步。

provider 优先级：dashscope（有 key）→ edge-tts（有网络/中文音色）→ Windows SAPI（离线）。
合成在后台线程做（不碰 Qt/模型），产物缓存为 mp3/wav；播放用 QMediaPlayer，必须在主线程。
口型：播放期间用 QTimer 驱动 ParamMouthOpenY（若模型有该参数）。

开关与细节走 deskpet_settings 的 `tts` 段（右键菜单「设置 → 语音」）：
enabled / provider / model / voice / edge_voice / sapi_voice / rate / volume / lip_sync。
apply_config() 现场生效，不用重启。

控制面 /speak、/say 与 /event（默认播报，显式 speak=false 静音）走本服务，不再看 data/input_disabled.flag；
旧对话框路径仍用 chart.tts.realtime_tts_speak（保留 flag 语义）。
"""
from __future__ import print_function

import asyncio
import hashlib
import importlib.util
import math
import os
import subprocess
import threading
import time
import wave
from collections import deque
from pathlib import Path

from PyQt5.QtCore import QObject, pyqtSignal, Qt, QTimer, QUrl
from PyQt5.QtMultimedia import QMediaPlayer, QMediaContent

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0
MAX_WAITING = 3
DEFAULT_EDGE_VOICE = "zh-CN-XiaoxiaoNeural"
SYNTH_TIMEOUT = 30

# ---------------------------------------------------------------- 可选项
PROVIDER_LABELS = {
    "auto": "自动（在线优先，逐级兜底）",
    "dashscope": "阿里云 CosyVoice",
    "edge-tts": "微软 Edge TTS",
    "sapi": "Windows SAPI（离线）",
}

# 只列实测/文档可查的模型名；要试新模型用菜单里的「自定义模型名…」
DASHSCOPE_MODELS = (
    ("cosyvoice-v2", "CosyVoice v2（推荐，中文音色多）"),
)

# 音色名取自阿里云百炼「CosyVoice 音色列表」cosyvoice-v2 一节
COSYVOICE_VOICES = (
    ("longxiaochun_v2", "龙小淳 · 知性积极女"),
    ("longxiaoxia_v2", "龙小夏 · 沉稳权威女"),
    ("longwan_v2", "龙婉 · 积极知性女"),
    ("longcheng_v2", "龙橙 · 智慧青年男"),
    ("longhua_v2", "龙华 · 元气甜美女"),
    ("longshu_v2", "龙书 · 沉稳青年男"),
    ("longmiao_v2", "龙妙 · 抑扬顿挫女"),
    ("longyue_v2", "龙悦 · 温暖磁性女"),
    ("longyuan_v2", "龙媛 · 温暖治愈女"),
    ("longfei_v2", "龙飞 · 热血磁性男"),
    ("longxiaocheng_v2", "龙小诚 · 磁性低音男"),
    ("longjing_v2", "龙婧 · 典型播音女"),
    ("longhuhu", "龙呼呼 · 天真烂漫女童"),
)

# Edge TTS 中文音色（微软公开音色名）
EDGE_VOICES = (
    (DEFAULT_EDGE_VOICE, "晓晓 · 女声（默认）"),
    ("zh-CN-XiaoyiNeural", "晓伊 · 女声"),
    ("zh-CN-YunxiNeural", "云希 · 男声"),
    ("zh-CN-YunjianNeural", "云健 · 男声"),
    ("zh-CN-YunyangNeural", "云扬 · 男声（播报）"),
    ("zh-CN-YunxiaNeural", "云夏 · 男童"),
    ("zh-CN-liaoning-XiaobeiNeural", "晓北 · 东北女声"),
    ("zh-CN-shaanxi-XiaoniNeural", "晓妮 · 陕西女声"),
    ("zh-TW-HsiaoChenNeural", "曉臻 · 台湾女声"),
    ("zh-HK-HiuMaanNeural", "曉曼 · 粤语女声"),
)

RATE_CHOICES = (
    ("-20%", "慢 20%"),
    ("-10%", "慢 10%"),
    ("+0%", "正常"),
    ("+10%", "快 10%"),
    ("+20%", "快 20%"),
)

VOLUME_CHOICES = ((30, "30%"), (50, "50%"), (70, "70%"), (90, "90%"), (100, "100%"))

DEFAULT_TTS = {
    "enabled": True,
    "provider": "auto",
    "model": "cosyvoice-v2",
    "voice": "longxiaochun_v2",
    "edge_voice": DEFAULT_EDGE_VOICE,
    "sapi_voice": "",
    "rate": "+0%",
    "volume": 90,
    "lip_sync": True,
}

SAPI_PS1 = r"""
param([string]$TextFile,[string]$OutFile,[string]$Voice)
Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
if ($Voice) { try { $s.SelectVoice($Voice) } catch {} }
$s.SetOutputToWaveFile($OutFile)
$t = Get-Content -Raw -Encoding UTF8 $TextFile
$s.Speak($t)
$s.Dispose()
"""

SAPI_LIST_PS1 = r"""
Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
$s.GetInstalledVoices() | ForEach-Object { $_.VoiceInfo.Name }
$s.Dispose()
"""


def load_tts_config(overrides=None):
    """内置默认 → 仓库配置 → 用户配置 → 调用方覆盖。读不到就用默认，不抛异常。"""
    cfg = dict(DEFAULT_TTS)
    try:
        import deskpet_settings
        cfg.update(deskpet_settings.section("tts"))
    except Exception as exc:
        print("[语音] 配置读取失败，用内置默认：%s" % exc)
    if isinstance(overrides, dict):
        cfg.update(overrides)
    return cfg


def cache_dir():
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    p = Path(base) / "DeskPet" / "voice-cache"
    p.mkdir(parents=True, exist_ok=True)
    return p


# ---------------------------------------------------------------- providers
def _no_proxy_matches(host, no_proxy):
    host = (host or "").strip().lower().strip(".")
    for raw in (no_proxy or "").split(","):
        item = raw.strip().lower()
        if not item:
            continue
        if item == "*":
            return True
        item = item.split(":")[0].lstrip(".")
        if item.startswith("*."):
            item = item[2:]
        if not item:
            continue
        if host == item or host.endswith("." + item):
            return True
    return False


def edge_proxy_candidates(host="speech.platform.bing.com"):
    """Edge TTS 连接候选：[环境代理（可用时）, None 直连]。

    edge-tts 默认不读 HTTP(S)_PROXY，而本机直连微软语音服务经常返回空音频
    （NoAudioReceived），只有经系统代理才稳定；代理挂了再退回直连兜底。
    """
    no_proxy = os.environ.get("NO_PROXY") or os.environ.get("no_proxy") or ""
    proxy = ""
    if not _no_proxy_matches(host, no_proxy):
        for name in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy",
                     "ALL_PROXY", "all_proxy"):
            value = (os.environ.get(name) or "").strip()
            if value:
                proxy = value if "://" in value else "http://" + value
                break
    candidates = [proxy] if proxy else []
    candidates.append(None)
    return candidates


class EdgeProvider(object):
    name = "edge-tts"
    ext = ".mp3"
    ATTEMPTS_PER_ROUTE = 3
    ATTEMPT_TIMEOUT = 12

    def __init__(self, default_voice=DEFAULT_EDGE_VOICE):
        self.default_voice = default_voice or DEFAULT_EDGE_VOICE

    def available(self):
        return importlib.util.find_spec("edge_tts") is not None

    def synthesize(self, text, voice, rate, out_path):
        import edge_tts
        v = voice or self.default_voice
        r = rate if isinstance(rate, str) and rate.endswith("%") else "+0%"
        deadline = time.monotonic() + SYNTH_TIMEOUT
        errors = []
        routes = edge_proxy_candidates()
        for attempt in range(1, self.ATTEMPTS_PER_ROUTE + 1):
            for proxy in routes:
                remaining = deadline - time.monotonic()
                if remaining <= 0.5:
                    break

                async def run():
                    comm = edge_tts.Communicate(text, v, rate=r, proxy=proxy)
                    await asyncio.wait_for(
                        comm.save(out_path),
                        timeout=min(remaining, self.ATTEMPT_TIMEOUT))

                try:
                    asyncio.run(run())
                    if os.path.exists(out_path) and os.path.getsize(out_path) > 0:
                        return
                    raise RuntimeError("edge-tts 输出为空")
                except Exception as exc:
                    route = "proxy" if proxy else "direct"
                    errors.append("%s#%d: %s" % (route, attempt, exc))
                    try:
                        if os.path.exists(out_path):
                            os.remove(out_path)
                    except Exception:
                        pass
            if deadline - time.monotonic() <= 0.5:
                break
        raise RuntimeError("；".join(errors[-3:]) or "edge-tts 无输出")


class SapiProvider(object):
    name = "sapi"
    ext = ".wav"
    _voices_cache = None

    def __init__(self, default_voice=""):
        self.default_voice = default_voice or ""

    def available(self):
        return os.name == "nt"

    @classmethod
    def list_voices(cls, timeout=4):
        """列本机已装 SAPI 音色；结果缓存，失败返回空表。"""
        if cls._voices_cache is not None:
            return list(cls._voices_cache)
        voices = []
        if os.name == "nt":
            try:
                proc = subprocess.run(
                    ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                     "-Command", SAPI_LIST_PS1],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                    timeout=timeout, creationflags=CREATE_NO_WINDOW)
                for line in proc.stdout.decode("utf-8", "ignore").splitlines():
                    line = line.strip()
                    if line:
                        voices.append(line)
            except Exception as exc:
                print("[语音] 列系统音色失败：%s" % exc)
        cls._voices_cache = voices
        return list(voices)

    def synthesize(self, text, voice, rate, out_path):
        d = cache_dir()
        ps1 = d / "_sapi_synth.ps1"
        ps1.write_text(SAPI_PS1, encoding="utf-8")
        txt = d / ("_sapi_text_%s.txt" % hashlib.sha1(text.encode("utf-8")).hexdigest()[:12])
        txt.write_text(text, encoding="utf-8")
        try:
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                 str(ps1), str(txt), str(out_path), voice or self.default_voice],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                timeout=SYNTH_TIMEOUT, creationflags=CREATE_NO_WINDOW)
            if not os.path.exists(out_path) or os.path.getsize(out_path) == 0:
                raise RuntimeError("SAPI 无输出：%s" % (proc.stderr.decode("utf-8", "ignore")[:160]))
        finally:
            try:
                txt.unlink()
            except Exception:
                pass


def dashscope_api_key():
    """百炼 Key：与 chart/asr2 认同一组变量名，先 ALIBABA_CLOUD_ACCESS_KEY_ID。"""
    for name in ("ALIBABA_CLOUD_ACCESS_KEY_ID", "DASHSCOPE_API_KEY"):
        value = os.getenv(name)
        if value:
            return value
    return ""


class DashScopeProvider(object):
    """cosyvoice：qwen-tts 已下线（404 Model not exist），换实测可用的语音模型。"""
    name = "dashscope"
    ext = ".wav"
    MODEL = "cosyvoice-v2"
    DEFAULT_VOICE = "longxiaochun_v2"

    def __init__(self, model=None, default_voice=None):
        self.model = model or self.MODEL
        self.default_voice = default_voice or self.DEFAULT_VOICE

    def available(self):
        return bool(dashscope_api_key()) and \
            importlib.util.find_spec("dashscope") is not None

    def synthesize(self, text, voice, rate, out_path):
        import dashscope
        from dashscope.audio.tts_v2 import SpeechSynthesizer, AudioFormat
        dashscope.api_key = dashscope_api_key()
        synth = SpeechSynthesizer(
            model=self.model, voice=voice or self.default_voice,
            format=AudioFormat.PCM_24000HZ_MONO_16BIT)
        pcm = synth.call(text)
        if not pcm:
            raise RuntimeError("cosyvoice 无音频返回")
        with wave.open(out_path, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(24000)
            w.writeframes(pcm)


def provider_chain(cfg=None):
    """按配置挑 provider：auto 全链，指定引擎只留那一个（不可用就报错，不偷偷替换）。"""
    cfg = dict(DEFAULT_TTS, **(cfg or {}))
    dash = DashScopeProvider(model=cfg.get("model"), default_voice=cfg.get("voice"))
    edge = EdgeProvider(default_voice=cfg.get("edge_voice"))
    sapi = SapiProvider(default_voice=cfg.get("sapi_voice"))
    all_providers = [dash, edge, sapi]
    selected = str(cfg.get("provider") or "auto")
    if selected == "auto":
        return all_providers
    return [p for p in all_providers if p.name == selected]


# ---------------------------------------------------------------- 服务
class VoiceService(QObject):
    _ready = pyqtSignal(dict)

    def __init__(self, widget, config=None):
        super().__init__(widget)
        self.widget = widget
        self.cfg = load_tts_config(config)
        self.providers = provider_chain(self.cfg)
        self.player = QMediaPlayer(self)
        self.player.setVolume(self._volume())
        self.player.stateChanged.connect(self._on_state)
        self.player.error.connect(self._on_error)
        self._ready.connect(self._on_ready, Qt.QueuedConnection)
        self._queue = deque()
        self._state = "idle"        # idle / synthesizing / playing
        self._current = None
        self._last_provider = None
        self._last_error = None
        self._last_fallback = None
        self._mouth_phase = 0.0
        self._lip = QTimer(self)
        self._lip.setInterval(33)
        self._lip.timeout.connect(self._tick_mouth)

    # -- 配置 ----------------------------------------------------------
    def _volume(self):
        try:
            return max(0, min(100, int(self.cfg.get("volume", 90))))
        except Exception:
            return 90

    def enabled(self):
        return bool(self.cfg.get("enabled", True))

    def apply_config(self, config=None):
        """重新读配置并热更新 provider / 音量 / 口型；关掉就停掉队列。"""
        self.cfg = load_tts_config(config) if config is None else \
            dict(DEFAULT_TTS, **load_tts_config(config))
        self.providers = provider_chain(self.cfg)
        self.player.setVolume(self._volume())
        if not self.enabled():
            self.stop_all()
        print("[语音] 配置已应用：%s" % self.cfg)
        return self.status()

    # -- 对外 ----------------------------------------------------------
    def submit(self, text, voice=None, rate=None):
        text = (text or "").strip()
        if not text:
            return {"ok": False, "reason": "bad-request", "message": "text 为空"}
        if not self.enabled():
            return {"ok": False, "reason": "tts-disabled",
                    "message": "语音播报已在设置里关闭"}
        avail = [p.name for p in self.providers if p.available()]
        if not avail:
            selected = str(self.cfg.get("provider") or "auto")
            message = "没有可用 TTS provider"
            if selected != "auto":
                message = "所选播放引擎不可用：%s" % PROVIDER_LABELS.get(selected, selected)
            return {"ok": False, "reason": "tts-unavailable", "message": message}
        req = {"text": text,
               "voice": voice,
               "rate": rate if rate is not None else self.cfg.get("rate")}
        if self._state == "idle":
            self._current = req
            self._begin_synth(req)
        else:
            if len(self._queue) >= MAX_WAITING:
                self._queue.popleft()
            self._queue.append(req)
        return {"ok": True, "data": {"queued": len(self._queue),
                                     "playing": self._state == "playing",
                                     "providers": avail}}

    def status(self):
        return {
            "available": any(p.available() for p in self.providers),
            "providers": [p.name for p in self.providers if p.available()],
            "provider": self._last_provider,
            "state": self._state,
            "playing": self._state == "playing",
            "queued": len(self._queue),
            "last_error": self._last_error,
            "last_fallback": self._last_fallback,
            "cache_dir": str(cache_dir()),
            "enabled": self.enabled(),
            "provider_selected": self.cfg.get("provider"),
            "model": self.cfg.get("model"),
            "voice": self.cfg.get("voice"),
            "edge_voice": self.cfg.get("edge_voice"),
            "rate": self.cfg.get("rate"),
            "volume": self._volume(),
            "lip_sync": bool(self.cfg.get("lip_sync", True)),
        }

    def stop_all(self):
        self._queue.clear()
        self._lip.stop()
        self._set_mouth(0.0)
        try:
            self.player.stop()
        except Exception:
            pass
        self._state = "idle"
        self._current = None

    def shutdown(self):
        self.stop_all()

    # -- 合成（后台线程）----------------------------------------------
    def _begin_synth(self, req):
        self._state = "synthesizing"
        threading.Thread(target=self._synth_worker, args=(req,), daemon=True).start()

    def _synth_worker(self, req):
        text, voice, rate = req["text"], req["voice"], req["rate"]
        result = {"text": text}
        last_err = None
        fallbacks = []
        for p in self.providers:
            if not p.available():
                continue
            key = hashlib.sha1(("%s|%s|%s|%s|%s" % (
                p.name, getattr(p, "model", ""), voice or "", rate or "", text))
                .encode("utf-8")).hexdigest()
            path = cache_dir() / (key + p.ext)
            if path.exists() and path.stat().st_size > 0:
                result.update(path=str(path), provider=p.name, fallbacks=list(fallbacks))
                self._ready.emit(result)
                return
            try:
                p.synthesize(text, voice, rate, str(path))
                if path.exists() and path.stat().st_size > 0:
                    result.update(path=str(path), provider=p.name, fallbacks=list(fallbacks))
                    self._ready.emit(result)
                    return
                raise RuntimeError("输出为空")
            except Exception as exc:
                last_err = "%s: %s" % (p.name, exc)
                fallbacks.append(last_err)
                print("[语音] %s 合成失败，尝试下一个：%s" % (p.name, exc))
                try:
                    path.unlink()
                except Exception:
                    pass
                continue
        result["fallbacks"] = fallbacks
        result["error"] = last_err or "没有可用 provider"
        self._ready.emit(result)

    # -- 播放（主线程）------------------------------------------------
    def _on_ready(self, info):
        if info.get("error"):
            self._last_error = info["error"]
            fallbacks = info.get("fallbacks") or []
            self._last_fallback = "；".join(fallbacks) if fallbacks else None
            print("[语音] 合成失败：%s" % info["error"])
            self._state = "idle"
            self._next()
            return
        self._last_error = None
        self._last_provider = info.get("provider")
        fallbacks = info.get("fallbacks") or []
        self._last_fallback = "；".join(fallbacks) if fallbacks else None
        self._state = "playing"
        self.player.setMedia(QMediaContent(QUrl.fromLocalFile(info["path"])))
        self.player.play()
        if self._lip_sync() and self._has_mouth():
            self._mouth_phase = 0.0
            self._lip.start()
        if fallbacks:
            print("[语音] 已降级到 %s 播放：%s" % (self._last_provider, self._last_fallback))
        print("[语音] 播放（%s）：%s" % (info.get("provider"), info.get("text", "")[:30]))

    def _on_state(self, state):
        if state == QMediaPlayer.StoppedState and \
                self.player.mediaStatus() == QMediaPlayer.EndOfMedia:
            self._lip.stop()
            self._set_mouth(0.0)
            self._state = "idle"
            self._next()

    def _on_error(self, err):
        if err == QMediaPlayer.NoError:
            return
        self._last_error = "播放错误：%s" % self.player.errorString()
        print("[语音] %s" % self._last_error)
        self._lip.stop()
        self._set_mouth(0.0)
        self._state = "idle"
        self._next()

    def _next(self):
        if self._queue:
            req = self._queue.popleft()
            self._current = req
            self._begin_synth(req)
        else:
            self._current = None

    # -- 口型 ----------------------------------------------------------
    def _lip_sync(self):
        return bool(self.cfg.get("lip_sync", True))

    def _has_mouth(self):
        c = self.widget.controller
        return bool(c and c.has_param("ParamMouthOpenY"))

    def _set_mouth(self, value):
        c = self.widget.controller
        if c and c.has_param("ParamMouthOpenY"):
            c.set_param("ParamMouthOpenY", value)

    def _tick_mouth(self):
        self._mouth_phase += 0.033 * 6.0 * 2 * math.pi
        value = (math.sin(self._mouth_phase) * 0.5 + 0.5) * 0.8
        self._set_mouth(value)
