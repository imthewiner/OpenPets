# -*- coding: utf-8 -*-
"""动作/表情匹配自检：真机加载模型，逐个触发全部动作与开关，验证参数真的变了。

用法：
    python test_model_actions.py --model Resources/DeepSeekChan/大肥鱼.model3.json
    python test_model_actions.py --all --quick   # 依次测 Resources 下所有模型

检查项：
1. 清单（model3.json）与运行时（LAppModel）的动作组/表情/参数是否一致；
2. 每个动作都能启动且不崩；
3. 每个开关打开/关闭后，参数值确实等于配置值；
4. 过渡动作播完停住后，状态不会被循环首帧打回默认；
5. 没有开关语义的模型，每个原生表情都能 SetExpression。

动作时长依赖真实时间（LAppModel 用墙上时钟算 deltaTime），所以检查按真实延时排队执行。
"""
from __future__ import print_function

import argparse
import os
import subprocess
import sys
import traceback

import pet_model

BASE_DIR = os.path.dirname(os.path.abspath(__file__))


def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", help="model3.json 路径")
    parser.add_argument("--all", action="store_true", help="测 Resources 下全部模型")
    parser.add_argument("--shot", default="", help="截图输出路径")
    parser.add_argument("--quick", action="store_true", help="跳过过渡动作的等待验证")
    parser.add_argument("--child", action="store_true", help=argparse.SUPPRESS)
    return parser.parse_args()


def model_list(args):
    if args.model:
        return [os.path.abspath(args.model)]
    if args.all:
        return pet_model.find_model_jsons(os.path.join(BASE_DIR, "Resources"))
    return [os.path.join(BASE_DIR, "Resources", "DeepSeekChan", "大肥鱼.model3.json")]


class JobRunner(object):
    """按真实时间串联执行检查步骤。"""

    def __init__(self):
        self.jobs = []
        self.index = 0
        self.fail = []

    def add(self, delay_ms, fn):
        self.jobs.append((delay_ms, fn))

    def log(self, text):
        print(text)

    def check(self, ok, text):
        if ok:
            print("  [ok] " + text)
        else:
            self.fail.append(text)
            print("  [FAIL] " + text)
        return ok


