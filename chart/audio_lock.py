# -*- coding: utf-8 -*-
"""PortAudio 全局互斥：同一时刻只让一个模块持有音频设备。

`pyaudio.PyAudio()` 与 `.terminate()` 会成对调用 PortAudio 的
`Pa_Initialize` / `Pa_Terminate`。语音识别（输入流）和语音播报（输出流）在不同
线程里同时开关设备时，Windows 上曾触发 `_portaudio.cp38-win_amd64.pyd` 的
0xc0000005（访问违例，Python 侧拦不住，进程直接消失）。

这把锁把"开设备 → 用 → 关设备"整段串起来。识别要等播报播完才能开始录音，
顺带也避免了"自己说话被自己录进去"。
"""
from __future__ import print_function

import threading

#: 可重入，避免同一线程重复获取时自锁。
AUDIO_LOCK = threading.RLock()
