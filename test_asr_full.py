"""完整 ASR 测试：模拟 speech_to_text 流程"""
import sys, os, time
sys.path.insert(0, os.path.dirname(__file__))
from dotenv import load_dotenv
load_dotenv(os.path.join(os.path.dirname(__file__), '.env'))

import dashscope
import pyaudio
dashscope.api_key = os.getenv("ALIBABA_CLOUD_ACCESS_KEY_ID")
print(f"API Key: {dashscope.api_key[:8] if dashscope.api_key else 'None'}...")

from dashscope.audio.asr import TranslationRecognizerRealtime, TranslationRecognizerCallback

class TestCallback(TranslationRecognizerCallback):
    def __init__(self):
        self.sentences = {}
        self.last_time = 0
        self.start_time = 0
        
    def on_open(self):
        print("[CB] on_open - 连接已建立")
        self.start_time = time.time()
        
    def on_close(self):
        print("[CB] on_close - 连接已关闭")
        
    def on_event(self, request_id, transcription_result, translation_result, usage):
        if transcription_result:
            sid = transcription_result.sentence_id
            text = transcription_result.text.strip()
            print(f"[CB] 识别结果 [sentence {sid}]: {text}")
            self.sentences[sid] = text
            self.last_time = time.time()
        
    def on_error(self, error):
        print(f"[CB] ❌ 服务端错误: {error}")

print("\n1. 初始化 ASR...")
cb = TestCallback()
translator = TranslationRecognizerRealtime(
    model="gummy-realtime-v1",
    format="pcm",
    sample_rate=16000,
    transcription_enabled=True,
    translation_enabled=False,
    callback=cb,
)

print("2. 打开麦克风...")
mic = pyaudio.PyAudio()
try:
    stream = mic.open(
        format=pyaudio.paInt16,
        channels=1,
        rate=16000,
        input=True,
        frames_per_buffer=3200,
    )
    print("   麦克风已开启 ✅")
except Exception as e:
    print(f"   ❌ 麦克风打开失败: {e}")
    mic.terminate()
    sys.exit(1)

print("3. 启动 ASR 连接...")
translator.start()
print("   已启动 ✅")
time.sleep(0.5)  # 等连接稳定

print("4. 开始录音并发送音频（请说话，5秒后自动停止）...")
deadline = time.time() + 5
sent_any = False
try:
    while time.time() < deadline:
        data = stream.read(3200, exception_on_overflow=False)
        if translator._running:
            translator.send_audio_frame(data)
            if not sent_any:
                sent_any = True
                print("   已开始发送音频数据...")
        else:
            print("   ⚠ translator 已停止，退出循环")
            break
except Exception as e:
    print(f"   发送音频出错: {e}")

print(f"\n5. 结果汇总:")
print(f"   收到 {len(cb.sentences)} 条识别结果")
if cb.sentences:
    for sid, text in sorted(cb.sentences.items()):
        print(f"   [{sid}] {text}")
else:
    print("   ❌ 未识别到任何语音")

# 清理
if translator._running:
    translator.stop()
stream.stop_stream()
stream.close()
mic.terminate()
print("\n6. 已清理 ✅")
