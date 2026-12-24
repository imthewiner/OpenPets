# -*- mode: python ; coding: utf-8 -*-
"""
OpenPets 打包配置（PyInstaller onedir）

为什么用 onedir 而不是 onefile：
  1) 桌宠启动快，onefile 每次解压 60MB 模型要几秒；
  2) 增量更新只需要替换变动的文件，不用重下整个包；
  3) Live2D 的 native dll 在 onefile 下容易被杀软误报。

运行：pyinstaller openpets.spec --noconfirm
产物：dist/OpenPets/OpenPets.exe
"""
import os
import sys
from PyInstaller.utils.hooks import collect_all, collect_submodules

# SPECPATH 本身就已经是 spec 所在目录，不要再 dirname 一次
PROJ = os.path.abspath(SPECPATH)

datas = [
    (os.path.join(PROJ, 'Resources'), 'Resources'),
    (os.path.join(PROJ, 'config'), 'config'),
]
for extra in ('.env.example', '.env', 'version.json', 'pet_starmem_bridge.mjs'):
    p = os.path.join(PROJ, extra)
    if os.path.exists(p):
        datas.append((p, '.'))

hiddenimports = [
    'live2d', 'live2d.v2', 'live2d.v3', 'live2d.utils',
    'PyQt5.sip', 'OpenGL', 'OpenGL.GL', 'OpenGL.platform',
    'keyboard', 'pyttsx3', 'edge_tts', 'dashscope', 'pyaudio',
    'chart', 'chart.asr2', 'chart.qwen', 'chart.tts', 'chart.audio_lock',
    'pet_model', 'pet_ai', 'pet_tools', 'pet_mcp_core', 'pet_starmem', 'pet_sync_engine',
    'deskpet_control', 'deskpet_settings', 'deskpet_shell', 'deskpet_voice',
    'deskpet_hotkeys',
    'PIL', 'numpy',
]
hiddenimports += collect_submodules('chart')

# live2d 的 dll / 资源要一起收
for pkg in ('live2d', 'OpenGL'):
    d, b, h = collect_all(pkg)
    datas += d
    binaries = b
    hiddenimports += h
    globals().setdefault('_extra_binaries', []).extend(b)

a = Analysis(
    [os.path.join(PROJ, 'deskpet1.2.py')],
    pathex=[PROJ],
    binaries=globals().get('_extra_binaries', []),
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    runtime_hooks=[],
    excludes=['tkinter', 'matplotlib', 'scipy', 'pandas', 'IPython', 'pytest'],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='OpenPets',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    icon=(os.path.join(PROJ, 'Resources', 'openpets.ico')
          if os.path.exists(os.path.join(PROJ, 'Resources', 'openpets.ico'))
          else (os.path.join(PROJ, 'Resources', 'v3', 'icon.ico')
                if os.path.exists(os.path.join(PROJ, 'Resources', 'v3', 'icon.ico')) else None)),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name='OpenPets',
)
