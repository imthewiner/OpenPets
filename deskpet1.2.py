import sys
import os
import io
import json
import math
import time
import datetime
import traceback
from PyQt5.QtWidgets import (QApplication, QOpenGLWidget, QPushButton, QVBoxLayout, QWidget,
                             QDialog, QTextEdit, QLineEdit, QLabel, QHBoxLayout, QMenu, QAction,
                             QInputDialog, QSystemTrayIcon, QStyle)
from PyQt5.QtCore import Qt, QCoreApplication, QEvent, QTimer, QPoint, QPointF, QRect, QThread, pyqtSignal
from PyQt5.QtGui import (QCursor, QFont, QPainter, QPen, QColor, QBrush, QMouseEvent,
                         QTextLayout, QTextOption, QIcon)
import live2d.v3 as live2d
import keyboard
import threading

# ---- 自动更新：以 --openpets-apply-update 启动时，只做"退出后替换 + 重启"，不加载界面 ----
if "--openpets-apply-update" in sys.argv:
    try:
        import updater as _updater
        raise SystemExit(_updater.apply_from_argv())
    except SystemExit:
        raise
    except Exception as _upd_exc:
        print("更新替换失败：%s" % _upd_exc)
        raise SystemExit(1)

# ---- 自动更新：以 --openpets-update-now 启动时，前台检查+下载，退出后由替换进程覆盖 ----
if "--openpets-update-now" in sys.argv:
    try:
        import updater as _updater_now
        raise SystemExit(_updater_now.update_now())
    except SystemExit:
        raise
    except Exception as _upd_exc:
        print("更新失败：%s" % _upd_exc)
        raise SystemExit(1)

try:
    # 本项目中已有的模块，直接导入（与工作目录同级）
    import chart.asr2 as asr2
    import chart.qwen as qwen
    import chart.tts as tts
except Exception as e:
    print(f"导入模块失败，请检查文件位置：{e}")
    raise

import pet_model
import pet_ai
import pet_tools
import deskpet_hotkeys
try:
    import deskpet_shell
except Exception as _shell_exc:  # 外壳只加"穿透/自适应"，缺了也照常跑
    deskpet_shell = None
    print("窗口外壳不可用：%s" % _shell_exc)
# 设置资源目录路径，指向Hiyori模型
CUBISM_SAMPLES_DIR = os.path.join(os.path.dirname(__file__), "Resources", "v3")

# 皮肤目录：默认用大肥鱼（DeepSeek-chan），换皮只需改这里或设环境变量 DESKPET_MODEL
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
SKIN_DIR = os.path.join(BASE_DIR, "Resources", "DeepSeekChan")
DEEPSEEK_CHAN_JSON = os.path.join(SKIN_DIR, "大肥鱼.model3.json")
HIYORI_JSON = os.path.join(BASE_DIR, "Resources", "v3", "Hiyori", "Hiyori.model3.json")


def app_icon_path():
    """应用与托盘图标：优先 Resources/openpets.ico，其次 png。"""
    for name in ("openpets.ico", "openpets.png"):
        path = os.path.join(BASE_DIR, "Resources", name)
        if os.path.exists(path):
            return path
    return ""


def load_app_icon():
    path = app_icon_path()
    if not path:
        return QIcon()
    icon = QIcon(path)
    return icon if not icon.isNull() else QIcon()


