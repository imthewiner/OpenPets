# -*- coding: utf-8 -*-
"""语音识别：阿里云百炼 paraformer 实时识别。

两个踩过的坑，这里都修掉了：

1. 模型下线。旧版用 `TranslationRecognizerRealtime(model="gummy-realtime-v1")`，
   服务端已返回 404 Model not exist，任务秒失败，一句都识别不出来。
   现在换成实测可用的 `paraformer-realtime-v2`（`Recognition`，16k 单声道 PCM）。

2. 闪退。旧版把 `mic` / `stream` 放在模块级全局，dashscope 的 asyncio 线程会在
   `Callback.on_close` 里 `stream.stop_stream()` / `mic.terminate()` 并把它们置 None；
   而录音线程还在 `stream.read(3200)` —— 读到已释放的 PortAudio 流，
   `_portaudio.cp38-win_amd64.pyd` 抛 0xc0000005，进程直接消失（Python 侧
   try/except 拦不住，所以日志里没有 traceback）。
   现在：一次识别一个 session，音频设备只在本线程 open/close，回调只写标志和
   文本，绝不碰设备。另外支持 cancel 事件，对话框一关就停止录音、立刻释放麦克风。

对外只暴露 `speech_to_text(cancel=None)`：返回识别文本，超时/无语音/出错返回 None。

识别模型与参数走 deskpet_settings 的 `asr` 段（右键菜单可改）：
model / api_key_env / sample_rate / silence_timeout / first_wait_timeout /
total_timeout / enabled。改完下次识别即生效，不用重启。
"""
from __future__ import print_function

import os
import threading
import time

import pyaudio
import dashscope
from dashscope.audio.asr import Recognition, RecognitionCallback
from dotenv import load_dotenv

try:
    from .audio_lock import AUDIO_LOCK
except ImportError:  # 直接按脚本跑
    from audio_lock import AUDIO_LOCK

load_dotenv(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".env"))

dashscope.api_key = os.getenv("ALIBABA_CLOUD_ACCESS_KEY_ID")

ASR_MODEL = "paraformer-realtime-v2"
SAMPLE_RATE = 16000
CHUNK = 3200                 # 0.1 秒 16bit 单声道
SILENCE_TIMEOUT = 1.2        # 说完后静音这么久就算一句结束
FIRST_WAIT_TIMEOUT = 20      # 一直没听到任何语音，最多等这么久
ASR_TOTAL_TIMEOUT = 60       # 单次识别总时长上限

# 菜单可选项：(模型名, 说明)。8k 模型自带窄带采样率约束。
ASR_MODELS = (
    ("paraformer-realtime-v2", "Paraformer v2（推荐，16k）"),
    ("paraformer-realtime-v1", "Paraformer v1（旧 Key 兼容）"),
    ("paraformer-realtime-8k-v2", "Paraformer v2 8k（窄带/电话）"),
)

DEFAULT_ASR = {
    "enabled": True,
    "model": ASR_MODEL,
    "api_key_env": "ALIBABA_CLOUD_ACCESS_KEY_ID",
    "sample_rate": SAMPLE_RATE,
    "silence_timeout": SILENCE_TIMEOUT,
    "first_wait_timeout": FIRST_WAIT_TIMEOUT,
    "total_timeout": ASR_TOTAL_TIMEOUT,
}


def _settings_module():
    """取 deskpet_settings；直接跑 chart/asr2.py 时把项目根目录补进 sys.path。"""
    try:
        import deskpet_settings
        return deskpet_settings
    except Exception:
        import sys
        base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        if base not in sys.path:
            sys.path.insert(0, base)
        import deskpet_settings
        return deskpet_settings


def load_asr_config(overrides=None):
    """内置默认 → 仓库配置 → 用户配置 → 调用方覆盖。读不到就用默认，不抛异常。"""
    cfg = dict(DEFAULT_ASR)
    try:
        cfg.update(_settings_module().section("asr"))
    except Exception as exc:
        print("[ASR] 配置读取失败，用内置默认：%s" % exc)
    if isinstance(overrides, dict):
        cfg.update(overrides)
    return cfg


def resolve_api_key(cfg=None):
    """按 api_key_env 取 Key，再退常见变量名；都没有返回空串。"""
    cfg = cfg or DEFAULT_ASR
    names = [cfg.get("api_key_env"), "ALIBABA_CLOUD_ACCESS_KEY_ID", "DASHSCOPE_API_KEY"]
    for name in names:
        if not name:
            continue
        value = os.getenv(str(name))
        if value:
            return value
    return ""


def asr_ready(cfg=None):
    """菜单/状态用：能否识别 = 开关开 + Key 有 + dashscope 可用。"""
    cfg = load_asr_config(cfg)
    if not cfg.get("enabled", True):
        return False, "已关闭"
    if not resolve_api_key(cfg):
        return False, "未配置 %s" % (cfg.get("api_key_env") or "ALIBABA_CLOUD_ACCESS_KEY_ID")
    try:
        import dashscope  # noqa: F401
    except Exception as exc:
        return False, "dashscope 不可用：%s" % exc
    return True, "%s 就绪" % (cfg.get("model") or ASR_MODEL)



