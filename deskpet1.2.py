import sys
import os
import io
import json
import math
import datetime
import traceback
from PyQt5.QtWidgets import (QApplication, QOpenGLWidget, QPushButton, QVBoxLayout, QWidget,
                             QDialog, QTextEdit, QLineEdit, QLabel, QHBoxLayout, QMenu, QAction,
                             QInputDialog)
from PyQt5.QtCore import Qt, QCoreApplication, QEvent, QTimer, QPoint, QPointF, QRect, QThread, pyqtSignal
from PyQt5.QtGui import (QCursor, QFont, QPainter, QPen, QColor, QBrush, QMouseEvent,
                         QTextLayout, QTextOption)
import live2d.v3 as live2d
import keyboard
import threading
try:
    # 本项目中已有的模块，直接导入（与工作目录同级）
    import chart.asr2 as asr2
    import chart.qwen as qwen
    import chart.tts as tts
except Exception as e:
    print(f"导入模块失败，请检查文件位置：{e}")
    raise

import pet_model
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
        
        button_layout.addWidget(ok_button)
        button_layout.addWidget(cancel_button)
        layout.addLayout(button_layout)
        
        self.setLayout(layout)
        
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

class QwenResponseThread(QThread):
    """Qwen响应处理线程"""
    response_ready = pyqtSignal(str, str, list)  # 用户输入, Qwen回复, 更新后的历史
    response_error = pyqtSignal(str)       # 错误信息

    def __init__(self, api_key, user_text, conversation_history, memory=None,
                 persona=None, parent=None):
        super().__init__(parent)
        self.api_key = api_key
        self.user_text = user_text
        self.conversation_history = conversation_history
        # memory: callable(query) -> system 文本（空串表示不注入）；None 表示没开记忆
        self.memory = memory
        # persona: 固定人设文本；None 表示不带人设（退回纯助手腔）
        self.persona = persona

    def run(self):
        try:
            print(f"正在调用Qwen API，用户输入: {self.user_text}")
            # 人设与记忆线索合并成一条本轮 system，只发给 API、不写回长期历史
            system_parts = []
            if self.persona:
                system_parts.append(str(self.persona).strip())
            if self.memory is not None:
                try:
                    block = self.memory(self.user_text) or ""
                except Exception as exc:
                    print("[记忆] 召回失败（本轮不注入）：%s" % exc)
                    block = ""
                if block.strip():
                    system_parts.append(block.strip())
                    count = sum(1 for line in block.splitlines() if line[:1].isdigit())
                    print("[记忆] 已注入 %d 条标题线索" % count)
            system = "\n\n".join([p for p in system_parts if p]) or None

            # 调用Qwen API（已在 qwen.py 中加超时，不会无限阻塞）
            # max_tokens 压低"作文腔"；chat_with_qwen 不会把 system 塞进 history
            reply, updated_history = qwen.chat_with_qwen(
                self.api_key, self.user_text, history=list(self.conversation_history or []),
                system=system, temperature=0.8, max_tokens=220,
            )
            print(f"Qwen API调用成功，回复: {reply}")

            # 发送信号，包含用户输入、Qwen回复及更新后的对话历史（避免主线程再二次请求）
            self.response_ready.emit(self.user_text, reply, updated_history)
        except Exception as e:
            error_msg = f"处理Qwen响应时出错: {str(e)}"
            print(error_msg)
            self.response_error.emit(error_msg)

