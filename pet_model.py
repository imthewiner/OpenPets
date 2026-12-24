# -*- coding: utf-8 -*-
"""按模型匹配动作与表情：模型清单 + 运行时控制器。

设计要点：
1. 所有动作/表情都从 model3.json 自动发现，不再写死 "TapBody, 0"；
2. 每个模型可选的语义映射（手部开关、效果开关、服装开关、特殊动作）放在
   config/model_profiles.json，按 model3.json 相对路径匹配；
3. 模型自己的开关参数（如大肥鱼的 key1..key13 / Movement1..3 / Clothes1..5）
   由控制器直接驱动，可开可关；表情文件只作为语义来源，避免 Add 叠加；
4. 参数存在性校验：模型没有的参数不赋值（旧代码对 ParamArmLA 等静默空操作）。

仅依赖 live2d 与标准库，不依赖 Qt，便于单独测试。
"""
from __future__ import print_function

import io
import json
import os
import random
import time

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, "config", "model_profiles.json")
DEFAULT_MAX_MOC3_VERSION = 5  # live2d-py 0.5.4 内置 Cubism Core 05.00.0000，moc3 v6 会在 C 层崩进程


# ---------------------------------------------------------------- 基础工具
def read_json(path):
    with io.open(path, "r", encoding="utf-8-sig") as f:
        return json.load(f)


def rel_key(path):
    """把绝对路径转成配置文件里用的相对键（统一 / 分隔）。"""
    try:
        rel = os.path.relpath(os.path.abspath(path), BASE_DIR)
    except ValueError:
        rel = os.path.abspath(path)
    return rel.replace("\\", "/")


def moc3_header_version(moc_path):
    """读取 .moc3 文件头，返回 major 版本数字；不是 MOC3 或太短返回 None。"""
    try:
        with open(moc_path, "rb") as handle:
            head = handle.read(8)
    except Exception:
        return None
    if len(head) < 8 or head[:4] != b"MOC3":
        return None
    raw = int.from_bytes(head[4:8], "big")
    version = raw >> 24
    return version if 1 <= version <= 255 else None


def preflight_model(json_path, max_moc3=DEFAULT_MAX_MOC3_VERSION):
    """加载前做纯 Python 预检，避免 v2 .moc 或 moc3 v6 触发 C 层崩溃。"""
    result = {"ok": False, "reason": "", "moc_version": None}
    path = os.path.abspath(json_path or "")
    if not path or not os.path.isfile(path):
        result["reason"] = "模型文件不存在：%s" % json_path
        return result
    if not path.lower().endswith(".model3.json"):
        result["reason"] = "仅支持 Cubism 3 的 .model3.json（Cubism 2 的 .moc/.model.json 不支持）"
        return result
    try:
        data = read_json(path)
    except Exception as exc:
        result["reason"] = "model3.json 解析失败：%s" % exc
        return result
    refs = data.get("FileReferences") or {}
    moc_ref = (refs.get("Moc") or "").strip()
    if not moc_ref:
        result["reason"] = "model3.json 未声明 FileReferences.Moc"
        return result
    moc_path = os.path.join(os.path.dirname(path), moc_ref)
    if not os.path.isfile(moc_path):
        result["reason"] = "Moc 文件缺失：%s" % moc_ref
        return result
    if not moc_path.lower().endswith(".moc3"):
        result["reason"] = "非 .moc3 模型（Cubism 2 运行时不支持）"
        return result
    version = moc3_header_version(moc_path)
    result["moc_version"] = version
    if version is None:
        result["reason"] = "无法识别 MOC3 文件头：%s" % os.path.basename(moc_path)
        return result
    if version > int(max_moc3):
        result["reason"] = "moc3 v%d 超出当前 Cubism Core 支持上限 v%d" % (version, int(max_moc3))
        return result
    result["ok"] = True
    return result


def find_model_jsons(root=None):
    """扫描项目里的 model3.json（跳过 .orig/.bak 备份）。"""
    root = root or BASE_DIR
    found = []
    for dirpath, _dirs, files in os.walk(root):
        if os.sep + ".git" in dirpath:
            continue
        for name in files:
            if not name.endswith(".model3.json"):
                continue
            if ".orig." in name or ".bak" in name:
                continue
            found.append(os.path.join(dirpath, name))
    found.sort()
    return found


