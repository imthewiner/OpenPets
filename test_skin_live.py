# -*- coding: utf-8 -*-
"""真机冒烟：Live2D 运行期换肤、三体型单选菜单、皮肤隐藏设置与控制面同步。

运行（需要真实桌面/OpenGL 与 live2d 的 venv，不要设 QT_QPA_PLATFORM=offscreen）：
    python test_skin_live.py
"""
from __future__ import print_function

import os
import shutil
import sys
import tempfile
import time

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

TMP_DIR = tempfile.mkdtemp(prefix="deskpet-skin-live-")
SETTINGS_FILE = os.path.join(TMP_DIR, "integrations.json")
CONTROL_FILE = os.path.join(TMP_DIR, "control.json")
os.environ["DESKPET_SETTINGS"] = SETTINGS_FILE
os.environ["DESKPET_CONTROL"] = CONTROL_FILE
os.environ.pop("DESKPET_MODEL", None)


def fail(msg):
    print("[FAIL] " + msg)
    raise AssertionError(msg)


def check(ok, msg):
    if not ok:
        fail(msg)
    print("[ok] " + msg)


def pump(app, ms):
    end = time.time() + ms / 1000.0
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def walk(menu):
    for action in menu.actions():
        sub = action.menu()
        if sub is not None:
            for child in sub.actions():
                yield action.text(), child
        else:
            yield "", action


def submenu(menu, title):
    for action in menu.actions():
        if action.text() == title and action.menu() is not None:
            return action.menu()
    return None


def find_action(menu, parent_title, text):
    for parent, action in walk(menu):
        if parent == parent_title and action.text() == text:
            return action
    return None