class _Session(object):
    """一次识别的状态；回调线程只碰这里，不碰音频设备。"""

    def __init__(self):
        self.texts = []              # [(sentence_id, text)]
        self.last_voice = 0.0
        self.error = None
        self.closed = False
        self._lock = threading.Lock()

    def add(self, sentence):
        try:
            sid = sentence.get("sentence_id")
            text = (sentence.get("text") or "").strip()
        except Exception:
            return
        if not text:
            return
        with self._lock:
            # sentence_id 会随识别推进重复出现（中间结果），按 id 覆盖
            self.texts = [item for item in self.texts if item[0] != sid]
            self.texts.append((sid, text))
            self.last_voice = time.time()

    def result(self):
        with self._lock:
            return "".join(text for _, text in sorted(self.texts, key=lambda kv: kv[0]))


class _Callback(RecognitionCallback):
    def __init__(self, session):
        self.session = session

    def on_open(self):
        print("[ASR] 连接已建立")

    def on_close(self):
        self.session.closed = True
        print("[ASR] 连接已关闭")

    def on_event(self, result):
        try:
            sentence = result.get_sentence()
        except Exception:
            return
        if sentence:
            self.session.add(sentence)

    def on_complete(self):
        self.session.closed = True

    def on_error(self, error):
        self.session.error = str(error)
        print("[ASR] 服务端错误：%s" % error)


def speech_to_text(cancel=None, config=None):
    """录一段话并识别。cancel 是 threading.Event，置位即停止；config 覆盖 asr 段。"""
    cfg = load_asr_config(config)
    if not cfg.get("enabled", True):
        print("[ASR] 语音识别已在设置里关闭，跳过")
        return None
    api_key = resolve_api_key(cfg)
    if not api_key:
        print("[ASR] 未配置 %s，跳过语音识别" % (cfg.get("api_key_env") or "ALIBABA_CLOUD_ACCESS_KEY_ID"))
        return None
    dashscope.api_key = api_key

    model = str(cfg.get("model") or ASR_MODEL)
    sample_rate = int(cfg.get("sample_rate") or SAMPLE_RATE)
    if "8k" in model:
        sample_rate = 8000
    silence_timeout = float(cfg.get("silence_timeout") or SILENCE_TIMEOUT)
    first_wait = float(cfg.get("first_wait_timeout") or FIRST_WAIT_TIMEOUT)
    total_timeout = float(cfg.get("total_timeout") or ASR_TOTAL_TIMEOUT)

    session = _Session()
    recognizer = Recognition(
        model=model, format="pcm", sample_rate=sample_rate,
        semantic_punctuation_enabled=False, callback=_Callback(session))
    mic = None
    stream = None
    started = False
    # 和播报互斥：同一时刻只让一个线程开关 PortAudio 设备
    AUDIO_LOCK.acquire()
    try:
        mic = pyaudio.PyAudio()
        stream = mic.open(format=pyaudio.paInt16, channels=1, rate=sample_rate,
                          input=True, frames_per_buffer=CHUNK)
        recognizer.start()
        started = True
        print("[ASR] 使用模型 %s（%dHz）" % (model, sample_rate))
        print("开始录音：直接说话，或者手动输入文字")
        start = time.time()
        while True:
            if cancel is not None and cancel.is_set():
                print("[ASR] 已取消")
                break
            if session.error:
                break
            if session.closed:
                print("[ASR] 连接提前结束")
                break
            if time.time() - start > total_timeout:
                print("[ASR] 超过 %d 秒，停止录音" % int(total_timeout))
                break
            data = stream.read(CHUNK, exception_on_overflow=False)
            try:
                recognizer.send_audio_frame(data)
            except Exception as exc:
                print("[ASR] 发送音频失败：%s" % exc)
                break
            heard = session.result()
            if heard and (time.time() - session.last_voice) > silence_timeout:
                print("[ASR] 检测到停顿，结束录音")
                break
            if not heard and (time.time() - start) > first_wait:
                print("[ASR] %d 秒没有听到语音，结束录音" % int(first_wait))
                break
        final = session.result()
        print("[ASR] 识别结果：%s" % (final or "（空）"))
        return final or None
    except Exception as exc:
        print("[ASR] 识别失败：%s" % exc)
        return session.result() or None
    finally:
        # 音频设备只在本线程收尾；回调线程不会被叫来关流
        if started:
            try:
                recognizer.stop()
            except Exception:
                pass
        if stream is not None:
            try:
                stream.stop_stream()
            except Exception:
                pass
            try:
                stream.close()
            except Exception:
                pass
        if mic is not None:
            try:
                mic.terminate()
            except Exception:
                pass
        try:
            AUDIO_LOCK.release()
        except RuntimeError:
            pass


if __name__ == "__main__":
    print("-" * 60)
    print(speech_to_text())