_MOTION_META_CACHE = {}


def read_motion_meta(path):
    """读 motion3.json 的 Meta，返回 (duration, loop)。读不到就给保守值。"""
    if path in _MOTION_META_CACHE:
        return _MOTION_META_CACHE[path]
    duration, loop = 0.0, False
    if os.path.exists(path):
        try:
            meta = read_json(path).get("Meta", {})
            duration = float(meta.get("Duration") or 0.0)
            loop = bool(meta.get("Loop", False))
        except Exception:
            pass
    _MOTION_META_CACHE[path] = (duration, loop)
    return duration, loop


# ---------------------------------------------------------------- 数据模型
class MotionInfo(object):
    """一个动作条目。group/index 是给 StartMotion 用的坐标。"""

    def __init__(self, group, index, file_ref, path, duration, loop, sound="", text=""):
        self.group = group
        self.index = index
        self.file = file_ref
        self.path = path
        self.duration = duration
        self.loop = loop
        self.sound = sound
        self.text = text

    @property
    def stem(self):
        name = os.path.basename(self.file or "")
        for suffix in (".motion3.json", ".motion3", ".json"):
            if name.endswith(suffix):
                name = name[: -len(suffix)]
                break
        return name or (self.group + "_" + str(self.index))

    def label(self):
        text = " ".join(x for x in (self.stem, self.text.strip()) if x)
        return text

    def __repr__(self):
        return "<Motion %s/%d %s %.2fs%s>" % (
            self.group, self.index, self.stem, self.duration, " loop" if self.loop else "")


class ExpressionInfo(object):
    """一个表情。params 是它写入的参数（用作开关映射的依据）。"""

    def __init__(self, name, file_ref, path, params=None):
        self.name = name
        self.file = file_ref
        self.path = path
        self.params = params or {}

    def __repr__(self):
        return "<Expression %s %s>" % (self.name, self.params)


