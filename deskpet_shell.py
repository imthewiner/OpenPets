# -*- coding: utf-8 -*-
"""deskpet_shell —— 桌面宠物的窗口外壳：透明像素点击穿透 + 窗口跟随体型。

三块能力互相独立，都能单独关掉：

1. ``AlphaMask``         读 ``grabFramebuffer()`` 的 alpha 通道，得到"模型实体像素"掩膜。
2. ``ClickThroughMouse`` 主窗口**常驻** ``WS_EX_TRANSPARENT``（永远穿透），再挂一个全局
   低级鼠标钩子逐点查掩膜：透明处放行（点击穿到下层窗口），模型身上把**按键消息**吞掉，
   并往 GUI 线程投一个 ``ShellMouseEvent``，由窗口合成 ``QMouseEvent`` 走原有交互逻辑，
   所以拖拽/单击/右键/双击的既有代码一行都不用改。
   移动消息只投事件、**不吞**：低级钩子吞掉 ``WM_MOUSEMOVE`` 会连光标一起冻住——实测按住后
   光标纹丝不动，只有合成坐标在 ±1px 抖，宠物原地抖。
   之所以不让钩子去"临时取消穿透"，是因为系统按上一次鼠标移动缓存"光标下是谁"，改完
   样式还得再抖一次光标才生效；按住拖拽时抖光标等于把拖拽打断。
3. ``WindowAutoFit``     按掩膜包围盒把窗口裁到"模型 + 内边距"，用 ``SetScale`` 抵消
   ``Resize`` 带来的缩放、用 ``SetOffset`` 把内容定心，再把窗口按包围盒中心回位；
   换体型后窗口自动贴合。

坐标约定：Qt 侧是逻辑像素，Win32 钩子是物理像素。统一折成**设备像素**再查掩膜
（掩膜本身就是 grabFramebuffer 出来的设备像素图），换算只用 ``devicePixelRatioF()``。

钩子线程里只做算术和内存读，绝不调会阻塞的 Win32 写操作——跨线程 ``SetWindowLong``
是同步发消息，一旦 GUI 线程同时在等就会把低级钩子拖到超时、被系统悄悄摘掉。

只在 Windows 上启用穿透；其他平台自动降级为无操作。
"""
from __future__ import print_function

import ctypes
import os
import sys
import threading
import time

from PyQt5.QtCore import QPoint, QTimer, Qt, QEvent, QCoreApplication
from PyQt5.QtWidgets import QApplication

try:
    import numpy as _np
except Exception:  # pragma: no cover - 没有 numpy 时退回纯 Python 扫描
    _np = None

IS_WINDOWS = sys.platform.startswith("win")

# 排查开关：钩子里直接改窗口样式（默认）还是只做判定、交给 30ms 定时器落地。
# Windows 上极少数环境（安全软件拦截、跨线程改样式被拒）会让钩子路径不稳，
# 设 DESKPET_HOOK_NOAPPLY=1 可退回纯定时器模式。
HOOK_APPLIES_STYLE = os.environ.get("DESKPET_HOOK_NOAPPLY") != "1"

# ---------------------------------------------------------------- Win32 常量
GWL_EXSTYLE = -20
MOUSEEVENTF_MOVE = 0x0001
WS_EX_TRANSPARENT = 0x00000020
WS_EX_LAYERED = 0x00080000
WH_MOUSE_LL = 14
WM_MOUSEMOVE = 0x0200
WM_LBUTTONDOWN = 0x0201
WM_LBUTTONUP = 0x0202
WM_RBUTTONDOWN = 0x0204
WM_RBUTTONUP = 0x0205
WM_MBUTTONDOWN = 0x0207
WM_MBUTTONUP = 0x0208
WM_MOUSEWHEEL = 0x020A
GW_HWNDNEXT = 2
GA_ROOT = 2
HC_ACTION = 0

if IS_WINDOWS:  # pragma: no branch
    from ctypes import wintypes

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _LRESULT = ctypes.c_ssize_t
    _HOOKPROC = ctypes.WINFUNCTYPE(_LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

    class _MSLLHOOKSTRUCT(ctypes.Structure):
        _fields_ = [
            ("pt", wintypes.POINT),
            ("mouseData", wintypes.DWORD),
            ("flags", wintypes.DWORD),
            ("time", wintypes.DWORD),
            ("dwExtraInfo", ctypes.c_void_p),
        ]

    _user32.SetWindowsHookExW.argtypes = [ctypes.c_int, _HOOKPROC, ctypes.c_void_p, wintypes.DWORD]
    _user32.SetWindowsHookExW.restype = ctypes.c_void_p
    _user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
    _user32.UnhookWindowsHookEx.restype = wintypes.BOOL
    _user32.CallNextHookEx.argtypes = [ctypes.c_void_p, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
    _user32.CallNextHookEx.restype = _LRESULT
    _user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT]
    _user32.GetMessageW.restype = wintypes.BOOL
    _user32.PeekMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                                     wintypes.UINT, wintypes.UINT, wintypes.UINT]
    _user32.PeekMessageW.restype = wintypes.BOOL
    _user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
    _user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
    _user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
    _user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
    _user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
    _user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
    _user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
    _user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                     ctypes.c_int, ctypes.c_int, wintypes.UINT]
    _user32.SetWindowPos.restype = wintypes.BOOL
    _kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    _kernel32.GetModuleHandleW.restype = ctypes.c_void_p
    _user32.WindowFromPoint.argtypes = [wintypes.POINT]
    _user32.WindowFromPoint.restype = wintypes.HWND
    _user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
    _user32.GetAncestor.restype = wintypes.HWND
    _user32.GetTopWindow.argtypes = [wintypes.HWND]
    _user32.GetTopWindow.restype = wintypes.HWND
    _user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
    _user32.GetWindow.restype = wintypes.HWND
    _user32.GetDoubleClickTime.argtypes = []
    _user32.GetDoubleClickTime.restype = wintypes.UINT
    _user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
    _user32.GetAsyncKeyState.restype = ctypes.c_short


