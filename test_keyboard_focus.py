#!/usr/bin/env python3
"""
测试脚本：验证对话框的键盘焦点功能
"""

import sys
import os
import time
import threading

# 添加当前目录到Python路径
sys.path.insert(0, os.path.dirname(__file__))

def test_shortcut_functionality():
    """测试快捷键功能"""
    print("测试快捷键功能...")
    print("1. 确保deskpet1.1.py正在运行")
    print("2. 按下Ctrl+Shift+Space快捷键")
    print("3. 检查对话框是否出现并自动获得焦点")
    print("4. 尝试直接输入文本，验证是否能直接输入到对话框中")
    print("5. 按下Ctrl+Enter确认输入或Escape取消")
    print("6. 再次按下Ctrl+Shift+Space，检查对话框是否隐藏")
    
    # 等待用户测试
    input("\n按Enter键继续...")

def check_dependencies():
    """检查必要的依赖"""
    try:
        import PyQt5
        print("✓ PyQt5 已安装")
    except ImportError:
        print("✗ PyQt5 未安装，请安装：pip install PyQt5")
        return False
        
    try:
        import keyboard
        print("✓ keyboard 库已安装")
    except ImportError:
        print("✗ keyboard 库未安装，请安装：pip install keyboard")
        return False
        
    try:
        import live2d
        print("✓ live2d 库已安装")
    except ImportError:
        print("✗ live2d 库未安装，请检查安装")
        return False
        
    return True

if __name__ == "__main__":
    print("DeskPet 快捷键功能测试脚本")
    print("=" * 40)
    
    # 检查依赖
    if not check_dependencies():
        sys.exit(1)
        
    # 运行测试
    test_shortcut_functionality()
    
    print("\n测试完成！")