class ModelCheck(object):
    def __init__(self, widget, quick=False, shot_path=""):
        self.widget = widget
        self.model = widget.model
        self.profile = widget.profile
        self.controller = widget.controller
        self.quick = quick
        self.shot_path = shot_path
        self.runner = JobRunner()
        self.param_index = {pid: i for i, pid in enumerate(self.model.GetParamIds())}

    # -- 工具
    def param_value(self, pid):
        index = self.param_index.get(pid)
        if index is None:
            return None
        return self.model.GetParameterValue(index)

    def shot(self):
        if not self.shot_path:
            return
        image = self.widget.grabFramebuffer()
        directory = os.path.dirname(self.shot_path)
        if directory and not os.path.isdir(directory):
            os.makedirs(directory)
        ok = (not image.isNull()) and image.save(self.shot_path)
        self.runner.log("  截图 -> %s（%s）" % (self.shot_path, "成功" if ok else "失败"))

    # -- 1. 清单一致性
    def build_inventory(self):
        r = self.runner
        r.add(0, lambda: r.log("== 清单一致性：%s" % self.profile.label))
        groups = dict(self.model.GetMotionGroups())
        exprs = list(self.model.GetExpressionIds())

        def check_groups():
            for group, motions in self.profile.motions.items():
                r.check(group in groups, "动作组 %s（清单 %d / 运行时 %d）"
                        % (group, len(motions), groups.get(group, 0)))

        def check_exprs():
            for exp in self.profile.expressions:
                r.check(exp.name in exprs, "表情 %s 已加载" % exp.name)

        def check_params():
            for item in self.profile.switches:
                pid = item.get("param")
                if pid:
                    r.check(pid in self.param_index, "开关参数 %s（%s）存在"
                            % (pid, item.get("label")))
            for err in self.profile.errors:
                r.check(False, "清单警告：%s" % err)

        r.add(0, check_groups)
        r.add(0, check_exprs)
        r.add(0, check_params)

    # -- 2. 操作菜单
    def build_menu(self):
        r = self.runner

        def check_menu():
            menu = self.widget.build_control_menu()
            labels = []
            checkable = []
            for action in menu.actions():
                if action.menu() is not None:
                    labels.append(action.text())
                    for sub in action.menu().actions():
                        labels.append(sub.text())
                        if sub.isCheckable():
                            checkable.append(sub)
                elif action.text():
                    labels.append(action.text())
                    if action.isCheckable():
                        checkable.append(action)
            expected = (sum(len(v) for v in self.profile.motions.values())
                        + len(self.profile.switches) + len(self.profile.specials))
            r.check(len(labels) >= expected,
                    "操作菜单条目 %d >= 动作+开关+特殊 %d" % (len(labels), expected))
            r.check(len(checkable) >= len(self.profile.switches),
                    "开关项可勾选 %d（开关 %d）" % (len(checkable), len(self.profile.switches)))
            print("  菜单项：" + " | ".join(labels))

        r.add(0, lambda: r.log("== 操作菜单"))
        r.add(0, check_menu)

    # -- 3. 菜单动作是否真的接上控制器
    def build_menu_clicks(self):
        r = self.runner

        def check():
            ctrl = self.controller
            calls = {"play_motion": 0, "toggle_switch": 0, "set_expression": 0}
            originals = (ctrl.play_motion, ctrl.toggle_switch, ctrl.set_expression)

            def make_counter(name):
                def counter(*args, **kwargs):
                    calls[name] += 1
                    ok = False
                    if name == "play_motion" and len(args) >= 2:
                        ok = (isinstance(args[0], str) and args[0] in self.profile.motions
                              and isinstance(args[1], int)
                              and 0 <= args[1] < len(self.profile.motions[args[0]]))
                    elif name == "toggle_switch" and args:
                        ok = isinstance(args[0], str) and self.profile.switch(args[0]) is not None
                    elif name == "set_expression" and args:
                        ok = args[0] in self.controller.expression_ids
                    if not ok:
                        bad_args.append((name, args))
                return counter

            ctrl.play_motion = make_counter("play_motion")
            ctrl.toggle_switch = make_counter("toggle_switch")
            ctrl.set_expression = make_counter("set_expression")
            results = []
            bad_args = []
            try:
                menu = self.widget.build_control_menu()
                for parent, action in self._walk_menu(menu):
                    if not action.text():
                        continue
                    is_motion = parent.startswith("动作 · ") or parent == "特殊动作"
                    is_expr = parent.startswith("表情")
                    if parent in ("窗口", "设置", "同步", "皮肤") or parent.startswith("皮肤"):
                        continue
                    if not (is_motion or is_expr or action.isCheckable()):
                        continue
                    before = dict(calls)
                    try:
                        action.trigger()
                    except Exception as exc:
                        results.append((action.text(), "异常：%s" % exc))
                        continue
                    delta = sum(calls.values()) - sum(before.values())
                    if delta <= 0:
                        results.append((action.text(), "点了没有调用控制器"))
            finally:
                ctrl.play_motion, ctrl.toggle_switch, ctrl.set_expression = originals
            r.check(not results,
                    "菜单项逐个点击都真正触发控制器（失败 %d 项%s）"
                    % (len(results), "" if not results else "：" + str(results[:4])))
            r.check(not bad_args,
                    "菜单项传参有效（非法参数 %d 个%s）"
                    % (len(bad_args), "" if not bad_args else "：" + str(bad_args[:3])))
            r.log("  菜单点击调用统计：%s" % calls)

        r.add(0, lambda: r.log("== 菜单点击是否生效"))
        r.add(0, check)

    def _walk_menu(self, menu):
        for action in menu.actions():
            sub = action.menu()
            if sub is None:
                yield ("", action)
            else:
                for child in sub.actions():
                    yield (action.text(), child)

    # -- 4. 全部动作
    def build_motions(self):
        r = self.runner
        r.add(0, lambda: r.log("== 全部动作逐个播放（每组每个动作）"))
        for group, motions in self.profile.motions.items():
            for info in motions:
                def play(g=group, i=info.index, name=info.stem):
                    try:
                        self.controller.play_motion(g, i, once=False)
                        r.check(True, "%s/%d %s" % (g, i, name))
                    except Exception as exc:
                        r.check(False, "%s/%d 启动失败：%s" % (g, i, exc))
                r.add(60, play)

    # -- 3. 开关参数
    def build_switches(self):
        r = self.runner
        if not self.profile.switches:
            r.add(0, lambda: r.log("== 该模型没有开关语义，跳过开关检查"))
            return
        r.add(0, lambda: r.log("== 开关效果（开/关后的参数真实值）"))
        r.add(10, lambda: self.controller.stop_all())
        r.add(200, lambda: None)
        for item in self.profile.switches:
            sid = item.get("id")
            pid = item.get("param")
            on_val = float(item.get("on", 1.0))
            off_val = float(item.get("off", 0.0))
            # 带过渡动作的开关，播放期间参数由动作驱动，要等动作播完再读
            motion_on = item.get("motion_on")
            info = self.profile.motion(*motion_on) if motion_on else None
            wait_on = int((info.duration + 0.5) * 1000) if info else 80
            motion_off = item.get("motion_off")
            info_off = self.profile.motion(*motion_off) if motion_off else None
            wait_off = int((info_off.duration + 0.5) * 1000) if info_off else 80

            def turn_on(sid=sid):
                self.controller.set_switch(sid, True)

            def verify_on(pid=pid, on_val=on_val, item=item, sid=sid):
                self.controller.tick()
                if not pid:
                    return
                value = self.param_value(pid)
                r.check(value is not None and abs(value - on_val) < 0.05,
                        "%s 打开 -> %s=%.3f（期望 %.3f）"
                        % (item.get("label"), pid, value or 0, on_val))

            def turn_off(sid=sid):
                self.controller.set_switch(sid, False)

            def verify_off(pid=pid, off_val=off_val, item=item, sid=sid):
                self.controller.tick()
                if not pid:
                    return
                value = self.param_value(pid)
                r.check(value is not None and abs(value - off_val) < 0.05,
                        "%s 关闭 -> %s=%.3f（期望 %.3f）"
                        % (item.get("label"), pid, value or 0, off_val))

            r.add(10, turn_on)
            r.add(wait_on, verify_on)
            r.add(10, turn_off)
            r.add(wait_off, verify_off)

    # -- 4. 过渡动作播完停住
    def build_transitions(self):
        r = self.runner
        items = [s for s in self.profile.switches if s.get("motion_on") and s.get("param")]
        if not items or self.quick:
            r.add(0, lambda: r.log("== 跳过过渡动作停留验证"))
            return
        r.add(0, lambda: r.log("== 过渡动作播完是否停住状态"))
        for item in items:
            sid, pid = item.get("id"), item.get("param")
            on_val = float(item.get("on", 1.0))
            info = self.profile.motion(*item["motion_on"])
            wait_ms = int((info.duration + 0.6) * 1000)

            def turn_on(sid=sid):
                self.controller.set_switch(sid, True)

            def verify(sid=sid, pid=pid, on_val=on_val, item=item, info=info):
                self.controller.tick()
                value = self.param_value(pid)
                r.check(value is not None and abs(value - on_val) < 0.05,
                        "%s 过渡（%.1fs）后 %s=%.3f（期望保持 %.3f）"
                        % (item.get("label"), info.duration, pid, value or 0, on_val))

            def turn_off(sid=sid):
                self.controller.set_switch(sid, False)

            r.add(10, turn_on)
            r.add(wait_ms, verify)
            r.add(120, turn_off)
            r.add(80, lambda: None)

    # -- 5. 原生表情
    def build_expressions(self):
        r = self.runner
        if self.profile.switches:
            r.add(0, lambda: r.log("== 该模型用开关参数控制效果，跳过原生表情遍历"))
            return
        r.add(0, lambda: r.log("== 原生表情逐个设置"))
        for name in list(self.model.GetExpressionIds()):
            def apply(name=name):
                try:
                    self.controller.set_expression(name)
                    r.check(True, "表情 %s" % name)
                except Exception as exc:
                    r.check(False, "表情 %s 失败：%s" % (name, exc))
            r.add(60, apply)

    def build(self):
        self.build_inventory()
        self.build_menu()
        self.build_menu_clicks()
        self.build_motions()
        self.build_switches()
        self.build_transitions()
        self.build_expressions()
        self.runner.add(200, self.shot)
        return self.runner


