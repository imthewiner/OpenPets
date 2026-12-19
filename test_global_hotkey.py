import keyboard
import time

print("测试全局快捷键功能")
print("按下 Ctrl+Shift+Space 测试快捷键")
print("按下 ESC 退出测试")

def on_hotkey():
    print("检测到 Ctrl+Shift+Space 快捷键！")

# 注册全局快捷键
keyboard.add_hotkey('ctrl+shift+space', on_hotkey)

# 等待ESC键退出
keyboard.wait('esc')

print("测试结束")