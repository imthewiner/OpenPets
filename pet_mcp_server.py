# -*- coding: utf-8 -*-
"""DeskPet MCP stdio 桥：把 MCP 工具调用翻译成对桌宠控制面的 HTTP 请求。

独立进程，不导入 PyQt5/Live2D，也不直接读模型或 rsrs；只经 control.json 找到
桌宠的 host/port/token，再走 HTTP。stdout 只输出按行分隔的 JSON-RPC，日志写 stderr。
工具与协议逻辑都在 pet_mcp_core.py（与 streamable-http 端点共用）。

启动：
  python.exe pet_mcp_server.py
客户端（DSH/Qoder/opencode/Claude）以 stdio 方式挂载本脚本即可。
"""
from __future__ import print_function

import json
import sys

import pet_mcp_core as core


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        sys.stdin.reconfigure(encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass
    core.log("启动；control.json=%s" % core.control_file_path())
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError as exc:
            resp = core.error(None, -32700, "JSON 解析失败：%s" % exc)
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
            continue
        try:
            resp = core.handle(msg)
        except Exception as exc:
            core.log("handle 异常：%s" % exc)
            resp = core.error(msg.get("id"), -32603, "内部错误：%s" % exc)
        if resp is not None:
            sys.stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            sys.stdout.flush()
    core.log("stdin 关闭，退出")


if __name__ == "__main__":
    main()