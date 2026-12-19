# -*- coding: utf-8 -*-
"""语音播报：cosyvoice-v2 在线合成 → pyttsx3 离线兜底。

修掉两个坑：

1. 模型下线。旧版用 `dashscope.audio.qwen_tts.SpeechSynthesizer(model="qwen-tts")`，
   服务端已返回 404 Model not exist（qwen-tts / qwen-tts-latest / qwen-tts-realtime
   都一样），一句音频都拿不到。现在换实测可用的 `cosyvoice-v2`（WAV 24000 单声道
   16bit），失败自动退到本机 pyttsx3（Windows SAPI）。

2. 相对路径。旧版 `OUTPUT_FILE = "data/output_message.json"`、`tts_sound.txt` 都是
   相对 cwd；从桌面快捷方式启动时 cwd 是桌面，`data/` 不存在 → 每轮都抛
   `[Errno 2] No such file or directory`。现在所有路径按 BASE_DIR 绝对化，目录自动创建，
   写文件失败只打日志，绝不再把异常抛给调用方。

对外仍是 `realtime_tts_speak(text, ...)`，签名兼容旧调用方。
"""
from __future__ import print_function

import hashlib
import os
import struct
import time

import pyaudio
from dotenv import load_dotenv

try:
    from .audio_lock import AUDIO_LOCK
except ImportError:  # 直接按脚本跑
    from audio_lock import AUDIO_LOCK

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# 悬浮球兼容：存在这个标志就用"直接播报"，否则把文本写到输出文件给悬浮球显示
INPUT_DISABLE_FLAG = os.path.join(BASE_DIR, "data", "input_disabled.flag")
OUTPUT_FILE = os.path.join(BASE_DIR, "data", "output_message.json")
SOUND_FILE = os.path.join(BASE_DIR, "tts_sound.txt")

# 在线合成总耗时上限（秒），避免网络不通时无限阻塞
TTS_TOTAL_TIMEOUT = 30

DEFAULT_VOICE = "longxiaochun_v2"
TTS_MODEL = "cosyvoice-v2"

load_dotenv(os.path.join(BASE_DIR, ".env"))


def _cache_dir():
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    path = os.path.join(base, "DeskPet", "voice-cache")
    os.makedirs(path, exist_ok=True)
    return path


def read_tts_sound_file(file_path=None):
    """读 tts_sound.txt（一行）；读不到返回空串，不再返回"文件未找到"这种文案。"""
    path = file_path or SOUND_FILE
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return handle.readline().strip()
    except Exception:
        return ""


def _wav_pcm(data):
    """从 wav 字节里剥出 PCM 和参数；不是 wav 返回 None。"""
    if not data or data[:4] != b"RIFF" or data[8:12] != b"WAVE":
        return None
    index = data.find(b"data")
    if index < 0 or index + 8 > len(data):
        return None
    size = struct.unpack("<I", data[index + 4:index + 8])[0]
    pcm = data[index + 8:index + 8 + size] if size else data[index + 8:]
    try:
        channels = struct.unpack("<H", data[22:24])[0]
        rate = struct.unpack("<I", data[24:28])[0]
        bits = struct.unpack("<H", data[34:36])[0]
    except Exception:
        return None
    return pcm, rate or 24000, channels or 1, bits or 16


def _play_pcm(pcm, rate, channels):
    """直接用 pyaudio 播 16bit PCM；和识别共用一把设备锁。"""
    with AUDIO_LOCK:
        player = pyaudio.PyAudio()
        stream = None
        try:
            stream = player.open(format=pyaudio.paInt16, channels=int(channels),
                                 rate=int(rate), output=True)
            stream.write(pcm)
        finally:
            if stream is not None:
                try:
                    stream.stop_stream()
                except Exception:
                    pass
                try:
                    stream.close()
                except Exception:
                    pass
            try:
                player.terminate()
            except Exception:
                pass


def _load_tts_settings():
    """读 deskpet_settings 的 tts 段；读不到按空表（等于旧行为）。"""
    try:
        import deskpet_settings
    except Exception:
        try:
            import sys
            base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            if base not in sys.path:
                sys.path.insert(0, base)
            import deskpet_settings
        except Exception as exc:
            print("[TTS] 配置读取失败，用内置默认：%s" % exc)
            return {}
    try:
        return deskpet_settings.section("tts")
    except Exception as exc:
        print("[TTS] 配置读取失败，用内置默认：%s" % exc)
        return {}