def _force_foreground_window(hwnd):
    """Windows：把对话框拉到最前并抢回键盘焦点（全局热键从后台唤起时用）。"""
    if not sys.platform.startswith("win") or not hwnd:
        return False
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        user32.GetForegroundWindow.restype = wintypes.HWND
        user32.GetWindowThreadProcessId.argtypes = [
            wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
        user32.GetWindowThreadProcessId.restype = wintypes.DWORD
        user32.AttachThreadInput.argtypes = [
            wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
        user32.AttachThreadInput.restype = wintypes.BOOL
        user32.SetWindowPos.argtypes = [
            wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, ctypes.c_int, wintypes.UINT]
        user32.SetWindowPos.restype = wintypes.BOOL
        user32.SetForegroundWindow.argtypes = [wintypes.HWND]
        user32.SetForegroundWindow.restype = wintypes.BOOL
        user32.BringWindowToTop.argtypes = [wintypes.HWND]
        user32.BringWindowToTop.restype = wintypes.BOOL
        user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.ShowWindow.restype = wintypes.BOOL

        target = wintypes.HWND(int(hwnd))
        foreground = user32.GetForegroundWindow()
        current_tid = kernel32.GetCurrentThreadId()
        fg_tid = user32.GetWindowThreadProcessId(foreground, None) if foreground else 0
        target_tid = user32.GetWindowThreadProcessId(target, None)
        attached = []
        for tid in (fg_tid, target_tid):
            if tid and tid != current_tid and tid not in attached:
                if user32.AttachThreadInput(current_tid, tid, True):
                    attached.append(tid)
        try:
            hwnd_topmost = wintypes.HWND(-1)
            flags = 0x0001 | 0x0002 | 0x0040  # SWP_NOSIZE | SWP_NOMOVE | SWP_SHOWWINDOW
            user32.SetWindowPos(target, hwnd_topmost, 0, 0, 0, 0, flags)
            user32.ShowWindow(target, 5)  # SW_SHOW
            user32.BringWindowToTop(target)
            return bool(user32.SetForegroundWindow(target))
        finally:
            for tid in attached:
                user32.AttachThreadInput(current_tid, tid, False)
    except Exception as exc:
        print("[快捷键] 窗口置前失败（忽略）：%s" % exc)
        return False


def _saved_skin_id():
    try:
        import deskpet_settings
        return str((deskpet_settings.section("appearance") or {}).get("skin") or "").strip()
    except Exception:
        return ""


def _saved_skin_path():
    skin_id = _saved_skin_id()
    if not skin_id:
        return None
    try:
        info = pet_model.SkinCatalog().find(skin_id)
        if info is not None and info.supported and os.path.exists(info.path):
            return info.path
    except Exception as exc:
        print("[皮肤] 读取已保存皮肤失败：%s" % exc)
    return None


def resolve_model_path(argv=None):
    """优先级：--model 参数 > 环境变量 DESKPET_MODEL > 已保存皮肤 > 大肥鱼 > Hiyori。"""
    argv = sys.argv if argv is None else argv
    for i, arg in enumerate(argv):
        if arg == "--model" and i + 1 < len(argv):
            return os.path.abspath(argv[i + 1])
        if arg.startswith("--model="):
            return os.path.abspath(arg.split("=", 1)[1])
    env = os.getenv("DESKPET_MODEL")
    if env:
        return os.path.abspath(env)
    saved = _saved_skin_path()
    if saved:
        return saved
    return DEEPSEEK_CHAN_JSON if os.path.exists(DEEPSEEK_CHAN_JSON) else HIYORI_JSON


DEFAULT_MODEL_JSON = resolve_model_path()

# 窗口外壳（deskpet_shell）：透明处点击穿透、窗口随体型自适应
SHELL_PADDING = 3          # 窗口比模型实体像素多留的边距（像素）
FIT_DELAY_MS = 1200        # 切换开关后等过渡动作播完再适配窗口
SHELL_DEBUG = "--shell-debug" in sys.argv   # 打印鼠标与外壳状态（排查穿透用）

LOG_PATH = os.path.join(BASE_DIR, "deskpet1.2.log")

# ---------------------------------------------------------------- 对话人设
# 桌宠的固定人设：只讲"怎么说话"，不放任何记忆内容。记忆线索按轮临时注入。
PET_NAME = "大肥鱼"
PERSONA_PROMPT = (
    "你叫大肥鱼，是住在用户 Windows 桌面上的一只小桌宠，不是客服、不是通用助手。"
    "说话像闲聊，不像写文章：一般一到两句话，控制在 40 个字左右；不分点、不列表、不用 Markdown、不堆 emoji。"
    "语气轻松、亲近，可以撒娇、吐槽、闹点小脾气，但不浮夸、不排比、不感叹号连发。"
    "不要每句都问“需要我帮你吗”，也不要主动推销功能。"
    "做不到的事别假装做到了，直说不会，或者给个大概方向就好。"
    "被问到记得什么，只凭这次对话里真实出现过的内容回答；拿不准就说记不清，别编。"
    "永远不要提“记忆库”“存档”“记录”“系统提示”“模型”“API”“上下文”这类词，你只是在聊天。"
)

# 跨次启动保留最近若干轮，重启之后还接得上话
HISTORY_MAX_MESSAGES = 24


def chat_history_path():
    """对话历史落盘位置；DESKPET_HISTORY 可覆盖（测试用）。"""
    override = os.environ.get("DESKPET_HISTORY")
    if override:
        return override
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(base, "DeskPet", "chat_history.json")


def _as_float(value, default):
    """配置里的值可能是字符串/None/脏值；转 float 失败就回默认。"""
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(default)


class _TeeStream(object):
    """把 stdout/stderr 同时写到控制台和日志文件（pyw 无控制台时只写文件）。"""

    def __init__(self, stream, path):
        self.stream = stream
        self.file = io.open(path, "a", encoding="utf-8", buffering=1)

    def write(self, data):
        if self.stream is not None:
            try:
                self.stream.write(data)
            except Exception:
                pass
        try:
            self.file.write(data)
        except Exception:
            pass

    def flush(self):
        if self.stream is not None:
            try:
                self.stream.flush()
            except Exception:
                pass
        try:
            self.file.flush()
        except Exception:
            pass


# ---------------------------------------------------------------- 单实例守卫
_INSTANCE_MUTEX = None


def acquire_single_instance():
    """同一登录会话只允许一只桌宠；--smoke / --list-models 自检可并存。"""
    global _INSTANCE_MUTEX
    if os.name != "nt":
        return True
    if "--smoke" in sys.argv or "--list-models" in sys.argv or "--allow-multi" in sys.argv:
        return True
    try:
        import ctypes
        from ctypes import wintypes
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
        kernel32.CreateMutexW.restype = wintypes.HANDLE
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL
        handle = kernel32.CreateMutexW(None, False, "Local\\DeskPet1.2_Instance")
        if not handle:
            return True
        if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            kernel32.CloseHandle(handle)
            return False
        _INSTANCE_MUTEX = handle
        return True
    except Exception as exc:
        print("[单实例] 守卫不可用，继续启动：%s" % exc)
        return True


def setup_logging():
    """每次启动把输出落到 deskpet1.2.log，双击启动失败时也能查原因。"""
    sys.stdout = _TeeStream(sys.stdout, LOG_PATH)
    sys.stderr = _TeeStream(sys.stderr, LOG_PATH)
    print("\n" + "=" * 60)
    print("[启动] %s" % datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    print("[启动] python = %s" % sys.executable)
    print("[启动] cwd = %s" % os.getcwd())
    print("[启动] model = %s" % DEFAULT_MODEL_JSON)

class SpeechBubbleWindow(QLabel):
    """会话气泡：文字自动换行，气泡大小按内容算，圆角 + 内边距。"""

    MAX_WIDTH = 360          # 气泡最大宽度（含内边距）
    MIN_WIDTH = 64
    PADDING_X = 14
    PADDING_Y = 10
    RADIUS = 14

    def __init__(self, text, parent=None):
        super().__init__("", parent)
        self._raw_text = ""
        self._text_layouts = []
        self._layout_height = 0.0
        self.init_ui()
        self.set_text(text)

    def init_ui(self):
        # 无边框、置顶、不抢焦点（桌宠本身也不接受焦点）
        self.setWindowFlags(
            Qt.FramelessWindowHint |
            Qt.WindowStaysOnTopHint |
            Qt.Tool |
            Qt.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setTextFormat(Qt.PlainText)
        self.setWordWrap(True)
        self.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        self.setContentsMargins(self.PADDING_X, self.PADDING_Y,
                                self.PADDING_X, self.PADDING_Y)

        font = QFont("Microsoft YaHei UI", 10)
        font.setStyleStrategy(QFont.PreferAntialias)
        self.setFont(font)
        self.setStyleSheet("""
            QLabel {
                color: #202124;
                background: transparent;
            }
        """)

    def set_text(self, text):
        """换文字并重新计算气泡大小（整段显示、窗口缩放都走这里）。"""
        self._raw_text = str(text or "")
        self.setText(self._raw_text)
        self._apply_size()

    def _build_text_layouts(self, text, width):
        """按实际宽度逐段排版：保留显式换行，长单词/URL 也允许在任意处折行。"""
        layouts = []
        max_width = 0.0
        total_height = 0.0
        normalized = (text or " ").replace("\r\n", "\n").replace("\r", "\n")
        for paragraph in normalized.split("\n"):
            layout = QTextLayout(paragraph if paragraph else " ", self.font())
            option = QTextOption()
            option.setWrapMode(QTextOption.WrapAtWordBoundaryOrAnywhere)
            layout.setTextOption(option)
            layout.beginLayout()
            y = 0.0
            while True:
                line = layout.createLine()
                if not line.isValid():
                    break
                line.setLineWidth(float(width))
                line.setPosition(QPointF(0, y))
                max_width = max(max_width, line.naturalTextWidth())
                y += line.height()
            layout.endLayout()
            layouts.append((layout, y))
            total_height += y
        return layouts, max_width, total_height

    def _apply_size(self):
        """按字体度量和行数算宽高，再补内边距；高度随内容行数自适应。"""
        text = self._raw_text or " "
        max_inner = max(40, self.MAX_WIDTH - 2 * self.PADDING_X - 2)
        # 先按最大宽度排一次，拿到最宽行；再留 2px 余量，
        # 否则「正好等于行宽」的文字会被判定放不下，多折一行。
        _, max_line_width, _ = self._build_text_layouts(text, max_inner)
        inner = min(max_inner, int(math.ceil(max_line_width)) + 2)
        width = max(self.MIN_WIDTH, inner + 2 * self.PADDING_X + 2)
        inner = max(1, width - 2 * self.PADDING_X - 2)
        layouts, _, total_height = self._build_text_layouts(text, inner)
        self._text_layouts = layouts
        self._layout_height = total_height
        height = int(math.ceil(total_height)) + 2 * self.PADDING_Y + 2
        self.setFixedSize(width, height)

    def paintEvent(self, event):
        """圆角底板 + 边框，再按排版结果逐行画完整文字（不截断）。"""
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.TextAntialiasing)
        painter.setBrush(QBrush(QColor(255, 255, 255, 238)))
        painter.setPen(QPen(QColor(120, 128, 140, 190), 1))
        painter.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1),
                                self.RADIUS, self.RADIUS)
        painter.setPen(QPen(QColor("#202124")))
        painter.setFont(self.font())
        content_height = max(0.0, self.height() - 2 * self.PADDING_Y)
        y = self.PADDING_Y + max(0.0, (content_height - self._layout_height) / 2.0)
        for layout, line_height in self._text_layouts:
            layout.draw(painter, QPointF(self.PADDING_X, y))
            y += line_height
        painter.end()

    def set_position(self, x, y):
        """设置气泡位置"""
        self.move(x, y)
        self.show()

class DialogWindow(QDialog):
    """对话输入窗口"""
    ai_config_requested = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("与宠物对话")
        # 增强窗口标志以确保置顶
        self.setWindowFlags(
            Qt.FramelessWindowHint | 
            Qt.WindowStaysOnTopHint | 
            Qt.Tool |
            Qt.WindowDoesNotAcceptFocus  # 先设置不接受焦点，然后手动设置
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setModal(False)  # 改为非模态对话框，允许更好的键盘焦点控制
        
        # 设置窗口大小和位置
        self.setGeometry(0, 0, 300, 150)
        self.center_on_parent()
        
        self.init_ui()
        
    def center_on_parent(self):
        """将对话框居中到父窗口"""
        if self.parent():
            parent_geo = self.parent().geometry()
            self.move(
                parent_geo.center().x() - self.width() // 2,
                parent_geo.center().y() - self.height() // 2
            )
            
    def showEvent(self, event):
        """重写showEvent确保窗口显示后获得焦点"""
        super().showEvent(event)
        # 延迟设置焦点，确保窗口完全显示
        QTimer.singleShot(50, self.ensure_focus)  # 缩短延迟时间
        
    def ensure_focus(self):
        """确保窗口和输入框获得焦点"""
        # 多重确保焦点的方法
        self.raise_()
        self.activateWindow()
        self.setFocus(Qt.ActiveWindowFocusReason)
        self.text_edit.setFocus(Qt.ActiveWindowFocusReason)
        self.text_edit.activateWindow()
        
        # 确保窗口标志正确
        self.setWindowFlags(
            Qt.FramelessWindowHint | 
            Qt.WindowStaysOnTopHint | 
            Qt.Tool
        )
        self.show()
        
    def init_ui(self):
        layout = QVBoxLayout()
        
        # 标题
        title_label = QLabel("请输入要对宠物说的话:")
        title_label.setStyleSheet("color: white; font-weight: bold;")
        layout.addWidget(title_label)

        # AI 状态提示（当前模式 / 无 AI 固定回复）
        self.ai_status_label = QLabel("")
        self.ai_status_label.setStyleSheet("color: rgba(255, 255, 255, 220); font-size: 8.5pt;")
        self.ai_status_label.setWordWrap(True)
        layout.addWidget(self.ai_status_label)

        # 文本输入框
        self.text_edit = QTextEdit()
        self.text_edit.setStyleSheet("""
            QTextEdit {
                background-color: rgba(255, 255, 255, 200);
                border: 1px solid rgba(100, 100, 100, 200);
                border-radius: 5px;
                padding: 5px;
            }
        """)
        # 设置文本输入框的焦点策略
        self.text_edit.setFocusPolicy(Qt.StrongFocus)
        layout.addWidget(self.text_edit)
        
        # 按钮布局
        button_layout = QHBoxLayout()
        
        # 确定按钮
        ok_button = QPushButton("确定")
        ok_button.setStyleSheet("""
            QPushButton {
                background-color: rgba(100, 200, 100, 200);
                border: 1px solid rgba(50, 150, 50, 200);
                border-radius: 5px;
                padding: 5px;
                color: white;
            }
            QPushButton:hover {
                background-color: rgba(150, 255, 150, 200);
            }
        """)
        ok_button.clicked.connect(self.accept)
        ok_button.setDefault(True)  # 设置为默认按钮
        
        # 取消按钮
        cancel_button = QPushButton("取消")
        cancel_button.setStyleSheet("""
            QPushButton {
                background-color: rgba(200, 100, 100, 200);
                border: 1px solid rgba(150, 50, 50, 200);
                border-radius: 5px;
                padding: 5px;
                color: white;
            }
            QPushButton:hover {
                background-color: rgba(255, 150, 150, 200);
            }
        """)
        cancel_button.clicked.connect(self.reject)

        # AI 配置按钮：打开 API Key / Headless 配置菜单
        ai_button = QPushButton("AI 配置")
        ai_button.setStyleSheet("""
            QPushButton {
                background-color: rgba(70, 130, 220, 210);
                border: 1px solid rgba(40, 90, 170, 220);
                border-radius: 5px;
                padding: 5px;
                color: white;
            }
            QPushButton:hover {
                background-color: rgba(110, 170, 255, 230);
            }
        """)
        ai_button.clicked.connect(self.ai_config_requested.emit)

        button_layout.addWidget(ai_button)
        button_layout.addWidget(ok_button)
        button_layout.addWidget(cancel_button)
        layout.addLayout(button_layout)
        
        self.setLayout(layout)
        
    def set_ai_status(self, text):
        self.ai_status_label.setText(text or "")

    def keyPressEvent(self, event):
        """处理键盘事件"""
        # 如果按下回车键且同时按下Ctrl键，则接受对话框
        if event.key() in (Qt.Key_Return, Qt.Key_Enter) and event.modifiers() & Qt.ControlModifier:
            self.accept()
        # 如果按下Escape键，则拒绝对话框
        elif event.key() == Qt.Key_Escape:
            self.reject()
        else:
            # 其他按键传递给父类处理
            super().keyPressEvent(event)
            
    def get_text(self):
        """获取输入的文本"""
        return self.text_edit.toPlainText().strip()

class VoiceRecognitionThread(QThread):
    """语音识别线程"""
    recognition_finished = pyqtSignal(str)  # 识别完成信号
    recognition_error = pyqtSignal(str)     # 识别错误信号
    
    def __init__(self, parent=None):
        super().__init__(parent)
        # 对话框一关就置位，让录音循环立刻退出并释放麦克风
        self._cancel = threading.Event()

    def cancel(self):
        """请求停止录音（可在任意线程调用）。"""
        self._cancel.set()

    def run(self):
        try:
            # 调用语音识别功能（把取消事件传进去，避免关窗后还占着麦克风）
            recognized_text = asr2.speech_to_text(cancel=self._cancel)
            if recognized_text:
                self.recognition_finished.emit(recognized_text)
            else:
                self.recognition_finished.emit("")
        except Exception as e:
            self.recognition_error.emit(str(e))

class MemoryCommandThread(QThread):
    """后台执行「记住… / 想想…」记忆指令，不阻塞 UI。"""
    reply_ready = pyqtSignal(str)

    def __init__(self, plane, action, content, parent=None):
        super().__init__(parent)
        self.plane = plane
        self.action = action
        self.content = content

    def run(self):
        try:
            reply = pet_ai.execute_memory_command(self.plane, self.action, self.content)
        except Exception as exc:
            reply = "记忆指令处理出错：%s" % exc
        self.reply_ready.emit(reply)


class QwenResponseThread(QThread):
    """对话响应线程：支持 DashScope Qwen 与本地 headless agent。"""
    response_ready = pyqtSignal(str, str, list)  # 用户输入, 回复, 更新后的历史
    response_error = pyqtSignal(str)       # 错误信息

    def __init__(self, api_key, user_text, conversation_history, memory=None,
                 persona=None, parent=None, backend="dashscope",
                 agent_config=None, agent_session=""):
        super().__init__(parent)
        self.api_key = api_key
        self.user_text = user_text
        self.conversation_history = conversation_history
        # memory: callable(query) -> system 文本（空串表示不注入）；None 表示没开记忆
        self.memory = memory
        # persona: 固定人设文本；None 表示不带人设（退回纯助手腔）
        self.persona = persona
        self.backend = backend or "dashscope"
        self.agent_config = agent_config or {}
        self.agent_session = agent_session or ""

    def _context_text(self, include_history=False):
        parts = []
        if self.persona:
            parts.append(str(self.persona).strip())
        if self.memory is not None:
            try:
                block = self.memory(self.user_text) or ""
            except Exception as exc:
                print("[记忆] 召回失败（本轮不注入）：%s" % exc)
                block = ""
            if block.strip():
                parts.append(block.strip())
                count = sum(1 for line in block.splitlines() if line[:1].isdigit())
                print("[记忆] 已注入 %d 条标题线索" % count)
        if include_history and self.conversation_history:
            lines = []
            for item in list(self.conversation_history or [])[-HISTORY_MAX_MESSAGES:]:
                if not isinstance(item, dict):
                    continue
                role = item.get("role")
                content = str(item.get("content") or "").strip()
                if not content:
                    continue
                if role == "user":
                    lines.append("用户：%s" % content)
                elif role == "assistant":
                    lines.append("桌宠：%s" % content)
            if lines:
                parts.append("之前聊过：\n" + "\n".join(lines))
        return "\n\n".join([p for p in parts if p])

    def run(self):
        try:
            if self.backend == "headless":
                print("正在调用 headless agent，用户输入: %s" % self.user_text)
                context = self._context_text(include_history=not self.agent_session)
                if pet_ai.allowed_tools(self.agent_config):
                    context = (context + "\n\n" + pet_ai.HEADLESS_TOOL_HINT
                               if context else pet_ai.HEADLESS_TOOL_HINT)
                prompt = ("%s\n\n用户：%s" % (context, self.user_text)
                          if context else self.user_text)
                try:
                    result = pet_ai.ask_agent(
                        self.agent_config, prompt, session=self.agent_session)
                except Exception as first_exc:
                    if not self.agent_session:
                        raise
                    print("[AI] headless session 续聊失败，改用新会话重试：%s" % first_exc)
                    context = self._context_text(include_history=True)
                    if pet_ai.allowed_tools(self.agent_config):
                        context = (context + "\n\n" + pet_ai.HEADLESS_TOOL_HINT
                                   if context else pet_ai.HEADLESS_TOOL_HINT)
                    prompt = ("%s\n\n用户：%s" % (context, self.user_text)
                              if context else self.user_text)
                    result = pet_ai.ask_agent(self.agent_config, prompt, session="")
                reply = result.get("text") or ""
                session = result.get("session") or ""
                if session:
                    self.agent_session = session
                history = list(self.conversation_history or [])
                history.append({"role": "user", "content": self.user_text})
                history.append({"role": "assistant", "content": reply})
                print("Headless agent 调用成功，回复: %s" % reply)
                self.response_ready.emit(self.user_text, reply, history)
                return

            print(f"正在调用Qwen API，用户输入: {self.user_text}")
            # 人设与记忆线索合并成一条本轮 system，只发给 API、不写回长期历史
            system = self._context_text(include_history=False) or None
            tools = pet_tools.TOOL_SCHEMAS if pet_ai.ai_tools_enabled() else None
            if tools:
                system = (system + "\n\n" + pet_tools.TOOL_PROMPT_HINT
                          if system else pet_tools.TOOL_PROMPT_HINT)
            tool_runner = pet_tools.execute_tool if tools else None

            # 调用Qwen API（已在 qwen.py 中加超时，不会无限阻塞）
            # max_tokens 压低"作文腔"；chat_with_qwen 不会把 system 塞进 history
            reply, updated_history = qwen.chat_with_qwen(
                self.api_key, self.user_text, history=list(self.conversation_history or []),
                system=system, temperature=0.8, max_tokens=220,
                tools=tools, tool_runner=tool_runner,
                max_tool_rounds=pet_ai.ai_tool_rounds(),
            )
            print(f"Qwen API调用成功，回复: {reply}")

            # 发送信号，包含用户输入、Qwen回复及更新后的对话历史（避免主线程再二次请求）
            self.response_ready.emit(self.user_text, reply, updated_history)
        except Exception as e:
            error_msg = f"处理对话响应时出错: {str(e)}"
            print(error_msg)
            self.response_error.emit(error_msg)

class FullBodyTrackingLive2DWidget(QOpenGLWidget):
    hotkey_triggered = pyqtSignal(str)  # 全局快捷键线程 → 主线程

    def __init__(self, passthrough=True, autofit=True):
        super().__init__()
        self.model = None
        self.profile = None        # 当前模型的静态清单（pet_model.ModelProfile）
        self.controller = None     # 动作/表情/开关控制器（pet_model.PetController）
        self.shell = None          # 窗口外壳（deskpet_shell.DeskPetShell）
        self.passthrough_enabled = bool(passthrough)
        self.autofit_enabled = bool(autofit)
        self._fit_token = 0
        self.drag_position = QPoint()
        self.is_dragging = False
        self.buttons_visible = False
        self.buttons = []
        self.mouse_press_pos = QPoint()
        self.click_threshold = 5  # 点击和拖拽的阈值
        self.speech_bubble = None  # 会话气泡窗口
        self._bubble_token = 0     # 气泡代次：旧定时器不许关掉新气泡
        self.control_menu = None   # 右键菜单引用：外部左击时主动关闭
        self.global_hotkey_thread = None  # 兼容旧属性；快捷键由 keyboard 后台钩子驱动
        self.hotkey_registry = None       # 全局快捷键注册器（deskpet_hotkeys.HotkeyRegistry）
        self.hotkey_errors = []           # 最近一次注册/配置错误
        self.hotkey_triggered.connect(self._on_hotkey_triggered)
        self.dialog_window = None  # 对话窗口引用
        self.voice_thread = None   # 语音识别线程
        self.qwen_thread = None    # 对话处理线程（Qwen / headless agent）
        self.memory_thread = None  # 记忆指令线程
        self.agent_session = ""    # headless agent 多轮会话 id
        self.control_plane = None  # 控制面（main() 里装配后回填，菜单/记忆要用）
        self.current_skin_id = None
        self.active_model_path = None
        self.model_registry = None
        self.skin_catalog = None
        self._skin_switching = False
        self.tray_icon = None      # 系统托盘图标
        self.tray_menu = None      # 托盘右键菜单
        self._tray_show_action = None
        self._tray_hide_action = None
        self._quitting = False     # 真正退出（托盘退出 / ESC）时为 True
        self.conversation_history = self._load_history()  # 对话历史（跨启动保留最近若干轮）

        # ---- 性能：自适应帧率 / 空闲降帧 / 定时自动重启 ----
        self._perf = self._performance_config()
        self._perf_start = time.monotonic()
        self._perf_last_cursor = QCursor.pos()
        self._perf_last_move = time.monotonic()
        self._perf_fps_current = None
        self._perf_fullscreen = False
        self._perf_fullscreen_at = 0.0
        self._perf_restarting = False
        self.api_key = pet_ai.resolve_api_key()
        try:
            ai_mode = str(pet_ai.load_ai_config().get("mode") or "api_key").strip().lower()
        except Exception:
            ai_mode = "api_key"
        if ai_mode == "headless":
            print("[AI] 模式=headless（本地 agent CLI）")
        elif self.api_key:
            print("[AI] 模式=api_key（DashScope）")
        else:
            print("[AI] 未填写 API Key 且未选择 headless：对话将使用固定回复")
        self.initUI()
        
    def initUI(self):
        # 设置窗口属性
        self.setWindowFlags(
            Qt.FramelessWindowHint |  # 无边框
            Qt.WindowStaysOnTopHint |  # 置顶
            Qt.Tool  # 工具窗口（不在任务栏显示）
        )
        
        # 设置窗口透明背景
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        
        # 设置窗口大小和位置（按模型清单里的建议尺寸，默认大肥鱼 400×600）
        width, height = (self.profile.window_size if self.profile
                         else (400, 600))
        self.setGeometry(100, 100, width, height)
        self.setWindowTitle('DeskPet - Full Body Tracking')
        icon = load_app_icon()
        if not icon.isNull():
            self.setWindowIcon(icon)
        
        # 显示使用说明
        print("DeskPet - Full Body Tracking")
        print("左键拖拽: 移动宠物")
        print("左键单击角色: 跟角色互动——点不同部位给不同反应（头→换表情，手→换手部姿势，尾巴→收放尾巴，身上→身体动作）")
        print("右键单击角色: 打开动作/表情/效果菜单（全部动作、特技、开关都在里面）")
        print("中键点击: 下一个身体动作")
        print("空格键: 随机动作  回车: 随机效果  M: 菜单  E: 切换原生表情")
        print("ESC键: 退出")
        print("F1键: 置顶窗口")
        print("Ctrl+Space: 快速对话（打开窗口并聚焦输入框）；Ctrl+Shift+Space: 切换对话窗口")
        print("快捷键可在 右键菜单 → 设置 → 快捷键 中修改（配置段 hotkeys）")
        print("托盘图标: 左键点击显示桌宠；右键菜单可显示/隐藏/退出")
        print("透明处点击穿透: 只有模型身上的像素吃鼠标，其余点穿到下层窗口")
        print("菜单 -> 窗口: 开关点击穿透 / 窗口随体型自适应，或手动适配一次")

    def initializeGL(self):
        # 初始化OpenGL
        live2d.glInit()

        # 加载模型（--model / DESKPET_MODEL / 已保存皮肤 / 默认大肥鱼）
        model_path = DEFAULT_MODEL_JSON
        if not os.path.exists(model_path):
            print(f"未找到模型文件: {model_path}")
            return
        check = pet_model.preflight_model(model_path)
        if not check["ok"]:
            print("[模型] 不可加载：%s（%s）" % (model_path, check["reason"]))
            fallback = DEEPSEEK_CHAN_JSON if os.path.exists(DEEPSEEK_CHAN_JSON) else HIYORI_JSON
            if (os.path.abspath(fallback) != os.path.abspath(model_path)
                    and pet_model.preflight_model(fallback)["ok"]):
                model_path = fallback
                print("[模型] 回退默认皮肤：%s" % model_path)
            else:
                return
        print(f"加载模型: {model_path}")
        self.active_model_path = model_path

        # 先读静态清单（动作组/表情/开关），模型加载后按运行时校验一遍
        registry = self._ensure_registry()
        self.profile = registry.load(model_path)
        print(self.profile.summary())
        self.model = live2d.LAppModel()
        self.model.LoadModelJson(model_path)
        self.controller = pet_model.PetController(
            self.profile, self.model, live2d.MotionPriority, log=print)
        print(self.controller.describe())
        if self.controller.missing:
            print("⚠ 有 %d 处配置与模型不一致，见上方 [模型] 提示" % len(self.controller.missing))
        info = self._ensure_catalog().by_path(model_path)
        self.current_skin_id = info.id if info is not None else None
        if info is not None:
            print("[皮肤] %s" % info.describe())

        # 按模型清单调整窗口比例（例如大肥鱼 1:2.05 全身立绘）
        width, height = self.profile.window_size
        if (self.width(), self.height()) != (width, height):
            self.setGeometry(self.x(), self.y(), width, height)

        # 调整模型大小
        self.model.Resize(self.width(), self.height())

        # 启用自动眨眼
        self.model.SetAutoBlinkEnable(True)

        # 启动定时器更新画面（起始帧率取自性能配置，运行中会自适应升降）
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.update_and_track_full_body)
        self.timer.start(int(round(1000.0 / max(1, self._perf["fps"]))))  # 默认约 24 FPS

        # 按配置注册全局快捷键
        self.start_global_hotkey_listener()

        # 窗口外壳：透明像素点击穿透 + 窗口随体型自适应（见 deskpet_shell.py）
        self.install_shell()

    # ---------------------------------------------------------- 皮肤切换
    def _ensure_registry(self):
        if self.model_registry is None:
            self.model_registry = pet_model.ProfileRegistry()
        return self.model_registry

    def _ensure_catalog(self):
        if self.skin_catalog is None:
            self.skin_catalog = pet_model.SkinCatalog(registry=self._ensure_registry())
        return self.skin_catalog

    def _hidden_skin_ids(self):
        try:
            import deskpet_settings
            cfg = deskpet_settings.section("appearance") or {}
            raw = cfg.get("hidden_skins") or []
            if isinstance(raw, str):
                raw = [raw]
            return set(str(item) for item in raw if str(item).strip())
        except Exception as exc:
            print("[皮肤] 读取隐藏皮肤列表失败：%s" % exc)
            return set()

    def _visible_skin_infos(self):
        return self._ensure_catalog().available(hidden=self._hidden_skin_ids())

    def _skin_info_dict(self, info, active=None):
        if info is None:
            profile = self.profile
            data = {
                "id": "",
                "label": profile.label if profile else "",
                "path": profile.json_path if profile else "",
                "key": profile.key if profile else "",
                "credit": "",
                "license": "",
                "source": "",
                "notes": "",
                "supported": bool(profile),
            }
            if active is not None:
                data["active"] = bool(active)
            return data
        return info.to_dict(active=active)

    def current_skin_info(self):
        if not self.profile:
            return None
        return self._ensure_catalog().by_path(self.profile.json_path)

    def skin_status(self):
        """当前皮肤 + 可见皮肤列表（受 appearance.hidden_skins 控制）。"""
        catalog = self._ensure_catalog()
        hidden = self._hidden_skin_ids()
        visible = catalog.available(hidden=hidden)
        current_info = self.current_skin_info()
        current_id = current_info.id if current_info is not None else None
        return {
            "current": self._skin_info_dict(current_info, True),
            "skins": [self._skin_info_dict(item, active=(item.id == current_id))
                      for item in visible],
            "hidden_count": len(hidden),
            "total_playable": len(catalog.playable()),
        }

    def _save_skin_choice(self, skin_id):
        try:
            import deskpet_settings
            deskpet_settings.save_section("appearance", {"skin": str(skin_id)})
        except Exception as exc:
            print("[皮肤] 保存当前皮肤失败：%s" % exc)

    def _toggle_skin_visible(self, skin_id):
        info = self._ensure_catalog().by_id(skin_id)
        if info is None:
            return False
        hidden = set(self._hidden_skin_ids())
        if skin_id in hidden:
            hidden.discard(skin_id)
            action = "显示"
        else:
            hidden.add(skin_id)
            action = "隐藏"
        try:
            import deskpet_settings
            deskpet_settings.save_section("appearance", {"hidden_skins": sorted(hidden)})
        except Exception as exc:
            print("[皮肤] 保存皮肤显示设置失败：%s" % exc)
            return False
        print("[皮肤] %s：%s" % (action, info.label))
        return True

    def _schedule_fit_after_skin(self, reason="换肤"):
        if not self.autofit_enabled or self.shell is None:
            return
        self._fit_token += 1
        token = self._fit_token

        def fire():
            if token == self._fit_token and self.shell is not None:
                self.shell.fit_now(reason)

        QTimer.singleShot(250, fire)

    def switch_skin(self, query):
        """运行期热换皮肤：模型/清单/控制器一起替换，失败保留旧皮肤。"""
        if getattr(self, "_skin_switching", False):
            return {"ok": False, "reason": "pet-busy", "message": "皮肤正在切换"}
        if not self.model or not self.profile or not self.controller:
            return {"ok": False, "reason": "pet-busy", "message": "模型尚未加载完成"}
        catalog = self._ensure_catalog()
        info = catalog.find(query)
        if info is None:
            return {"ok": False, "reason": "unknown-skin",
                    "message": "未知皮肤：%s" % query}
        if not info.supported:
            return {"ok": False, "reason": "unsupported-skin",
                    "message": "皮肤不可用：%s" % (info.reason or info.label)}
        if self.current_skin_id == info.id:
            return {"ok": True, "data": {"skin": self._skin_info_dict(info, True),
                                         "changed": False}}
        try:
            new_profile = self._ensure_registry().load(info.path)
        except Exception as exc:
            return {"ok": False, "reason": "skin-failed",
                    "message": "读取皮肤清单失败：%s" % exc}
        check = pet_model.preflight_model(info.path)
        if not check["ok"]:
            return {"ok": False, "reason": "unsupported-skin", "message": check["reason"]}

        self._skin_switching = True
        made_current = False
        old_model = None
        old_controller = None
        try:
            if not self.isValid():
                raise RuntimeError("OpenGL 控件尚未就绪")
            self.makeCurrent()
            made_current = True
            new_model = live2d.LAppModel()
            new_model.LoadModelJson(info.path)
            try:
                param_ids = new_model.GetParamIds()
            except Exception:
                param_ids = []
            if not param_ids:
                raise RuntimeError("模型未加载出参数，可能不兼容")
            new_controller = pet_model.PetController(
                new_profile, new_model, live2d.MotionPriority, log=print)
            old_model = self.model
            old_controller = self.controller
            self.model = new_model
            self.profile = new_profile
            self.controller = new_controller
            self.current_skin_id = info.id
            self.active_model_path = info.path
            try:
                self.model.SetAutoBlinkEnable(True)
            except Exception as exc:
                print("[皮肤] SetAutoBlinkEnable 失败：%s" % exc)
            width, height = new_profile.window_size
            center = self.frameGeometry().center()
            new_x = int(round(center.x() - width / 2.0))
            new_y = int(round(center.y() - height / 2.0))
            self.setGeometry(new_x, new_y, width, height)
            self.model.Resize(width, height)
            if self.shell is not None:
                try:
                    self._fit_token += 1
                    self.shell.autofit.reset()
                    self.shell.mask.refresh()
                    self.shell.passthrough.refresh_geometry()
                except Exception as exc:
                    print("[皮肤] 重置窗口自适应失败：%s" % exc)
            print("[皮肤] 已切换：%s" % info.describe())
            print(new_profile.summary())
            print(new_controller.describe())
            if new_controller.missing:
                print("⚠ 有 %d 处配置与模型不一致，见上方 [模型] 提示" % len(new_controller.missing))
            try:
                new_controller.resume_idle()
            except Exception:
                pass
        except Exception as exc:
            print("[皮肤] 切换失败：%s\n%s" % (exc, traceback.format_exc()))
            return {"ok": False, "reason": "skin-failed",
                    "message": "切换皮肤失败：%s" % exc}
        finally:
            # 旧模型必须在 GL 上下文仍 current 时释放，且只释放已成功提交的旧对象
            old_controller = None
            old_model = None
            if made_current:
                try:
                    self.doneCurrent()
                except Exception:
                    pass
            self._skin_switching = False
        self._save_skin_choice(info.id)
        plane = getattr(self, "control_plane", None)
        if plane is not None and hasattr(plane, "set_model_hint"):
            try:
                plane.set_model_hint(info.path)
            except Exception as exc:
                print("[皮肤] 更新控制面 model_hint 失败：%s" % exc)
        self.update()
        if self.autofit_enabled and self.shell is not None:
            self._schedule_fit_after_skin("换肤")
        return {"ok": True, "data": {"skin": self._skin_info_dict(info, True),
                                     "changed": True}}

    # ---------------------------------------------------------- 窗口外壳
    def event(self, ev):
        """接住穿透钩子合成的鼠标事件，还原成 Qt 事件走原有交互逻辑。"""
        if deskpet_shell is not None and ev.type() == deskpet_shell.ShellMouseEvent.TYPE:
            self._on_shell_mouse(ev)
            return True
        return super().event(ev)

    def _on_shell_mouse(self, ev):
        """合成事件的入口：包一层，任何异常都不许抛回 Qt（PyQt5 会直接 abort 进程）。"""
        try:
            self._dispatch_shell_mouse(ev)
        except Exception:
            print("[外壳] 合成鼠标事件失败：\n%s" % traceback.format_exc())

    def _dispatch_shell_mouse(self, ev):
        if SHELL_DEBUG:
            print("[外壳] 收到合成事件 kind=%s 屏幕=(%d,%d)" % (ev.kind, ev.gx, ev.gy))
        if getattr(ev, "kind", "") == "popup_outside":
            # 点在右键菜单矩形外：关菜单，点击本身照常交给下层窗口
            self._close_popup_menu()
            return
        kinds = {
            "press": QEvent.MouseButtonPress,
            "release": QEvent.MouseButtonRelease,
            "move": QEvent.MouseMove,
            "dblclick": QEvent.MouseButtonDblClick,
        }
        etype = kinds.get(getattr(ev, "kind", ""))
        if etype is None:
            return
        gpos = QPoint(int(ev.gx), int(ev.gy))
        # 按位置找真正该收事件的控件（子控件或本体）
        try:
            target = QApplication.widgetAt(gpos) or self
        except Exception:
            target = self
        if target is not self and not self.isAncestorOf(target):
            target = self
        if ev.kind in ("press", "dblclick"):
            # 窗口常驻穿透，系统不会给它焦点；自己补一下，键盘快捷键才能用
            try:
                self.raise_()
                self.activateWindow()
            except Exception:
                pass
        qt_ev = QMouseEvent(
            etype, QPointF(target.mapFromGlobal(gpos)), QPointF(gpos),
            Qt.MouseButton(ev.button), Qt.MouseButtons(ev.buttons),
            Qt.KeyboardModifiers(ev.mods))
        if SHELL_DEBUG:
            print("[外壳] 派发 kind=%s type=%s target=%s button=%s buttons=%s"
                  % (ev.kind, etype, type(target).__name__, qt_ev.button(), qt_ev.buttons()))
        try:
            ok = QApplication.sendEvent(target, qt_ev)
            if SHELL_DEBUG:
                print("[外壳] 派发结果=%s 被接受=%s" % (ok, qt_ev.isAccepted()))
        except Exception as exc:
            print("[外壳] 合成鼠标事件失败：%s" % exc)

    def install_shell(self):
        """装窗口外壳。失败不影响主功能，只是没有穿透和自适应。"""
        if self.shell is not None or deskpet_shell is None:
            return self.shell
        try:
            self.shell = deskpet_shell.DeskPetShell(self, padding=SHELL_PADDING, log=print)
            self.shell.start(passthrough=self.passthrough_enabled,
                             autofit=self.autofit_enabled,
                             initial_fit=self.autofit_enabled)
            print("[外壳] %s" % self.shell.describe())
        except Exception as exc:
            print("[外壳] 安装失败：%s" % exc)
            self.shell = None
        return self.shell

    def fit_window(self, reason="手动"):
        """按当前模型的真实像素重新裁一次窗口。"""
        if self.shell is not None:
            self.shell.fit_now(reason)

    def _schedule_fit(self, reason):
        """切换开关后延迟适配：等过渡动作播完再量，否则量到的是动作中途的姿势。"""
        if not self.autofit_enabled or self.shell is None:
            return
        self._fit_token += 1
        token = self._fit_token

        def fire():
            if token == self._fit_token and self.shell is not None:
                self.shell.fit_now(reason)

        QTimer.singleShot(FIT_DELAY_MS, fire)

    def _switch_with_fit(self, sid):
        """菜单里切开关：切完再按新体型适配窗口。"""
        if not self.controller:
            return
        self.controller.toggle_switch(sid)
        self._schedule_fit("切换 %s" % sid)

    def _reset_effects_with_fit(self):
        if self.controller:
            self.controller.reset_switches()
        self._schedule_fit("复位效果")

    def toggle_passthrough(self):
        self.passthrough_enabled = not self.passthrough_enabled
        if self.shell is not None:
            self.shell.set_passthrough(self.passthrough_enabled)
        print("[外壳] 透明处点击穿透 = %s" % ("开" if self.passthrough_enabled else "关"))

    def toggle_autofit(self):
        self.autofit_enabled = not self.autofit_enabled
        if self.shell is not None:
            self.shell.set_autofit(self.autofit_enabled)
            if self.autofit_enabled:
                self.fit_window("开关打开")
        print("[外壳] 窗口随体型自适应 = %s" % ("开" if self.autofit_enabled else "关"))

    def reset_window(self):
        if self.shell is not None:
            self.shell.autofit.reset()
        print("[外壳] 窗口回默认尺寸")

    def hide_to_tray(self):
        """隐藏桌宠到系统托盘；进程、控制面、starmem 桥与语音服务继续常驻。"""
        if self._quitting:
            return
        try:
            self._close_popup_menu()
        except Exception:
            pass
        try:
            if self.dialog_window is not None and self.dialog_window.isVisible():
                self.hide_dialog()
        except Exception as exc:
            print("[托盘] 关闭对话窗口失败（忽略）：%s" % exc)
        self.hide_speech_bubble()
        self.hide()
        self._update_tray_actions()
        print("[托盘] 桌宠已隐藏（托盘图标保留；左键点击显示，右键菜单可退出）")

    def show_from_tray(self):
        """从托盘恢复显示桌宠，并刷新点击穿透外壳。"""
        if self._quitting:
            return
        if self.isMinimized():
            self.showNormal()
        else:
            self.show()
        self.raise_()
        if self.shell is not None:
            try:
                self.shell.passthrough.reinstall_if_recreated()
                self.shell.passthrough.refresh_geometry()
                self.shell.mask.refresh()
            except Exception as exc:
                print("[托盘] 恢复外壳失败（忽略）：%s" % exc)
        self._update_tray_actions()
        print("[托盘] 桌宠已显示")

    def _on_tray_activated(self, reason):
        """托盘左键/双击/中键显示桌宠；右键由 QMenu 处理。"""
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick,
                      QSystemTrayIcon.MiddleClick):
            self.show_from_tray()

    def _update_tray_actions(self):
        show_action = getattr(self, "_tray_show_action", None)
        hide_action = getattr(self, "_tray_hide_action", None)
        if show_action is None or hide_action is None:
            return
        visible = bool(self.isVisible() and not self.isMinimized())
        show_action.setEnabled(not visible)
        hide_action.setEnabled(visible)

    def setup_tray(self):
        """创建系统托盘图标与右键菜单。失败只记日志，不影响桌宠本体。"""
        if self.tray_icon is not None:
            return self.tray_icon
        try:
            if not QSystemTrayIcon.isSystemTrayAvailable():
                print("[托盘] 系统托盘不可用，跳过托盘图标")
                return None
        except Exception as exc:
            print("[托盘] 检测系统托盘失败：%s" % exc)
            return None
        icon = self.windowIcon()
        if icon.isNull():
            icon = load_app_icon()
        if icon.isNull():
            try:
                icon = self.style().standardIcon(QStyle.SP_ComputerIcon)
            except Exception:
                icon = QIcon()
        try:
            tray = QSystemTrayIcon(icon, self)
            tray.setToolTip("OpenPets 桌宠（左键点击显示，右键菜单显示/隐藏/退出）")
            menu = QMenu(self)
            self._tray_show_action = self._add_action(menu, "显示桌宠", self.show_from_tray)
            self._tray_hide_action = self._add_action(menu, "隐藏桌宠", self.hide_to_tray)
            menu.addSeparator()
            self._add_action(menu, "AI / Headless 配置", self.open_ai_menu)
            menu.addSeparator()
            self._add_action(menu, "退出 OpenPets", self.quit_app)
            menu.aboutToShow.connect(self._update_tray_actions)
            tray.setContextMenu(menu)
            tray.activated.connect(self._on_tray_activated)
            tray.show()
            self.tray_icon = tray
            self.tray_menu = menu
            self._update_tray_actions()
            print("[托盘] 系统托盘图标已创建（左键显示；右键 显示/隐藏/退出）")
            return tray
        except Exception as exc:
            print("[托盘] 创建托盘图标失败：%s" % exc)
            return None

    def quit_app(self):
        """真正退出（托盘菜单 / ESC）：清理外壳和托盘后退出进程。"""
        if self._quitting:
            return
        self._quitting = True
        print("[托盘] 退出 OpenPets")
        try:
            registry = getattr(self, "hotkey_registry", None)
            if registry is not None:
                registry.clear()
        except Exception as exc:
            print("[快捷键] 退出时注销失败（忽略）：%s" % exc)
        try:
            if self.tray_icon is not None:
                self.tray_icon.hide()
        except Exception:
            pass
        try:
            self.hide_speech_bubble()
            if self.dialog_window is not None and self.dialog_window.isVisible():
                self.hide_dialog()
        except Exception:
            pass
        try:
            self.close()
        except Exception as exc:
            print("[托盘] 关闭窗口失败（忽略）：%s" % exc)
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def closeEvent(self, event):
        # 有托盘时关闭窗口只隐藏到托盘；真正退出走 quit_app / 托盘菜单。
        tray = getattr(self, "tray_icon", None)
        if not getattr(self, "_quitting", False) and tray is not None and tray.isVisible():
            event.ignore()
            self.hide_to_tray()
            return
        if tray is not None:
            try:
                tray.hide()
            except Exception:
                pass
        if self.shell is not None:
            try:
                self.shell.stop()
            except Exception as exc:
                print("[外壳] 卸载失败：%s" % exc)
            self.shell = None
        super().closeEvent(event)
        if not getattr(self, "_quitting", False):
            self._quitting = True
            app = QApplication.instance()
            if app is not None:
                app.quit()
        
    def resizeGL(self, width, height):
        if self.model:
            self.model.Resize(width, height)
            
    def paintGL(self):
        if self.model:
            try:
                # 使用透明背景
                live2d.clearBuffer(0.0, 0.0, 0.0, 0.0)

                # 更新和绘制模型（加保护，避免 live2d C 扩展异常把渲染线程/进程带崩）
                self.model.Update()
                self.model.Draw()
            except Exception as e:
                print("[渲染] Live2D 绘制异常：%s" % e)

    # ------------------------------------------------------ 性能：帧率 / 节流 / 自动重启
    PERFORMANCE_DEFAULTS = {
        "fps": 24,            # 正常帧率（原来是 60，太吃 CPU）
        "idle_fps": 15,       # 鼠标静止时的帧率（呼吸/眨眼还看得见）
        "fullscreen_fps": 8,  # 前台有全屏程序（游戏/视频/演示）时的帧率
        "idle_seconds": 15,   # 鼠标静止多少秒算空闲
        "restart_hours": 6,   # 连续运行多少小时自动重启释放内存，0 = 关闭
    }

    def _performance_config(self):
        cfg = dict(self.PERFORMANCE_DEFAULTS)
        try:
            import deskpet_settings
            raw = deskpet_settings.section("performance") or {}
            for key, default in self.PERFORMANCE_DEFAULTS.items():
                if key not in raw:
                    continue
                try:
                    cfg[key] = int(float(raw[key]))
                except (TypeError, ValueError):
                    print("[性能] 配置项 %s=%r 无效，改用默认 %r" % (key, raw[key], default))
        except Exception as exc:
            print("[性能] 读取性能配置失败（用默认值）：%s" % exc)
        cfg["fps"] = max(5, min(60, cfg["fps"]))
        cfg["idle_fps"] = max(1, min(cfg["fps"], cfg["idle_fps"]))
        cfg["fullscreen_fps"] = max(1, min(cfg["fps"], cfg["fullscreen_fps"]))
        cfg["idle_seconds"] = max(1, cfg["idle_seconds"])
        cfg["restart_hours"] = max(0, cfg["restart_hours"])
        print("[性能] 正常 %d FPS / 空闲 %d FPS / 全屏 %d FPS，每 %d 小时自动重启%s"
              % (cfg["fps"], cfg["idle_fps"], cfg["fullscreen_fps"], cfg["restart_hours"],
                 "" if cfg["restart_hours"] else "（已关闭）"))
        return cfg

    def _foreground_is_fullscreen(self):
        """前台窗口是否占满整块屏幕（游戏/全屏视频）。结果缓存 2 秒，避免每帧查询。"""
        now = time.monotonic()
        if now - self._perf_fullscreen_at < 2.0:
            return self._perf_fullscreen
        self._perf_fullscreen_at = now
        full = False
        try:
            import ctypes
            from ctypes import wintypes
            user32 = ctypes.windll.user32
            hwnd = user32.GetForegroundWindow()
            if hwnd and hwnd != int(self.winId()):

                class _MONITORINFO(ctypes.Structure):
                    _fields_ = [("cbSize", wintypes.DWORD),
                                ("rcMonitor", wintypes.RECT),
                                ("rcWork", wintypes.RECT),
                                ("dwFlags", wintypes.DWORD)]

                rect = wintypes.RECT()
                if user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                    mon = user32.MonitorFromWindow(hwnd, 2)  # MONITOR_DEFAULTTONEAREST
                    info = _MONITORINFO()
                    info.cbSize = ctypes.sizeof(_MONITORINFO)
                    if mon and user32.GetMonitorInfoW(mon, ctypes.byref(info)):
                        m = info.rcMonitor
                        full = (rect.left <= m.left and rect.top <= m.top
                                and rect.right >= m.right and rect.bottom >= m.bottom)
        except Exception:
            full = False
        self._perf_fullscreen = full
        return full

    def _performance_tick(self):
        """每帧调用：按鼠标是否在动、前台是否全屏，动态调整定时器间隔。"""
        now = time.monotonic()
        pos = QCursor.pos()
        if pos != self._perf_last_cursor:
            self._perf_last_cursor = pos
            self._perf_last_move = now

        if self._foreground_is_fullscreen():
            target = self._perf["fullscreen_fps"]
        elif now - self._perf_last_move >= self._perf["idle_seconds"]:
            target = self._perf["idle_fps"]
        else:
            target = self._perf["fps"]

        if target != self._perf_fps_current:
            self._perf_fps_current = target
            self.timer.setInterval(int(round(1000.0 / target)))

        hours = self._perf.get("restart_hours", 0)
        if hours and not self._perf_restarting and (now - self._perf_start) >= hours * 3600.0:
            self._auto_restart()

    def _auto_restart(self):
        """连续运行到达设定时长后重启自身，清掉累积的提交内存。"""
        if self._perf_restarting:
            return
        self._perf_restarting = True
        print("[性能] 已连续运行 %.1f 小时，自动重启释放内存"
              % ((time.monotonic() - self._perf_start) / 3600.0))
        try:
            import subprocess
            flags = 0
            if os.name == "nt":
                flags = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
            subprocess.Popen([sys.executable] + list(sys.argv[1:]),
                             close_fds=True, creationflags=flags)
        except Exception as exc:
            print("[性能] 自动重启失败：%s" % exc)
            self._perf_restarting = False
            return
        QTimer.singleShot(3000, lambda: os._exit(0))  # 兜底：quit 卡住也一定退出
        QCoreApplication.quit()

    def update_and_track_full_body(self):
        """更新画面并跟踪全身姿态"""
        # 自适应帧率：鼠标静止降低帧率，前台全屏程序时降到最低
        try:
            self._performance_tick()
        except Exception as exc:
            print("[性能] 帧率调节异常：%s" % exc)

        # 获取全局鼠标位置
        cursor_pos = QCursor.pos()
        
        # 如果模型存在，更新全身跟踪
        if self.model:
            # 将全局鼠标位置转换为相对于窗口的位置
            local_x = cursor_pos.x() - self.x()
            local_y = cursor_pos.y() - self.y()
            
            # 计算窗口中心点
            center_x = self.width() / 2
            center_y = self.height() / 2
            
            # 计算相对于中心的偏移（修复Y轴反向问题）
            offset_x = (local_x - center_x) / (self.width() / 2)
            offset_y = -(local_y - center_y) / (self.height() / 2)  # 添加负号修复Y轴反向
            
            # 限制偏移范围
            offset_x = max(-1.0, min(1.0, offset_x))
            offset_y = max(-1.0, min(1.0, offset_y))
            
            # 只给模型真实存在的参数赋值（大肥鱼没有 ParamArm*，旧代码是静默空操作）
            if self.controller:
                self.controller.apply_tracking(offset_x, offset_y)
                self.controller.tick()
            else:
                try:
                    self.model.SetParameterValue("ParamEyeBallX", offset_x * 0.8)
                    self.model.SetParameterValue("ParamEyeBallY", offset_y * 0.8)
                    self.model.SetParameterValue("ParamAngleX", offset_x * 30)
                    self.model.SetParameterValue("ParamAngleY", offset_y * 30)
                    self.model.SetParameterValue("ParamAngleZ", offset_x * 10)
                    self.model.SetParameterValue("ParamBodyAngleX", offset_x * 10)
                    self.model.SetParameterValue("ParamBodyAngleY", offset_y * 5)
                    self.model.SetParameterValue("ParamBodyAngleZ", offset_x * 5)
                except:
                    pass

            # 当鼠标在窗口内且不在拖拽窗口时，使用原有的Drag功能
            if (0 <= local_x <= self.width() and 0 <= local_y <= self.height() and 
                not self.is_dragging):
                try:
                    self.model.Drag(local_x, local_y)
                except Exception as e:
                    print("[拖拽] Live2D Drag 异常：%s" % e)
                    
        # 更新显示
        self.update()
            
    def mousePressEvent(self, event):
        if SHELL_DEBUG:
            print("[鼠标] press=%s 窗口内坐标=%s" % (event.button(), event.pos()))
        if event.button() in (Qt.LeftButton, Qt.RightButton):
            # 记录按下位置：左键单击=跟角色互动，右键单击=弹操作菜单，两者都可能是拖拽起点
            self.mouse_press_pos = event.globalPos()
            self.drag_position = event.globalPos() - self.frameGeometry().topLeft()
            event.accept()
        elif event.button() == Qt.MiddleButton:
            if self.controller:
                self.controller.cycle_motion("TapBody")
            
    def is_click_on_model(self, pos):
        """检查点击是否在模型上：优先用模型自带的 HitAreas，退回中心区域估算。"""
        if self.controller and self.controller.profile.hit_areas:
            for area in self.controller.hit_area_names():
                try:
                    if self.model.HitTest(area, pos.x(), pos.y()):
                        return True
                except Exception:
                    continue
            return False
        center_x = self.width() / 2
        center_y = self.height() / 2
        distance = ((pos.x() - center_x) ** 2 + (pos.y() - center_y) ** 2) ** 0.5
        return distance < min(self.width(), self.height()) / 3

    def _add_action(self, menu, text, handler, checkable=False, checked=False):
        action = QAction(text, menu)
        if checkable:
            action.setCheckable(True)
            action.setChecked(checked)
        # QAction.triggered 会带一个 bool 参数（checked），直接连到带默认参数的
        # lambda 会把这个 bool 当成第一个位置参数，导致 play_motion(False, idx) 之类
        # 静默失败（菜单点了没反应）。这里统一吞掉该参数再调用真实处理函数。
        action.triggered.connect(lambda _checked=False, h=handler: h())
        menu.addAction(action)
        return action

    def build_control_menu(self):
        """按当前模型的清单生成操作菜单：每个动作、每个开关效果都能单独触发。"""
        menu = QMenu(self)
        menu.setAttribute(Qt.WA_DeleteOnClose, False)
        menu.setStyleSheet("""
            QMenu {
                background: #ffffff;
                border: 1px solid #d0d4d9;
                border-radius: 8px;
                padding: 6px;
                font-family: "Microsoft YaHei UI";
                font-size: 9.5pt;
                color: #202124;
            }
            QMenu::item {
                padding: 6px 20px 6px 24px;
                border-radius: 5px;
                margin: 1px 2px;
            }
            QMenu::item:selected { background: #e8f0fe; color: #1a56c4; }
            QMenu::item:disabled { color: #9aa0a6; }
            QMenu::separator { height: 1px; background: #e8eaed; margin: 5px 8px; }
            QMenu::indicator { width: 14px; height: 14px; left: 6px; }
            QMenu::right-arrow { width: 10px; height: 10px; }
        """)
        if not self.controller:
            self._add_action(menu, "模型未加载", lambda: None)
            return menu

        hint = menu.addAction("左键点角色 = 互动，右键 = 本菜单")
        hint.setEnabled(False)
        menu.addSeparator()

        # 皮肤：单选切换，模型/清单/控制器整套替换
        skin_menu = menu.addMenu("皮肤")
        self._build_skin_menu(skin_menu)

        profile = self.profile
        controller = self.controller

        # 动作组：按 model3.json 里的组逐个列出（只承载特殊动作的组由下面单独列出，避免重复）
        special_groups = set(s.get("group") for s in profile.specials)
        for group, motions in profile.motions.items():
            if group in special_groups:
                continue
            sub = menu.addMenu("动作 · %s（%d）" % (group, len(motions)))
            for info in motions:
                label = "%d. %s（%.1fs%s）" % (
                    info.index + 1, info.stem, info.duration,
                    "，播完停住" if info.loop else "，单次")
                self._add_action(sub, label, lambda g=group, i=info.index: controller.play_motion(g, i))

        # 特殊动作
        if profile.specials:
            sub = menu.addMenu("特殊动作")
            for item in profile.specials:
                self._add_action(sub, item.get("label", "特殊"), lambda it=item: controller.play_motion(
                    it.get("group"), it.get("index", 0)))

        # 体型：单选组，始终有一项选中，点击当前项不取消
        radio_items = [item for item in profile.switches if item.get("radio")]
        if radio_items:
            sub = menu.addMenu("体型")
            for item in radio_items:
                sid = item.get("id")
                self._add_action(
                    sub, controller.switch_label(item),
                    lambda s=sid: self._switch_with_fit(s),
                    checkable=True, checked=controller.is_on(sid))

        # 开关效果（手部/表情/服装），可反复开关；体型单选项不混在服装组里
        groups = []
        for item in profile.switches:
            if item.get("radio"):
                continue
            name = item.get("group") or "效果开关"
            if name not in groups:
                groups.append(name)
        for name in groups:
            items = [item for item in profile.switches
                     if not item.get("radio") and (item.get("group") or "效果开关") == name]
            if not items:
                continue
            sub = menu.addMenu(name)
            for item in items:
                sid = item.get("id")
                self._add_action(
                    sub, controller.switch_label(item),
                    lambda s=sid: self._switch_with_fit(s),
                    checkable=True, checked=controller.is_on(sid))

        # 没有开关语义的模型，直接列原生表情
        if not profile.switches and profile.expressions:
            sub = menu.addMenu("表情（%d）" % len(profile.expressions))
            for exp in profile.expressions:
                self._add_action(sub, exp.name, lambda n=exp.name: controller.set_expression(n))

        menu.addSeparator()
        self._add_action(menu, "随机效果", controller.random_effect)
        self._add_action(menu, "随机动作", controller.random_motion)
        self._add_action(menu, "下一个特殊动作", controller.play_next_special)
        self._add_action(menu, "停止动作并回到待机", controller.stop_all)
        self._add_action(menu, "复位全部效果", self._reset_effects_with_fit)

        # 窗口：穿透与自适应
        win_menu = menu.addMenu("窗口")
        self._add_action(win_menu, "透明处点击穿透", self.toggle_passthrough,
                         checkable=True, checked=self.passthrough_enabled)
        self._add_action(win_menu, "窗口随体型自适应", self.toggle_autofit,
                         checkable=True, checked=self.autofit_enabled)
        self._add_action(win_menu, "适配窗口到当前体型", lambda: self.fit_window("菜单"))
        self._add_action(win_menu, "恢复默认窗口尺寸", self.reset_window)

        # 设置：星核记忆开关（每次弹出按配置重建勾选态，不需要常驻引用）
        settings_menu = menu.addMenu("设置")
        self._build_settings_menu(settings_menu)

        # AI 配置放一级菜单，避免必须展开 设置 才看到 API Key / Headless
        ai_menu = menu.addMenu("AI / Headless 配置")
        self._build_ai_menu(ai_menu)

        # 同步：账号 + P2P 配对（把同一份记忆/人格带到另一台设备）
        sync_menu = menu.addMenu("同步")
        self._build_sync_menu(sync_menu)

        menu.addSeparator()
        self._add_action(menu, "对话", self.show_dialog)
        self._add_action(menu, "隐藏到托盘", self.hide_to_tray)
        self._add_action(menu, "模型信息（控制台打印）", self.show_model_info)
        return menu

    def show_model_info(self):
        if self.profile:
            print(self.profile.summary())
        if self.controller:
            print(self.controller.describe())
        info = self.current_skin_info()
        if info is not None:
            print("[皮肤] %s" % info.describe())

    def _build_skin_menu(self, sub):
        """右键“皮肤”子菜单：只列可加载且未被设置隐藏的皮肤。"""
        skins = self._visible_skin_infos()
        if not skins:
            action = sub.addAction("没有显示的皮肤")
            action.setEnabled(False)
            return
        current_id = getattr(self, "current_skin_id", None)
        for info in skins:
            self._add_action(
                sub, info.label,
                lambda sid=info.id: self.switch_skin(sid),
                checkable=True, checked=(info.id == current_id)
            ).setToolTip("署名：%s\n许可：%s\n来源：%s" % (
                info.credit or "未标注", info.license or "未标注", info.source or "未标注"))
        current = self.current_skin_info()
        if current is not None:
            sub.addSeparator()
            credit = sub.addAction("当前署名：%s" % (current.credit or "未标注"))
            credit.setEnabled(False)
            credit.setToolTip("许可：%s\n来源：%s" % (
                current.license or "未标注", current.source or "未标注"))

    def _build_skin_visibility_menu(self, sub):
        """设置里的皮肤显示开关：勾选=在皮肤菜单与 /skin 列表显示。"""
        catalog = self._ensure_catalog()
        hidden = self._hidden_skin_ids()
        skins = catalog.playable()
        if not skins:
            action = sub.addAction("没有可显示的皮肤")
            action.setEnabled(False)
            return
        for info in skins:
            self._add_action(
                sub, info.label,
                lambda sid=info.id: self._toggle_skin_visible(sid),
                checkable=True, checked=(info.id not in hidden)
            ).setToolTip("署名：%s\n许可：%s" % (
                info.credit or "未标注", info.license or "未标注"))

    # -- 设置：星核记忆 ------------------------------------------------
    def _memory_status_snapshot(self):
        """拿一份记忆状态；控制面没起时给一个可展示的降级结果。"""
        plane = getattr(self, "control_plane", None)
        if plane is None:
            return {"available": False, "running": False, "ready": False, "starting": False,
                    "enabled": False, "last_error": "控制面未启动（--no-control）"}
        try:
            data = dict(plane.memory_status() or {})
        except Exception as exc:
            return {"available": False, "running": False, "ready": False, "starting": False,
                    "enabled": False, "last_error": str(exc)}
        data["available"] = True
        return data

    def _memory_state_text(self, state, enabled):
        if state.get("ready"):
            return "已就绪（%s）" % (state.get("persona") or "deskpet")
        if state.get("starting"):
            return "启动中…"
        if enabled:
            return "未运行：%s" % (state.get("last_error") or "未启动")
        return "已关闭"

    # -- 设置：AI 对话（API Key / Headless） ---------------------------
    def _ai_config(self):
        try:
            return pet_ai.load_ai_config()
        except Exception as exc:
            print("[AI] 读取配置失败：%s" % exc)
            return dict(pet_ai.DEFAULT_AI_CONFIG)

    def _headless_config(self):
        try:
            return pet_ai.load_headless_config()
        except Exception as exc:
            print("[AI] 读取 headless 配置失败：%s" % exc)
            return dict(pet_ai.DEFAULT_HEADLESS_CONFIG)

    def _save_ai_options(self, values):
        try:
            import deskpet_settings
            deskpet_settings.save_section("ai", values)
            return True
        except Exception as exc:
            print("[AI] 配置保存失败：%s" % exc)
            self.show_speech_bubble_segmented("AI 配置保存失败：%s" % exc)
            return False

    def _save_headless_options(self, values):
        try:
            import deskpet_settings
            deskpet_settings.save_section("headless", values)
            return True
        except Exception as exc:
            print("[AI] headless 配置保存失败：%s" % exc)
            self.show_speech_bubble_segmented("Headless 配置保存失败：%s" % exc)
            return False

    def _set_ai_mode(self, mode):
        if not self._save_ai_options({"mode": mode}):
            return
        self.api_key = pet_ai.resolve_api_key(self._ai_config())
        if mode == "headless":
            ok, detail = pet_ai.headless_ready(self._headless_config())
            msg = ("AI 模式：Headless（%s）" % ("可用" if ok else "未就绪，将用固定回复：%s" % detail))
        else:
            msg = "AI 模式：API Key（%s）" % ("已填写" if self.api_key else "未填写，将用固定回复")
        print("[AI] " + msg)
        self.show_speech_bubble_segmented(msg)

    def _prompt_ai_api_key(self):
        cfg = self._ai_config()
        current = str(cfg.get("api_key") or "")
        text, ok = QInputDialog.getText(
            self, "AI 配置",
            "填写 DashScope API Key（留空清除；也可写在 .env 的 ALIBABA_CLOUD_ACCESS_KEY_ID）：",
            echo=QLineEdit.Password, text=current)
        if not ok:
            return
        value = str(text or "").strip()
        if not self._save_ai_options({"api_key": value}):
            return
        self.api_key = pet_ai.resolve_api_key(self._ai_config())
        msg = "API Key 已保存" if value else "API Key 已清除"
        print("[AI] " + msg)
        self.show_speech_bubble_segmented(msg)

    def _prompt_headless_value(self, title, hint, key, current):
        text, ok = QInputDialog.getText(
            self, title, hint, text=str(current or ""))
        if not ok:
            return
        value = str(text or "").strip()
        if key == "timeout_secs":
            try:
                value = max(10, int(float(value or "120")))
            except Exception:
                self.show_speech_bubble_segmented("超时秒数需要是数字，例如 120")
                return
        if not self._save_headless_options({key: value}):
            return
        print("[AI] headless.%s 已更新" % key)
        self.show_speech_bubble_segmented("Headless 配置已保存：%s" % title)

    def _set_headless_kind(self, kind):
        if not self._save_headless_options({"kind": kind}):
            return
        print("[AI] headless.kind=%s" % kind)
        self.show_speech_bubble_segmented("Headless Agent 类型：%s" % kind)

    def _show_headless_status(self):
        result = pet_ai.probe_headless(self._headless_config())
        print("[AI] headless probe: %s" % result)
        if result.get("ok"):
            detail = result.get("version") or result.get("bin") or ""
            msg = "Headless 可用：%s %s" % (result.get("kind"), detail)
        else:
            msg = "Headless 未就绪：%s" % (result.get("message") or "未知原因")
        self.show_speech_bubble_segmented(msg[:180])

    def _build_ai_menu(self, sub):
        ai_cfg = self._ai_config()
        headless_cfg = self._headless_config()
        mode = str(ai_cfg.get("mode") or "api_key").strip().lower()
        key = pet_ai.resolve_api_key(ai_cfg)
        self._add_action(sub, "API Key（百炼）", lambda: self._set_ai_mode("api_key"),
                         checkable=True, checked=(mode == "api_key"))
        self._add_action(sub, "Headless Agent（本地）", lambda: self._set_ai_mode("headless"),
                         checkable=True, checked=(mode == "headless"))
        self._add_action(sub, "填写 API Key…", self._prompt_ai_api_key)
        sub.addSeparator()

        head = sub.addMenu("Headless 设置")
        kind = str(headless_cfg.get("kind") or "opencode").strip().lower()
        kind_menu = head.addMenu("Agent 类型")
        for value, label in (("opencode", "opencode"), ("qoder", "Qoder CLI"),
                             ("custom", "自定义 CLI")):
            self._add_action(kind_menu, label,
                             lambda k=value: self._set_headless_kind(k),
                             checkable=True, checked=(kind == value))
        self._add_action(
            head, "可执行文件…",
            lambda: self._prompt_headless_value(
                "Headless 可执行文件",
                "填 opencode / qodercli / 自定义 CLI 的完整路径；留空自动探测：",
                "bin", headless_cfg.get("bin") or ""))
        self._add_action(
            head, "模型…",
            lambda: self._prompt_headless_value(
                "Headless 模型",
                "opencode 填 provider/model；Qoder 填 auto/efficient 等档位；留空用默认：",
                "model", headless_cfg.get("model") or ""))
        self._add_action(
            head, "Agent 名称…",
            lambda: self._prompt_headless_value(
                "opencode Agent",
                "opencode --agent 名称（留空用默认）：",
                "agent", headless_cfg.get("agent") or ""))
        self._add_action(
            head, "超时秒数…",
            lambda: self._prompt_headless_value(
                "Headless 超时",
                "每次调用的超时秒数，默认 120：",
                "timeout_secs", str(headless_cfg.get("timeout_secs") or 120)))
        self._add_action(head, "检测 Headless 状态", self._show_headless_status)

        if mode == "headless":
            ok, detail = pet_ai.headless_ready(headless_cfg)
            status_text = "状态：%s" % ("可用" if ok else "未就绪（%s）" % detail)
        elif mode == "auto":
            status_text = "状态：自动（Key %s / Headless）" % ("有" if key else "无")
        else:
            status_text = "状态：API Key %s" % ("已填写" if key else "未填写（固定回复）")
        label = sub.addAction(status_text)
        label.setEnabled(False)

    def _ai_status_text(self):
        """对话窗口里显示当前 AI 配置，让用户一眼知道去哪里配 Headless。"""
        try:
            backend = pet_ai.resolve_backend()
        except Exception as exc:
            return "AI：配置读取失败（%s）" % exc
        kind = backend.get("kind")
        if kind == "headless":
            cfg = backend.get("config") or {}
            return "AI：Headless 模式 · %s（点「AI 配置」可修改）" % (
                cfg.get("kind") or "opencode")
        if kind == "dashscope":
            return "AI：API Key 模式 · 已配置（点「AI 配置」可切换）"
        reason = backend.get("reason") or "未配置"
        return "AI：固定回复（%s；点「AI 配置」填写 Key 或选 Headless）" % reason

    def open_ai_menu(self):
        """从对话窗口/托盘直接弹出 AI 配置菜单。"""
        menu = QMenu(self)
        self._build_ai_menu(menu)
        self._ai_menu_ref = menu
        try:
            menu.exec_(QCursor.pos())
        finally:
            self._ai_menu_ref = None
            dialog = getattr(self, "dialog_window", None)
            if dialog is not None and dialog.isVisible():
                try:
                    dialog.set_ai_status(self._ai_status_text())
                except Exception:
                    pass

    def _build_settings_menu(self, sub):
        try:
            import deskpet_settings
            cfg = deskpet_settings.section("starmem")
        except Exception as exc:
            self._add_action(sub, "配置不可用：%s" % exc, lambda: None)
            return
        enabled = bool(cfg.get("enabled"))
        semantic = bool(cfg.get("semantic"))
        write_turns = bool(cfg.get("write_turns", True))
        state = self._memory_status_snapshot()

        self._add_action(sub, "启用星核记忆", lambda: self._toggle_memory(not enabled),
                         checkable=True, checked=enabled)
        self._add_action(sub, "语义召回（慢，需本地编码器）",
                         lambda: self._toggle_memory_option("semantic", not semantic),
                         checkable=True, checked=semantic)
        self._add_action(sub, "对话写入记忆",
                         lambda: self._toggle_memory_option("write_turns", not write_turns),
                         checkable=True, checked=write_turns)
        sub.addSeparator()
        label = sub.addAction("状态：%s" % self._memory_state_text(state, enabled))
        label.setEnabled(False)
        self._add_action(sub, "打开记忆目录", lambda: self._open_memory_dir(cfg))

        # AI 对话：API Key / Headless 两种模式
        sub.addSeparator()
        self._build_ai_menu(sub.addMenu("AI 对话"))

        # 语音：识别与播放各一组开关 + 模型/音色等细项
        sub.addSeparator()
        self._build_voice_menu(sub.addMenu("语音"))

        # 皮肤显示：勾选要在右键皮肤菜单与 /skin 列表里显示的皮肤
        sub.addSeparator()
        self._build_skin_visibility_menu(sub.addMenu("皮肤显示"))

        # 全局快捷键：设置里逐项查看/修改组合键
        sub.addSeparator()
        self._build_hotkeys_menu(sub.addMenu("快捷键"))

    def _save_memory_option(self, key, value):
        try:
            import deskpet_settings
            deskpet_settings.save_section("starmem", {key: value})
            return True
        except Exception as exc:
            print("[记忆] 配置保存失败：%s" % exc)
            self.show_speech_bubble_segmented("配置保存失败：%s" % exc)
            return False

    def _toggle_memory(self, on):
        """总开关：写配置 + 后台起停常驻桥（不阻塞菜单）。"""
        if not self._save_memory_option("enabled", bool(on)):
            return
        plane = getattr(self, "control_plane", None)
        if plane is None:
            self.show_speech_bubble_segmented("星核记忆需要控制面，别用 --no-control 启动")
            return
        if not on:
            try:
                plane.stop_memory()
            except Exception as exc:
                print("[记忆] 停止失败：%s" % exc)
            self.show_speech_bubble_segmented("星核记忆：已关闭")
            return
        self.show_speech_bubble_segmented("星核记忆：启动中…")

        def worker():
            state = plane.start_memory()
            ready = bool(state.get("ready"))
            text = "星核记忆已开启" if ready else (
                "星核记忆开启失败：%s" % (state.get("last_error") or "未知原因"))
            print("[记忆] %s" % text)
            # ingest 内部会排回 Qt 主线程，别在 worker 里碰界面
            plane.ingest_event({"source": "starmem", "type": "memory.status",
                                "title": "星核记忆", "text": text, "speak": True,
                                "dedupe_key": "starmem|toggle|%s" % ready})

        threading.Thread(target=worker, name="starmem-toggle", daemon=True).start()

    def _toggle_memory_option(self, key, value):
        """子开关：写配置 + 热更新到现有客户端（语义召回/写入记忆）。"""
        if not self._save_memory_option(key, value):
            return
        plane = getattr(self, "control_plane", None)
        client = getattr(plane, "memory", None) if plane is not None else None
        if client is not None:
            client.cfg[key] = value
        label = {"semantic": "语义召回", "write_turns": "对话写入记忆"}.get(key, key)
        self.show_speech_bubble_segmented("%s：%s" % (label, "开" if value else "关"))

    def _open_memory_dir(self, cfg):
        try:
            import pet_starmem
            path = self._memory_status_snapshot().get("home") or pet_starmem.memory_home(cfg)
        except Exception:
            path = None
        if not path:
            self.show_speech_bubble_segmented("还没有记忆目录（先启用星核记忆）")
            return
        try:
            os.makedirs(path, exist_ok=True)
            if hasattr(os, "startfile"):
                os.startfile(path)
            else:
                print("[记忆] 目录：%s" % path)
        except Exception as exc:
            print("[记忆] 打开目录失败：%s" % exc)
            self.show_speech_bubble_segmented("打开目录失败：%s" % exc)

    # -- 设置：语音（识别 / 播放）--------------------------------------
    def _voice_config(self, name):
        """读 asr / tts 段；读不到返回空表，调用方按内置默认处理。"""
        try:
            import deskpet_settings
            return deskpet_settings.section(name)
        except Exception as exc:
            print("[语音] 读取 %s 配置失败：%s" % (name, exc))
            return {}

    def _save_voice_options(self, name, values, note=""):
        """写用户层配置；tts 改完立刻热更新，asr 下次识别自动生效。"""
        try:
            import deskpet_settings
            deskpet_settings.save_section(name, values)
        except Exception as exc:
            print("[语音] 保存 %s 配置失败：%s" % (name, exc))
            self.show_speech_bubble_segmented("语音配置保存失败：%s" % exc)
            return False
        if name == "tts":
            voice = getattr(self, "voice", None)
            if voice is not None:
                try:
                    voice.apply_config()
                except Exception as exc:
                    print("[语音] 热更新失败：%s" % exc)
        if note:
            self.show_speech_bubble_segmented(note)
        return True

    def _build_voice_menu(self, sub):
        self._build_asr_menu(sub.addMenu("语音识别"))
        self._build_tts_menu(sub.addMenu("语音播放"))
        sub.addSeparator()
        self._add_action(sub, "试听一句", self._test_tts)

    # -- 设置：语音识别（ASR）------------------------------------------
    def _build_asr_menu(self, sub):
        cfg = self._voice_config("asr")
        try:
            import chart.asr2 as asr
            models = asr.ASR_MODELS
            ready, detail = asr.asr_ready(cfg)
        except Exception as exc:
            models = ()
            ready, detail = False, "ASR 模块不可用：%s" % exc
        enabled = bool(cfg.get("enabled", True))
        current = str(cfg.get("model") or "")

        self._add_action(sub, "启用语音识别", lambda: self._toggle_asr(not enabled),
                         checkable=True, checked=enabled)

        model_menu = sub.addMenu("识别模型")
        for name, label in models:
            self._add_action(model_menu, "%s · %s" % (label, name),
                             lambda m=name: self._set_asr_option(
                                 {"model": m}, "识别模型：%s" % m),
                             checkable=True, checked=(name == current))
        self._add_action(model_menu, "自定义模型名…",
                         lambda: self._prompt_asr_model(current))

        auto = bool(cfg.get("auto_submit", True))
        self._add_action(sub, "识别后自动发送",
                         lambda: self._set_asr_option(
                             {"auto_submit": not auto},
                             "识别后自动发送：%s" % ("关" if auto else "开")),
                         checkable=True, checked=auto)

        silence = _as_float(cfg.get("silence_timeout"), 1.2)
        silence_menu = sub.addMenu("断句静音")
        for value in (0.8, 1.2, 2.0):
            self._add_action(silence_menu, "%.1f 秒" % value,
                             lambda v=value: self._set_asr_option(
                                 {"silence_timeout": v}, "断句静音：%.1f 秒" % v),
                             checkable=True, checked=abs(silence - value) < 0.05)

        total = _as_float(cfg.get("total_timeout"), 60.0)
        total_menu = sub.addMenu("单次最长识别")
        for value in (30, 60, 120):
            self._add_action(total_menu, "%d 秒" % value,
                             lambda v=value: self._set_asr_option(
                                 {"total_timeout": v}, "单次最长识别：%d 秒" % v),
                             checkable=True, checked=abs(total - value) < 0.5)

        key_env = str(cfg.get("api_key_env") or "ALIBABA_CLOUD_ACCESS_KEY_ID")
        key_menu = sub.addMenu("Key 环境变量")
        for name in ("ALIBABA_CLOUD_ACCESS_KEY_ID", "DASHSCOPE_API_KEY"):
            self._add_action(key_menu, "%s（%s）" % (name, "已配置" if os.getenv(name) else "未配置"),
                             lambda n=name: self._set_asr_option(
                                 {"api_key_env": n}, "识别 Key 变量：%s" % n),
                             checkable=True, checked=(name == key_env))

        status = sub.addAction("状态：%s（%s）" % ("可用" if ready else "不可用", detail))
        status.setEnabled(False)

    def _toggle_asr(self, on):
        if not self._save_voice_options("asr", {"enabled": bool(on)},
                                        "语音识别：%s" % ("开" if on else "关")):
            return
        if not on:
            self._stop_voice_recognition()

    def _set_asr_option(self, values, note):
        self._save_voice_options("asr", values, note)

    def _prompt_asr_model(self, current):
        text, ok = QInputDialog.getText(
            self, "识别模型", "填 DashScope 实时识别模型名：", text=current or "")
        text = (text or "").strip()
        if not ok or not text:
            return
        self._set_asr_option({"model": text}, "识别模型：%s" % text)

    # -- 设置：语音播放（TTS）------------------------------------------
    def _build_tts_menu(self, sub):
        cfg = self._voice_config("tts")
        try:
            import deskpet_voice as voice_mod
        except Exception as exc:
            self._add_action(sub, "语音模块不可用：%s" % exc, lambda: None)
            return
        enabled = bool(cfg.get("enabled", True))
        provider = str(cfg.get("provider") or "auto")
        model = str(cfg.get("model") or "cosyvoice-v2")
        voice_name = str(cfg.get("voice") or "longxiaochun_v2")
        edge_voice = str(cfg.get("edge_voice") or voice_mod.DEFAULT_EDGE_VOICE)
        rate = str(cfg.get("rate") or "+0%")
        volume = int(_as_float(cfg.get("volume"), 90))
        lip_sync = bool(cfg.get("lip_sync", True))

        def usable(name):
            try:
                chain = voice_mod.provider_chain(dict(cfg, provider=name))
                return bool(chain and chain[0].available())
            except Exception:
                return False

        self._add_action(sub, "启用语音播放", lambda: self._toggle_tts(not enabled),
                         checkable=True, checked=enabled)

        engine_menu = sub.addMenu("播放引擎")
        for name, label in voice_mod.PROVIDER_LABELS.items():
            mark = "" if name == "auto" or usable(name) else "（不可用）"
            self._add_action(
                engine_menu, "%s%s" % (label, mark),
                lambda n=name: self._save_voice_options(
                    "tts", {"provider": n}, "播放引擎：%s" % voice_mod.PROVIDER_LABELS.get(n, n)),
                checkable=True, checked=(name == provider))

        model_menu = sub.addMenu("语音模型")
        for name, label in voice_mod.DASHSCOPE_MODELS:
            self._add_action(model_menu, "%s · %s" % (label, name),
                             lambda m=name: self._save_voice_options(
                                 "tts", {"model": m}, "语音模型：%s" % m),
                             checkable=True, checked=(name == model))
        self._add_action(model_menu, "自定义模型名…",
                         lambda: self._prompt_tts_value(
                             "语音模型", "填 DashScope 语音合成模型名：", model, "model"))

        timbre_menu = sub.addMenu("音色")
        cosy_menu = timbre_menu.addMenu("CosyVoice 音色")
        for name, label in voice_mod.COSYVOICE_VOICES:
            self._add_action(cosy_menu, label,
                             lambda n=name: self._save_voice_options(
                                 "tts", {"voice": n}, "音色：%s" % label),
                             checkable=True, checked=(name == voice_name))
        edge_menu = timbre_menu.addMenu("Edge TTS 音色")
        for name, label in voice_mod.EDGE_VOICES:
            self._add_action(edge_menu, "%s · %s" % (label, name),
                             lambda n=name: self._save_voice_options(
                                 "tts", {"edge_voice": n}, "Edge 音色：%s" % label),
                             checkable=True, checked=(name == edge_voice))
        sapi_menu = timbre_menu.addMenu("系统 SAPI 音色")
        sapi_menu.aboutToShow.connect(
            lambda m=sapi_menu, cur=str(cfg.get("sapi_voice") or ""): self._fill_sapi_voices(m, cur))
        self._add_action(timbre_menu, "自定义音色名…",
                         lambda: self._prompt_tts_value(
                             "音色", "填音色名（CosyVoice voice 参数或 SAPI 音色全名）：",
                             voice_name, "voice"))

        rate_menu = sub.addMenu("语速")
        for value, label in voice_mod.RATE_CHOICES:
            self._add_action(rate_menu, label,
                             lambda v=value: self._save_voice_options(
                                 "tts", {"rate": v}, "语速：%s" % label),
                             checkable=True, checked=(value == rate))

        volume_menu = sub.addMenu("音量")
        for value, label in voice_mod.VOLUME_CHOICES:
            self._add_action(volume_menu, label,
                             lambda v=value: self._save_voice_options(
                                 "tts", {"volume": v}, "音量：%s" % label),
                             checkable=True, checked=(value == volume))

        self._add_action(sub, "口型同步", lambda: self._save_voice_options(
            "tts", {"lip_sync": not lip_sync},
            "口型同步：%s" % ("关" if lip_sync else "开")),
            checkable=True, checked=lip_sync)

        avail = [p.name for p in voice_mod.provider_chain(cfg) if p.available()]
        if not enabled:
            detail = "已关闭"
        else:
            detail = "引擎 %s · 模型 %s · 音色 %s · 可用 %s" % (
                voice_mod.PROVIDER_LABELS.get(provider, provider), model, voice_name,
                "/".join(avail) if avail else "无（检查 Key 与依赖）")
        status = sub.addAction("状态：%s" % detail)
        status.setEnabled(False)

    def _toggle_tts(self, on):
        if not self._save_voice_options("tts", {"enabled": bool(on)},
                                        "语音播放：%s" % ("开" if on else "关")):
            return
        if not on:
            voice = getattr(self, "voice", None)
            if voice is not None:
                try:
                    voice.stop_all()
                except Exception as exc:
                    print("[语音] 停止播放失败：%s" % exc)

    def _prompt_tts_value(self, title, hint, current, key):
        text, ok = QInputDialog.getText(self, title, hint, text=current or "")
        text = (text or "").strip()
        if not ok or not text:
            return
        self._save_voice_options("tts", {key: text}, "%s：%s" % (title, text))

    def _fill_sapi_voices(self, menu, current):
        """子菜单弹出时再枚举系统音色（PowerShell 调用较慢，结果有缓存）。"""
        try:
            import deskpet_voice as voice_mod
            voices = voice_mod.SapiProvider.list_voices()
        except Exception as exc:
            voices = []
            print("[语音] 枚举系统音色失败：%s" % exc)
        menu.clear()
        self._add_action(menu, "系统默认音色",
                         lambda: self._save_voice_options(
                             "tts", {"sapi_voice": ""}, "SAPI 音色：系统默认"),
                         checkable=True, checked=not current)
        for name in voices:
            self._add_action(menu, name,
                             lambda n=name: self._save_voice_options(
                                 "tts", {"sapi_voice": n}, "SAPI 音色：%s" % n),
                             checkable=True, checked=(name == current))
        if not voices:
            note = menu.addAction("没有枚举到系统音色")
            note.setEnabled(False)

    def _test_tts(self):
        voice = getattr(self, "voice", None)
        if voice is None:
            self.show_speech_bubble_segmented("语音服务未启动（看控制台日志）")
            return
        result = voice.submit("你好，我是大肥鱼，现在这样说话。")
        if result.get("ok"):
            self.show_speech_bubble_segmented("试听中…", speak=False)
        else:
            self.show_speech_bubble_segmented("试听失败：%s" % result.get("message"))

    # -- 同步：账号 + P2P 配对 ------------------------------------------
    def _sync_status_snapshot(self):
        plane = getattr(self, "control_plane", None)
        if plane is None:
            return {"available": False, "state": "idle", "account": {},
                    "error": "控制面未启动（--no-control）"}
        try:
            data = dict(plane.sync_status() or {})
        except Exception as exc:
            return {"available": False, "state": "idle", "account": {}, "error": str(exc)}
        data["available"] = True
        return data

    def _sync_state_text(self, state):
        if not state.get("available"):
            return state.get("error") or "控制面未启动"
        account = state.get("account") or {}
        if not account.get("configured"):
            return "未登录（先注册同步账号）"
        name = account.get("username") or "?"
        device = account.get("device_name") or "?"
        if not account.get("logged_in"):
            return "账号 %s 未登录（同步需要密码）" % name
        phase = state.get("state") or "idle"
        if phase == "hosting":
            return "等待配对：%s" % (state.get("code") or "")
        if phase == "joining":
            return "正在找设备/连接…"
        if phase == "syncing":
            return "同步中…"
        if phase == "error":
            return "上次失败：%s" % (state.get("error") or "未知")
        last = state.get("last_result") or {}
        if phase == "done" and last:
            return "已登录 %s@%s｜上次收 %s 发 %s" % (
                name, device, last.get("received", 0), last.get("sent", 0))
        return "已登录 %s@%s" % (name, device)

    def _sync_notify(self, text, state="info"):
        """从任意线程往气泡推一条同步消息（ingest 会排回主线程）。"""
        print("[同步] %s" % text)
        plane = getattr(self, "control_plane", None)
        if plane is None:
            return
        try:
            plane.ingest_event({"source": "sync", "type": "sync.%s" % state,
                                "title": "同步", "text": text, "speak": True,
                                "dedupe_key": "sync|ui|%s" % text[:40]})
        except Exception as exc:
            print("[同步] 提示失败：%s" % exc)

    def _build_sync_menu(self, sub):
        state = self._sync_status_snapshot()
        account = state.get("account") or {}
        label = sub.addAction("状态：%s" % self._sync_state_text(state))
        label.setEnabled(False)
        sub.addSeparator()
        if account.get("logged_in"):
            self._add_action(sub, "退出同步登录", self._sync_logout)
        elif account.get("configured"):
            self._add_action(sub, "登录同步账号（%s）" % account.get("username"), self._sync_login)
        else:
            self._add_action(sub, "注册同步账号…", self._sync_register)
            self._add_action(sub, "用已有账号登录…", self._sync_login)
        sub.addSeparator()
        self._add_action(sub, "生成配对码（本机等对方）", self._sync_host)
        self._add_action(sub, "输入配对码（连对方）…", self._sync_join)
        if state.get("busy"):
            self._add_action(sub, "取消当前同步", self._sync_cancel)
        policy = ((state.get("config") or {}).get("delete_policy") or "keep")
        self._add_action(sub, "删除也同步到对方（默认只增不删）",
                         lambda: self._sync_set_policy("keep" if policy == "propagate" else "propagate"),
                         checkable=True, checked=(policy == "propagate"))
        sub.addSeparator()
        ledger = state.get("ledger") or {}
        info = sub.addAction("已见 %s 条 / 墓碑 %s 条 / 设备 %s 台" % (
            ledger.get("records_known", 0), ledger.get("tombstones", 0),
            len(ledger.get("peers") or [])))
        info.setEnabled(False)
        self._add_action(sub, "打开同步目录", self._open_sync_dir)

    def _sync_credentials(self, title):
        username, ok = QInputDialog.getText(self, title, "同步账号（两台设备必须同一个）：")
        if not ok or not str(username).strip():
            return None
        password, ok = QInputDialog.getText(self, title, "密码（至少 8 位，不会离开本机）：",
                                            QLineEdit.Password)
        if not ok or not password:
            return None
        return str(username).strip(), str(password)

    def _sync_register(self):
        creds = self._sync_credentials("注册同步账号")
        if not creds:
            return
        username, password = creds

        def worker():
            plane = getattr(self, "control_plane", None)
            if plane is None:
                self._sync_notify("同步需要控制面，别用 --no-control 启动")
                return
            try:
                data = plane.sync_account().register(username, password, remember=True)
                self._sync_notify("同步账号已注册：%s（设备 %s）；另一台设备用同一账号密码登录即可"
                                  % (data.get("username"), data.get("device_name")))
            except Exception as exc:
                self._sync_notify("注册失败：%s" % getattr(exc, "message", exc), state="error")

        threading.Thread(target=worker, name="sync-register", daemon=True).start()

    def _sync_login(self):
        creds = self._sync_credentials("登录同步账号")
        if not creds:
            return
        username, password = creds

        def worker():
            plane = getattr(self, "control_plane", None)
            if plane is None:
                self._sync_notify("同步需要控制面，别用 --no-control 启动")
                return
            try:
                data = plane.sync_account().login(username, password, remember=True)
                self._sync_notify("同步账号已登录：%s（设备 %s）"
                                  % (data.get("username"), data.get("device_name")))
            except Exception as exc:
                self._sync_notify("登录失败：%s" % getattr(exc, "message", exc), state="error")

        threading.Thread(target=worker, name="sync-login", daemon=True).start()

    def _sync_logout(self):
        plane = getattr(self, "control_plane", None)
        if plane is None:
            return
        try:
            plane.sync_cancel()
            plane.sync_account().logout()
            self._sync_notify("已退出同步登录（本机不再保存同步密钥）")
        except Exception as exc:
            self._sync_notify("退出失败：%s" % getattr(exc, "message", exc), state="error")

    def _sync_host(self):
        state = self._sync_status_snapshot()
        if not (state.get("account") or {}).get("logged_in"):
            self._sync_notify("先注册/登录同步账号")
            return

        def worker():
            plane = getattr(self, "control_plane", None)
            if plane is None:
                self._sync_notify("同步需要控制面，别用 --no-control 启动")
                return
            try:
                ready = plane.ensure_memory_ready()
                if not ready.get("ready"):
                    self._sync_notify("同步前要先启用星核记忆：%s"
                                      % (ready.get("last_error") or "未就绪"), state="error")
                    return
                res = plane.sync_peer().start_host()
                if not res.get("ok"):
                    self._sync_notify("开房失败：%s" % res.get("message"), state="error")
                    return
                self._sync_notify("配对码 %s（端口 %d，本机 %s）。在另一台设备点"
                                  "「输入配对码」填这 8 位"
                                  % (res.get("display"), res.get("port"), res.get("address")))
            except Exception as exc:
                self._sync_notify("开房失败：%s" % exc, state="error")

        threading.Thread(target=worker, name="sync-host", daemon=True).start()

    def _sync_join(self):
        state = self._sync_status_snapshot()
        if not (state.get("account") or {}).get("logged_in"):
            self._sync_notify("先注册/登录同步账号")
            return
        code, ok = QInputDialog.getText(self, "输入配对码",
                                        "另一台设备显示的 8 位配对码（可用 - 分隔）：")
        if not ok or not str(code).strip():
            return
        address, ok = QInputDialog.getText(
            self, "对方地址（可留空）",
            "同一局域网留空自动发现；跨网段填 IP:端口：")
        if not ok:
            return

        def worker():
            plane = getattr(self, "control_plane", None)
            if plane is None:
                self._sync_notify("同步需要控制面，别用 --no-control 启动")
                return
            try:
                ready = plane.ensure_memory_ready()
                if not ready.get("ready"):
                    self._sync_notify("同步前要先启用星核记忆：%s"
                                      % (ready.get("last_error") or "未就绪"), state="error")
                    return
                res = plane.sync_peer().join(str(code).strip(), str(address).strip() or None)
                if not res.get("ok"):
                    self._sync_notify("发起失败：%s" % res.get("message"), state="error")
                    return
                self._sync_notify("开始同步：%s" % res.get("address"))
            except Exception as exc:
                self._sync_notify("发起失败：%s" % exc, state="error")

        threading.Thread(target=worker, name="sync-join", daemon=True).start()

    def _sync_cancel(self):
        plane = getattr(self, "control_plane", None)
        if plane is None:
            return
        plane.sync_cancel()
        self._sync_notify("已取消当前同步")

    def _sync_set_policy(self, value):
        try:
            import deskpet_settings
            deskpet_settings.save_section("sync", {"delete_policy": value})
        except Exception as exc:
            self._sync_notify("配置保存失败：%s" % exc, state="error")
            return
        plane = getattr(self, "control_plane", None)
        if plane is not None:
            plane.sync_reload()
        self._sync_notify("删除策略：%s" % ("跟随对方删除（会真删本地记忆）"
                                           if value == "propagate" else "只增不删（默认，最安全）"))

    def _open_sync_dir(self):
        plane = getattr(self, "control_plane", None)
        if plane is None:
            self._sync_notify("控制面未启动，找不到同步目录")
            return
        try:
            path = plane.sync_dir()
            os.makedirs(path, exist_ok=True)
            if hasattr(os, "startfile"):
                os.startfile(path)
            else:
                print("[同步] 目录：%s" % path)
        except Exception as exc:
            self._sync_notify("打开目录失败：%s" % exc, state="error")

    def open_control_menu(self):
        """弹出右键菜单；桌宠窗口不接受焦点，Qt 的弹出抓取拿不到外部点击，
        所以由外壳鼠标钩子兜底：菜单矩形外的任意按键都回来关掉它。"""
        menu = self.build_control_menu()
        self.control_menu = menu
        try:
            # 菜单显示后立刻登记矩形，别等 60ms 的看门狗
            QTimer.singleShot(0, self._refresh_popup_rects)
            menu.exec_(QCursor.pos())
        finally:
            self.control_menu = None
            self._refresh_popup_rects()

    def _refresh_popup_rects(self):
        shell = getattr(self, "shell", None)
        if shell is not None and hasattr(shell, "refresh_popup_rects"):
            try:
                shell.refresh_popup_rects()
            except Exception:
                pass

    def _close_popup_menu(self):
        """外壳钩子判定点在菜单外：关掉菜单（exec_ 随之返回）。"""
        menu = getattr(self, "control_menu", None)
        if menu is not None:
            menu.close()
            return
        popup = QApplication.activePopupWidget()
        if popup is not None:
            popup.close()

    def toggle_buttons(self):
        """保留旧接口：现在改为弹出完整操作菜单。"""
        self.open_control_menu()

    def show_buttons(self):
        self.open_control_menu()

    def hide_buttons(self):
        pass

    def show_dialog(self, toggle=True):
        """显示对话输入框；toggle=False 时已打开只聚焦输入框，不关闭。"""
        print("显示对话输入框")
        # 确保在主线程中执行GUI操作
        if not self.model:
            return

        # 使用QTimer确保在主线程中执行GUI操作
        QTimer.singleShot(0, lambda: self._show_dialog_ui(toggle=bool(toggle)))

    def hide_dialog(self):
        """隐藏对话输入框"""
        self._stop_voice_recognition()
        if self.dialog_window and self.dialog_window.isVisible():
            self.dialog_window.close()
            self.dialog_window = None

    def _stop_voice_recognition(self):
        """停止正在跑的录音线程，释放麦克风（不阻塞 UI）。"""
        thread = getattr(self, "voice_thread", None)
        if thread is not None and thread.isRunning():
            try:
                thread.cancel()
            except Exception as exc:
                print("[语音] 取消录音失败：%s" % exc)
        
    def _focus_dialog_window(self, dialog):
        """把对话窗口置前，并把键盘焦点放到输入框。"""
        if dialog is None:
            return
        try:
            dialog.show()
            dialog.raise_()
            dialog.activateWindow()
            dialog.setFocusPolicy(Qt.StrongFocus)
            dialog.setFocus(Qt.ActiveWindowFocusReason)
            if hasattr(dialog, "text_edit"):
                dialog.text_edit.setFocusPolicy(Qt.StrongFocus)
                dialog.text_edit.setFocus(Qt.ActiveWindowFocusReason)
            dialog.setWindowState(
                (dialog.windowState() & ~Qt.WindowMinimized) | Qt.WindowActive)
            if hasattr(dialog, "ensure_focus"):
                dialog.ensure_focus()
            if hasattr(dialog, "text_edit"):
                dialog.text_edit.setFocus(Qt.ActiveWindowFocusReason)
        except Exception as exc:
            print("[对话] 聚焦输入框失败（忽略）：%s" % exc)
        try:
            if sys.platform.startswith("win"):
                _force_foreground_window(dialog.winId())
        except Exception as exc:
            print("[对话] 置前窗口失败（忽略）：%s" % exc)

    def _show_dialog_ui(self, toggle=True):
        """在主线程中显示对话框UI；toggle=False 时已打开只聚焦不关闭。"""
        if self.dialog_window and self.dialog_window.isVisible():
            if toggle:
                self.hide_dialog()
            else:
                self._focus_dialog_window(self.dialog_window)
            return

        # 创建新的对话框
        self.dialog_window = DialogWindow(self)

        # 连接信号：AI 配置按钮 + 当前 AI 状态提示
        try:
            self.dialog_window.set_ai_status(self._ai_status_text())
        except Exception as exc:
            print("[AI] 刷新对话窗口状态失败：%s" % exc)
        self.dialog_window.ai_config_requested.connect(self.open_ai_menu)
        self.dialog_window.finished.connect(self._on_dialog_finished)

        # 显示并聚焦输入框
        self._focus_dialog_window(self.dialog_window)

        # 启动语音识别
        self.start_voice_recognition()
        
    def start_voice_recognition(self):
        """启动语音识别（设置里关掉、或 Key 缺失时只留手动输入，不去抢麦克风）。"""
        cfg = self._voice_config("asr")
        if not cfg.get("enabled", True):
            print("[语音] 识别已在设置里关闭")
            if self.dialog_window:
                self.dialog_window.text_edit.setPlaceholderText(
                    "语音识别已关闭（右键 → 设置 → 语音）")
            return
        try:
            import chart.asr2 as asr
            ready, detail = asr.asr_ready(cfg)
        except Exception as exc:
            ready, detail = False, str(exc)
        if not ready:
            print("[语音] 识别不可用：%s" % detail)
            if self.dialog_window:
                self.dialog_window.text_edit.setPlaceholderText(
                    "语音识别不可用：%s（可手动输入）" % detail)
            return

        print("开始语音识别...")
        if self.dialog_window:
            self.dialog_window.text_edit.setPlaceholderText("正在聆听，请说话...")
        
        # 创建并启动语音识别线程
        self.voice_thread = VoiceRecognitionThread()
        self.voice_thread.recognition_finished.connect(self.on_voice_recognition_finished)
        self.voice_thread.recognition_error.connect(self.on_voice_recognition_error)
        self.voice_thread.start()
        
    def on_voice_recognition_finished(self, text):
        """语音识别完成回调"""
        print(f"语音识别完成: {text}")
        if text and self.dialog_window:
            self.dialog_window.text_edit.setPlainText(text)
            # 自动提交对话（设置里可关：只填字，让用户自己确认）
            if self._voice_config("asr").get("auto_submit", True):
                self.process_dialog_text(text)
        elif self.dialog_window:
            self.dialog_window.text_edit.setPlaceholderText("未识别到语音，请重试或手动输入")
            
    def on_voice_recognition_error(self, error):
        """语音识别错误回调"""
        print(f"语音识别出错: {error}")
        if self.dialog_window:
            hint = "请检查API Key是否有效（阿里云百炼控制台）"
            self.dialog_window.text_edit.setPlaceholderText(hint)
            
    def process_dialog_text(self, text):
        """处理对话文本：记忆指令优先，其次按配置选择 API Key / Headless / 固定兜底。"""
        if not text:
            return
        text = str(text).strip()
        if not text:
            return

        # 「记住… / 想想…」：不依赖 AI，直接操作星核记忆，没配 AI 时也能用
        command = pet_ai.parse_memory_command(text)
        if command is not None:
            action, content = command
            plane = getattr(self, "control_plane", None)
            self.memory_thread = MemoryCommandThread(plane, action, content)
            self.memory_thread.reply_ready.connect(self.on_memory_command_reply)
            self.memory_thread.start()
            return

        backend = pet_ai.resolve_backend()
        kind = backend.get("kind")
        # 兼容旧测试/外部脚本直接注入 widget.api_key 的用法
        if (kind == "fallback" and backend.get("mode") == "api_key"
                and getattr(self, "api_key", "")):
            backend = {"kind": "dashscope", "mode": "api_key",
                       "api_key": self.api_key}
            kind = "dashscope"
        if kind == "fallback":
            msg = pet_ai.pick_fallback_reply()
            print("[对话] AI 不可用（%s）：%s" % (backend.get("reason") or "未配置", msg))
            self.show_speech_bubble_segmented(msg)
            return

        # 在后台线程中处理对话；开着星核记忆时把召回函数一起带进去（在子线程里查，不卡 UI）
        if kind == "headless":
            self.qwen_thread = QwenResponseThread(
                "", text, self.conversation_history,
                memory=self.memory_context_provider(),
                persona=PERSONA_PROMPT,
                backend="headless",
                agent_config=backend.get("config") or {},
                agent_session=getattr(self, "agent_session", ""),
            )
        else:
            self.api_key = backend.get("api_key") or self.api_key
            self.qwen_thread = QwenResponseThread(
                backend.get("api_key") or "", text, self.conversation_history,
                memory=self.memory_context_provider(),
                persona=PERSONA_PROMPT,
                backend="dashscope",
            )
        self.qwen_thread.response_ready.connect(self.on_qwen_response_ready)
        self.qwen_thread.response_error.connect(self.on_qwen_response_error)
        self.qwen_thread.start()

    def on_memory_command_reply(self, reply):
        """显示「记住… / 想想…」的结果，不写入对话历史。"""
        reply = (reply or "").strip()
        if not reply:
            return
        print("[记忆指令] " + reply)
        self.show_speech_bubble_segmented(reply)
        if self.model:
            try:
                self.model.SetRandomExpression()
            except Exception as e:
                print("[表情] SetRandomExpression 失败：%s" % e)

    def memory_context_provider(self):
        """返回「问题 -> system 文本」；星核记忆没开就返回 None（等于完全不走记忆）。"""
        plane = getattr(self, "control_plane", None)
        if plane is None:
            return None
        client = getattr(plane, "memory", None)
        if client is None or not getattr(client, "available", lambda: False)():
            return None
        return plane.memory_recall
    
    def on_qwen_response_ready(self, user_text, reply, history):
        """对话响应准备好的回调"""
        # 直接使用子线程已返回的更新后对话历史，不再二次请求（避免重复阻塞请求）
        self.conversation_history = history or self.conversation_history
        thread = getattr(self, "qwen_thread", None)
        if getattr(thread, "backend", "") == "headless":
            session = getattr(thread, "agent_session", "") or ""
            if session:
                self.agent_session = session
        self._save_history(self.conversation_history)

        # 压成桌宠该说的长度（模型偶尔还是会写小作文），再整段一次显示并跟随语音开关播报
        reply = self._tame_reply(reply)
        self.show_speech_bubble_segmented(reply)

        # 写完存：这轮问答落一条星核记忆（后台线程，失败不影响表现）
        self.memory_write_turn(user_text, reply)

        # 触发表情变化（加保护，避免 live2d C 扩展异常把进程带崩）
        if self.model:
            try:
                self.model.SetRandomExpression()
            except Exception as e:
                print("[表情] SetRandomExpression 失败：%s" % e)

    @staticmethod
    def _tame_reply(text, limit=120):
        """把过长的回复截到一两句：优先在句末标点收尾，加省略号。"""
        text = (text or "").strip()
        if not text or len(text) <= limit:
            return text
        cut = max(text.rfind(mark, 0, limit) for mark in "。！？!?；;\n")
        if cut >= limit // 3:
            text = text[:cut + 1]
        else:
            text = text[:limit]
        return text.rstrip("，、,  ") + "…"

    # -- 对话历史持久化 ------------------------------------------------
    def _load_history(self):
        """读回上次的最近若干条消息；文件缺失/损坏都当空历史。"""
        try:
            with open(chat_history_path(), encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data, dict):
                self.agent_session = str(data.get("agent_session") or "").strip()
            messages = [m for m in (data.get("messages") or [])
                        if isinstance(m, dict) and m.get("role") in ("user", "assistant")
                        and isinstance(m.get("content"), str)]
            return messages[-HISTORY_MAX_MESSAGES:]
        except FileNotFoundError:
            return []
        except Exception as exc:
            print("[会话] 历史读取失败，从空开始：%s" % exc)
            return []

    def _save_history(self, history):
        """原子写回最近若干条消息；失败只打日志，不影响对话。"""
        messages = [m for m in (history or [])
                    if isinstance(m, dict) and m.get("role") in ("user", "assistant")
                    and isinstance(m.get("content"), str)][-HISTORY_MAX_MESSAGES:]
        try:
            path = chat_history_path()
            parent = os.path.dirname(path)
            if parent:
                os.makedirs(parent, exist_ok=True)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"messages": messages,
                           "agent_session": getattr(self, "agent_session", "") or ""},
                          f, ensure_ascii=False)
            os.replace(tmp, path)
        except Exception as exc:
            print("[会话] 历史保存失败（忽略）：%s" % exc)

    def memory_write_turn(self, user_text, reply):
        """把一轮问答写进星核记忆；没开/失败都静默跳过，不弹“记下啦”气泡。"""
        plane = getattr(self, "control_plane", None)
        if plane is None:
            return
        client = getattr(plane, "memory", None)
        if client is None or not getattr(client, "available", lambda: False)():
            return

        def worker():
            try:
                result = plane.memory_write(user_text, reply)
                skipped = result.get("skipped") or (result.get("data") or {}).get("skipped")
                if result.get("ok") and not skipped:
                    # 只留调试日志，不往气泡里播报“记下了”，避免像在存档
                    print("[记忆] 已静默写入一条：%s" % ((user_text or "")[:20] or "刚才那段"))
            except Exception as exc:
                print("[记忆] 写入异常（忽略）：%s" % exc)

        threading.Thread(target=worker, name="starmem-write", daemon=True).start()
            
    def on_qwen_response_error(self, error_msg):
        """Qwen响应错误的回调"""
        print(error_msg)
        self.show_speech_bubble(error_msg)
        
    def play_tts_in_thread(self, text):
        """播放回复：优先走统一语音服务（设置里的开关/模型/音色都在这条链上）。"""
        if not self._voice_config("tts").get("enabled", True):
            print("[语音] 播报已在设置里关闭，只出气泡")
            return
        voice = getattr(self, "voice", None)
        if voice is not None:
            try:
                result = voice.submit(text)
                if not result.get("ok"):
                    print("[语音] %s" % result.get("message"))
            except Exception as exc:
                print("[语音] 播放失败：%s" % exc)
            return

        # 统一服务起不来时退回旧 TTS（同样受 tts.enabled 约束）
        def tts_worker():
            try:
                print("正在调用TTS播放回复...")
                tts.realtime_tts_speak(text)
                print("TTS播放完成")
            except Exception as e:
                print(f"TTS播放出错: {e}")
                
        tts_thread = threading.Thread(target=tts_worker, daemon=True)
        tts_thread.start()
        
    def show_speech_bubble(self, text, speak=True):
        """兼容旧入口：统一走自适应气泡。"""
        self.show_speech_bubble_segmented(text, speak=speak)

    def show_speech_bubble_segmented(self, text, speak=True):
        """显示会话气泡并跟随全局语音播放开关播报；speak=False 只出气泡。"""
        self.hide_speech_bubble()
        self.speech_bubble = SpeechBubbleWindow(text, self)
        self._place_bubble()
        self.speech_bubble.show()
        token = self._bubble_token
        QTimer.singleShot(3000, lambda: self._hide_bubble_if(token))
        if speak:
            self.play_tts_in_thread(text)

    def _hide_bubble_if(self, token):
        if token == self._bubble_token:
            self.hide_speech_bubble()

    def _place_bubble(self):
        """气泡在桌宠上方居中；上方放不下就放到下方，再按屏幕可用区域夹紧。"""
        bubble = getattr(self, "speech_bubble", None)
        if bubble is None:
            return
        screen = QApplication.desktop().availableGeometry(self)
        bw, bh = bubble.width(), bubble.height()
        x = self.x() + (self.width() - bw) // 2
        y = self.y() - bh - 10
        if y < screen.top() + 4:
            y = self.y() + self.height() + 10
        x = max(screen.left() + 4, min(x, screen.right() - bw - 3))
        y = max(screen.top() + 4, min(y, screen.bottom() - bh - 3))
        bubble.move(x, y)

    def hide_speech_bubble(self):
        """隐藏会话气泡；递增代次，让排队中的旧定时器失效。"""
        self._bubble_token += 1
        if self.speech_bubble:
            self.speech_bubble.close()
            self.speech_bubble.deleteLater()
            self.speech_bubble = None
            
    def start_global_hotkey_listener(self):
        """按配置注册全局快捷键（keyboard 库自带后台监听线程）。"""
        self._apply_hotkeys()

    def _hotkey_config(self):
        """读取 hotkeys 配置段（三层合并）。"""
        try:
            import deskpet_settings
            return deskpet_settings.section("hotkeys")
        except Exception as exc:
            print("[快捷键] 读取配置失败：%s" % exc)
            cfg = {"enabled": True}
            cfg.update(deskpet_hotkeys.DEFAULTS)
            return cfg

    def _build_hotkeys_menu(self, sub):
        cfg = self._hotkey_config()
        enabled = bool(cfg.get("enabled", True))
        hint = sub.addAction("点一项修改；留空清除（如 ctrl+space）")
        hint.setEnabled(False)
        self._add_action(sub, "启用全局快捷键",
                         lambda: self._set_hotkeys_enabled(not enabled),
                         checkable=True, checked=enabled)
        sub.addSeparator()
        for action, label, _default in deskpet_hotkeys.ACTIONS:
            raw = cfg.get(action, deskpet_hotkeys.DEFAULTS.get(action, ""))
            try:
                combo = deskpet_hotkeys.normalize_hotkey(raw)
            except ValueError:
                combo = str(raw or "").strip()
            self._add_action(
                sub, "%s：%s" % (label, combo or "未设置"),
                lambda a=action: self._prompt_hotkey(a))
        sub.addSeparator()
        self._add_action(sub, "恢复默认快捷键", self._reset_hotkeys)
        errors = getattr(self, "hotkey_errors", None) or []
        if errors:
            note = sub.addAction("注册提示：%s" % errors[0])
            note.setEnabled(False)
            if len(errors) > 1:
                more = sub.addAction("另有 %d 条提示（见日志）" % (len(errors) - 1))
                more.setEnabled(False)

    def _save_hotkey_options(self, values):
        try:
            import deskpet_settings
            deskpet_settings.save_section("hotkeys", values)
            return True
        except Exception as exc:
            print("[快捷键] 配置保存失败：%s" % exc)
            self.show_speech_bubble_segmented("快捷键保存失败：%s" % exc)
            return False

    def _apply_hotkeys(self):
        """按当前配置重建全部全局快捷键注册。"""
        registry = getattr(self, "hotkey_registry", None)
        if registry is None:
            registry = deskpet_hotkeys.HotkeyRegistry(keyboard)
            self.hotkey_registry = registry
        cfg = self._hotkey_config()
        self.hotkey_errors = []
        if not bool(cfg.get("enabled", True)):
            registry.clear()
            print("[快捷键] 已在设置中关闭")
            return []
        bindings, errors = deskpet_hotkeys.resolve_bindings(cfg)
        errors = list(errors)
        try:
            errors.extend(registry.apply(
                bindings, lambda action: self.hotkey_triggered.emit(action)))
        except Exception as exc:
            errors.append("快捷键注册异常：%s" % exc)
        self.hotkey_errors = errors
        for msg in errors:
            print("[快捷键] %s" % msg)
        if not bindings and not errors:
            print("[快捷键] 没有绑定任何快捷键")
        return errors

    def _hotkey_notice(self, text, errors=None):
        message = text
        if errors:
            message += "\n%d 项未生效：%s" % (len(errors), errors[0])
        self.show_speech_bubble_segmented(message)

    def _set_hotkeys_enabled(self, on):
        if not self._save_hotkey_options({"enabled": bool(on)}):
            return
        errors = self._apply_hotkeys()
        self._hotkey_notice("全局快捷键已%s" % ("开启" if on else "关闭"), errors)

    def _set_hotkey(self, action, combo):
        """校验并保存单个动作的快捷键，然后立即重注册。"""
        label = deskpet_hotkeys.ACTION_LABELS.get(action, action)
        try:
            normalized = deskpet_hotkeys.normalize_hotkey(combo)
        except ValueError as exc:
            self.show_speech_bubble_segmented("快捷键无效：%s" % exc)
            return False
        if normalized:
            cfg = self._hotkey_config()
            for other in deskpet_hotkeys.ACTION_ORDER:
                if other == action:
                    continue
                try:
                    other_combo = deskpet_hotkeys.normalize_hotkey(
                        cfg.get(other, deskpet_hotkeys.DEFAULTS.get(other, "")))
                except ValueError:
                    continue
                if other_combo == normalized:
                    self.show_speech_bubble_segmented(
                        "与「%s」冲突：%s" % (
                            deskpet_hotkeys.ACTION_LABELS.get(other, other), normalized))
                    return False
        if not self._save_hotkey_options({action: normalized}):
            return False
        errors = self._apply_hotkeys()
        if normalized:
            self._hotkey_notice("%s：%s" % (label, normalized), errors)
        else:
            self._hotkey_notice("已清除快捷键：%s" % label, errors)
        return True

    def _prompt_hotkey(self, action):
        cfg = self._hotkey_config()
        label = deskpet_hotkeys.ACTION_LABELS.get(action, action)
        current = cfg.get(action, deskpet_hotkeys.DEFAULTS.get(action, ""))
        text, ok = QInputDialog.getText(
            self, "快捷键 - %s" % label,
            "输入组合键（如 ctrl+space；留空清除）：",
            text=str(current or ""))
        if not ok:
            return
        self._set_hotkey(action, text)

    def _reset_hotkeys(self):
        values = {"enabled": True}
        values.update(deskpet_hotkeys.DEFAULTS)
        if not self._save_hotkey_options(values):
            return
        errors = self._apply_hotkeys()
        self._hotkey_notice("已恢复默认快捷键", errors)

    def _on_hotkey_triggered(self, action):
        """全局快捷键回调切回主线程后的分发。"""
        print("[快捷键] 触发：%s" % deskpet_hotkeys.ACTION_LABELS.get(action, action))
        try:
            if action in ("open_chat", "toggle_chat"):
                # 快速对话与切换对话窗口都按切换处理：未打开则打开并聚焦输入框，
                # 已打开再按一次隐藏（与 Ctrl+Shift+Space 行为一致）。
                self.show_dialog()
            elif action == "open_menu":
                self.open_control_menu()
            elif action in ("random_motion", "random_effect", "stop_action"):
                controller = getattr(self, "controller", None)
                if controller is None:
                    return
                if action == "random_motion":
                    controller.random_motion()
                elif action == "random_effect":
                    controller.random_effect()
                else:
                    controller.stop_all()
            elif action == "toggle_pet":
                if self.isVisible() and not self.isMinimized():
                    self.hide_to_tray()
                else:
                    self.show_from_tray()
            elif action == "toggle_passthrough":
                self.toggle_passthrough()
        except Exception as exc:
            print("[快捷键] 执行 %s 失败：%s" % (action, exc))

    def _on_dialog_finished(self, result):
        print(f"对话框关闭，结果: {result}")
        """对话框关闭后的处理"""
        # 不管提交还是取消，先把录音停掉，别让麦克风一直被占着
        self._stop_voice_recognition()
        if result == QDialog.Accepted and self.dialog_window:
            text = self.dialog_window.get_text()
            print(f"用户输入文本: {text}")
            if text:
                # 触发表情变化（有开关语义的模型走效果池，其余走原生表情）
                if self.controller:
                    self.controller.random_effect()
                # 处理对话文本（现在在后台线程中处理）
                self.process_dialog_text(text)
        self.hide_buttons()
        self.dialog_window = None
        
    def moveEvent(self, event):
        """窗口移动时气泡跟随（保持上方居中/自动翻到下方）。"""
        super().moveEvent(event)
        self._place_bubble()

    def resizeEvent(self, event):
        """窗口随体型自适应改变尺寸时，气泡也要重新贴到新位置。"""
        super().resizeEvent(event)
        self._place_bubble()
            
    def mouseMoveEvent(self, event):
        if event.buttons() == Qt.LeftButton:
            # 计算鼠标移动距离
            move_distance = (event.globalPos() - self.mouse_press_pos).manhattanLength()
            
            # 如果移动距离超过阈值，则认为是拖拽
            if move_distance > self.click_threshold:
                self.is_dragging = True
                # 拖拽窗口
                self.move(event.globalPos() - self.drag_position)
                event.accept()
            
    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton:
            # 计算鼠标移动距离
            move_distance = (event.globalPos() - self.mouse_press_pos).manhattanLength()
            
            # 如果移动距离小于阈值，则认为是点击：左键只跟角色互动（点哪儿反应哪儿）
            if move_distance <= self.click_threshold:
                self.click_reaction(event.pos())
            
            # 释放拖拽状态
            self.is_dragging = False
            self.drag_position = QPoint()
            event.accept()
        elif event.button() == Qt.RightButton:
            # 右键单击：弹出完整的动作/表情/效果菜单（列表只挂在右键上）
            move_distance = (event.globalPos() - self.mouse_press_pos).manhattanLength()
            if move_distance <= self.click_threshold:
                self.open_control_menu()
            self.is_dragging = False
            self.drag_position = QPoint()
            event.accept()
        elif event.button() == Qt.MiddleButton:
            # 中键释放时不做事
            pass

    def click_reaction(self, pos):
        """左键单击的反应：按点在哪个部位给不同表情/动作（头→换表情，手→换手部姿势，
        尾巴→收放尾巴，其余身体→轮换身体动作）。"""
        if not self.controller:
            return
        if not self.on_model(pos):
            return
        zone, part, action = self.controller.react_at(pos.x(), pos.y())
        if SHELL_DEBUG:
            print("[交互] %s(%s) → %s" % (self.controller.profile.zone_label(zone), part or "-", action))

    def on_model(self, pos):
        """点击是否落在角色身上：有外壳就查 alpha 掩膜（准确），没有就退回模型 HitAreas。"""
        if self.shell is not None and self.shell.mask.mask is not None:
            return self.shell.mask.opaque_logical(pos.x(), pos.y())
        return self.is_click_on_model(pos)

    def mouseDoubleClickEvent(self, event):
        """双击不再单独绑动作：左键单击已经"点哪儿反应哪儿"，右键单击已经开菜单，
        再来一次反而会重复触发，所以这里什么都不做。"""
        pass
            
    def keyPressEvent(self, event):
        if event.key() == Qt.Key_Escape:
            self.quit_app()
        elif event.key() == Qt.Key_F1:
            # F1键重新设置窗口为最前端
            self.setWindowFlags(
                Qt.FramelessWindowHint |  # 无边框
                Qt.WindowStaysOnTopHint |  # 置顶
                Qt.Tool  # 工具窗口（不在任务栏显示）
            )
            self.show()
        elif event.key() == Qt.Key_Space:
            # 空格键触发随机动作
            if self.controller:
                self.controller.random_motion()
        elif event.key() == Qt.Key_Return:
            # 回车键触发随机效果
            if self.controller:
                self.controller.random_effect()
        elif event.key() == Qt.Key_M:
            # M 键打开完整操作菜单
            self.open_control_menu()
        elif event.key() == Qt.Key_E:
            # E 键切换原生表情（没有开关语义的模型用得上）
            if self.controller:
                self.controller.cycle_expression()
        else:
            super().keyPressEvent(event)

