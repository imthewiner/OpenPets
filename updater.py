# -*- coding: utf-8 -*-
"""
OpenPets 自动更新器
===================

和排版工坊（paiban）走同一套更新源思路，只是把 electron-updater 换成 Python 版：
  - 清单：<feedUrl>            —— {"version","file","size","sha256","files","notes"}
  - 补丁：<feedUrl 同目录>/OpenPets-patch-<版本>.zip（只含本次改动过的文件）
  - 流程：启动后台检查 -> 有新版就下载并校验 sha256 -> 记到 pending.json
          -> 主程序退出时拉起一个"替换进程"（本 exe 带 --openpets-apply-update）
          -> 等主进程退出 -> 解压覆盖 -> 写 version.json -> 重新启动

为什么用"退出后再替换"：Windows 上正在运行的 exe / dll 是锁住的，只能退出后覆盖。

用法（由主程序调用，不需要手点）：
    import updater
    updater.start_background_check()      # 启动后后台跑，失败了不影响桌宠
    updater.install_pending_on_exit()     # 主程序关闭时调用，有补丁就替换

手动排查：
    <安装目录>\\OpenPets.exe --openpets-apply-update <zip> --pid <pid>
日志：
    %LOCALAPPDATA%\\OpenPets\\logs\\updater.log
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile

# 发布通道：GitHub Release 的 latest 清单（客户端只依赖这一个固定 URL）
DEFAULT_FEED = "https://github.com/imthewiner/OpenPets/releases/latest/download/manifest.json"

UA = "OpenPets-Updater/1.1"

# 两个 opener：直连（忽略 HTTP_PROXY 等环境变量）与环境代理。
# 国内机器常见"代理软件关了、HTTP_PROXY 还留着"，此时环境代理会让所有请求
# 直接 ConnectionRefused（updater.log 里那些 WinError 10061 就是这个），
# 所以一律先直连、失败再退回环境代理。
_OPENER_DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_OPENER_ENV = urllib.request.build_opener()

# 用户数据：更新时绝不覆盖（version.json 是程序元数据，必须跟着更新走，否则会一直判定"有新版本"）
PROTECTED = (".env", os.path.join("config", "integrations.json"), "data", "logs",
             "deskpet1.2.log", "__pycache__")

_state = {"ready": None, "error": None, "checked": False}


# --------------------------------------------------------------------------- 基础
def app_dir():
    """安装目录：冻结后是 exe 所在目录 _internal 的上一级，源码运行是项目目录。"""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def data_dir():
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(base, "OpenPets")


def log(msg):
    line = "[%s] %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
    try:
        d = os.path.join(data_dir(), "logs")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "updater.log"), "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass
    try:
        print("[updater] " + msg)
    except Exception:
        pass


def local_version():
    for base in (app_dir(), os.path.join(app_dir(), "_internal")):
        p = os.path.join(base, "version.json")
        if os.path.exists(p):
            try:
                with open(p, "r", encoding="utf-8") as f:
                    return str(json.load(f).get("version") or "0.0.0"), json.load(
                        open(p, "r", encoding="utf-8"))
            except Exception as e:
                log("读取本地版本失败：%s" % e)
    return "0.0.0", {}


def _ver_tuple(v):
    out = []
    for part in str(v).replace("-", ".").split("."):
        num = ""
        for ch in part:
            if ch.isdigit():
                num += ch
            else:
                break
        out.append(int(num) if num else 0)
    while len(out) < 3:
        out.append(0)
    return tuple(out[:4])


def feed_urls(cfg=None):
    """按优先级返回候选清单地址：环境变量 > 配置 feedUrl > feedFallbacks > 内置 GitHub。"""
    cfg = cfg or local_version()[1]
    urls = []
    env = os.environ.get("OPENPETS_FEED_URL")
    if env and env.strip():
        urls.append(env.strip())
    for key in ("feedUrl", "feedFallbacks"):
        value = cfg.get(key)
        if isinstance(value, str) and value.strip():
            urls.append(value.strip())
        elif isinstance(value, list):
            urls.extend([str(v).strip() for v in value if str(v).strip()])
    urls.append(DEFAULT_FEED)
    seen, out = set(), []
    for u in urls:
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out


def feed_url(cfg=None):
    return feed_urls(cfg)[0]


def _urlopen(url, timeout, method=None):
    """先绕开环境代理直连，失败再退回系统/环境代理；两路都失败才抛错。"""
    errors = []
    for name, opener in (("直连", _OPENER_DIRECT), ("代理", _OPENER_ENV)):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA}, method=method)
            return opener.open(req, timeout=timeout)
        except Exception as e:  # noqa: BLE001 - 两路都要试过再报错
            errors.append("%s失败(%s)" % (name, e))
    raise RuntimeError("%s -> %s" % (url, "；".join(errors)))


def _get(url, timeout=20, retries=3):
    last = None
    for attempt in range(retries):
        try:
            with _urlopen(url, timeout) as r:
                return r.read()
        except Exception as e:  # noqa: BLE001
            last = e
            if attempt + 1 < retries:
                time.sleep(1.5 * (attempt + 1))
                log("清单请求重试 %d/%d" % (attempt + 1, retries))
    raise last


# --------------------------------------------------------------------------- 检查
def check(timeout=20):
    """返回 (has_update, info)。任何异常都吞掉，只记日志。"""
    cur, cfg = local_version()
    info = None
    errors = []
    for url in feed_urls(cfg):
        try:
            raw = _get(url, timeout=timeout)
            info = json.loads(raw.decode("utf-8-sig"))
            break
        except Exception as e:  # noqa: BLE001 - 换下一个源
            errors.append("%s -> %s" % (url, e))
    if info is None:
        _state["error"] = "；".join(errors)
        log("检查更新失败（忽略）：%s" % _state["error"])
        return False, None
    _state["checked"] = True
    remote = str(info.get("version") or "0.0.0")
    if _ver_tuple(remote) <= _ver_tuple(cur):
        log("已是最新：本地 %s / 线上 %s" % (cur, remote))
        return False, info
    log("发现新版本：本地 %s -> %s（清单 %s）" % (cur, remote, url))
    return True, info


def _sha256(path):
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _patch_plan(info, cur, cfg):
    """决定这次下全量还是增量，返回 (payload 字典, 是否增量)。

    清单里的 url/size/sha256 是全量补丁；delta 是相对某个基线版本的差量包。
    只有本地版本正好等于 delta.base 时，差量包才是完整可信的，其余一律走全量。
    """
    delta = info.get("delta")
    if isinstance(delta, dict):
        base = str(delta.get("base") or "")
        if base and _ver_tuple(base) == _ver_tuple(cur):
            return delta, True
    return info, False


def _candidate_urls(plan, info, cfg):
    """候选下载地址：清单里的绝对 url 优先，其次按各个清单源推同目录地址。"""
    urls = []
    if plan.get("url"):
        urls.append(str(plan["url"]))
    name = plan.get("file") or info.get("file") or ("OpenPets-patch-%s.zip" % info.get("version"))
    for feed in feed_urls(cfg):
        urls.append(feed.rsplit("/", 1)[0] + "/" + name)
    seen, out = set(), []
    for u in urls:
        if u not in seen:
            seen.add(u)
            out.append(u)
    return out


def download(info):
    """下载补丁到 %LOCALAPPDATA%\\OpenPets\\updates，校验后写 pending.json。"""
    cur, cfg = local_version()
    plan, is_delta = _patch_plan(info, cur, cfg)
    name = plan.get("file") or info.get("file") or ("OpenPets-patch-%s.zip" % info.get("version"))
    dest_dir = os.path.join(data_dir(), "updates")
    os.makedirs(dest_dir, exist_ok=True)
    tmp = os.path.join(dest_dir, name + ".part")
    dest = os.path.join(dest_dir, name)
    expect = plan.get("size")
    sha = plan.get("sha256")

    log("开始下载%s补丁 %s（%s）" % ("增量" if is_delta else "全量", name,
                                 "%.1f MB" % (int(expect) / 1048576.0) if expect else "大小未知"))

    last_error = None
    for url in _candidate_urls(plan, info, cfg):
        try:
            got = 0
            next_report = 20 * 1024 * 1024
            with _urlopen(url, 60) as r, open(tmp, "wb") as f:
                while True:
                    chunk = r.read(256 * 1024)
                    if not chunk:
                        break
                    f.write(chunk)
                    got += len(chunk)
                    if got >= next_report:
                        log("下载中 %.1f MB" % (got / 1048576.0))
                        next_report += 20 * 1024 * 1024
            size = os.path.getsize(tmp)
            if expect and int(expect) != size:
                raise RuntimeError("大小不一致：期望 %s，实际 %s" % (expect, size))
            if sha and _sha256(tmp).lower() != str(sha).lower():
                raise RuntimeError("sha256 校验失败")
            log("下载完成并校验通过：%s（%.2f MB%s）" % (name, size / 1048576.0,
                                                 "，增量" if is_delta else ""))
            break
        except Exception as e:  # noqa: BLE001 - 换下一个候选地址
            last_error = e
            log("下载失败 %s：%s" % (url, e))
            try:
                if os.path.exists(tmp):
                    os.remove(tmp)
            except Exception:
                pass
    else:
        raise RuntimeError("所有下载地址都失败：%s" % last_error)

    os.replace(tmp, dest)
    pending = {
        "version": info.get("version"),
        "zip": dest,
        "files": plan.get("files") or info.get("files") or [],
        "notes": info.get("notes") or "",
        "delta": bool(is_delta),
    }
    with open(os.path.join(data_dir(), "pending.json"), "w", encoding="utf-8") as f:
        json.dump(pending, f, ensure_ascii=False, indent=2)
    _state["ready"] = pending
    return pending


def start_background_check():
    """主程序启动时调用；线程化，绝不阻塞界面。"""
    def worker():
        try:
            has, info = check()
            if has:
                download(info)
        except Exception as e:
            _state["error"] = str(e)
            log("自动更新异常（忽略）：%s" % e)
    t = threading.Thread(target=worker, name="openpets-updater", daemon=True)
    t.start()
    return t


def pending():
    if _state["ready"]:
        return _state["ready"]
    p = os.path.join(data_dir(), "pending.json")
    if os.path.exists(p):
        try:
            with open(p, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return None
    return None


# --------------------------------------------------------------------------- 替换
def _is_protected(rel):
    rel = rel.replace("/", os.sep)
    # 补丁里的路径通常带 _internal\ 前缀，判断时按"相对应用根"再看一遍
    candidates = [rel]
    prefix = "_internal" + os.sep
    if rel.startswith(prefix):
        candidates.append(rel[len(prefix):])
    for c in candidates:
        if os.path.basename(c) in (".env",):
            return True
        for p in PROTECTED:
            if c == p or c.startswith(p + os.sep):
                return True
    return False


_spawned = {"done": False}


def install_pending_on_exit():
    """主程序退出前调用：有补丁就拉起替换进程（独立进程，不受本进程退出影响）。"""
    if _spawned["done"]:
        return False
    info = pending()
    if not info or not os.path.exists(info.get("zip") or ""):
        return False
    if not getattr(sys, "frozen", False):
        log("源码模式不执行替换，跳过")
        return False
    exe = sys.executable
    args = [exe, "--openpets-apply-update", info["zip"], "--pid", str(os.getpid())]
    try:
        DETACHED = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
        subprocess.Popen(args, creationflags=DETACHED, close_fds=True,
                         cwd=os.path.dirname(exe))
        _spawned["done"] = True
        log("已拉起替换进程：%s" % " ".join(args))
        return True
    except Exception as e:
        log("拉起替换进程失败：%s" % e)
        return False


def update_now():
    """--openpets-update-now：前台检查并下载，成功就立刻安排替换，返回退出码。

    给"想马上更新、不想等下次退出"的用户和排障用；界面不会启动。
    """
    cur, _cfg = local_version()
    has, info = check()
    if not has:
        log("没有可用更新（本地 %s）" % cur)
        return 0
    try:
        pending_info = download(info)
    except Exception as e:  # noqa: BLE001
        log("更新失败：%s" % e)
        return 1
    if not getattr(sys, "frozen", False):
        log("源码模式只下载不替换：已就绪 %s" % pending_info.get("zip"))
        return 0
    return 0 if install_pending_on_exit() else 1


def apply_from_argv(argv=None):
    """--openpets-apply-update <zip> --pid <pid>：等主进程退出后覆盖文件并重启。"""
    argv = argv or sys.argv
    try:
        zip_path = argv[argv.index("--openpets-apply-update") + 1]
        pid = int(argv[argv.index("--pid") + 1]) if "--pid" in argv else 0
    except Exception:
        log("替换参数不完整：%s" % argv)
        return 1

    target = app_dir()
    log("替换进程启动：zip=%s target=%s 等待 pid=%s" % (zip_path, target, pid))

    if pid:
        deadline = time.time() + 120
        while time.time() < deadline:
            if not _pid_alive(pid):
                break
            time.sleep(0.5)
    time.sleep(1.5)  # 等文件句柄真正释放

    installed = []
    try:
        with zipfile.ZipFile(zip_path) as z:
            for item in z.infolist():
                rel = item.filename
                if item.is_dir() or _is_protected(rel):
                    continue
                dest = os.path.join(target, rel.replace("/", os.sep))
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                with z.open(item) as src, open(dest, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                installed.append(rel)
        log("已覆盖 %d 个文件" % len(installed))
    except Exception as e:
        log("覆盖失败：%s" % e)
        return 1

    # 更新本地版本号：补丁里带的是 _internal\version.json（onefile/onedir 布局不同），
    # 统一把同一份内容写到已存在的那些位置，避免更新后版本号不涨、每次启动都重下。
    try:
        data = None
        with zipfile.ZipFile(zip_path) as z:
            names = z.namelist()
            for name in ("version.json", "_internal/version.json"):
                if name in names:
                    with z.open(name) as f:
                        data = json.loads(f.read().decode("utf-8"))
                    break
        if data:
            wrote = []
            internal = os.path.join(target, "_internal")
            if os.path.isdir(internal):
                path = os.path.join(internal, "version.json")
                with open(path, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, indent=2)
                wrote.append(path)
            root_ver = os.path.join(target, "version.json")
            if os.path.exists(root_ver) or not wrote:
                with open(root_ver, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, indent=2)
                wrote.append(root_ver)
            log("版本号已更新为 %s（%s）" % (data.get("version"), "、".join(wrote)))
        else:
            log("补丁里没有 version.json，版本号保持原样")
    except Exception as e:
        log("写版本号失败（不影响运行）：%s" % e)

    # 清掉 pending
    try:
        os.remove(os.path.join(data_dir(), "pending.json"))
    except Exception:
        pass

    # 重启
    exe = os.path.join(target, "OpenPets.exe")
    if os.path.exists(exe):
        try:
            subprocess.Popen([exe], cwd=target)
            log("已重新启动 OpenPets")
        except Exception as e:
            log("重启失败，请手动打开：%s" % e)
    return 0


def _pid_alive(pid):
    try:
        out = subprocess.run(["tasklist", "/FI", "PID eq %d" % pid, "/NH"],
                             capture_output=True, timeout=10)
        return str(pid) in out.stdout.decode("mbcs", "ignore")
    except Exception:
        return False


if __name__ == "__main__":
    if "--openpets-apply-update" in sys.argv:
        raise SystemExit(apply_from_argv())
    if "--openpets-update-now" in sys.argv:
        raise SystemExit(update_now())
    has, info = check()
    print("有更新" if has else "无更新")
    if has:
        download(info)