def _synth_online(text, voice, model=None, api_key=None):
    """cosyvoice 合成，返回 wav 字节；失败返回 None。"""
    import dashscope
    from dashscope.audio.tts_v2 import SpeechSynthesizer, AudioFormat

    api_key = api_key or os.getenv("ALIBABA_CLOUD_ACCESS_KEY_ID")
    if not api_key:
        print("[TTS] 未配置 ALIBABA_CLOUD_ACCESS_KEY_ID，跳过在线合成")
        return None
    dashscope.api_key = api_key
    synth = SpeechSynthesizer(model=model or TTS_MODEL, voice=voice or DEFAULT_VOICE,
                              format=AudioFormat.WAV_24000HZ_MONO_16BIT)
    started = time.time()
    audio = synth.call(text)
    if time.time() - started > TTS_TOTAL_TIMEOUT:
        print("[TTS] 在线合成超时，放弃")
        return None
    if not audio:
        print("[TTS] 在线合成为空")
        return None
    return audio


def _speak_offline(text):
    """pyttsx3（Windows SAPI）离线兜底。"""
    import pyttsx3
    engine = pyttsx3.init()
    try:
        for candidate in engine.getProperty("voices"):
            if "Chinese" in (candidate.name or "") or "Huihui" in (candidate.name or ""):
                engine.setProperty("voice", candidate.id)
                break
    except Exception:
        pass
    engine.say(text)
    engine.runAndWait()
    try:
        engine.stop()
    except Exception:
        pass


def _cache_path(text, voice, model=None):
    key = hashlib.sha1(("%s|%s|%s" % (model or TTS_MODEL, voice or DEFAULT_VOICE, text))
                       .encode("utf-8")).hexdigest()
    return os.path.join(_cache_dir(), key + ".wav")


def realtime_tts_speak(text, voice=None, api_key=None, rate=None):
    """播报一段文字；在线失败自动退离线。任何异常都不外抛。"""
    text = (text or "").strip()
    if not text:
        return

    cfg = _load_tts_settings()
    if not cfg.get("enabled", True):
        print("[TTS] 语音播报已在设置里关闭，跳过")
        return
    voice = voice or cfg.get("voice") or DEFAULT_VOICE
    model = cfg.get("model") or TTS_MODEL
    rate = rate if rate is not None else cfg.get("rate")

    # 悬浮球兼容分支：标志不存在时顺手把文本写出去（路径已绝对化，失败只记日志）
    try:
        if not os.path.exists(INPUT_DISABLE_FLAG):
            import json
            response_data = {
                "request_id": str(time.time()),
                "content": text + "...\n\n" + "当前请不要在输入框输入任何内容。",
                "timestamp": time.time(),
            }
            os.makedirs(os.path.dirname(OUTPUT_FILE), exist_ok=True)
            with open(OUTPUT_FILE, "w", encoding="utf-8") as handle:
                json.dump(response_data, handle, ensure_ascii=False)
    except Exception as exc:
        print("[TTS] 写输出文件失败（忽略）：%s" % exc)

    # 1) 在线：命中缓存直接放，否则合成后缓存
    try:
        path = _cache_path(text, voice, model)
        audio = None
        if os.path.exists(path) and os.path.getsize(path) > 0:
            with open(path, "rb") as handle:
                audio = handle.read()
        else:
            audio = _synth_online(text, voice, model, api_key)
            if audio:
                try:
                    with open(path, "wb") as handle:
                        handle.write(audio)
                except Exception:
                    pass
        parsed = _wav_pcm(audio) if audio else None
        if parsed:
            pcm, pcm_rate, channels, _bits = parsed
            _play_pcm(pcm, pcm_rate, channels)
            return
        if audio:
            print("[TTS] 在线返回的不是 wav，改用离线")
    except Exception as exc:
        print("[TTS] 在线播报失败：%s" % exc)

    # 2) 离线兜底
    try:
        _speak_offline(text)
        return
    except Exception as exc:
        print("[TTS] 离线播报失败：%s" % exc)

    print("[TTS] 本轮没有可用的播报方式")


if __name__ == "__main__":
    realtime_tts_speak("随时为您效劳，先生")