def _get_window_long_ptr(hwnd, index):
    if not IS_WINDOWS or not hwnd:
        return 0
    return int(_user32.GetWindowLongPtrW(hwnd, index))


def _set_window_long_ptr(hwnd, index, value):
    if not IS_WINDOWS or not hwnd:
        return 0
    return int(_user32.SetWindowLongPtrW(hwnd, index, value))


# ---------------------------------------------------------------- alpha 掩膜
class AlphaMask(object):
    """模型当前帧的实体像素掩膜。

    ``refresh()`` 抓一帧 framebuffer，把 alpha > threshold 的像素标记为"实体"，并做 1px
    膨胀（避免描边/发丝边缘刚好穿过去），同时算出包围盒。查询只有一次数组索引，够快，
    可以在鼠标钩子/每帧定时器里调用。

    没有 numpy 时退回纯 Python 逐字节扫描（慢，但保证能用）。
    """

    def __init__(self, widget, threshold=8, pad_pixels=1):
        self.widget = widget
        self.threshold = int(threshold)
        self.pad_pixels = max(0, int(pad_pixels))
        self.mask = None            # bool 数组 [h][w]（已膨胀）
        self.bbox = None            # 逻辑像素 (x, y, w, h)
        self.device_size = (0, 0)   # 掩膜的设备像素尺寸
        self.dpr = 1.0
        self.empty = True
        self.last_error = ""
        self._child_rects = []      # 逻辑像素的额外可点击矩形（按钮等非 GL 子控件）

    # -- 抓帧 ----------------------------------------------------------
    def refresh(self):
        """重新抓一帧；返回逻辑像素包围盒 (x, y, w, h)，抓不到返回 None。"""
        widget = self.widget
        if widget is None or widget.width() <= 0 or widget.height() <= 0:
            return None
        try:
            dpr = max(1.0, float(widget.devicePixelRatioF() or 1.0))
            img = widget.grabFramebuffer()
        except Exception as exc:
            self.last_error = "grabFramebuffer 失败：%s" % exc
            return None
        if img is None or img.isNull():
            self.last_error = "grabFramebuffer 返回空图"
            return None

        if img.format() != img.Format_RGBA8888:
            img = img.convertToFormat(img.Format_RGBA8888)
        mw, mh = img.width(), img.height()
        if mw <= 0 or mh <= 0:
            return None

        # 改窗口尺寸的中间帧（FBO 还是旧尺寸）不能拿来当掩膜，会算出错的包围盒
        expect_w = int(round(widget.width() * dpr))
        expect_h = int(round(widget.height() * dpr))
        if abs(mw - expect_w) > 1 or abs(mh - expect_h) > 1:
            self.last_error = "帧 %dx%d 与窗口 %dx%d 不一致（正在改尺寸）" % (mw, mh, expect_w, expect_h)
            return self.bbox

        mask = self._alpha_mask(img, mw, mh)
        if mask is None:
            return None

        self.device_size = (mw, mh)
        self.dpr = dpr
        self._child_rects = self._collect_child_rects()

        if not mask.any():
            # 空帧不覆盖上一份好掩膜：宁可短暂用旧掩膜，也别让整个窗口突然变成全穿透
            self.last_error = "这一帧没有实体像素"
            if self.mask is None:
                self.bbox = None
                self.empty = True
                return None
            return self.bbox

        bbox = self._bbox_of(mask)
        if bbox is None:
            self.bbox = None
            self.empty = True
            self.mask = None
            return None

        self.mask = self._dilate(mask, self.pad_pixels)
        self.empty = False
        self.last_error = ""
        sx = float(widget.width()) / float(mw)
        sy = float(widget.height()) / float(mh)
        x0, y0, x1, y1 = bbox
        self.bbox = (x0 * sx, y0 * sy, (x1 - x0 + 1) * sx, (y1 - y0 + 1) * sy)
        return self.bbox

    def _alpha_mask(self, img, mw, mh):
        if _np is not None:
            try:
                ptr = img.constBits()
                ptr.setsize(img.sizeInBytes())
                stride = img.bytesPerLine()
                buf = _np.frombuffer(ptr, dtype=_np.uint8, count=stride * mh)
                rows = buf.reshape(mh, stride)[:, : mw * 4].reshape(mh, mw, 4)
                return rows[:, :, 3] > self.threshold
            except Exception as exc:
                self.last_error = "numpy 读帧失败：%s" % exc
                # 落到纯 Python 路径
        data = bytes(img.constBits().asstring(img.sizeInBytes()))
        stride = img.bytesPerLine()
        mask = []
        for y in range(mh):
            row = data[y * stride: y * stride + mw * 4]
            mask.append([row[i * 4 + 3] > self.threshold for i in range(mw)])
        return mask

    @staticmethod
    def _bbox_of(mask):
        """返回 (x0, y0, x1, y1) 闭区间；全空返回 None。"""
        if _np is not None and getattr(mask, "ndim", 0) == 2:
            rows = _np.where(mask.any(axis=1))[0]
            if rows.size == 0:
                return None
            cols = _np.where(mask.any(axis=0))[0]
            return int(cols[0]), int(rows[0]), int(cols[-1]), int(rows[-1])
        x0 = y0 = None
        x1 = y1 = -1
        for y, row in enumerate(mask):
            xs = [x for x, v in enumerate(row) if v]
            if not xs:
                continue
            if y0 is None:
                y0 = y
            y1 = y
            x0 = xs[0] if x0 is None else min(x0, xs[0])
            x1 = max(x1, xs[-1])
        if x0 is None:
            return None
        return x0, y0, x1, y1

    @staticmethod
    def _dilate(mask, pad):
        if pad <= 0:
            return mask
        if _np is not None and getattr(mask, "ndim", 0) == 2:
            out = mask.copy()
            for _ in range(pad):
                src = out.copy()
                out[1:, :] |= src[:-1, :]
                out[:-1, :] |= src[1:, :]
                out[:, 1:] |= src[:, :-1]
                out[:, :-1] |= src[:, 1:]
            return out
        h = len(mask)
        w = len(mask[0]) if h else 0
        out = [list(r) for r in mask]
        for y in range(h):
            for x in range(w):
                if not mask[y][x]:
                    continue
                for dy in (-1, 0, 1):
                    for dx in (-1, 0, 1):
                        yy, xx = y + dy, x + dx
                        if 0 <= yy < h and 0 <= xx < w:
                            out[yy][xx] = True
        return out

    def _collect_child_rects(self):
        """非 GL 子控件（比如左上角按钮）不在 framebuffer 里，单独按矩形算可点击。"""
        from PyQt5.QtWidgets import QWidget
        rects = []
        widget = self.widget
        try:
            children = widget.findChildren(QWidget)
        except Exception:
            children = []
        for child in children:
            try:
                if not child.isVisible() or child.width() <= 0 or child.height() <= 0:
                    continue
                pos = child.mapTo(widget, QPoint(0, 0))
                rects.append((pos.x(), pos.y(), child.width(), child.height()))
            except Exception:
                continue
        return rects

    # -- 查询 ----------------------------------------------------------
    def opaque_logical(self, x, y):
        """逻辑像素坐标是否压在模型实体像素（或可点击子控件）上。"""
        for rx, ry, rw, rh in self._child_rects:
            if rx <= x < rx + rw and ry <= y < ry + rh:
                return True
        mw, mh = self.device_size
        if not mw or not mh:
            return False
        dx = int(x * mw / max(1, self.widget.width()))
        dy = int(y * mh / max(1, self.widget.height()))
        return self.opaque_device(dx, dy)

    def opaque_device(self, x, y):
        """设备像素坐标（相对窗口左上角）是否压在模型实体像素上。"""
        mask = self.mask
        if mask is None:
            return False
        mw, mh = self.device_size
        if not (0 <= x < mw and 0 <= y < mh):
            return False
        try:
            return bool(mask[y][x])
        except Exception:
            return False

    def describe(self):
        if self.empty or not self.bbox:
            return "掩膜：空（%s）" % (self.last_error or "无实体像素")
        return "掩膜：%dx%d dpr=%.2f bbox=%s" % (
            self.device_size[0], self.device_size[1], self.dpr,
            tuple(int(round(v)) for v in self.bbox))


