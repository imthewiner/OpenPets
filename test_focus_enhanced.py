#!/usr/bin/env python3
"""
增强测试脚本：验证对话框的焦点和置顶功能
"""

import sys
import os
import time
import threading

# 添加当前目录到Python路径
sys.path.insert(0, os.path.dirname(__file__))

def test_focus_and_foreground():
    """测试焦点和前台功能"""
    print("增强测试：对话框焦点和置顶功能")
    print("=" * 40)
    print("测试步骤：")
    print("1. 确保deskpet1.1.py正在运行（需要管理员权限）")
    print("2. 切换到其他应用程序（如记事本）")
    print("3. 按下Ctrl+Shift+Space快捷键")
    print("4. 检查以下功能：")
    print("   - 对话框是否出现在所有窗口之上")
    print("   - 对话框是否自动获得焦点")
    print("   - 键盘输入是否直接输入到对话框中")
    print("   - 再次按下Ctrl+Shift+Space是否隐藏对话框")
    print("\n预期结果：")
    print("- 对话框应该在所有应用程序之上显示")
    print("- 对话框应该自动获得输入焦点")
    print("- 键盘输入应该直接进入对话框的文本区域")
    print("- 再次按下快捷键应该隐藏对话框")
    
    # 等待用户测试
    input("\n按Enter键开始测试...")

def check_system_compatibility():
    """检查系统兼容性"""
    print("系统兼容性检查：")
    print(f"操作系统: {sys.platform}")
    print(f"Python版本: {sys.version}")
    
    if sys.platform.startswith('win'):
        print("✓ Windows系统，支持增强的窗口管理")
    else:
        print("⚠ 非Windows系统，部分功能可能受限")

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

def print_troubleshooting():
    """打印故障排除指南"""
    print("\n故障排除指南：")
    print("如果功能不正常，请检查以下几点：")
    print("1. 确保以管理员权限运行 deskpet1.1.py")
    print("2. 确保 keyboard 库已正确安装")
    print("3. 检查 Windows 防病毒软件是否阻止了全局快捷键")
    print("4. 确保没有其他程序占用了 Ctrl+Shift+Space 快捷键")
    print("5. 尝试重启应用程序")

if __name__ == "__main__":
    print("DeskPet 焦点和置顶功能增强测试脚本")
    print("=" * 50)
    
    # 检查系统兼容性
    check_system_compatibility()
    
    # 检查依赖
    if not check_dependencies():
        sys.exit(1)
        
    # 打印故障排除指南
    print_troubleshooting()
        
    # 运行测试
    test_focus_and_foreground()
    
    print("\n测试完成！请按照说明进行功能验证。")