class ModelProfile(object):
    """一个 model3.json 的静态清单（不依赖 GL 上下文）。"""

    def __init__(self, json_path, semantic=None):
        self.json_path = os.path.abspath(json_path)
        self.base_dir = os.path.dirname(self.json_path)
        self.key = rel_key(self.json_path)
        self.semantic = semantic or {}
        self.label = self.semantic.get("label") or os.path.splitext(
            os.path.basename(self.json_path))[0]
        self.motions = {}          # group -> [MotionInfo]
        self.voice_only = {}       # group -> [{"Sound","Text"}] 只有语音/台词、没有动作文件的条目
        self.expressions = []      # [ExpressionInfo]
        self.hit_areas = []        # [{"Id":..., "Name":...}]
        self.groups = {}
        self.cdi_params = {}       # id -> 显示名
        self.cdi_parts = {}        # part id -> 显示名（用于"点哪儿反应哪儿"）
        self.errors = []
        self._load()

    # -- 解析 ----------------------------------------------------------
    def _load(self):
        data = read_json(self.json_path)
        refs = data.get("FileReferences") or {}
        for group, items in (refs.get("Motions") or {}).items():
            bucket = self.motions.setdefault(group, [])
            for index, item in enumerate(items or []):
                file_ref = (item.get("File") or "").strip()
                path = os.path.join(self.base_dir, file_ref) if file_ref else ""
                if not file_ref:
                    # VTube 导出的配置里常见"只有语音/台词、没有动作文件"的条目
                    self.voice_only.setdefault(group, []).append(
                        {"Sound": item.get("Sound") or "", "Text": item.get("Text") or ""})
                    continue
                if not os.path.exists(path):
                    self.errors.append("动作文件缺失：%s" % file_ref)
                duration, loop = read_motion_meta(path)
                bucket.append(MotionInfo(
                    group, len(bucket), file_ref, path, duration, loop,
                    item.get("Sound") or "", item.get("Text") or ""))

        for item in (refs.get("Expressions") or []):
            name = item.get("Name") or ""
            file_ref = item.get("File") or ""
            path = os.path.join(self.base_dir, file_ref) if file_ref else ""
            params = {}
            if path and os.path.exists(path):
                try:
                    for p in read_json(path).get("Parameters", []):
                        if "Id" in p:
                            params[p["Id"]] = p.get("Value", 0.0)
                except Exception as exc:
                    self.errors.append("表情解析失败 %s：%s" % (file_ref, exc))
            elif file_ref:
                self.errors.append("表情文件缺失：%s" % file_ref)
            self.expressions.append(ExpressionInfo(name, file_ref, path, params))

        self.hit_areas = data.get("HitAreas") or []
        for group in data.get("Groups") or []:
            self.groups[group.get("Name", "")] = group.get("Ids") or []

        cdi = refs.get("DisplayInfo")
        if cdi:
            cdi_path = os.path.join(self.base_dir, cdi)
            if os.path.exists(cdi_path):
                try:
                    data = read_json(cdi_path)
                    for p in data.get("Parameters", []):
                        self.cdi_params[p.get("Id", "")] = p.get("Name", "")
                    for p in data.get("Parts", []):
                        self.cdi_parts[p.get("Id", "")] = p.get("Name", "")
                except Exception as exc:
                    self.errors.append("cdi3 解析失败：%s" % exc)

    # -- 查询 ----------------------------------------------------------
    def motion(self, group, index):
        items = self.motions.get(group) or []
        if 0 <= index < len(items):
            return items[index]
        return None

    def all_motions(self):
        for group in self.motions:
            for info in self.motions[group]:
                yield info

    def expression(self, name):
        for exp in self.expressions:
            if exp.name == name:
                return exp
        return None

    def pick_group(self, *names):
        """按优先级找动作组；找不到返回 None。"""
        for name in names:
            if name in self.motions:
                return name
        return None

    @property
    def idle_group(self):
        return self.semantic.get("idle_group") or self.pick_group(
            "Idle", "idle", "IDLE", "idel", "Main")

    @property
    def window_size(self):
        size = self.semantic.get("window") or [400, 600]
        return int(size[0]), int(size[1])

    @property
    def switches(self):
        return self.semantic.get("switches") or []

    @property
    def specials(self):
        return self.semantic.get("specials") or []

    def switch(self, switch_id):
        for item in self.switches:
            if item.get("id") == switch_id:
                return item
        return None

    # -- 点击部位 ------------------------------------------------------
    # 部位名关键字 → 区域。顺序有意义：细的在前（"手臂"先归手，不归身体）。
    ZONE_RULES = (
        ("hand", ("手", "臂", "指", "袖")),
        ("tail", ("尾", "狗尾草")),
        ("head", ("头", "脸", "发", "眼", "耳", "嘴", "眉", "鼻", "呆毛", "帽", "牙", "汗")),
        ("body", ("身体", "胸", "脖", "裙", "领", "腰", "腿", "脚", "鞋", "肩", "衣")),
    )
    ZONE_LABELS = {"head": "头部", "hand": "手", "tail": "尾巴", "body": "身体"}

    def part_name(self, part_id):
        return self.cdi_parts.get(part_id, "") or ""

    def zone_of(self, part_name):
        """把 part 显示名归到 head/hand/tail/body；认不出返回 None。"""
        name = part_name or ""
        for zone, keys in self.ZONE_RULES:
            for key in keys:
                if key in name:
                    return zone
        return None

    def zone_by_hit_area(self, model, x, y):
        """没有部位名时退回模型的 HitAreas（TapHead/TapBody）。"""
        for area in self.hit_areas:
            name = area.get("Name") or area.get("Id") or ""
            try:
                if model.HitTest(name, x, y):
                    return "head" if "head" in name.lower() else "body"
            except Exception:
                continue
        return None

    def zone_label(self, zone):
        return self.ZONE_LABELS.get(zone, zone or "未知")

    def summary(self):
        lines = ["模型：%s（%s）" % (self.label, self.key)]
        if self.motions:
            for group in self.motions:
                lines.append("  动作组 %-12s %d 个：%s" % (
                    group, len(self.motions[group]),
                    ", ".join(m.stem for m in self.motions[group])))
        else:
            lines.append("  动作组：无")
        if self.expressions:
            lines.append("  表情 %d 个：%s" % (
                len(self.expressions), ", ".join(e.name for e in self.expressions)))
        else:
            lines.append("  表情：无")
        if self.hit_areas:
            lines.append("  点击区域：%s" % ", ".join(
                h.get("Name", h.get("Id", "")) for h in self.hit_areas))
        if self.voice_only:
            total = sum(len(v) for v in self.voice_only.values())
            lines.append("  语音/台词条目 %d 个（无动作文件，运行时跳过）" % total)
        if self.switches:
            lines.append("  可切换效果：%s" % ", ".join(
                s.get("label", s.get("id", "")) for s in self.switches))
        if self.specials:
            lines.append("  特殊动作：%s" % ", ".join(s.get("label", "") for s in self.specials))
        for err in self.errors:
            lines.append("  [警告] " + err)
        return "\n".join(lines)