# ---------------------------------------------------------------- 点击穿透
class ShellMouseEvent(QEvent):
    """钩子线程投给 GUI 线程的鼠标事件（postEvent 是线程安全的）。"""

    TYPE = QEvent.Type(QEvent.registerEventType())

    def __init__(self, kind, gx, gy, button, buttons, mods=0):
        QEvent.__init__(self, ShellMouseEvent.TYPE)
        self.kind = kind            # press / release / move / dblclick
        self.gx = int(gx)
        self.gy = int(gy)
        self.button = int(button)
        self.buttons = int(buttons)
        self.mods = int(mods)


class ClickThroughMouse(object):
    """透明处穿透、模型身上吃点击。

    窗口**常驻** ``WS_EX_TRANSPARENT``：真实鼠标消息永远不发给它，也就不受"系统缓存的
    命中窗口"影响（改完样式还要再抖一下光标才生效，抖动对拖拽是致命的）。

    全局低级鼠标钩子逐点查 alpha 掩膜：
      * 落在透明像素上 —— ``CallNextHookEx``，点击正常穿到下层窗口；
      * 落在模型实体像素上 —— 按下/抬起/双击这类**按键消息**返回 1 吞掉（低层钩子返回非零
        即不再下发），同时 ``postEvent`` 一个 ``ShellMouseEvent`` 给窗口合成 ``QMouseEvent``；
      * 移动消息**只投事件、不吞**——吞掉 ``WM_MOUSEMOVE`` 会连光标一起冻住（实测按住后光标
        不动、合成坐标在 ±1px 抖，宠物原地抖）。所以拖拽时下层窗口会收到一些 hover 移动，
        但它没有按下，不会被它拖走或点击。
    再叠一道 z 序判断：只在"自己确实是这一点最上层的窗口"时才吞，菜单/对话框/别的置顶窗
    盖在身上时照常让它们吃点击。

    钩子里只做算术和内存读，不碰 Win32 写操作（跨线程 SetWindowLong 会同步发消息，
    一旦 GUI 线程同时在等就会把低级钩子拖到超时被系统摘掉）。
    """

    def __init__(self, widget, mask, log=print):
        self.widget = widget
        self.mask = mask
        self.log = log
        self.hwnd = 0
        self.enabled = False
        self._base_ex = 0
        self._map = None
        self._pressed = 0            # 当前吞下的按键（Qt 按钮位）
        self._last_click = 0.0
        self._last_click_pos = (0, 0)
        self._hook_handle = None
        self._hook_proc_ref = None
        self._thread = None
        self._watchdog = None
        self._decisions = 0
        self._intercepted = 0
        self._moves = 0
        self._popup_open = False
        self._popup_rects = ()       # 可见弹出菜单的屏幕矩形 (l,t,r,b)，钩子线程只读
        self._hook_tid = 0           # 钩子线程 id（重挂时投 WM_QUIT 让旧线程退出）
        self._last_event_wall = time.time()   # 最近一次钩子收到鼠标事件的时刻（心跳）
        self._health_wall = 0.0      # 上次钩子健康检查时刻
        self._health_last_pos = None # 上次健康检查时的光标位置

    # -- 安装/卸载 ------------------------------------------------------
    def install(self):
        if not IS_WINDOWS:
            self.log("[穿透] 非 Windows 平台，跳过")
            return False
        try:
            self.hwnd = int(self.widget.winId())
        except Exception as exc:
            self.log("[穿透] 取窗口句柄失败：%s" % exc)
            return False
        if not self.hwnd:
            return False
        self._base_ex = _get_window_long_ptr(self.hwnd, GWL_EXSTYLE)
        if not self._base_ex & WS_EX_LAYERED:
            self.log("[穿透] 提醒：窗口不是 WS_EX_LAYERED（0x%08X）" % self._base_ex)
        self.enabled = True
        self._apply(True, force=True)
        if os.environ.get("DESKPET_NO_HOOK") != "1":
            self._start_hook()
        self._start_watchdog()
        self.log("[穿透] 已安装：hwnd=0x%X ex=0x%08X" % (self.hwnd, self._base_ex))
        return True

    def uninstall(self):
        self.enabled = False
        self._stop_watchdog()
        self._stop_hook()
        if self.hwnd:
            try:
                self._apply(False, force=True)
            except Exception:
                pass
        self.log("[穿透] 已卸载")

    def reinstall_if_recreated(self):
        """窗口标志被改（F1/对话框）时 Qt 会重建 HWND，句柄变了就重新挂一遍。"""
        if not self.enabled:
            return False
        try:
            hwnd = int(self.widget.winId())
        except Exception:
            return False
        if hwnd and hwnd != self.hwnd:
            self.log("[穿透] 句柄变化 0x%X -> 0x%X，重新挂载" % (self.hwnd, hwnd))
            self.hwnd = hwnd
            self._base_ex = _get_window_long_ptr(hwnd, GWL_EXSTYLE)
            self._apply(True, force=True)
            return True
        return False

    def set_enabled(self, on):
        on = bool(on)
        if on and not self.enabled:
            self.install()
        elif not on and self.enabled:
            self.uninstall()

    # -- 窗口样式 ------------------------------------------------------
    def _apply(self, transparent, force=False):
        if not self.hwnd or not IS_WINDOWS:
            return
        ex = _get_window_long_ptr(self.hwnd, GWL_EXSTYLE)
        new = (int(ex) | WS_EX_TRANSPARENT) if transparent else (int(ex) & ~WS_EX_TRANSPARENT)
        if new != ex or force:
            _set_window_long_ptr(self.hwnd, GWL_EXSTYLE, new)

    # -- 几何与判定 ----------------------------------------------------
    def refresh_geometry(self):
        widget = self.widget
        if widget is None:
            self._map = None
            return
        try:
            dpr = max(1.0, float(widget.devicePixelRatioF() or 1.0))
            origin = widget.mapToGlobal(QPoint(0, 0))
        except Exception:
            self._map = None
            return
        mw, mh = self.mask.device_size
        if not mw or not mh:
            self._map = None
            return
        sx = float(mw) / max(1.0, float(widget.width()) * dpr)
        sy = float(mh) / max(1.0, float(widget.height()) * dpr)
        self._map = (origin.x() * dpr, origin.y() * dpr, sx, sy, mw, mh)

    def wants_intercept(self, px, py):
        """设备坐标 (px,py) 上该不该由自己吃这条鼠标消息。"""
        m = self._map
        if not m:
            self.last_reason = "没有几何映射"
            return False
        ox, oy, sx, sy, mw, mh = m
        mx = int((px - ox) * sx)
        my = int((py - oy) * sy)
        if not (0 <= mx < mw and 0 <= my < mh):
            self.last_reason = "点在窗口外 (%d,%d)" % (mx, my)
            return False
        if not (self.mask.opaque_device(mx, my) or self._child_hit(mx, my)):
            self.last_reason = "透明像素 (%d,%d)" % (mx, my)
            return False
        if not self._above_others(px, py):
            self.last_reason = "有窗口压在上面"
            return False
        self.last_reason = "命中模型 (%d,%d)" % (mx, my)
        return True

    def _child_hit(self, mx, my):
        """子控件（左上角按钮）不在 GL 掩膜里，按矩形单独判定（mx/my 是掩膜像素）。"""
        m = self._map
        if not m or not self.mask._child_rects:
            return False
        ox, oy, sx, sy, mw, mh = m
        widget = self.widget
        dpr = max(1.0, float(widget.devicePixelRatioF() or 1.0))
        for rx, ry, rw, rh in self.mask._child_rects:
            x0 = (rx * dpr) * sx
            y0 = (ry * dpr) * sy
            x1 = x0 + (rw * dpr) * sx
            y1 = y0 + (rh * dpr) * sy
            if x0 <= mx < x1 and y0 <= my < y1:
                return True
        return False

    def _above_others(self, px, py):
        """自己是否是这一点上的最上层窗口（菜单/对话框/别的置顶窗压着就让开）。"""
        if not IS_WINDOWS or not self.hwnd:
            return True
        h = _user32.WindowFromPoint(wintypes.POINT(int(px), int(py)))
        if not h:
            return True
        top = int(_user32.GetAncestor(h, GA_ROOT) or h)
        if top == self.hwnd:
            return True
        cur = _user32.GetTopWindow(None)
        guard = 0
        while cur and guard < 4000:
            if int(cur) == self.hwnd:
                return True
            if int(cur) == top:
                return False
            cur = _user32.GetWindow(cur, GW_HWNDNEXT)
            guard += 1
        return False

    # -- 钩子 ----------------------------------------------------------
    def _start_hook(self):
        if self._thread is not None or not IS_WINDOWS:
            return
        self._hook_proc_ref = _HOOKPROC(self._hook_entry)
        self._thread = threading.Thread(target=self._hook_loop, name="deskpet-mouse-hook", daemon=True)
        self._thread.start()

    def _stop_hook(self):
        handle = self._hook_handle
        self._hook_handle = None
        if handle and IS_WINDOWS:
            try:
                _user32.UnhookWindowsHookEx(handle)
            except Exception:
                pass

    def _reinstall_hook(self):
        """钩子被系统摘除后的自救：卸旧钩子、让旧线程退出、重新挂一个。"""
        handle = self._hook_handle
        self._hook_handle = None
        if handle:
            try:
                _user32.UnhookWindowsHookEx(handle)
            except Exception:
                pass
        tid, self._hook_tid = self._hook_tid, 0
        if tid:
            try:
                _user32.PostThreadMessageW(tid, 0x0012, 0, 0)   # WM_QUIT，旧 GetMessageW 循环退出
            except Exception:
                pass
        self._thread = None
        self._last_event_wall = time.time()
        self._start_hook()

    def _check_hook_health(self):
        """低级钩子回调超时会被系统**静默**摘除且无任何通知。

        判据：光标确实在动（鼠标输入必然过 LL 钩子），但钩子 5 秒没见到任何鼠标
        事件 —— 说明钩子已经不在链上，重挂一次。键盘输入不动光标，不会误判。
        """
        if not self.enabled or not IS_WINDOWS or not self._hook_handle:
            return
        try:
            pt = wintypes.POINT()
            if not _user32.GetCursorPos(ctypes.byref(pt)):
                return
        except Exception:
            return
        pos = (int(pt.x), int(pt.y))
        old = self._health_last_pos
        self._health_last_pos = pos
        if old is None:
            return
        if abs(pos[0] - old[0]) + abs(pos[1] - old[1]) < 4:
            return          # 光标基本没动，不构成判据
        if time.time() - self._last_event_wall < 5.0:
            return          # 最近 5 秒还有事件，钩子活着
        self.log("[穿透] 检测到鼠标钩子被系统摘除（光标在动但收不到事件），自动重挂")
        self._reinstall_hook()

    def _hook_loop(self):
        try:
            self._hook_tid = _kernel32.GetCurrentThreadId()
            hmod = _kernel32.GetModuleHandleW(None)
            handle = _user32.SetWindowsHookExW(WH_MOUSE_LL, self._hook_proc_ref, hmod, 0)
            if not handle:
                self.log("[穿透] SetWindowsHookExW 失败：err=%d" % ctypes.get_last_error())
                return
            self._hook_handle = handle
            self.log("[穿透] 鼠标钩子已挂上（hmod=0x%X）" % (hmod or 0))
            msg = wintypes.MSG()
            _user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)
            while True:
                ret = _user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret == 0 or ret == -1:
                    self.log("[穿透] 钩子消息循环退出 ret=%d err=%d" % (ret, ctypes.get_last_error()))
                    return
                _user32.TranslateMessage(ctypes.byref(msg))
                _user32.DispatchMessageW(ctypes.byref(msg))
        except Exception as exc:
            self.log("[穿透] 钩子线程异常：%s" % exc)

    def _hook_entry(self, n_code, w_param, l_param):
        try:
            if n_code == HC_ACTION:
                info = ctypes.cast(l_param, ctypes.POINTER(_MSLLHOOKSTRUCT)).contents
                if self._handle_mouse(w_param, info.pt.x, info.pt.y):
                    return 1        # 吞掉：不再下发给目标窗口
        except Exception:
            pass
        return _user32.CallNextHookEx(None, n_code, w_param, l_param)

    def _handle_mouse(self, msg, px, py):
        self._last_event_wall = time.time()   # 钩子活着的心跳，供健康检查判死
        # 菜单打开时：矩形外的按键交回主线程关菜单；按键本身不吞，下层照常收到。
        # 桌宠窗口不接受焦点，Qt 自己的弹出抓取在外部点击时收不到事件，这里兜底。
        if self._popup_rects:
            if msg in (WM_LBUTTONDOWN, WM_RBUTTONDOWN, WM_MBUTTONDOWN):
                if not self._in_popup(px, py):
                    self._post("popup_outside", px, py, 0, 0)
            return False

        if not self.enabled:
            return False

        if msg in (WM_LBUTTONDOWN, WM_RBUTTONDOWN, WM_MBUTTONDOWN):
            button = {WM_LBUTTONDOWN: Qt.LeftButton, WM_RBUTTONDOWN: Qt.RightButton,
                      WM_MBUTTONDOWN: Qt.MiddleButton}[msg]
            self._decisions += 1
            if not self.wants_intercept(px, py):
                return False
            self._intercepted += 1
            self._pressed = button
            kind = "press"
            if button == Qt.LeftButton and self._is_double_click(px, py):
                kind = "dblclick"
            self._post(kind, px, py, button, button)
            return True

        if msg in (WM_LBUTTONUP, WM_RBUTTONUP, WM_MBUTTONUP):
            button = {WM_LBUTTONUP: Qt.LeftButton, WM_RBUTTONUP: Qt.RightButton,
                      WM_MBUTTONUP: Qt.MiddleButton}[msg]
            if self._pressed == button:
                # 按下的那条被我们吞了，松开也吞，否则下层窗口会收到一个没有按下的松开
                self._pressed = 0
                self._post("release", px, py, button, 0)
                return True
            return False

        if msg == WM_MOUSEMOVE:
            self._moves += 1
            if self._pressed:
                # 只投事件、**绝不吞**：低级钩子吞掉 WM_MOUSEMOVE 会把光标一起冻住
                # （实测按住后光标纹丝不动，只有合成坐标在 ±1px 抖，宠物原地抖）。
                self._post("move", px, py, 0, self._pressed)
            return False

        return False

    def _is_double_click(self, px, py):
        now = time.time()
        limit = 0.5
        try:
            limit = max(0.2, _user32.GetDoubleClickTime() / 1000.0)
        except Exception:
            pass
        lx, ly = self._last_click_pos
        far = abs(px - lx) > 6 or abs(py - ly) > 6
        double = (now - self._last_click) <= limit and not far
        self._last_click = now
        self._last_click_pos = (px, py)
        return double

    def _post(self, kind, px, py, button, buttons):
        try:
            QCoreApplication.postEvent(self.widget, ShellMouseEvent(
                kind, px, py, button, buttons, self._modifiers()))
        except Exception:
            pass

    def _modifiers(self):
        """在钩子线程里取修饰键：Qt 的键盘状态查询不能跨线程用，改问 Win32。"""
        mods = 0
        try:
            if _user32.GetAsyncKeyState(0x11) & 0x8000:      # VK_CONTROL
                mods |= int(Qt.ControlModifier)
            if _user32.GetAsyncKeyState(0x10) & 0x8000:      # VK_SHIFT
                mods |= int(Qt.ShiftModifier)
            if _user32.GetAsyncKeyState(0x12) & 0x8000:      # VK_MENU
                mods |= int(Qt.AltModifier)
        except Exception:
            pass
        return mods

    # -- 兜底定时器 ----------------------------------------------------
    def _start_watchdog(self):
        if self._watchdog is not None:
            return
        timer = QTimer(self.widget)
        timer.setInterval(60)
        timer.timeout.connect(self._watchdog_tick)
        timer.start()
        self._watchdog = timer

    def _stop_watchdog(self):
        if self._watchdog is not None:
            try:
                self._watchdog.stop()
                self._watchdog.deleteLater()
            except Exception:
                pass
            self._watchdog = None

    def _watchdog_tick(self):
        if not self.enabled or not IS_WINDOWS:
            return
        self.refresh_popup_rects()
        self.reinstall_if_recreated()
        self.refresh_geometry()
        now = time.time()
        if now - self._health_wall >= 2.0:
            self._health_wall = now
            self._check_hook_health()

    def refresh_popup_rects(self):
        """主线程调用：登记当前可见弹出菜单的屏幕矩形，供钩子线程判断点内/点外。"""
        rects = []
        try:
            for w in QApplication.topLevelWidgets():
                try:
                    # 注意：Qt.Tool(0xB) 内含 Popup 位(0x8)，按位与会把桌宠自己的
                    # Qt.Tool 主窗口误判成弹出菜单、让钩子永远不拦截。
                    # 必须用 WindowType_Mask 截出窗口类型后做精确比较。
                    flags = int(w.windowFlags()) & 0x000000FF   # Qt.WindowType_Mask
                    if not w.isVisible() or flags != int(Qt.Popup):
                        continue
                    g = w.frameGeometry()
                    rects.append((g.left(), g.top(), g.right() + 1, g.bottom() + 1))
                except Exception:
                    continue
        except Exception:
            rects = []
        self._popup_rects = tuple(rects)
        self._popup_open = bool(rects)

    def _in_popup(self, px, py):
        for left, top, right, bottom in self._popup_rects:
            if left <= px <= right and top <= py <= bottom:
                return True
        return False

    def debug_zorder(self):
        """排查用：光标点上的窗口与自窗口在 z 序里的相对位置。"""
        if not IS_WINDOWS or not self.hwnd:
            return "-"
        try:
            from PyQt5.QtGui import QCursor
            pos = QCursor.pos()
            h = _user32.WindowFromPoint(wintypes.POINT(pos.x(), pos.y()))
            top = int(_user32.GetAncestor(h, GA_ROOT) or h) if h else 0
            marks = []
            cur = _user32.GetTopWindow(None)
            i = 0
            while cur and i < 4000:
                if int(cur) == self.hwnd:
                    marks.append("SELF@%d" % i)
                if int(cur) == top:
                    marks.append("TOP@%d" % i)
                if len(marks) >= 2:
                    break
                cur = _user32.GetWindow(cur, GW_HWNDNEXT)
                i += 1
            return "光标%s h=0x%X top=0x%X %s" % (
                (pos.x(), pos.y()), int(h or 0), top, " ".join(marks) or "都没走到")
        except Exception as exc:
            return "排查失败：%s" % exc

    def describe(self):
        return "穿透：常驻 hwnd=0x%X 按下 %d / 吞下 %d / 移动 %d / 末次=%s / 弹窗=%s" % (
            self.hwnd or 0, self._decisions, self._intercepted, self._moves,
            getattr(self, "last_reason", "-"), self._popup_open)


