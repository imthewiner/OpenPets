"""
chat.py

协调 asr2 -> qwen -> tts 三个模块的简单脚本：
 1) 从麦克风录音并调用 asr2.speech_to_text() 获取文字
 2) 将文字发给 qwen.chat_with_qwen(...) 获得回复
 3) 用 tts.realtime_tts_speak(...) 播放回复

使用说明：
 - 请确保环境变量 ALIBABA_CLOUD_ACCESS_KEY_ID 已设置（asr2/tts 依赖）
 - 为 qwen API 提供环境变量 QWEN_API_KEY，或运行时输入
 - 在 Windows PowerShell 中运行： python .\chat.py
"""
import os
import time
import sys

try:
    # 本项目中已有的模块，直接导入（与工作目录同级）
    import asr2
    import qwen
    import tts
except Exception as e:
    print(f"导入模块失败，请检查文件位置：{e}")
    raise


def get_qwen_api_key():
    """优先从环境变量读取 QWEN_API_KEY，否则交互式输入"""
    key = os.getenv("ALIBABA_CLOUD_ACCESS_KEY_ID")
    if key:
        return key
    try:
        # 非交互式环境下 input 可能阻塞；但通常用户在终端运行，这里做提示
        key = input("请输入 QWEN API Key（回车使用环境变量 QWEN_API_KEY）：").strip()
        if key:
            return key
    except Exception:
        pass
    return None


def main():
    print("启动语音对话（按 Ctrl+C 退出）")

    # 检查 ALIBABA_CLOUD_ACCESS_KEY_ID（asr2/tts 使用）
    ali_key = os.getenv("ALIBABA_CLOUD_ACCESS_KEY_ID")
    if not ali_key:
        print("警告：环境变量 ALIBABA_CLOUD_ACCESS_KEY_ID 未设置，asr2/tts 可能无法工作。请在运行前设置。")

    api_key = get_qwen_api_key()
    if not api_key:
        print("未提供 QWEN API Key，qwen.chat 可能无法调用。继续将尝试运行但可能返回错误。")

    # 对话历史，传给 qwen.chat_with_qwen 保持上下文
    conversation_history = []

    try:
        while True:
            print("\n请开始说话（等待识别结果...），或说 '退出' 来结束：")
            user_text = None
            try:
                user_text = asr2.speech_to_text()
            except Exception as e:
                print(f"调用 asr2.speech_to_text() 出错: {e}")
                # 等待片刻后重试
                time.sleep(1)
                continue

            # 处理返回
            if user_text is None:
                print("未检测到语音或识别返回为空，重试...")
                continue

            user_text = user_text.strip()
            if not user_text:
                print("识别到空文本，重试...")
                continue

            print(f"识别到：{user_text}")

            # 用户说退出词则结束
            if user_text.lower() in ("退出", "quit", "exit"):
                print("收到退出命令，结束程序")
                break

            # 调用 qwen
            try:
                reply, conversation_history = qwen.chat_with_qwen(api_key, user_text, history=conversation_history)
            except Exception as e:
                reply = f"调用 qwen 出错: {e}"

            print(f"Qwen 回复：{reply}")

            # 播放回复
            try:
                tts.realtime_tts_speak(reply)
            except Exception as e:
                print(f"调用 tts.realtime_tts_speak() 出错: {e}")

            # 短暂间隔，避免立刻进入下一轮（可按需调整或移除）
            time.sleep(0.2)

    except KeyboardInterrupt:
        print("\n用户中断，程序结束")
    except Exception as e:
        print(f"发生未处理的异常: {e}")
    finally:
        print("退出。")


if __name__ == "__main__":
    main()