<a id="top"></a>

<div align="center">
  <img src="Resources/openpets.png" alt="OpenPets Logo" width="128" height="128">

  <h1>OpenPets <sub>DeskPet</sub></h1>

  <p>基于 <code>live2d-py</code> 的 Windows 源码公开 Live2D 桌面宠物</p>

  <p>
    <a href="LICENSE"><img src="https://img.shields.io/badge/License-PolyForm_Noncommercial_1.0.0-orange?style=flat-square" alt="License: PolyForm Noncommercial 1.0.0"></a>
    <img src="https://img.shields.io/badge/Platform-Windows-0078D6?style=flat-square&logo=windows&logoColor=white" alt="Platform: Windows">
    <img src="https://img.shields.io/badge/Python-3.8%20%E2%80%93%203.12-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.8 - 3.12">
    <a href="#联系作者"><img src="https://img.shields.io/badge/Contact-WX%2FQQ_4388887-07C160?style=flat-square&logo=wechat&logoColor=white" alt="Contact: WX/QQ 4388887"></a>
  </p>

  <p>
    <a href="#功能特性"><b>功能特性</b></a> ·
    <a href="#快速开始windows"><b>快速开始</b></a> ·
    <a href="#ai-对话"><b>AI 对话</b></a> ·
    <a href="#快捷键"><b>快捷键</b></a> ·
    <a href="#模型与授权重要"><b>模型与授权</b></a> ·
    <a href="#联系作者"><b>联系作者</b></a>
  </p>
</div>

---

<details>
<summary><b>目录</b></summary>