def run():
    import live2d.v3 as live2d
    from PyQt5.QtCore import Qt, QCoreApplication
    from PyQt5.QtWidgets import QApplication
    import importlib.util
    import deskpet_control
    import deskpet_settings
    import pet_model

    spec = importlib.util.spec_from_file_location(
        "deskpet12_live", os.path.join(BASE_DIR, "deskpet1.2.py"))
    pet = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pet)

    QCoreApplication.setAttribute(Qt.AA_ShareOpenGLContexts)
    live2d.init()
    app = QApplication.instance() or QApplication(sys.argv)
    widget = pet.FullBodyTrackingLive2DWidget(passthrough=False, autofit=True)
    widget.show()
    deadline = time.time() + 12
    while time.time() < deadline and (widget.controller is None or widget.profile is None):
        pump(app, 50)
    check(widget.controller is not None and widget.profile is not None, "默认模型加载完成")
    check(widget.current_skin_id == "dafeiyu", "默认皮肤 id = dafeiyu")
    check("大肥鱼" in widget.profile.label, "默认 profile 是大肥鱼")

    # 控制面对象只用来验证 model_hint 同步，不启动 watcher
    plane = deskpet_control.ControlPlane(widget, port=0, model_hint=widget.profile.json_path)
    widget.control_plane = plane
    try:
        # 1) 菜单：三体型单选、皮肤列表、皮肤显示设置
        menu = widget.build_control_menu()
        body_menu = submenu(menu, "体型")
        check(body_menu is not None, "右键菜单含独立「体型」子菜单")
        body_items = [a for a in body_menu.actions() if a.text()]
        check([a.text() for a in body_items] == ["体型 0（默认）", "体型 1", "体型 2"],
              "体型菜单三项：%s" % [a.text() for a in body_items])
        check([a.isChecked() for a in body_items] == [True, False, False],
              "初始勾选：体型 0（默认）")
        skin_menu = submenu(menu, "皮肤")
        check(skin_menu is not None, "右键菜单含「皮肤」子菜单")
        skin_items = [a for a in skin_menu.actions() if a.isCheckable()]
        check(len(skin_items) == 7, "皮肤菜单展示全部 7 个可玩皮肤（实际 %d）" % len(skin_items))
        checked_skin = [a.text() for a in skin_items if a.isChecked()]
        check(len(checked_skin) == 1 and "大肥鱼" in checked_skin[0],
              "皮肤菜单当前勾选大肥鱼")
        settings_menu = submenu(menu, "设置")
        visibility_menu = submenu(settings_menu, "皮肤显示")
        check(visibility_menu is not None, "设置菜单含「皮肤显示」子菜单")
        vis_items = [a for a in visibility_menu.actions() if a.isCheckable()]
        check(len(vis_items) == 7 and all(a.isChecked() for a in vis_items),
              "皮肤显示默认 7 项全勾选（全部展示）")

        # 2) 三体型实际参数切换 + 点当前项不取消
        find_action(menu, "体型", "体型 1").trigger()
        pump(app, 150)
        check(widget.controller.is_on("body_1") and not widget.controller.is_on("body_default"),
              "点体型 1：选中 body_1，取消默认")
        ids = list(widget.model.GetParamIds())
        idx = ids.index("Clothes2")
        pump(app, 100)
        val = widget.model.GetParameterValue(idx)
        check(abs(val - 0.4) < 0.05, "体型 1 的 Clothes2=%.3f" % val)
        menu = widget.build_control_menu()
        find_action(menu, "体型", "体型 1").trigger()
        pump(app, 100)
        check(widget.controller.is_on("body_1"), "再点体型 1 仍保持选中")
        menu = widget.build_control_menu()
        find_action(menu, "体型", "体型 2").trigger()
        pump(app, 150)
        check(widget.controller.is_on("body_2") and not widget.controller.is_on("body_1"),
              "切到体型 2 自动取消体型 1")
        pump(app, 100)
        val = widget.model.GetParameterValue(idx)
        check(abs(val - 1.0) < 0.05, "体型 2 的 Clothes2=%.3f" % val)
        menu = widget.build_control_menu()
        find_action(menu, "体型", "体型 0（默认）").trigger()
        pump(app, 150)
        check(widget.controller.is_on("body_default") and not widget.controller.is_on("body_2"),
              "切回体型 0（默认）")
        pump(app, 100)
        val = widget.model.GetParameterValue(idx)
        check(abs(val - 0.0) < 0.05, "默认体型 Clothes2=%.3f" % val)

        # 选过体型 2 后再切体型 1：实机帧循环 tick 不得把 0.4 覆盖回 0
        menu = widget.build_control_menu()
        find_action(menu, "体型", "体型 1").trigger()
        pump(app, 200)
        check(widget.controller.is_on("body_1") and not widget.controller.is_on("body_default"),
              "选过体型 2 后仍能切到体型 1")
        check(abs(widget.model.GetParameterValue(idx) - 0.4) < 0.05,
              "体型 1 经帧循环后 Clothes2=%.3f" % widget.model.GetParameterValue(idx))

        # 3) 运行期换肤：大肥鱼 -> Mao -> nn -> 大肥鱼
        res = widget.switch_skin("mao")
        check(res.get("ok"), "switch_skin('mao') 返回 ok：%s" % res)
        check(widget.current_skin_id == "mao", "当前皮肤 id = mao")
        check(widget.profile.key.endswith("Resources/v3/Mao/Mao.model3.json"),
              "profile 已换为 Mao：%s" % widget.profile.key)
        check(widget.controller.profile is widget.profile, "controller 绑定新 profile")
        check(plane.model_hint.endswith("Mao.model3.json"), "控制面 model_hint 同步为 Mao")
        pump(app, 900)
        menu = widget.build_control_menu()
        skin_items = [a for a in submenu(menu, "皮肤").actions() if a.isCheckable()]
        checked_skin = [a.text() for a in skin_items if a.isChecked()]
        check(len(checked_skin) == 1 and "Mao" in checked_skin[0], "皮肤菜单勾选 Mao")
        check(submenu(menu, "表情（8）") is not None, "Mao 菜单列出其 8 个原生表情")
        check(submenu(menu, "体型") is None, "Mao 没有大肥鱼体型菜单")
        check(widget.shell is not None and widget.shell.mask.mask is not None,
              "换肤后外壳掩膜已刷新")
        print("[info] Mao 换肤后窗口 %dx%d autofit_busy=%s" % (
            widget.width(), widget.height(), widget.shell.autofit.busy))

        res = widget.switch_skin("hiyori")
        check(res.get("ok") and widget.current_skin_id == "hiyori", "switch_skin('hiyori') 成功")
        pump(app, 400)
        check(len(widget.profile.expressions) == 0, "Hiyori 无原生表情组")
        res = widget.switch_skin("dafeiyu")
        check(res.get("ok") and widget.current_skin_id == "dafeiyu", "切回大肥鱼成功")
        pump(app, 500)
        check(len(widget.profile.switches) == 23, "大肥鱼 23 个开关恢复")
        menu = widget.build_control_menu()
        body_menu = submenu(menu, "体型")
        body_items = [a for a in body_menu.actions() if a.text()]
        check([a.isChecked() for a in body_items] == [True, False, False],
              "切回大肥鱼后默认体型重新选中")

        # 4) 失败路径保留旧皮肤
        res = widget.switch_skin("not-a-skin")
        check(not res.get("ok") and res.get("reason") == "unknown-skin",
              "未知皮肤返回 unknown-skin")
        check(widget.current_skin_id == "dafeiyu" and "大肥鱼" in widget.profile.label,
              "失败后旧皮肤不变")

        # 5) 隐藏设置：隐藏 mark 后菜单/列表中不显示
        check(widget._toggle_skin_visible("mark"), "设置项可隐藏 Mark")
        hidden = deskpet_settings.section("appearance").get("hidden_skins")
        check(hidden == ["mark"], "hidden_skins 已写入用户配置：%s" % hidden)
        menu = widget.build_control_menu()
        skin_items = [a for a in submenu(menu, "皮肤").actions() if a.isCheckable()]
        check(len(skin_items) == 6 and all("Mark" not in a.text() for a in skin_items),
              "隐藏后皮肤菜单剩 6 项且不含 Mark")
        vis_menu = submenu(submenu(menu, "设置"), "皮肤显示")
        mark_action = find_action(submenu(menu, "设置"), "皮肤显示", "Mark（官方示例）")
        check(mark_action is not None and not mark_action.isChecked(),
              "皮肤显示菜单里 Mark 未勾选")
        status = widget.skin_status()
        check(len(status["skins"]) == 6 and status["hidden_count"] == 1,
              "skin_status 同样过滤隐藏项")
        check(widget._toggle_skin_visible("mark"), "可重新显示 Mark")
        check(deskpet_settings.section("appearance").get("hidden_skins") == [],
              "hidden_skins 清空")

        # 6) 持久化：换肤后 resolve_model_path 读回保存皮肤
        res = widget.switch_skin("mao")
        check(res.get("ok"), "再次切到 Mao")
        saved = deskpet_settings.section("appearance").get("skin")
        check(saved == "mao", "appearance.skin 已保存 mao")
        restored = pet.resolve_model_path([])
        check(os.path.normcase(restored) == os.path.normcase(widget.profile.json_path),
              "resolve_model_path 读回保存皮肤：%s" % restored)
    finally:
        try:
            widget.close()
        except Exception:
            pass
        try:
            plane.httpd.server_close()
        except Exception:
            pass
        pump(app, 150)
    print("ALL LIVE TESTS PASS")


if __name__ == "__main__":
    try:
        run()
    finally:
        shutil.rmtree(TMP_DIR, ignore_errors=True)
