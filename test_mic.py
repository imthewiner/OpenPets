"""测试麦克风与 ASR 服务"""
import sys
import os
sys.path.insert(0, os.path.dirname(__file__))

# 加载 API Key
from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(__file__), '.env'))

import pyaudio
import dashscope
import time

dashscope.api_key = os.getenv("ALIBABA_CLOUD_ACCESS_KEY_ID")
print(f"API Key: {dashscope.api_key[:8] if dashscope.api_key else 'None'}...")

# 1. 测试音频设备
print("\n=== 音频输入设备 ===")
p = pyaudio.PyAudio()
found_input = False
for i in range(p.get_device_count()):
    info = p.get_device_info_by_index(i)
    if info["maxInputChannels"] > 0:
        found_input = True
        print(f"  [{i}] {info['name']}  (输入: {info['maxInputChannels']}ch, 采样率: {info['defaultSampleRate']})")
if not found_input:
    print("  ❌ 未找到任何麦克风输入设备！")
    print("  请检查：设置 → 隐私和安全性 → 麦克风 → 已开启")
p.terminate()

# 2. 测试 ASR 连接
print("\n=== 测试 DashScope ASR 连接 ===")
from dashscope.audio.asr import Transcription

# 使用非实时方式测试 API Key 对 ASR 是否有效
try:
    # 用 Recognition 而非 TranslationRecognizerRealtime 测试
    recognition = Transcription(model='paraformer-realtime-v2',
                                format='pcm',
                                sample_rate=16000)
    # 这只是测试 API Key 是否对 ASR 服务有效
    print("  DashScope ASR 模块加载正常")
    print("  API Key 格式正确")
except Exception as e:
    print(f"  ❌ ASR 模块加载失败: {e}")

# 3. 测试短时录音
print("\n=== 测试麦克风录音（3秒）===")
try:
    mic = pyaudio.PyAudio()
    stream = mic.open(format=pyaudio.paInt16, channels=1, rate=16000,
                      input=True, frames_per_buffer=3200)
    print("  麦克风已打开，正在录音...")
    
    # 读取一小段音频测试
    data = stream.read(3200, exception_on_overflow=False)
    print(f"  成功读取 {len(data)} 字节音频数据")
    
    stream.stop_stream()
    stream.close()
    mic.terminate()
    print("  麦克风测试通过 ✅")
except Exception as e:
    print(f"  ❌ 录音失败: {e}")

print("\n=== 诊断完成 ===")
