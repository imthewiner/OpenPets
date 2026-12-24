# -*- coding: utf-8 -*-
"""OpenPets 对话后端：DashScope API Key 模式 / 本地 headless agent 模式。

参考 respire-memtool 的 agent 配置：
- 支持 opencode / qoder / custom 三类 CLI；
- 子进程 + argv 数组直调（不拼 shell），Windows 加 CREATE_NO_WINDOW；
- 解析 opencode 的 NDJSON 事件流 / Qoder 的 JSON / custom 输出；
- 支持 --session 续聊、超时终止、可执行文件探测与登录提示；
- 默认使用独立 agent 工作区，opencode 权限默认全拒，避免聊天文本触发工具。

另外提供无 AI 时的固定兜底语，以及「记住… / 想想…」记忆指令解析。
"""
from __future__ import print_function

import json
import os
import random
import re
import shutil
import socket
import subprocess
import time
from pathlib import Path
try:
    from urllib.parse import urlparse
except Exception:  # pragma: no cover
    from urlparse import urlparse

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

DEFAULT_FALLBACK_REPLIES = [
    "没有大米饭了，脑子转不动了……主人，帮我配个AI吧。",
    "我还没有接上AI……主人，给我填个API Key或者开个headless吧。",
    "脑子空空的，转不动啦……先陪我发会儿呆吧。",
]

DEFAULT_AI_CONFIG = {
    "mode": "api_key",
    "api_key": "",
    "api_key_env": "ALIBABA_CLOUD_ACCESS_KEY_ID",
    "fallback_replies": list(DEFAULT_FALLBACK_REPLIES),
    "tools_enabled": True,
    "max_tool_rounds": 3,
}

DEFAULT_HEADLESS_CONFIG = {
    "kind": "opencode",
    "bin": "",
    "model": "opencode-go/deepseek-v4.1-flash",
    "agent": "",
    "timeout_secs": 120,
    "workdir": "",
    "auto": False,
    "standalone": True,
    "isolate_config": True,
    "allow_tools": ["websearch", "webfetch"],
    "max_turns": 0,
    "allowed_tools": "",
    "disallowed_tools": "",
    "extra_args": [],
    "token": "",
    "token_env": "",
    "args": [],
    "env": [],
    "models": [],
    "output": "",
}

OPENCODE_DEFAULT_TOOLS = ["websearch", "webfetch"]
HEADLESS_TOOL_HINT = (
    "需要实时信息（例如天气）时，可先调用可用工具查询（webfetch 可访问 "
    "https://wttr.in/<城市>?format=3）；如果查不到或工具失败，就如实说明没查到，"
    "再按已有知识简短回答，不要编造实时数据。"
)

SUPPORTED_KINDS = ("opencode", "qoder", "custom")


def _load_section(name, defaults):
    cfg = dict(defaults or {})
    try:
        import deskpet_settings
        cfg.update(deskpet_settings.section(name) or {})
    except Exception as exc:
        print("[AI] 读取 %s 配置失败，使用默认值：%s" % (name, exc))
    return cfg


def load_ai_config():
    cfg = _load_section("ai", DEFAULT_AI_CONFIG)
    replies = cfg.get("fallback_replies")
    if not isinstance(replies, list) or not any(str(x).strip() for x in replies):
        cfg["fallback_replies"] = list(DEFAULT_FALLBACK_REPLIES)
    return cfg


def load_headless_config():
    return _load_section("headless", DEFAULT_HEADLESS_CONFIG)


def ai_tools_enabled(ai_cfg=None):
    cfg = ai_cfg if isinstance(ai_cfg, dict) else load_ai_config()
    return bool(cfg.get("tools_enabled", True))


def ai_tool_rounds(ai_cfg=None):
    cfg = ai_cfg if isinstance(ai_cfg, dict) else load_ai_config()
    try:
        return max(1, min(5, int(cfg.get("max_tool_rounds") or 3)))
    except Exception:
        return 3


def allowed_tools(cfg=None):
    """解析 headless.allow_tools：支持列表或逗号分隔字符串。"""
    raw = (cfg if isinstance(cfg, dict) else load_headless_config()).get("allow_tools")
    if isinstance(raw, str):
        items = raw.replace("，", ",").split(",")
    elif isinstance(raw, (list, tuple)):
        items = raw
    else:
        items = []
    out = []
    for item in items:
        name = str(item or "").strip().lower()
        if name and name not in out:
            out.append(name)
    return out