class FullBodyTrackingLive2DWidget(QOpenGLWidget):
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
        self.global_hotkey_thread = None  # 全局快捷键线程
        self.dialog_window = None  # 对话窗口引用
        self.voice_thread = None   # 语音识别线程
        self.qwen_thread = None    # Qwen处理线程
        self.control_plane = None  # 控制面（main() 里装配后回填，菜单/记忆要用）
        self.current_skin_id = None
        self.active_model_path = None
        self.model_registry = None
        self.skin_catalog = None
        self._skin_switching = False
        self.conversation_history = self._load_history()  # 对话历史（跨启动保留最近若干轮）
        self.api_key = os.getenv("ALIBABA_CLOUD_ACCESS_KEY_ID")  # Qwen API密钥
        if not self.api_key:
            print("⚠ 未设置API Key。语音/对话/TTS功能不可用。")
            print("   请在 .env 文件中设置 ALIBABA_CLOUD_ACCESS_KEY_ID")
            print("   或前往 https://dashscope.aliyun.com/ 获取Key")
        elif len(self.api_key) < 20:
            print("⚠ API Key 格式异常，可能无效。")
        else:
            print(f"API密钥已加载: {self.api_key[:8]}...")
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
        
        # 显示使用说明
        print("DeskPet - Full Body Tracking")
        print("左键拖拽: 移动宠物")
        print("左键单击角色: 跟角色互动——点不同部位给不同反应（头→换表情，手→换手部姿势，尾巴→收放尾巴，身上→身体动作）")
        print("右键单击角色: 打开动作/表情/效果菜单（全部动作、特技、开关都在里面）")
        print("中键点击: 下一个身体动作")
        print("空格键: 随机动作  回车: 随机效果  M: 菜单  E: 切换原生表情")
        print("ESC键: 退出")
        print("F1键: 置顶窗口")
        print("Ctrl+Shift+Space: 打开会话功能")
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

        # 启动定时器更新画面
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.update_and_track_full_body)
        self.timer.start(16)  # 约60 FPS

        # 启动全局快捷键监听线程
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

    def closeEvent(self, event):
        if self.shell is not None:
            try:
                self.shell.stop()
            except Exception as exc:
                print("[外壳] 卸载失败：%s" % exc)
            self.shell = None
        super().closeEvent(event)
        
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

    def update_and_track_full_body(self):
        """更新画面并跟踪全身姿态"""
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

        # 同步：账号 + P2P 配对（把同一份记忆/人格带到另一台设备）
        sync_menu = menu.addMenu("同步")
        self._build_sync_menu(sync_menu)

        menu.addSeparator()
        self._add_action(menu, "对话", self.show_dialog)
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

        # 语音：识别与播放各一组开关 + 模型/音色等细项
        sub.addSeparator()
        self._build_voice_menu(sub.addMenu("语音"))

        # 皮肤显示：勾选要在右键皮肤菜单与 /skin 列表里显示的皮肤
        sub.addSeparator()
        self._build_skin_visibility_menu(sub.addMenu("皮肤显示"))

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
                                "title": "星核记忆", "text": text, "speak": False,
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
        self.show_speech_bubble_segmented(
            "试听中…" if result.get("ok") else "试听失败：%s" % result.get("message"))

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
                                "title": "同步", "text": text, "speak": False,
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

    def show_dialog(self):
        print("显示对话输入框")
        """显示对话输入框"""
        # 确保在主线程中执行GUI操作
        if not self.model:
            return
            
        # 使用QTimer确保在主线程中执行GUI操作
        QTimer.singleShot(0, self._show_dialog_ui)
        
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
        
    def _show_dialog_ui(self):
        """在主线程中显示对话框UI"""
        # 如果对话框已经打开，则隐藏它
        if self.dialog_window and self.dialog_window.isVisible():
            self.hide_dialog()
            return
            
        # 创建新的对话框
        self.dialog_window = DialogWindow(self)
        
        # 显示对话框并确保它处于active状态
        self.dialog_window.show()
        self.dialog_window.raise_()
        self.dialog_window.activateWindow()
        # 设置焦点策略确保窗口能接收键盘输入
        self.dialog_window.setFocusPolicy(Qt.StrongFocus)
        self.dialog_window.setFocus()
        self.dialog_window.text_edit.setFocus()
        # 确保窗口在最前端
        self.dialog_window.setWindowState(self.dialog_window.windowState() & ~Qt.WindowMinimized | Qt.WindowActive)
        
        # 进一步确保窗口置顶和焦点
        self.dialog_window.showNormal()
        self.dialog_window.raise_()
        self.dialog_window.activateWindow()

        # 启动语音识别
        self.start_voice_recognition()
        
        # 使用Windows API进一步确保窗口置顶（如果在Windows上运行）
        try:
            if sys.platform.startswith('win'):
                import ctypes
                # 获取窗口句柄
                hwnd = self.dialog_window.winId()
                # 设置窗口置顶
                ctypes.windll.user32.SetWindowPos(
                    int(hwnd), 
                    0,  # HWND_TOPMOST
                    0, 0, 0, 0,
                    0x0001 | 0x0002 | 0x0040  # SWP_NOSIZE | SWP_NOMOVE | SWP_SHOWWINDOW
                )
        except:
            pass  # 如果失败则忽略
        
        # 连接信号
        self.dialog_window.finished.connect(self._on_dialog_finished)
        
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
        """处理对话文本"""
        if not text:
            return
            
        # 在后台线程中处理Qwen对话；开着星核记忆时把召回函数一起带进去（在子线程里查，不卡 UI）
        self.qwen_thread = QwenResponseThread(
            self.api_key, text, self.conversation_history,
            memory=self.memory_context_provider(),
            persona=PERSONA_PROMPT,
        )
        self.qwen_thread.response_ready.connect(self.on_qwen_response_ready)
        self.qwen_thread.response_error.connect(self.on_qwen_response_error)
        self.qwen_thread.start()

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
        """Qwen响应准备好的回调"""
        # 直接使用子线程已返回的更新后对话历史，不再二次请求 Qwen（避免重复阻塞请求）
        self.conversation_history = history or self.conversation_history
        self._save_history(self.conversation_history)

        # 压成桌宠该说的长度（模型偶尔还是会写小作文），再整段一次显示
        reply = self._tame_reply(reply)
        self.show_speech_bubble_segmented(reply)

        # 在新线程中播放语音回复
        self.play_tts_in_thread(reply)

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
                json.dump({"messages": messages}, f, ensure_ascii=False)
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
        
    def show_speech_bubble(self, text):
        """兼容旧入口：统一走自适应气泡。"""
        self.show_speech_bubble_segmented(text)

    def show_speech_bubble_segmented(self, text):
        """显示会话气泡：整段一次显示不切段，气泡高度随内容行数自适应。"""
        self.hide_speech_bubble()
        self.speech_bubble = SpeechBubbleWindow(text, self)
        self._place_bubble()
        self.speech_bubble.show()
        token = self._bubble_token
        QTimer.singleShot(3000, lambda: self._hide_bubble_if(token))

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
        """启动全局快捷键监听"""
        def hotkey_callback():
            # 在主线程中执行show_dialog方法
            self.show_dialog()
            
        # 在单独的线程中监听快捷键
        self.global_hotkey_thread = threading.Thread(target=self._listen_hotkey, args=(hotkey_callback,), daemon=True)
        self.global_hotkey_thread.start()
        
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
        
    def _listen_hotkey(self, callback):
        """监听全局快捷键"""
        try:
            # 注册全局快捷键 Ctrl+Shift+Space
            keyboard.add_hotkey('ctrl+shift+space', callback)
        except Exception as e:
            print("[快捷键] 注册失败：%s（需管理员权限）" % e)
            return

        # 保持线程运行；加保护避免 keyboard 库异常悄然结束监听线程
        try:
            keyboard.wait()
        except Exception as e:
            print("[快捷键] 监听异常：%s" % e)
            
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
            self.close()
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