- [项目简介](#项目简介)
- [功能特性](#功能特性)
- [目录结构](#目录结构)
- [快速开始（Windows）](#快速开始windows)
- [AI 对话](#ai-对话)
- [快捷键](#快捷键)
- [模型与授权（重要）](#模型与授权重要)
- [配置与运行数据](#配置与运行数据)
- [可选集成（不随仓库分发）](#可选集成不随仓库分发)
- [测试](#测试)
- [安全提示](#安全提示)
- [联系作者](#联系作者)

</details>

## 项目简介

基于 `live2d-py` 的 Windows 源码公开 Live2D 桌面宠物。项目由 DeskPet 脱敏整理而来：移除了本机路径、密钥与未授权模型，只保留已确认可公开再分发的皮肤资源。

> **无需 API Key 即可运行**：桌面形象本身不需要凭据；语音识别、Qwen 对话与在线 TTS 需要另行配置。

## 功能特性

- **Live2D v3 桌面宠物**：透明窗口、点击穿透、按部位互动、动作 / 表情 / 效果 / 换肤。
- **全局快捷键**：默认 `Ctrl+Space` 快速打开对话窗口并聚焦输入框，右键「设置 → 快捷键」可逐项修改。
- **AI 对话双模式**：支持百炼 API Key 与本地 Headless Agent，无 AI 时自动使用兜底回复。
- **可选语音链路**：麦克风 ASR、Qwen 对话、TTS 播报（DashScope / edge-tts / Windows SAPI）。TTS 为 `auto` 时优先在线；edge-tts 会显式沿用系统 `HTTPS_PROXY` / `HTTP_PROXY`（遵守 `NO_PROXY`）并自动重试，连续失败才降级到 Windows SAPI（机械音），降级原因写入日志与 `/status` 的 `voice.last_fallback`。所有气泡（对话回复、记忆动态、同步提示、控制面 `/say`）默认跟随右键「设置 → 语音 → 启用语音播放」开关播报；关掉后只出气泡不出声。
- **本地控制面**：HTTP API + MCP 服务（`pet_mcp_server.py`）。
- **可选记忆集成**：rsrs 动态监听、starmem 星核记忆、跨设备 P2P 同步（均为外部可选程序，仓库不含其源码）。
- **DSH 事件桥接插件**：`dsh-deskpet-bridge/`。

## 目录结构

| 路径 | 说明 |
| --- | --- |
| `deskpet1.2.py` | 主程序（Live2D 桌宠 + 对话框 + 右键菜单） |
| `deskpet_shell.py` | 透明点击穿透 / 窗口自适应外壳 |
| `deskpet_control.py` | 控制面 HTTP API（`/say` `/event` `/skin` `/memory` `/sync` `/mcp`） |
| `deskpet_settings.py` | 三层配置合并（默认值 → `config/integrations.json` → `%LOCALAPPDATA%\DeskPet\integrations.json`） |
| `deskpet_voice.py` | TTS 统一服务 |
| `pet_model.py` | 模型清单解析、皮肤目录与控制器 |
| `pet_starmem.py` | starmem 客户端 + `pet_starmem_bridge.mjs`（stdio NDJSON 桥，默认关闭） |
| `pet_sync_*.py` | 基于 starmem 命令的跨设备同步 |
| `rsrs_watch.py` | rsrs 记忆动态监听（轮询外部 rsrs CLI） |
| `pet_mcp_*.py` | MCP stdio 服务 |
| `chart/` | ASR / Qwen / TTS 模块 |
| `config/` | 仓库层默认配置（`model_profiles.json`、`integrations.json`） |
| `Resources/DeepSeekChan/` | 大肥鱼（DeepSeek-chan）皮肤 |
| `Resources/v3/` | Live2D 官方示例模型（Haru / Hiyori / Mao / Mark / Rice / Wanko） |
| `tests/`、`tools/` | 回归测试与模型资源工具 |
| `dsh-deskpet-bridge/` | DSH 会话事件转发插件 |

## 快速开始（Windows）

### 环境要求

- Python 3.8–3.12（需要支持 `live2d-py`、PyQt5 的环境）。

### 1. 安装依赖

```bash
python -m pip install -r requirements.txt
```

> **提示**：如果不需要语音 / 对话功能，可以不装 `pyaudio`、`dashscope`、`edge-tts`、`pyttsx3`、`cryptography` 等可选依赖，桌宠主体仍可运行。

### 2. 配置 API Key（可选）

语音识别 / Qwen 对话 / 在线 TTS 需要配置 API Key，桌面形象本身不需要。

```bash
copy .env.example .env
```

编辑 `.env`（或直接设置环境变量）：

```dotenv
ALIBABA_CLOUD_ACCESS_KEY_ID=你的DashScopeKey
# 也可用 DASHSCOPE_API_KEY
```

> `.env` 已被 `.gitignore` 忽略，不要提交到仓库。

### 3. 启动

```bash
python deskpet1.2.py
# 或双击 deskpet1.2.bat / start_deskpet1.2.bat
```

常用参数：

```bash
python deskpet1.2.py --list-models
python deskpet1.2.py --model Resources/v3/Hiyori/Hiyori.model3.json
python deskpet1.2.py --smoke 6 --shot shot.png
python deskpet1.2.py --no-control          # 不启动本地控制面
python deskpet1.2.py --no-passthrough      # 关闭透明处点击穿透
```

默认皮肤为大肥鱼；`DESKPET_MODEL` 环境变量或 `--model` 可切换皮肤。

## AI 对话

入口：对话窗口底部「AI 配置」按钮、桌宠右键一级菜单「AI / Headless 配置」、右键「设置 → AI 对话」、托盘右键「AI / Headless 配置」均可切换两种后端。配置写在 `%LOCALAPPDATA%\DeskPet\integrations.json`。

| 模式 | 说明 | 凭据 |
| --- | --- | --- |
| **API Key（百炼）** | 走云端 Qwen，默认支持工具调用 | DashScope API Key |
| **Headless Agent（本地）** | 子进程直调本机 Agent CLI，支持只读联网工具 | 使用 Agent 自身的 provider 凭据与额度 |
| **无 AI 兜底** | 未配置凭据时随机回复默认固定语句 | 不需要 |

### 1. API Key（百炼）

在菜单里填写 DashScope API Key，或使用 `.env` 的 `ALIBABA_CLOUD_ACCESS_KEY_ID` / `DASHSCOPE_API_KEY`，走原有 `chart/qwen.py` 的云端 Qwen。

- 默认开启工具调用（`ai.tools_enabled=true`）：问天气等问题时，Qwen 先调用本地 `get_weather` 工具（Open-Meteo）拿实时结果再回复。
- 查询失败会把失败原因交回模型，让它如实说明没查到再回答。
- 可用 `ai.max_tool_rounds` 限制工具往返轮数（默认 `3`）。

### 2. Headless Agent（本地）

参考 respire-memtool 的 agent 配置，用子进程直调本机 `opencode` / `Qoder CLI` / 自定义 CLI。

- **配置字段**：`headless` 段支持 `kind`、`bin`、`model`、`agent`、`timeout_secs`、`workdir`、`auto`、`standalone`、`allow_tools`、`max_turns`、`allowed_tools`、`disallowed_tools`、`extra_args`、`token`、`token_env`、`args`、`env`、`output`。
- **默认工作区**：优先使用 `%PUBLIC%\DeskPet\agent-workspace`，不可写时回退到 `%LOCALAPPDATA%\DeskPet\agent-workspace`；不在用户目录下，避免 opencode 向上合并 `~/AGENTS.md` 等全局提示。如自定义 `headless.workdir` 在用户目录内，仍可能读到上级 `AGENTS.md`。
- **工具权限**：opencode 工作区默认只放行 `websearch` / `webfetch` 两个只读联网工具（`headless.allow_tools` 可改，空列表则回到全拒），其余工具（shell/read/edit 等）仍拒绝；agent 可先查天气等实时信息再回复，查不到就按提示回复。
- **服务隔离**：`standalone=true` 时每次用 `--standalone` 私有服务，避免复用带旧代理环境的后台服务。
- **配置隔离**：`isolate_config=true` 时给子进程单独的 `XDG_CONFIG_HOME`（工作区下 `opencode-config`），不加载用户全局 opencode 的 instructions/MCP/插件，只保留工作区权限配置。
- **注意**：headless 仍使用 agent 自己的模型 provider 凭证与额度，不等于离线模型。

### 3. 无 AI 兜底

未填 API Key（且未选择 headless）时不再报 401，而是随机回默认固定语句，例如「没有大米饭了，脑子转不动了……主人，帮我配个AI吧。」；可用 `ai.fallback_replies` 覆盖。

### 记忆指令

记忆指令不依赖 AI，随时可用：

- `记住<内容>`：把内容写入星核记忆（需启用星核记忆）。
- `想想<关键词>`：从星核记忆检索并直接显示结果。

## 快捷键

全局快捷键默认开启，可在右键「设置 → 快捷键」逐项修改（点一项后输入组合键，留空清除），配置写入 `%LOCALAPPDATA%\DeskPet\integrations.json` 的 `hotkeys` 段：

| 动作 id | 菜单名称 | 默认组合键 | 说明 |
| --- | --- | --- | --- |
| `open_chat` | 快速对话 | `ctrl+space` | 打开对话窗口并聚焦输入框；已打开时再按隐藏（切换） |
| `toggle_chat` | 切换对话窗口 | `ctrl+shift+space` | 打开 / 关闭对话窗口 |
| `open_menu` | 打开操作菜单 | `ctrl+alt+m` | 弹出桌宠右键操作菜单 |
| `random_motion` | 随机动作 | 空 | 触发随机动作 |
| `random_effect` | 随机效果 | 空 | 触发随机表情 / 效果 |
| `toggle_pet` | 隐藏/显示宠物 | 空 | 在托盘隐藏与恢复显示之间切换 |
| `toggle_passthrough` | 切换点击穿透 | 空 | 开关透明处点击穿透 |
| `stop_action` | 停止动作并回到待机 | 空 | 停止当前动作并复位 |

- `hotkeys.enabled` 为总开关；各动作值为空字符串表示未绑定。
- 组合键语法与 `keyboard` 库一致（如 `ctrl+space`、`alt+f8`），至少需要一个修饰键（`ctrl` / `alt` / `shift` / `windows`），或使用 `F1`–`F24`；大小写与修饰键顺序会自动归一化。
- 与其他动作冲突、格式无效时拒绝保存并气泡提示；系统层面注册失败会在日志与设置菜单「注册提示」里显示，不影响其他快捷键和桌宠本体。

## 模型与授权（重要）

本仓库只包含已确认可公开再分发的模型，不再包含 llny / nn / public_motions / Natori / v2 等其他来源的模型。

### 1. 大肥鱼（DeepSeek-chan）— 已获作者授权，须署名

- **目录**：`Resources/DeepSeekChan/`，默认皮肤。
- **署名**：原画及拆分 **神宫凉子**；Live2D 建模 **霓虹猫_NeonNeko**。
- **授权**：作者已确认，可在声明原作者的前提下开源及公开再分发；使用、再分发与衍生作品须保留署名。
- **详情**：见 [`Resources/DeepSeekChan/CREDITS.md`](Resources/DeepSeekChan/CREDITS.md)。

### 2. Live2D 官方示例模型 — 非开源许可，需遵守官方条款

- **目录**：`Resources/v3/{Haru,Hiyori,Mao,Mark,Rice,Wanko}`。
- **适用条款**：Live2D Free Material License Agreement + Live2D Cubism 素材样本使用授权要求（以官方最新版本为准）。
- **版权声明**：使用作品须附官方版权声明（见 [`Resources/v3/README.md`](Resources/v3/README.md)）。
- **使用范围**：一般用户 / 小规模企业（最近年度营收低于 1000 万日元）可商用或非商用使用、变更与发布；更大规模企业需另行确认 Cubism SDK Release License 等条款。
- **个别限制**：Hiyori 不得改动角色设计，Mark 须保持卡通角色特性，Wanko 须尊重“年糕”设定。
- **官方条款**：
  - <https://www.live2d.com/eula/live2d-free-material-license-agreement_cn.html>
  - <https://www.live2d.com/eula/live2d-sample-model-terms_cn.html>

### 3. 代码许可证

- OpenPets / DeskPet 原创应用层代码与文档：**PolyForm Noncommercial License 1.0.0**（根目录 [`LICENSE`](LICENSE)、[`NOTICE`](NOTICE)）。
  - 仅限非商业用途；商业使用须另行取得许可，联系 **WX/QQ: 4388887**。
  - 再分发、修改或发布二开版本须保留 `NOTICE` 中的 `Required Notice`，并注明原开源地址：<https://github.com/imthewiner/OpenPets>。
  - 该许可为源码可见（source-available）许可，不是 OSI 批准的开源许可证。
- `live2d-py`（第三方 pip 依赖）：MIT License，Copyright (c) 2024 Arkueid；不随本仓库分发源码，MIT 全文见 [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)。
- Live2D 官方示例模型、大肥鱼模型不适用 PolyForm 许可，分别适用各自许可或作者授权。
- 第三方组件与模型声明汇总见 [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)。

## 配置与运行数据

- **仓库层默认配置**：`config/integrations.json`、`config/model_profiles.json`（只读，随仓库发布）。
- **用户配置**（右键菜单修改写入这里）：`%LOCALAPPDATA%\DeskPet\integrations.json`。
- **控制面发现文件**：`%LOCALAPPDATA%\DeskPet\control.json`（含每次启动随机生成的 token，勿分享）。
- **其他运行时文件**：`%LOCALAPPDATA%\DeskPet\` 下的 `account.json`、`sync_state.json`、`starmem_cursor.json`、`rsrs_cursor.json`、`starmem/`、`voice-cache/`。
- **日志**：项目目录下 `deskpet1.2.log`（已忽略）。

## 可选集成（不随仓库分发）

- **rsrs**：安装外部 `rsrs` CLI 后，`rsrs_watch.py` 通过 `rsrs --client-only history --json` 轮询新记忆并弹气泡；所有记忆动态（含更新与聚合）都跟随全局语音播放开关播报，不再使用旧的 `rsrs.speak` / `rsrs.speak_actions` 配置；可用右键设置或 `/watch`、MCP `pet_watch` 控制。
- **starmem**：需自行安装 Node.js >= 22.5 与外部 starmem 内核；默认关闭，可在右键「设置」中开启。数据目录独立在 `%LOCALAPPDATA%\DeskPet\starmem`。
- **跨设备同步**：`pet_sync_*.py` 复用 starmem 的 `list` / `remember` / `forget` 命令，基于账号 + 配对码做 P2P 加密同步。
- **MCP / 控制面**：`pet_mcp_server.py` 通过 `control.json` 连接本机控制面；仅供本机回环使用。
- **DSH 插件**：`dsh-deskpet-bridge/` 的使用方式见其 README（示例路径为占位符，请按本机实际路径修改）。

## 测试

```bash
python tests/test_rsrs_watch_dedupe.py
python tests/test_voice_all_bubbles.py -v
python test_ai_modes.py -v
python test_pet_sync.py -v
python test_voice_settings.py -v          # 需要 PyQt5，offscreen 即可
python test_hotkeys.py -v                 # 快捷键配置/注册/菜单/聚焦，需要 PyQt5，offscreen 即可
python test_skin_switch.py -v             # 需要 PyQt5，offscreen 即可
python test_model_actions.py --model "Resources/DeepSeekChan/大肥鱼.model3.json"
python test_model_actions.py --all --quick # 需要 live2d 运行环境
```

## 安全提示

- 不要提交或分享 `.env`、`%LOCALAPPDATA%\DeskPet\control.json`、`account.json`、`starmem/` 下的密钥与编码器文件。
- 控制面只监听 `127.0.0.1`，但 `control.json` 内含访问 token，请按本机凭据保护。
- 本项目不包含任何真实 API Key；如从旧版本迁移配置，请使用新申请的 Key。

## 联系作者

- **WX / QQ**：`4388887`
- **商业授权 / 二次开发 / 问题反馈**：欢迎联系。
- **原开源地址**：<https://github.com/imthewiner/OpenPets>

<p align="center">
  <img src="Resources/contact-qr.jpg" alt="微信二维码：扫码添加作者，WX/QQ 4388887" width="280">
  <br>
  <sub>微信扫码添加作者 · WX/QQ: 4388887</sub>
</p>

---

<p align="right"><a href="#top">返回顶部 ↑</a></p>