def _env_key_names(ai_cfg):
    names = []
    for name in (ai_cfg.get("api_key_env"), "ALIBABA_CLOUD_ACCESS_KEY_ID",
                 "DASHSCOPE_API_KEY"):
        name = str(name or "").strip()
        if name and name not in names:
            names.append(name)
    return names


def resolve_api_key(ai_cfg=None):
    """用户填写的 ai.api_key 优先，其次环境变量（.env 由 chart.asr2 载入）。"""
    cfg = ai_cfg or load_ai_config()
    direct = str(cfg.get("api_key") or "").strip()
    if direct:
        return direct
    for name in _env_key_names(cfg):
        value = str(os.environ.get(name) or "").strip()
        if value:
            return value
    return ""


def pick_fallback_reply(ai_cfg=None):
    cfg = ai_cfg or load_ai_config()
    replies = [str(x).strip() for x in (cfg.get("fallback_replies") or [])
               if str(x).strip()]
    if not replies:
        replies = list(DEFAULT_FALLBACK_REPLIES)
    return random.choice(replies)


def parse_memory_command(text):
    """解析记忆指令：记住<内容> -> remember；想想<内容> -> recall。

    返回 (action, content) 或 None。支持中英文冒号、逗号和空格分隔。
    """
    raw = (text or "").strip()
    if not raw:
        return None
    m = re.match(r"^(记住|想想)[\s:：,，、]*(.*)$", raw, re.S)
    if not m:
        return None
    action = "remember" if m.group(1) == "记住" else "recall"
    return action, m.group(2).strip()


def format_recall_reply(query, items):
    query = (query or "").strip()
    lines = []
    for index, item in enumerate((items or [])[:5], 1):
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip().replace("\n", " ")
        summary = str(item.get("summary") or "").strip().replace("\n", " ")
        if not title and not summary:
            continue
        day = str(item.get("occurred_at") or "")[:10]
        text = title or summary[:40]
        if summary and summary != title:
            text = (text + "：" + summary) if title else summary
        text = text[:80]
        prefix = "[%s] " % day if day else ""
        lines.append("%d. %s%s" % (index, prefix, text))
    if not lines:
        short = query[:30] or "这件事"
        return "我想了想，没找到关于「%s」的记忆。" % short
    return "我想起来这些：\n" + "\n".join(lines)


def execute_memory_command(plane, action, content):
    """执行记忆指令并返回可直接显示/播报的回复；不依赖 AI。"""
    content = (content or "").strip()
    if action == "remember":
        if not content:
            return "要记住什么呢？在「记住」后面写上内容就好。"
    elif action == "recall":
        if not content:
            return "想找什么呢？在「想想」后面写上关键词就好。"
    else:
        return ""

    if plane is None:
        return "星核记忆需要控制面，请别用 --no-control 启动。"

    state = {}
    if hasattr(plane, "ensure_memory_ready"):
        try:
            state = plane.ensure_memory_ready() or {}
        except Exception as exc:
            state = {"ready": False, "last_error": str(exc)}
    client = getattr(plane, "memory", None)
    if client is None or not getattr(client, "available", lambda: False)():
        err = state.get("last_error") or "星核记忆未启用或未就绪"
        return "星核记忆还没准备好：%s" % err

    try:
        if action == "remember":
            result = client.remember(content, title=content[:40], source="chat")
            if not isinstance(result, dict) or not result.get("ok"):
                err = (result or {}).get("error") or {}
                return "没记住：%s" % (err.get("message") or "写入失败")
            if result.get("skipped"):
                return "这件事我已经记住过啦：%s" % content[:40]
            return "记住啦：%s" % content[:60]

        if hasattr(client, "recall_items"):
            items = client.recall_items(content)
        else:
            block = client.recall_block(content) if hasattr(client, "recall_block") else ""
            return block or format_recall_reply(content, [])
        return format_recall_reply(content, items)
    except Exception as exc:
        return ("没记住：%s" % exc) if action == "remember" else ("没想起来：%s" % exc)