def main():
    args = parse_args()
    paths = model_list(args)
    if not paths:
        print("没有找到 model3.json")
        return 2

    if len(paths) > 1 and not args.child:
        results = []
        for path in paths:
            cmd = [sys.executable, os.path.abspath(__file__), "--model", path, "--child"]
            if args.quick:
                cmd.append("--quick")
            print("\n########## %s" % pet_model.rel_key(path))
            code = subprocess.call(cmd)
            results.append((pet_model.rel_key(path), code))
        print("\n==== 汇总")
        bad = 0
        for name, code in results:
            print("%-62s %s" % (name, "PASS" if code == 0 else "FAIL"))
            bad += 0 if code == 0 else 1
        return 0 if bad == 0 else 1

    import importlib.util
    spec = importlib.util.spec_from_file_location(
        "deskpet12", os.path.join(BASE_DIR, "deskpet1.2.py"))
    widget_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(widget_mod)
    from PyQt5.QtWidgets import QApplication
    from PyQt5.QtCore import Qt, QTimer, QCoreApplication
    live2d = widget_mod.live2d

    QCoreApplication.setAttribute(Qt.AA_ShareOpenGLContexts)
    live2d.init()
    app = QApplication(sys.argv)

    widget = widget_mod.FullBodyTrackingLive2DWidget()
    widget.show()

    shot = args.shot or os.path.join(BASE_DIR, ".preview", os.path.basename(paths[0]) + ".png")
    code = {"value": 1}
    started = {"done": False}

    def start_jobs():
        if started["done"] or widget.controller is None:
            return
        started["done"] = True
        checker = ModelCheck(widget, args.quick, shot)
        runner = checker.build()
        checker.shot()  # 先截一张加载后的图

        def run_next():
            if runner.index >= len(runner.jobs):
                ok = not runner.fail
                print("\n==== 结果：%s（%d 项失败）" % ("PASS" if ok else "FAIL", len(runner.fail)))
                for line in runner.fail:
                    print("  - " + line)
                code["value"] = 0 if ok else 1
                app.quit()
                return
            delay, fn = runner.jobs[runner.index]
            runner.index += 1

            def wrapped():
                try:
                    fn()
                except Exception:
                    runner.fail.append("步骤异常")
                    traceback.print_exc()
                run_next()

            QTimer.singleShot(delay, wrapped)

        run_next()

    QTimer.singleShot(1500, start_jobs)
    app.exec_()
    return code["value"]


if __name__ == "__main__":
    sys.exit(main())