# ---------------------------------------------------------------- 配置加载
class ProfileRegistry(object):
    """加载 config/model_profiles.json，并给 model3.json 配语义。"""

    def __init__(self, config_path=None):
        self.config_path = config_path or CONFIG_PATH
        self.profiles = {}
        self.defaults = {}
        self.skins_raw = []
        if os.path.exists(self.config_path):
            try:
                data = read_json(self.config_path)
                self.profiles = data.get("profiles") or {}
                self.defaults = data.get("defaults") or {}
                self.skins_raw = data.get("skins") or []
            except Exception as exc:
                print("[配置] 读取失败 %s：%s" % (self.config_path, exc))

    def semantic_for(self, json_path):
        key = rel_key(json_path)
        if key in self.profiles:
            return self.profiles[key]
        # 兼容：允许只写 "<目录>/<文件名>" 或纯文件名
        tail = "/".join(key.split("/")[-2:])
        for k, v in self.profiles.items():
            if k.replace("\\", "/").endswith(tail) or os.path.basename(k) == os.path.basename(key):
                return v
        return self.defaults or {}

    def load(self, json_path):
        return ModelProfile(json_path, self.semantic_for(json_path))


# ---------------------------------------------------------------- 皮肤目录
class SkinInfo(object):
    """一个可展示皮肤：模型路径 + 预检结果 + 署名/许可/来源元数据。"""

    def __init__(self, entry, base_dir=None):
        base_dir = base_dir or BASE_DIR
        self.id = str(entry.get("id") or "").strip()
        rel = str(entry.get("path") or "").strip().replace("\\", "/")
        self.path = os.path.abspath(rel if os.path.isabs(rel) else os.path.join(base_dir, rel))
        self.label = str(entry.get("label") or os.path.splitext(os.path.basename(self.path))[0])
        self.credit = str(entry.get("credit") or entry.get("author") or "")
        self.license = str(entry.get("license") or "")
        self.source = str(entry.get("source") or "")
        self.notes = str(entry.get("notes") or "")
        self.default = bool(entry.get("default"))
        self.key = rel_key(self.path)
        self.preflight = preflight_model(self.path)
        self.supported = bool(self.preflight.get("ok"))
        self.reason = self.preflight.get("reason") or ""
        self.moc_version = self.preflight.get("moc_version")

    def describe(self):
        parts = [self.label]
        if self.credit:
            parts.append("署名：%s" % self.credit)
        if self.license:
            parts.append("许可：%s" % self.license)
        if self.source:
            parts.append("来源：%s" % self.source)
        return "；".join(parts)

    def to_dict(self, active=None):
        data = {
            "id": self.id,
            "label": self.label,
            "path": self.path,
            "key": self.key,
            "credit": self.credit,
            "license": self.license,
            "source": self.source,
            "notes": self.notes,
            "moc_version": self.moc_version,
            "supported": self.supported,
        }
        if active is not None:
            data["active"] = bool(active)
        if not self.supported:
            data["reason"] = self.reason
        return data