# ---------------------------------------------------------------------------
# headless agent
# ---------------------------------------------------------------------------
def _parse_kind(raw):
    kind = str(raw or "").strip().lower()
    if kind in ("opencode", "open-code"):
        return "opencode"
    if kind in ("qoder", "qodercli"):
        return "qoder"
    if kind in ("custom", "自定", "自定义"):
        return "custom"
    raise RuntimeError("未知 agent 类型：%s（可选 opencode / qoder / custom）" % raw)


def _default_bin(kind):
    return {"opencode": "opencode", "qoder": "qodercli", "custom": ""}.get(kind, "")


def _which(name):
    found = shutil.which(name)
    return Path(found) if found else None


def _prefer_exe(path):
    """npm 的 .cmd/.bat 包装器尽量换成真正的 .exe（支持 scoped 包）。"""
    path = Path(path)
    if path.suffix.lower() not in (".cmd", ".bat"):
        return path
    try:
        text = path.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        text = ""
    for match in re.finditer(r"""([^\s"']+\.exe)""", text, re.I):
        raw = match.group(1).strip('"')
        for token in ("%~dp0%", "%~dp0", "%dp0%", "%dp0"):
            raw = raw.replace(token, str(path.parent) + os.sep)
        candidate = Path(raw)
        if candidate.is_file():
            return candidate
    # 兼容旧版一层 node_modules/<pkg>/bin/<name>.exe
    nm = path.parent / "node_modules"
    if nm.is_dir():
        for child in nm.glob("*/bin/%s.exe" % path.stem):
            if child.is_file():
                return child
        for child in nm.glob("@*/*/bin/%s.exe" % path.stem):
            if child.is_file():
                return child
    same = path.parent / (path.stem + ".exe")
    if same.is_file():
        return same
    return path


def _candidates(kind):
    out = []
    if kind == "opencode":
        for var in ("APPDATA", "LOCALAPPDATA"):
            base = os.environ.get(var)
            if base:
                out.append(Path(base) / "npm" / "opencode.cmd")
                out.append(Path(base) / "npm" / "opencode.exe")
    elif kind == "qoder":
        explicit = os.environ.get("QODER_CLI")
        if explicit:
            out.append(Path(explicit))
        tail = (Path("resources") / "app" / "resources" / "bin"
                / "x86_64_windows" / "qodercli.exe")
        local = os.environ.get("LOCALAPPDATA")
        if local:
            out.append(Path(local) / "Programs" / "Qoder" / tail)
        for var in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)"):
            base = os.environ.get(var)
            if base:
                out.append(Path(base) / "Qoder" / tail)
    return out


def resolve_bin(cfg):
    kind = _parse_kind((cfg or {}).get("kind"))
    custom = str((cfg or {}).get("bin") or "").strip()
    if custom:
        p = Path(custom)
        if p.is_file():
            return _prefer_exe(p)
        if not any(sep in custom for sep in ("\\", "/")):
            found = _which(custom)
            if found:
                return _prefer_exe(found)
            for cand in _candidates(kind):
                if cand.is_file():
                    return _prefer_exe(cand)
        raise RuntimeError(
            "找不到 agent 可执行文件：%s。请在右键「设置 → AI 对话 → Headless 设置」或 "
            "config 的 headless.bin 填完整路径。" % custom)
    if kind == "custom":
        raise RuntimeError("自定义 CLI 还没有配置可执行文件：请设置 headless.bin。")
    for cand in _candidates(kind):
        if cand.is_file():
            return _prefer_exe(cand)
    found = _which(_default_bin(kind))
    if found:
        return _prefer_exe(found)
    raise RuntimeError(
        "未找到 %s：请安装并加入 PATH，或在 headless.bin 指定完整路径。"
        % _default_bin(kind))


def headless_ready(cfg=None):
    cfg = load_headless_config() if cfg is None else dict(cfg)
    try:
        kind = _parse_kind(cfg.get("kind"))
        bin_path = resolve_bin(cfg)
    except Exception as exc:
        return False, str(exc)
    return True, "%s: %s" % (kind, bin_path)