# ---------------------------------------------------------------- 窗口自适应
class WindowAutoFit(object):
    """把窗口裁到模型真实像素的包围盒，并保持屏幕上看到的大小不变。

    三个换算关系都从 Live2D/Main/src/MatrixManager.cpp 的 GetMvp 推出来，并实测对过：

    * ``Resize`` 只改窗口，模型按"某一维铺满"重算基准缩放，所以换窗口尺寸会连带改变模型
      像素大小 —— 用 ``SetScale`` 按比例补偿（倍率线性生效）。
    * 模型画布中心 = 窗口中心，但内容在画布里通常不居中（大肥鱼偏左下），所以光裁窗口
      会把内容裁掉一截 —— 用 ``SetOffset`` 把内容挪到窗口中心（offset 在缩放之后叠加，
      实测 600 高时 1 个场景单位 = 300px，``+0.1`` 让包围盒右移 30px、上移 30px）。
    * 内容贴边说明窗口装不下（换了大体型），先回基准尺寸重量一遍，别把裁掉的部分当成全部。

    每轮：量包围盒 -> 贴边则回基准重量 -> 定目标尺寸 + 补偿缩放 + 内容定心 -> 窗口按包围盒
    中心回位；下一轮量到尺寸和位置都对上就收手。
    """

    def __init__(self, widget, mask, padding=3, min_width=80, min_height=80,
                 max_passes=5, settle_ms=45, log=print):
        self.widget = widget
        self.mask = mask
        self.padding = int(padding)
        self.min_width = int(min_width)
        self.min_height = int(min_height)
        self.max_passes = int(max_passes)
        self.settle_ms = int(settle_ms)
        self.log = log
        self.scale = 1.0
        self.offset = (0.0, 0.0)
        self.busy = False
        self.enabled = True
        self._passes = 0
        self._pending = False
        self._reset_done = False
        self._empty_retries = 0
        self._anchor = None      # 屏幕坐标 QPoint：内容中心要保持的位置
        self._reason = ""

    # -- 换算 ----------------------------------------------------------
    def _canvas_size(self):
        model = getattr(self.widget, "model", None)
        if model is None:
            return 0.0, 0.0
        try:
            mw, mh = model.GetCanvasSize()
            return float(mw), float(mh)
        except Exception:
            return 0.0, 0.0

    def _width_driven(self, width, height):
        """GetMvp 的分支：画布宽 > 1 且窗口竖长时按窗口宽度铺满，否则按高度铺满。"""
        mw, _mh = self._canvas_size()
        return mw > 1.0 and width < height

    def _base_pixels_per_unit(self, width, height):
        mw, mh = self._canvas_size()
        if width <= 0 or height <= 0 or mw <= 0 or mh <= 0:
            return 0.0
        if self._width_driven(width, height):
            return width / mw
        return height / mh

    def _unit_px(self, width, height):
        """1 个场景单位（SetOffset 的单位）对应多少像素。"""
        if self._width_driven(width, height):
            return width / 2.0
        return height / 2.0

    def _ppu(self, width, height):
        return self.scale * self._base_pixels_per_unit(width, height)

    # -- 应用 ----------------------------------------------------------
    def _apply_scale(self, scale):
        if abs(scale - self.scale) < 1e-4:
            return True
        model = getattr(self.widget, "model", None)
        if model is None:
            return False
        try:
            model.SetScale(float(scale))
        except Exception as exc:
            self.log("[自适应] SetScale(%.4f) 失败：%s" % (scale, exc))
            return False
        self.scale = float(scale)
        return True

    def _set_offset(self, ox, oy):
        # 场景单位：放大 4 倍时把内容从画布边缘挪回中心要 2 个单位以上，界放很宽只防跑飞
        ox = max(-20.0, min(20.0, ox))
        oy = max(-20.0, min(20.0, oy))
        model = getattr(self.widget, "model", None)
        if model is None:
            return False
        if abs(ox - self.offset[0]) < 1e-5 and abs(oy - self.offset[1]) < 1e-5:
            return True
        try:
            model.SetOffset(float(ox), float(oy))
        except Exception as exc:
            self.log("[自适应] SetOffset(%.4f, %.4f) 失败：%s" % (ox, oy, exc))
            return False
        self.offset = (float(ox), float(oy))
        return True

    def _profile_window(self):
        try:
            size = self.widget.profile.window_size
            return max(self.min_width, int(size[0])), max(self.min_height, int(size[1]))
        except Exception:
            return max(self.min_width, 400), max(self.min_height, 600)

    def _neutral_reset(self):
        """回到"没缩放、没偏移、模型清单建议尺寸"的基准状态再重新量。"""
        self._apply_scale(1.0)
        self._set_offset(0.0, 0.0)
        w, h = self._profile_window()
        x = int(round(self._anchor.x() - w / 2.0))
        y = int(round(self._anchor.y() - h / 2.0))
        self.widget.setGeometry(x, y, w, h)

    # -- 入口 ----------------------------------------------------------
    def fit(self, reason=""):
        if not self.enabled or getattr(self.widget, "model", None) is None:
            return False
        if self.busy:
            self._pending = True
            return False
        self.busy = True
        self._passes = 0
        self._pending = False
        self._reset_done = False
        self._empty_retries = 0
        self._anchor = None
        self._reason = reason or "手动"
        QTimer.singleShot(self.settle_ms, self._step)
        return True

    def reset(self):
        """丢掉自适应结果：缩放回 1、偏移归零、窗口回模型清单建议尺寸。"""
        self._apply_scale(1.0)
        self._set_offset(0.0, 0.0)
        w, h = self._profile_window()
        self.widget.resize(w, h)

    def _step(self):
        if not self.busy:
            return
        self._passes += 1
        try:
            status = self._one_pass()
        except Exception as exc:
            self.log("[自适应] 第 %d 轮异常：%s" % (self._passes, exc))
            status = "stop"
        if status == "retry" and self._passes < self.max_passes + 2:
            QTimer.singleShot(self.settle_ms, self._step)
            return
        if status == "again" and self._passes < self.max_passes:
            QTimer.singleShot(self.settle_ms, self._step)
            return
        self.busy = False
        if self._pending:
            self._pending = False
            self.fit(self._reason + "+")

    def _one_pass(self):
        widget = self.widget
        bbox = self.mask.refresh()
        width, height = widget.width(), widget.height()
        if not bbox or bbox[2] < 2 or bbox[3] < 2:
            if self._empty_retries < 2:
                self._empty_retries += 1
                self.log("[自适应] 没量到模型像素，等一帧再量（第 %d 次）" % self._empty_retries)
                return "retry"
            self.log("[自适应] 连续没量到模型像素，放弃本轮")
            return "stop"

        bx, by, bw, bh = [int(round(v)) for v in bbox]
        clipped = bx <= 0 or by <= 0 or bx + bw >= width or by + bh >= height
        center_local = QPoint(int(round(bx + bw / 2.0)), int(round(by + bh / 2.0)))
        if self._anchor is None:
            origin = widget.mapToGlobal(QPoint(0, 0))
            self._anchor = QPoint(origin.x() + center_local.x(), origin.y() + center_local.y())

        if clipped and not self._reset_done:
            self._reset_done = True
            self.log("[自适应] 包围盒贴边（内容被窗口裁掉），先回基准尺寸重量：窗口 %dx%d 包围盒 %dx%d"
                     % (width, height, bw, bh))
            self._neutral_reset()
            return "again"

        off_x = center_local.x() - width / 2.0
        off_y = center_local.y() - height / 2.0
        old_scale = self.scale
        old_offset = self.offset

        if clipped:
            # 基准尺寸都装不下：按 1.5 倍放大窗口，先看清全貌（缩放不动，内容会显得更小）
            target_w = int(round(width * 1.5))
            target_h = int(round(height * 1.5))
        else:
            target_w = max(self.min_width, bw + 2 * self.padding)
            target_h = max(self.min_height, bh + 2 * self.padding)

        avail = None
        try:
            avail = QApplication.primaryScreen().availableGeometry()
            target_w = min(target_w, max(self.min_width, avail.width() - 8))
            target_h = min(target_h, max(self.min_height, avail.height() - 8))
        except Exception:
            avail = None

        if not clipped:
            # 缩放补偿：窗口换尺寸会让模型像素大小跟着变，这里抵消掉
            ppu0 = self._ppu(width, height)
            ppu1 = self._base_pixels_per_unit(target_w, target_h)
            if ppu0 > 0 and ppu1 > 0:
                self._apply_scale(ppu0 / ppu1)
            # 内容定心：offset 是"缩放之后"叠加的场景单位，1 单位 = 目标窗口短边的一半像素，
            # 所以必须用**目标尺寸**的换算来算新 offset，否则换完尺寸又偏回去（实测 518→336
            # 高时同样的 offset 只走 65% 的像素，内容直接被裁掉）。
            u_old = self._unit_px(width, height)
            u_new = self._unit_px(target_w, target_h)
            if u_old > 0 and u_new > 0 and (abs(off_x) > 0.5 or abs(off_y) > 0.5):
                new_ox = (self.offset[0] * u_old - off_x) / u_new
                new_oy = (self.offset[1] * u_old + off_y) / u_new
                self._set_offset(new_ox, new_oy)
                off_x = off_y = 0.0

        new_x = int(round(self._anchor.x() - (off_x + target_w / 2.0)))
        new_y = int(round(self._anchor.y() - (off_y + target_h / 2.0)))
        if avail is not None:
            # 换肤/换体型后窗口变大时，别把窗口顶到屏幕外
            new_x = max(avail.left(), min(new_x, avail.right() - target_w + 1))
            new_y = max(avail.top(), min(new_y, avail.bottom() - target_h + 1))
        if (abs(target_w - width) <= 2 and abs(target_h - height) <= 2
                and abs(new_x - widget.x()) <= 2 and abs(new_y - widget.y()) <= 2
                and self._passes > 1):
            self.log("[自适应] 收敛：窗口 %dx%d@(%d,%d) 包围盒 %dx%d scale=%.3f offset=(%.3f,%.3f)（%s）"
                     % (width, height, widget.x(), widget.y(), bw, bh,
                        self.scale, self.offset[0], self.offset[1], self._reason))
            return "stop"

        self.log("[自适应] 第 %d 轮：窗口 %dx%d@(%d,%d) 图像 %dx%d 包围盒 %dx%d%s -> 窗口 %dx%d@(%d,%d) "
                 "scale %.3f->%.3f offset (%.3f,%.3f)->(%.3f,%.3f)"
                 % (self._passes, width, height, widget.x(), widget.y(),
                    self.mask.device_size[0], self.mask.device_size[1], bw, bh,
                    "（贴边，放大重量）" if clipped else "",
                    target_w, target_h, new_x, new_y, old_scale, self.scale,
                    old_offset[0], old_offset[1], self.offset[0], self.offset[1]))
        widget.setGeometry(new_x, new_y, target_w, target_h)
        return "again"