def main():
    # --list-models：列出项目里所有 model3.json（含动作/表情数量与兼容性预检）
    if "--list-models" in sys.argv:
        registry = pet_model.ProfileRegistry()
        for path in pet_model.find_model_jsons():
            check = pet_model.preflight_model(path)
            if not check["ok"]:
                print("%-58s 不可加载：%s" % (pet_model.rel_key(path), check["reason"]))
                continue
            profile = registry.load(path)
            motions = sum(len(v) for v in profile.motions.values())
            print("%-58s 动作 %2d 个 / 表情 %2d 个  %s" % (
                pet_model.rel_key(path), motions, len(profile.expressions), profile.label))
        return

    # 同一会话已有桌宠在跑时直接退出，避免手动启动叠出第二只；--smoke 自检不受限
    if not acquire_single_instance():
        print("[启动] 已有 DeskPet 实例在运行，本次退出（--smoke / --list-models 可并存）")
        return

    # 设置OpenGL共享上下文
    QCoreApplication.setAttribute(Qt.AA_ShareOpenGLContexts)
    
    # 初始化Live2D
    live2d.init()
    
    # 创建应用
    app = QApplication(sys.argv)
    
    # 创建带全身跟踪的Live2D控件（--no-passthrough / --no-autofit 可单独关掉外壳能力）
    widget = FullBodyTrackingLive2DWidget(
        passthrough="--no-passthrough" not in sys.argv,
        autofit="--no-autofit" not in sys.argv)
    widget.show()

    # 系统托盘图标：左键显示；右键菜单显示/隐藏/退出
    try:
        tray = widget.setup_tray()
    except Exception as exc:
        tray = None
        print("[托盘] 初始化失败（不影响桌宠）：%s" % exc)
    if tray is not None:
        # 关闭/隐藏主窗口不退出进程，常驻托盘；真正退出走托盘菜单或 ESC。
        app.setQuitOnLastWindowClosed(False)

    # 统一 TTS 服务（dashscope→edge-tts→SAPI 兜底 + 队列/缓存/口型）；控制面 speak 走这里
    widget.voice = None
    try:
        import deskpet_voice
        widget.voice = deskpet_voice.VoiceService(widget)
        app.aboutToQuit.connect(widget.voice.shutdown)
    except Exception as exc:
        print("[语音] 统一服务不可用（退回旧 TTS）：%s" % exc)

    # 本地控制面（回环 HTTP + MCP 桥的发现入口）；--no-control 关闭，--control-port 改端口
    control_plane = None
    if "--no-control" not in sys.argv:
        try:
            import deskpet_control
            port = deskpet_control.DEFAULT_PORT
            for i, arg in enumerate(sys.argv):
                if arg == "--control-port" and i + 1 < len(sys.argv):
                    port = int(sys.argv[i + 1])
                elif arg.startswith("--control-port="):
                    port = int(arg.split("=", 1)[1])
            control_plane = deskpet_control.ControlPlane(
                widget, port=port,
                model_hint=getattr(widget, "active_model_path", None) or DEFAULT_MODEL_JSON)
            control_plane.voice = widget.voice
            control_plane.start()
            widget.control_plane = control_plane   # 菜单与对话链路要用（main 局部变量拿不到）
            app.aboutToQuit.connect(control_plane.stop)
        except Exception as exc:
            print("[控制面] 启动失败（不影响桌宠本体）：%s" % exc)

    # --shell-debug：每秒打印一次外壳状态（掩膜/穿透），排查用
    if "--shell-debug" in sys.argv:
        def dump_shell():
            if widget.shell is not None:
                print("[外壳] %s win=%dx%d@(%d,%d) %s" % (
                    widget.shell.describe(), widget.width(), widget.height(),
                    widget.x(), widget.y(), widget.shell.passthrough.debug_zorder()))
        shell_timer = QTimer(widget)
        shell_timer.timeout.connect(dump_shell)
        shell_timer.start(1000)

    # --smoke <秒>：启动后自动退出，用于启动脚本/环境自检
    for i, arg in enumerate(sys.argv):
        if arg == "--smoke":
            delay = 6
            if i + 1 < len(sys.argv) and sys.argv[i + 1].isdigit():
                delay = int(sys.argv[i + 1])
            print("自检模式：%d 秒后自动退出" % delay)
            shot_path = None
            if "--shot" in sys.argv:
                j = sys.argv.index("--shot")
                if j + 1 < len(sys.argv):
                    shot_path = sys.argv[j + 1]
            if shot_path:
                def capture():
                    try:
                        pix = app.primaryScreen().grabWindow(int(widget.winId()))
                        ok = pix.save(shot_path)
                        print("窗口截图 -> %s（%s）" % (shot_path, "成功" if ok else "失败"))
                    except Exception as exc:
                        print("窗口截图失败：%s" % exc)
                QTimer.singleShot(max(1000, delay * 1000 - 1500), capture)
            QTimer.singleShot(delay * 1000, app.quit)
    
    # 运行应用
    sys.exit(app.exec_())

if __name__ == '__main__':
    # ---- 自动更新：后台检查，有新版本就下载；退出时如有补丁则替换后自动重启 ----
    try:
        import atexit
        import updater as _updater
        _updater.start_background_check()
        atexit.register(_updater.install_pending_on_exit)
    except Exception as _upd_exc:
        print("[updater] 初始化跳过：%s" % _upd_exc)
    setup_logging()
    try:
        main()
    except SystemExit:
        raise
    except Exception:
        traceback.print_exc()
        try:
            from PyQt5.QtWidgets import QMessageBox
            QMessageBox.critical(None, "DeskPet 启动失败",
                                 traceback.format_exc()[-1800:] + "\n\n详见 " + LOG_PATH)
        except Exception:
            pass
        sys.exit(1)