def build_args(cfg, prompt, session="", endpoint=""):
    cfg = dict(cfg or {})
    kind = _parse_kind(cfg.get("kind"))
    args = []
    if kind == "opencode":
        args.extend(["run", "--format", "json"])
        if cfg.get("standalone"):
            args.append("--standalone")
        if cfg.get("auto"):
            args.append("--auto")
        model = str(cfg.get("model") or "").strip()
        if model:
            args.extend(["-m", model])
        agent = str(cfg.get("agent") or "").strip()
        if agent:
            args.extend(["--agent", agent])
        if session:
            args.extend(["--session", session])
        if endpoint:
            args.extend(["--server", endpoint])
        for item in (cfg.get("extra_args") or []):
            args.append(str(item))
        args.append(prompt)
    elif kind == "qoder":
        args.extend(["-p", prompt, "-f", "json", "-q"])
        try:
            max_turns = int(cfg.get("max_turns") or 0)
        except Exception:
            max_turns = 0
        if max_turns > 0:
            args.extend(["--max-turns", str(max_turns)])
        model = str(cfg.get("model") or "").strip()
        if model:
            args.extend(["--model", model])
        allowed = str(cfg.get("allowed_tools") or "").strip()
        if allowed:
            args.extend(["--allowed-tools", allowed])
        disallowed = str(cfg.get("disallowed_tools") or "").strip()
        if disallowed:
            args.extend(["--disallowed-tools", disallowed])
        for item in (cfg.get("extra_args") or []):
            args.append(str(item))
    else:
        template = cfg.get("args") or ["{prompt}"]
        values = {
            "{prompt}": prompt,
            "{model}": str(cfg.get("model") or "").strip(),
            "{session}": session or "",
            "{endpoint}": endpoint or "",
            "{workdir}": str(cfg.get("workdir") or "").strip(),
            "{agent}": str(cfg.get("agent") or "").strip(),
        }
        for part in template:
            filled = str(part)
            for key, value in values.items():
                filled = filled.replace(key, value)
            if filled != "":
                args.append(filled)
        for item in (cfg.get("extra_args") or []):
            args.append(str(item))
    return args


def _opencode_config_payload(cfg):
    permissions = [{"action": "*", "resource": "*", "effect": "deny"}]
    for tool in allowed_tools(cfg):
        permissions.append({"action": tool, "resource": "*", "effect": "allow"})
    return {
        "$schema": "https://opencode.ai/config.json",
        "permissions": permissions,
    }


def _is_managed_opencode_config(data):
    """只覆盖应用自己写出的默认配置；用户自定义的 opencode.json 不动。"""
    if not isinstance(data, dict):
        return False
    if not set(data.keys()).issubset({ "$schema", "permissions" }):
        return False
    permissions = data.get("permissions")
    if not isinstance(permissions, list):
        return False
    return any(isinstance(item, dict) and item.get("action") == "*"
               and item.get("resource") == "*" and item.get("effect") == "deny"
               for item in permissions)


def _ensure_opencode_workspace_config(workdir, cfg):
    path = Path(workdir) / "opencode.json"
    payload = _opencode_config_payload(cfg)
    write = not path.exists()
    if not write:
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
            write = _is_managed_opencode_config(existing)
        except Exception:
            write = False
    if write:
        try:
            path.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                            encoding="utf-8")
        except Exception as exc:
            print("[AI] 写入 agent 工作区权限失败（忽略）：%s" % exc)