class SkinCatalog(object):
    """读取 config/model_profiles.json 的 skins 目录，按路径或 id 查找。"""

    def __init__(self, registry=None, base_dir=None):
        self.base_dir = base_dir or BASE_DIR
        self.registry = registry or ProfileRegistry()
        self.skins = []
        for entry in self.registry.skins_raw:
            if not isinstance(entry, dict):
                continue
            info = SkinInfo(entry, self.base_dir)
            if not info.id or any(item.id == info.id for item in self.skins):
                continue
            self.skins.append(info)

    def by_id(self, skin_id):
        for item in self.skins:
            if item.id == skin_id:
                return item
        return None

    def find(self, query):
        text = str(query or "").strip()
        if not text:
            return None
        for item in self.skins:
            if text == item.id:
                return item
        lower = text.lower()
        for item in self.skins:
            if lower in (item.id.lower(), item.label.lower()):
                return item
            if os.path.basename(item.path).lower() == lower:
                return item
        return None

    def by_path(self, json_path):
        if not json_path:
            return None
        target = os.path.normcase(os.path.abspath(json_path))
        for item in self.skins:
            if os.path.normcase(item.path) == target:
                return item
        return None

    def playable(self):
        return [item for item in self.skins if item.supported]

    def available(self, hidden=None):
        hidden = set(hidden or [])
        return [item for item in self.playable() if item.id not in hidden]


