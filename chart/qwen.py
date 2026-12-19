import os
import requests
import json


# 全局超时：连接 10s，读取 60s。避免网络不通/服务端慢时请求无限阻塞导致"卡死"。
REQUEST_TIMEOUT = (10, 60)


def chat_with_qwen(api_key, message, model="qwen-plus", history=None, system=None,
                   temperature=None, max_tokens=None):
    """
    与Qwen进行对话

    参数:
    api_key: 你的API Key
    message: 用户输入的消息
    model: 使用的模型，默认为qwen-plus
    history: 对话历史，格式为列表
    system: 本轮临时 system 提示（人设+记忆线索）。只在本次请求生效，
            不写回 history，避免越聊越长。
    temperature / max_tokens: 可选生成参数；max_tokens 用来压住长篇大论。

    返回: (reply, history)。出错时 reply 为错误提示字符串，history 原样返回。
    """

    # API端点
    url = "https://dashscope.aliyuncs.com/api/v1/services/aigc/text-generation/generation"

    # 请求头
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}"
    }

    # 构建本轮消息：历史 + 临时 system + 当前消息（history 本身不被污染）
    if history is None:
        history = []
    messages = list(history)
    if system:
        messages.insert(0, {"role": "system", "content": str(system)})
    messages.append({"role": "user", "content": message})

    parameters = {"result_format": "message"}
    if temperature is not None:
        parameters["temperature"] = float(temperature)
    if max_tokens is not None:
        parameters["max_tokens"] = int(max_tokens)

    # 请求数据
    data = {
        "model": model,
        "input": {
            "messages": messages
        },
        "parameters": parameters
    }

    try:
        # 发送请求（加超时，避免网络不通时无限阻塞）
        response = requests.post(url, headers=headers, json=data, timeout=REQUEST_TIMEOUT)
        response.raise_for_status()

        # 解析响应
        result = response.json()

        if "output" in result and "choices" in result["output"]:
            assistant_reply = result["output"]["choices"][0]["message"]["content"]

            # 成功之后才把这一轮写进长期历史
            history.append({"role": "user", "content": message})
            history.append({"role": "assistant", "content": assistant_reply})

            return assistant_reply, history
        else:
            return "抱歉，没有收到有效的回复", history

    except requests.exceptions.Timeout:
        err = "请求超时：网络不通或 Qwen 服务端响应过慢，请检查网络后重试。"
        print("[Qwen] " + err)
        return err, history
    except requests.exceptions.ProxyError as e:
        err = "代理不可用：HTTP(S)_PROXY 指向的本地代理没在监听，请开启代理客户端，或把该域名加进 NO_PROXY"
        print("[Qwen] " + err + " | " + str(e))
        return err, history
    except requests.exceptions.RequestException as e:
        err = "请求错误: %s" % e
        print("[Qwen] " + err)
        return err, history
    except Exception as e:
        err = "发生错误: %s" % e
        print("[Qwen] " + err)
        return err, history


def main():
    # 在这里输入你的API Key
    API_KEY = os.getenv("ALIBABA_CLOUD_ACCESS_KEY_ID") or os.getenv("DASHSCOPE_API_KEY") or ""
    if not API_KEY:
        print("请先设置环境变量 ALIBABA_CLOUD_ACCESS_KEY_ID 或 DASHSCOPE_API_KEY")
        return

    print("欢迎使用Qwen聊天程序！")
    print("输入 'quit' 或 '退出' 来结束对话")
    print("-" * 50)

    # 存储对话历史
    conversation_history = []

    while True:
        # 获取用户输入
        user_input = input("你: ").strip()

        # 检查是否退出
        if user_input.lower() in ['quit', '退出', 'exit']:
            print("再见！")
            break

        if not user_input:
            print("请输入有效内容")
            continue

        # 调用Qwen API
        reply, conversation_history = chat_with_qwen(API_KEY, user_input, history=conversation_history)

        # 显示回复
        print(f"Qwen: {reply}")
        print("-" * 50)

if __name__ == "__main__":
    main()