def _default_workspace_dir():
    """默认工作区放在用户目录之外：opencode 会向上合并 AGENTS.md，放在用户目录下会读到 ~/AGENTS.md。"""
    candidates = []
    public = str(os.environ.get("PUBLIC") or "").strip()
    if public:
        candidates.append(Path(public) / "DeskPet" / "agent-workspace")
    candidates.append(Path(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"))
                      / "DeskPet" / "agent-workspace")
    for candidate in candidates:
        try:
            candidate.mkdir(parents=True, exist_ok=True)
            probe = candidate / ".write-test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink()
            return candidate
        except Exception:
            continue
    fallback = candidates[-1]
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback


def _workspace_dir(cfg, kind):
    custom = str(cfg.get("workdir") or "").strip()
    if custom:
        p = Path(custom).expanduser()
        p.mkdir(parents=True, exist_ok=True)
    else:
        p = _default_workspace_dir()
    if kind == "opencode":
        _ensure_opencode_workspace_config(p, cfg)
    return p


def _proxy_host_port(env):
    for key in ("HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy", "ALL_PROXY", "all_proxy"):
        raw = str(env.get(key) or "").strip()
        if not raw:
            continue
        if "://" not in raw:
            raw = "http://" + raw
        try:
            parsed = urlparse(raw)
            host = parsed.hostname
            port = parsed.port or (443 if parsed.scheme == "https" else 80)
            if host and port:
                return host, port
        except Exception:
            continue
    return None


def _bypass_unreachable_proxy(env):
    """本机代理没监听时，让 opencode 直连（否则 webfetch 走死代理必失败）。"""
    target = _proxy_host_port(env)
    if not target:
        return False
    try:
        sock = socket.create_connection(target, timeout=0.4)
        sock.close()
        return False
    except OSError:
        env["NO_PROXY"] = "*"
        env["no_proxy"] = "*"
        return True


def _token_env_name(cfg, kind):
    custom = str(cfg.get("token_env") or "").strip()
    if custom:
        return custom
    if kind == "qoder":
        return "QODER_PERSONAL_ACCESS_TOKEN"
    if kind == "custom":
        return ""
    return "OPENCODE_API_KEY"


def _tail(text, limit=400):
    text = str(text or "").strip()
    if len(text) <= limit:
        return text
    return text[-limit:]


def _auth_hint(kind, stderr, stdout):
    raw = ("%s\n%s" % (stderr or "", stdout or "")).lower()
    hit = any(token in raw for token in (
        "not logged in", "please login", "unauthorized", "no api key",
        "api key is not", "invalid api key"))
    if not hit:
        return ""
    if kind == "qoder":
        return "Qoder 未登录：先运行 qodercli，在交互界面输入 /login（或设置 QODER_PERSONAL_ACCESS_TOKEN）。"
    if kind == "opencode":
        return "opencode 未配置模型鉴权：请确认 opencode 的 provider 可用，并设置 headless.model（如 opencode-go/deepseek-v4.1-flash）。"
    return "自定义 agent 返回鉴权失败：按该 CLI 的登录方式处理，或在 headless.token / token_env 注入凭据。"


def parse_event_line(line):
    line = (line or "").strip()
    if not line.startswith("{"):
        return None
    try:
        value = json.loads(line)
    except Exception:
        return None
    etype = value.get("type")
    if etype == "text":
        text = ((value.get("part") or {}).get("text") or "")
        if isinstance(text, str) and text:
            return {"type": "text", "text": text}
    elif etype in ("tool_use", "tool"):
        tool = ((value.get("part") or {}).get("tool") or "tool")
        return {"type": "tool", "tool": str(tool)}
    elif etype == "error":
        err = value.get("error") or {}
        if isinstance(err, dict):
            msg = err.get("message") or value.get("message") or "未知错误"
        else:
            msg = value.get("message") or str(err)
        return {"type": "error", "message": str(msg)}
    return None


def _parse_opencode(stdout):
    groups = []
    saw_event = False
    for line in str(stdout or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            value = json.loads(line)
        except Exception:
            continue
        if value.get("type") != "text":
            continue
        part = value.get("part") or {}
        text = part.get("text")
        if not isinstance(text, str):
            continue
        saw_event = True
        mid = str(part.get("messageID") or "")
        if groups and groups[-1][0] == mid:
            groups[-1][1].append(text)
        else:
            groups.append((mid, [text]))
    if saw_event:
        last = "".join(groups[-1][1]).strip() if groups else ""
        if not last:
            raise RuntimeError("opencode 未返回文本内容")
        return last
    lines = []
    skip_header = True
    for line in str(stdout or "").splitlines():
        if skip_header and (not line.strip() or line.strip().startswith(">")):
            continue
        skip_header = False
        lines.append(line)
    text = "\n".join(lines).strip()
    if not text:
        raise RuntimeError("opencode 未返回文本内容")
    return text


def _extract_text(value, depth=0):
    if depth > 4:
        return None
    if isinstance(value, str):
        text = value.strip()
        return text or None
    if isinstance(value, dict):
        for key in ("result", "content", "text", "response", "output", "message"):
            if key in value:
                found = _extract_text(value[key], depth + 1)
                if found:
                    return found
        return None
    if isinstance(value, list):
        for item in value:
            found = _extract_text(item, depth + 1)
            if found:
                return found
    return None


def _parse_qoder(stdout):
    raw = str(stdout or "").strip()
    if not raw:
        raise RuntimeError("qodercli 未返回内容")
    try:
        value = json.loads(raw)
        found = _extract_text(value)
        if found:
            return found
    except Exception:
        pass
    last = None
    for line in raw.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            value = json.loads(line)
        except Exception:
            continue
        found = _extract_text(value)
        if found:
            last = found
    if last:
        return last
    if raw.startswith("{"):
        raise RuntimeError("qodercli 输出无法解析为文本")
    return raw


def _parse_generic_json(stdout):
    raw = str(stdout or "").strip()
    if not raw:
        raise RuntimeError("自定义 agent 没有输出")
    try:
        value = json.loads(raw)
    except Exception:
        return raw
    if isinstance(value, dict):
        for key in ("result", "text", "content", "response", "output", "message"):
            item = value.get(key)
            if isinstance(item, str) and item.strip():
                return item.strip()
    return raw


def parse_output(kind, stdout, output=""):
    kind = _parse_kind(kind)
    if kind == "opencode":
        return _parse_opencode(stdout)
    if kind == "qoder":
        return _parse_qoder(stdout)
    mode = str(output or "").strip().lower()
    if mode == "opencode-json":
        return _parse_opencode(stdout)
    if mode == "qoder-json":
        return _parse_qoder(stdout)
    if mode == "json":
        return _parse_generic_json(stdout)
    text = str(stdout or "").strip()
    if not text:
        raise RuntimeError("自定义 agent 没有输出")
    return text


def _parse_session(stdout):
    for line in str(stdout or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            value = json.loads(line)
        except Exception:
            continue
        candidates = [value.get("sessionID"), value.get("session_id")]
        part = value.get("part")
        if isinstance(part, dict):
            candidates.extend([part.get("sessionID"), part.get("session_id")])
        for sid in candidates:
            if isinstance(sid, str) and sid.strip():
                return sid.strip()
    return ""


def _first_error_event(stdout):
    for line in str(stdout or "").splitlines():
        event = parse_event_line(line)
        if event and event.get("type") == "error":
            return event.get("message") or "未知错误"
    return ""


def ask_agent(cfg, prompt, session="", timeout=None):
    """调用 headless agent，返回 {text, session, elapsed_ms, bin, kind}。"""
    cfg = dict(cfg or {})
    kind = _parse_kind(cfg.get("kind"))
    if not str(prompt or "").strip():
        raise RuntimeError("内容为空")
    bin_path = resolve_bin(cfg)
    # .cmd/.bat 不允许带换行/引号参数，压平成单行
    safe_prompt = prompt
    if bin_path.suffix.lower() in (".cmd", ".bat"):
        safe_prompt = re.sub(r'[\r\n"]+', " ", prompt)
    endpoint = str(cfg.get("endpoint") or "").strip()
    args = build_args(cfg, safe_prompt, session=session, endpoint=endpoint)
    cwd = _workspace_dir(cfg, kind)
    env = dict(os.environ)
    env["CI"] = "1"
    if kind == "opencode":
        _bypass_unreachable_proxy(env)
        if cfg.get("isolate_config", True):
            # 隔离用户全局 opencode 配置（instructions/MCP/插件），只保留工作区配置
            xdg = Path(cwd) / "opencode-config"
            xdg.mkdir(parents=True, exist_ok=True)
            env["XDG_CONFIG_HOME"] = str(xdg)
            env.pop("OPENCODE_CONFIG", None)
            env.pop("OPENCODE_CONFIG_CONTENT", None)
    token = str(cfg.get("token") or "").strip()
    token_env = _token_env_name(cfg, kind)
    if token and token_env:
        env[token_env] = token
    for kv in (cfg.get("env") or []):
        kv = str(kv).strip()
        if not kv:
            continue
        if "=" not in kv:
            raise RuntimeError("headless.env 需写成 KEY=VALUE，当前：%s" % kv)
        key, value = kv.split("=", 1)
        if key.strip():
            env[key.strip()] = value.strip()
    if timeout is None:
        try:
            timeout = max(10.0, float(cfg.get("timeout_secs") or 120))
        except Exception:
            timeout = 120.0
    started = time.monotonic()
    try:
        proc = subprocess.run(
            [str(bin_path)] + args,
            cwd=str(cwd),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError(
            "%s 调用超时（%.0fs）：已终止。可增大 headless.timeout_secs 或换更小模型。"
            % (kind, timeout))
    except OSError as exc:
        raise RuntimeError("无法启动 %s：%s（检查 headless.bin / PATH）" % (kind, exc))
    elapsed_ms = int((time.monotonic() - started) * 1000)
    stdout = proc.stdout.decode("utf-8", "replace") if isinstance(proc.stdout, bytes) else str(proc.stdout or "")
    stderr = proc.stderr.decode("utf-8", "replace") if isinstance(proc.stderr, bytes) else str(proc.stderr or "")
    if proc.returncode != 0:
        hint = _auth_hint(kind, stderr, stdout)
        if hint:
            raise RuntimeError(hint)
        err_event = _first_error_event(stdout)
        if err_event:
            raise RuntimeError("%s 执行失败：%s" % (kind, err_event))
        raise RuntimeError("%s 执行失败（退出码 %s）：%s"
                           % (kind, proc.returncode, _tail(stderr, 400)))
    text = parse_output(kind, stdout, cfg.get("output"))
    return {
        "text": text,
        "session": _parse_session(stdout),
        "elapsed_ms": elapsed_ms,
        "bin": str(bin_path),
        "kind": kind,
    }


def probe_headless(cfg=None):
    cfg = dict(load_headless_config() if cfg is None else cfg)
    result = {"ok": False, "kind": str(cfg.get("kind") or ""),
              "bin": "", "version": "", "message": ""}
    try:
        kind = _parse_kind(cfg.get("kind"))
        bin_path = resolve_bin(cfg)
    except Exception as exc:
        result["message"] = str(exc)
        return result
    result["kind"] = kind
    result["bin"] = str(bin_path)
    try:
        proc = subprocess.run(
            [str(bin_path), "--version"],
            cwd=str(_workspace_dir(cfg, kind)),
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, timeout=10, creationflags=CREATE_NO_WINDOW)
        raw = proc.stdout or proc.stderr or b""
        out = raw.decode("utf-8", "replace").strip()
        if out:
            result["version"] = out.splitlines()[0][:80]
    except Exception:
        pass
    if kind == "qoder":
        try:
            proc = subprocess.run(
                [str(bin_path), "status"],
                cwd=str(_workspace_dir(cfg, kind)),
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, timeout=10, creationflags=CREATE_NO_WINDOW)
            out = ((proc.stdout or b"") + (proc.stderr or b"")).decode("utf-8", "replace")
            if "not logged in" in out.lower():
                result["message"] = ("Qoder 未登录：先运行 qodercli，在交互界面输入 /login"
                                     "（或设置 QODER_PERSONAL_ACCESS_TOKEN）。")
                return result
        except Exception:
            pass
    result["ok"] = True
    return result


def resolve_backend(ai_cfg=None, headless_cfg=None):
    """按配置选择对话后端：dashscope / headless / fallback。"""
    ai_cfg = dict(ai_cfg or load_ai_config())
    mode = str(ai_cfg.get("mode") or "api_key").strip().lower()
    if mode in ("api_key", "key", "dashscope", "qwen"):
        key = resolve_api_key(ai_cfg)
        if key:
            return {"kind": "dashscope", "mode": "api_key", "api_key": key}
        return {"kind": "fallback", "mode": "api_key",
                "reason": "未填写 DashScope API Key"}
    if mode in ("headless", "agent", "opencode", "qoder", "custom"):
        cfg = dict(load_headless_config() if headless_cfg is None else headless_cfg)
        if mode in ("opencode", "qoder", "custom"):
            cfg["kind"] = mode
        ok, detail = headless_ready(cfg)
        if ok:
            return {"kind": "headless", "mode": "headless", "config": cfg}
        return {"kind": "fallback", "mode": "headless", "reason": detail}
    if mode == "auto":
        key = resolve_api_key(ai_cfg)
        if key:
            return {"kind": "dashscope", "mode": "api_key", "api_key": key}
        cfg = dict(load_headless_config() if headless_cfg is None else headless_cfg)
        ok, detail = headless_ready(cfg)
        if ok:
            return {"kind": "headless", "mode": "headless", "config": cfg}
        return {"kind": "fallback", "mode": "auto",
                "reason": "未填写 API Key，Headless 也不可用：%s" % detail}
    return {"kind": "fallback", "mode": mode, "reason": "未知 AI 模式：%s" % mode}