# ---------------------------------------------------------------- 外壳总装
class DeskPetShell(object):
    """把掩膜、穿透、自适应装到同一个窗口上，并负责掩膜的定时刷新。"""

    def __init__(self, widget, padding=3, refresh_ms=400, log=print):
        self.widget = widget
        self.log = log
        self.mask = AlphaMask(widget)
        self.passthrough = ClickThroughMouse(widget, self.mask, log=log)
        self.autofit = WindowAutoFit(widget, self.mask, padding=padding, log=log)
        self.refresh_ms = int(refresh_ms)
        self._timer = None

    def start(self, passthrough=True, autofit=True, initial_fit=True):
        self.autofit.enabled = bool(autofit)
        self.passthrough.set_enabled(bool(passthrough))
        self._start_timer()
        if initial_fit:
            QTimer.singleShot(350, lambda: self.autofit.fit("启动"))

    def _start_timer(self):
        if self._timer is not None:
            return
        timer = QTimer(self.widget)
        timer.setInterval(self.refresh_ms)
        timer.timeout.connect(self._tick)
        timer.start()
        self._timer = timer

    def _tick(self):
        if not self.widget.isVisible():
            return
        self.passthrough.reinstall_if_recreated()
        self.passthrough.refresh_geometry()
        if self.autofit.busy:
            return          # 正在改尺寸，中间帧不可信
        if not self._near_window():
            return
        self.mask.refresh()
        self.passthrough.refresh_geometry()

    def _near_window(self, margin=64):
        """光标离开窗口一圈之外就不必刷新掩膜（每次刷新要抓一帧，有成本）。"""
        try:
            from PyQt5.QtGui import QCursor
            pos = QCursor.pos()
            rect = self.widget.frameGeometry().adjusted(-margin, -margin, margin, margin)
            return rect.contains(pos)
        except Exception:
            return True

    # -- 对外开关 ------------------------------------------------------
    def set_passthrough(self, on):
        self.passthrough.set_enabled(bool(on))
        self.passthrough.refresh_geometry()

    def set_autofit(self, on):
        self.autofit.enabled = bool(on)
        if on:
            self.autofit.fit("开关打开")

    def fit_now(self, reason="手动"):
        return self.autofit.fit(reason)

    def stop(self):
        try:
            if self._timer is not None:
                self._timer.stop()
                self._timer = None
        finally:
            self.passthrough.uninstall()

    def describe(self):
        return "%s | %s" % (self.mask.describe(), self.passthrough.describe())