# ---------------------------------------------------------------- 运行时
class PetController(object):
    """把静态清单绑到已加载的 LAppModel 上，负责动作、表情与开关状态。"""

    TRACK_PARAMS = [
        ("ParamEyeBallX", "x", 0.8),
        ("ParamEyeBallY", "y", 0.8),
        ("ParamAngleX", "x", 30.0),
        ("ParamAngleY", "y", 30.0),
        ("ParamAngleZ", "x", 10.0),
        ("ParamBodyAngleX", "x", 10.0),
        ("ParamBodyAngleY", "y", 5.0),
        ("ParamBodyAngleZ", "x", 5.0),
        ("ParamArmRA", "x", 10.0),
        ("ParamArmRB", "y", 5.0),
        ("ParamArmLA", "x", 10.0),
        ("ParamArmLB", "y", 5.0),
    ]

    def __init__(self, profile, model, priority_cls=None, log=print):
        self.profile = profile
        self.model = model
        self.log = log
        self.priority = priority_cls
        self.param_ids = set()
        self.motion_groups = {}
        self.expression_ids = []
        self.state = {}             # switch id -> bool
        self.current_expression = ""
        self._stop_at = None
        self._stop_reason = ""
        self._warned_params = set()
        self.missing = []           # 配置声明但运行时没有的东西
        for item in self.profile.switches:
            if item.get("default"):
                self.state[item.get("id")] = True
        self.bind()

    # -- 绑定与校验 ----------------------------------------------------
    def bind(self):
        model = self.model
        try:
            self.param_ids = set(model.GetParamIds())
        except Exception as exc:
            self.missing.append("取参数列表失败：%s" % exc)
        try:
            self.motion_groups = dict(model.GetMotionGroups())
        except Exception as exc:
            self.missing.append("取动作组失败：%s" % exc)
        try:
            self.expression_ids = list(model.GetExpressionIds())
        except Exception as exc:
            self.missing.append("取表情列表失败：%s" % exc)

        for group in self.profile.motions:
            if group not in self.motion_groups:
                self.missing.append("动作组未加载：%s" % group)
        for exp in self.profile.expressions:
            if exp.name not in self.expression_ids:
                self.missing.append("表情未加载：%s" % exp.name)
        for item in self.profile.switches:
            pid = item.get("param")
            if pid and pid not in self.param_ids:
                self.missing.append("开关参数不存在：%s（%s）" % (pid, item.get("label", "")))
            for key in ("motion_on", "motion_off"):
                ref = item.get(key)
                if ref and self.profile.motion(ref[0], ref[1]) is None:
                    self.missing.append("开关动作缺失：%s -> %s" % (item.get("label", ""), ref))
        for item in self.profile.specials:
            if self.profile.motion(item.get("group"), item.get("index", 0)) is None:
                self.missing.append("特殊动作缺失：%s" % item.get("label", ""))
        if self.missing:
            self.log("[模型] %s 有 %d 处不匹配：" % (self.profile.label, len(self.missing)))
            for msg in self.missing:
                self.log("   - " + msg)
        return self.missing

    def describe(self):
        return "%s | 动作组 %s | 表情 %d | 参数 %d" % (
            self.profile.label,
            ",".join("%s:%d" % (g, self.motion_groups.get(g, 0)) for g in self.profile.motions) or "无",
            len(self.expression_ids), len(self.param_ids))

    def has_param(self, pid):
        return pid in self.param_ids

    def set_param(self, pid, value):
        if pid not in self.param_ids:
            if pid not in self._warned_params:
                self._warned_params.add(pid)
                self.log("[参数] %s 不存在，跳过赋值" % pid)
            return False
        try:
            self.model.SetParameterValue(pid, float(value))
            return True
        except Exception as exc:
            self.log("[参数] %s 赋值失败：%s" % (pid, exc))
            return False

    # -- 动作 ----------------------------------------------------------
    def play_motion(self, group, index, once=None, force=True):
        info = self.profile.motion(group, index)
        if info is None:
            self.log("[动作] %s/%d 不在清单里" % (group, index))
            return False
        if group not in self.motion_groups:
            self.log("[动作] 运行时没有组 %s" % group)
            return False
        prio = 3 if force else 2
        if self.priority is not None:
            prio = self.priority.FORCE if force else self.priority.NORMAL
        try:
            self.model.StartMotion(group, index, prio)
        except Exception as exc:
            self.log("[动作] %s/%d StartMotion 失败：%s" % (group, index, exc))
            return False
        # 循环动作播一轮后停掉，让开关状态稳住，不会被循环首帧打回默认值
        if once is None:
            once = info.loop
        if once and info.duration > 0:
            self._stop_at = time.time() + info.duration + 0.2
            self._stop_reason = "%s/%d" % (group, index)
        self.log("[动作] %s/%d %s %s" % (group, index, info.stem,
                                          "（播完停住）" if once else "（循环）"))
        return True

    def play_switch_motion(self, item, turn_on):
        ref = item.get("motion_on" if turn_on else "motion_off")
        if ref:
            return self.play_motion(ref[0], ref[1])
        return False

    def cycle_motion(self, group=None, step=1):
        group = group or self.profile.pick_group("TapBody", "TapHead") or (
            list(self.profile.motions)[0] if self.profile.motions else None)
        if not group or not self.profile.motions.get(group):
            return False
        self._cycle = getattr(self, "_cycle", {})
        index = (self._cycle.get(group, -1) + step) % len(self.profile.motions[group])
        self._cycle[group] = index
        return self.play_motion(group, index)

    def random_motion(self, group=None):
        groups = [group] if group else [
            g for g in self.profile.motions if g != self.profile.idle_group] or list(self.profile.motions)
        groups = [g for g in groups if self.profile.motions.get(g)]
        if not groups:
            return False
        g = random.choice(groups)
        index = random.randrange(len(self.profile.motions[g]))
        return self.play_motion(g, index)

    def play_next_special(self):
        specials = [s for s in self.profile.specials
                    if self.profile.motion(s.get("group"), s.get("index", 0))]
        if not specials:
            return self.random_motion()
        self._special_index = (getattr(self, "_special_index", -1) + 1) % len(specials)
        item = specials[self._special_index]
        return self.play_motion(item.get("group"), item.get("index", 0))

    def resume_idle(self):
        group = self.profile.idle_group
        if not group or not self.profile.motions.get(group):
            return
        index = random.randrange(len(self.profile.motions[group]))
        prio = 1
        if self.priority is not None:
            prio = self.priority.IDLE
        try:
            self.model.StartMotion(group, index, prio)
        except Exception as exc:
            self.log("[动作] resume_idle StartMotion 失败：%s" % exc)

    def stop_all(self):
        try:
            self.model.StopAllMotions()
        except Exception as exc:
            self.log("[动作] StopAllMotions 失败：%s" % exc)
        self._stop_at = None
        self.reapply_state()
        self.resume_idle()

    def tick(self):
        """每帧调用：维持开关状态 + 处理"动作播完停住"。"""
        # 每帧回写开关参数：动作/物理在帧内可能临时改写，回写保证状态优先且稳定
        self._apply_state_params()
        if self._stop_at is not None and time.time() >= self._stop_at:
            self._stop_at = None
            try:
                self.model.StopAllMotions()
            except Exception as exc:
                self.log("[动作] StopAllMotions 失败：%s" % exc)
            self.reapply_state()
            self.resume_idle()
            self.log("[动作] %s 播放结束，保持当前状态" % self._stop_reason)

    def _skip_shared_param_off(self, item):
        """同互斥组共用参数时，未选中的 off 不能覆盖组内已选中项的值。

        大肥鱼三体型共用 Clothes2，但各自都有 off=0.0；若体型 2 曾在 state 里，
        每帧回写会把体型 1 的 0.4 覆盖成 0.0。
        """
        key = item.get("id")
        if self.state.get(key):
            return False
        group = item.get("exclusive")
        pid = item.get("param")
        if not group or not pid:
            return False
        return any(
            other is not item
            and other.get("exclusive") == group
            and other.get("param") == pid
            and self.state.get(other.get("id"))
            for other in self.profile.switches
        )

    def _apply_state_params(self):
        for item in self.profile.switches:
            key = item.get("id")
            if key not in self.state:
                continue
            if self._skip_shared_param_off(item):
                continue
            pid = item.get("param")
            if not pid:
                continue
            on = self.state[key]
            self.set_param(pid, item.get("on" if on else "off", 1.0 if on else 0.0))
            if on:
                for extra_id, extra_val in (item.get("clear") or {}).items():
                    if extra_id != pid:
                        self.set_param(extra_id, extra_val)

    # -- 表情 ----------------------------------------------------------
    def set_expression(self, name, fade_out=-1):
        if name not in self.expression_ids:
            self.log("[表情] %s 不存在" % name)
            return False
        try:
            self.model.SetExpression(name, fade_out)
        except Exception as exc:
            self.log("[表情] SetExpression %s 失败：%s" % (name, exc))
            return False
        self.current_expression = name
        self.log("[表情] %s" % name)
        return True

    def cycle_expression(self, step=1):
        if not self.expression_ids:
            return False
        try:
            index = self.expression_ids.index(self.current_expression)
        except ValueError:
            index = -1
        self.current_expression = self.expression_ids[(index + step) % len(self.expression_ids)]
        return self.set_expression(self.current_expression)

    def random_expression(self):
        names = self.expression_ids
        if not names:
            return False
        name = random.choice(names)
        return self.set_expression(name)

    def random_effect(self):
        """随机效果：优先用语义配置里的开关池（大肥鱼这类 key 参数模型），否则退回原生表情。"""
        pool = [sid for sid in (self.profile.semantic.get("random_effects") or [])
                if self.profile.switch(sid)]
        if not pool:
            return self.random_expression()
        for sid in pool:
            if self.is_on(sid):
                self._apply_switch(self.profile.switch(sid), False)
        sid = random.choice(pool)
        self.set_switch(sid, True)
        return True

    def cycle_effect(self, step=1):
        """按顺序换一个效果（左键点头部用），保证每次点出来的是"另一个"表情。"""
        pool = [sid for sid in (self.profile.semantic.get("random_effects") or [])
                if self.profile.switch(sid)]
        if not pool:
            return self.cycle_expression(step)
        index = getattr(self, "_effect_index", -1)
        index = (index + step) % len(pool)
        self._effect_index = index
        for sid in pool:
            if sid != pool[index] and self.is_on(sid):
                self._apply_switch(self.profile.switch(sid), False)
        self.set_switch(pool[index], True)
        return True

    # -- 点哪儿反应哪儿 -------------------------------------------------
    def zone_switches(self, zone):
        """某个区域对应的开关（手部动作 / 尾巴），没有就返回空。"""
        out = []
        for item in self.profile.switches:
            label = (item.get("label") or "") + (item.get("id") or "")
            if zone == "hand" and item.get("exclusive") == "hands":
                out.append(item)
            elif zone == "tail" and ("尾" in label) and item.get("exclusive") != "hands":
                out.append(item)
        return out

    def react_at(self, x, y):
        """按点击位置给反应：返回 (zone, part_name, action_label)。

        头/脸 → 换一个表情效果；手 → 换手部姿势（没有就换身体动作）；尾巴 → 收/放尾巴；
        其余身体部位 → 轮换身体动作。部位名认不出就用模型 HitAreas，再不行按身体处理。
        """
        part_id = ""
        try:
            hits = self.model.HitPart(float(x), float(y), True)
            if hits:
                part_id = hits[0]
        except Exception:
            part_id = ""
        name = self.profile.part_name(part_id) if part_id else ""
        zone = self.profile.zone_of(name)
        if zone is None:
            zone = self.profile.zone_by_hit_area(self.model, x, y)
        if zone is None:
            zone = "body"

        if zone == "head":
            if self.cycle_effect():
                action = "换表情"
            elif self.profile.motions.get("TapHead"):
                self.cycle_motion("TapHead")
                action = "头部动作"
            else:
                self.random_motion()
                action = "随机动作"
        elif zone in ("hand", "tail"):
            switches = self.zone_switches(zone)
            if switches:
                key = "_zone_switch_%s" % zone
                index = (getattr(self, key, -1) + 1) % len(switches)
                setattr(self, key, index)
                self.set_switch(switches[index].get("id"), True)
                action = "切到「%s」" % self.switch_label(switches[index])
            else:
                self.cycle_motion("TapBody")
                action = "身体动作"
        else:
            if self.profile.motions.get("TapBody"):
                self.cycle_motion("TapBody")
                action = "身体动作"
            else:
                self.random_motion()
                action = "随机动作"
        self.log("[交互] %s（%s）→ %s" % (self.profile.zone_label(zone), name or part_id or "-", action))
        return zone, name, action

    def reset_expression(self):
        try:
            self.model.ResetExpression()
        except Exception as exc:
            self.log("[表情] ResetExpression 失败：%s" % exc)
        self.current_expression = ""
        return True

    # -- 开关（模型自带 key/Movement/Clothes 参数）-----------------------
    def is_on(self, switch_id):
        return bool(self.state.get(switch_id))

    def toggle_switch(self, switch_id):
        item = self.profile.switch(switch_id)
        if item is not None and item.get("radio"):
            # 单选组：点当前项不取消，只保证它保持选中
            return self.set_switch(switch_id, True)
        return self.set_switch(switch_id, not self.is_on(switch_id))

    def set_switch(self, switch_id, on):
        item = self.profile.switch(switch_id)
        if item is None:
            return False
        if item.get("radio") and on and self.is_on(switch_id):
            return True
        group = item.get("exclusive")
        if on and group:
            for other in self.profile.switches:
                if other is not item and other.get("exclusive") == group and self.is_on(other.get("id")):
                    self._apply_switch(other, False)
        self._apply_switch(item, on)
        if on or not item.get("silent_off"):
            self.play_switch_motion(item, on)
        self.log("[开关] %s -> %s" % (item.get("label", switch_id), "开" if on else "关"))
        return True

    def _apply_switch(self, item, on):
        key = item.get("id")
        self.state[key] = bool(on)
        pid = item.get("param")
        if pid:
            value = item.get("on" if on else "off", 1.0 if on else 0.0)
            self.set_param(pid, value)
            # 表情里附带的清理参数（例如圈圈眼要顺手关掉其它眼型）
            for extra_id, extra_val in (item.get("clear") or {}).items():
                if on and extra_id != pid:
                    self.set_param(extra_id, extra_val)

    def reapply_state(self):
        for item in self.profile.switches:
            key = item.get("id")
            if key in self.state:
                if not self._skip_shared_param_off(item):
                    self._apply_switch(item, self.state[key])
            elif item.get("default"):
                self.state[key] = True
                self._apply_switch(item, True)

    def reset_switches(self):
        for item in self.profile.switches:
            self._apply_switch(item, False)
        for item in self.profile.switches:
            if item.get("default"):
                self._apply_switch(item, True)
        self.reset_expression()

    def switch_label(self, item):
        return item.get("label") or item.get("id")

    # -- 跟踪与点选 ----------------------------------------------------
    def apply_tracking(self, offset_x, offset_y):
        for pid, axis, scale in self.TRACK_PARAMS:
            if pid not in self.param_ids:
                continue
            value = offset_x if axis == "x" else offset_y
            try:
                self.model.SetParameterValue(pid, value * scale)
            except Exception:
                pass

    def hit_area_names(self):
        return [h.get("Name") or h.get("Id") for h in self.profile.hit_areas]

    def tap(self, x, y):
        """按模型自带的 HitAreas 分发点击动作，返回命中的区域名。"""
        hit = None
        for area in self.hit_area_names():
            try:
                if self.model.HitTest(area, x, y):
                    hit = area
                    break
            except Exception:
                continue
        if hit is None:
            return None
        group = "TapHead" if "head" in hit.lower() else "TapBody"
        if self.profile.motions.get(group):
            self.cycle_motion(group)
        elif self.profile.motions.get("TapBody"):
            self.cycle_motion("TapBody")
        return hit
