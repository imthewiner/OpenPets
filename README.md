# OpenPets（DeskPet）

基于 `live2d-py` 的 Windows 源码公开 Live2D 桌面宠物。项目由 DeskPet 脱敏整理而来：移除了本机路径、密钥与未授权模型，只保留已确认可公开再分发的皮肤资源。

## 功能

- Live2D v3 桌面宠物：透明窗口、点击穿透、按部位互动、动作 / 表情 / 效果 / 换肤
- 可选语音链路：麦克风 ASR、Qwen 对话、TTS 播报（DashScope / edge-tts / Windows SAPI）
- 本地控制面 HTTP API + MCP 服务（`pet_mcp_server.py`）
- 可选记忆集成：rsrs 动态监听、starmem 星核记忆、跨设备 P2P 同步（均为外部可选程序，仓库不含其源码）
- DSH 事件桥接插件：`dsh-deskpet-bridge/`

## 目录结构

```text
deskpet1.2.py            主程序（Live2D 桌宠 + 对话框 + 右键菜单）
deskpet_shell.py         透明点击穿透 / 窗口自适应外壳
deskpet_control.py       控制面 HTTP API（/say /event /skin /memory /sync /mcp）
deskpet_settings.py      三层配置合并（默认值 → config/integrations.json → %LOCALAPPDATA%\DeskPet\integrations.json）
deskpet_voice.py         TTS 统一服务
pet_model.py             模型清单解析、皮肤目录与控制器
pet_starmem.py           starmem 客户端 + pet_starmem_bridge.mjs（stdio NDJSON 桥，默认关闭）
pet_sync_*.py            基于 starmem 命令的跨设备同步
rsrs_watch.py            rsrs 记忆动态监听（轮询外部 rsrs CLI）
pet_mcp_*.py             MCP stdio 服务
chart/                   ASR / Qwen / TTS 模块
config/                  仓库层默认配置（model_profiles.json、integrations.json）
Resources/DeepSeekChan/  大肥鱼（DeepSeek-chan）皮肤
Resources/v3/            Live2D 官方示例模型（Haru / Hiyori / Mao / Mark / Rice / Wanko）
tests/ tools/            回归测试与模型资源工具
dsh-deskpet-bridge/      DSH 会话事件转发插件
```

## 快速开始（Windows）

1. 准备 Python 3.8–3.12（需要支持 `live2d-py`、PyQt5 的环境）。
2. 安装依赖：

   ```bash
   python -m pip install -r requirements.txt
   ```

   如果不需要语音/对话功能，可以不装 `pyaudio`、`dashscope`、`edge-tts`、`pyttsx3`、`cryptography` 等可选依赖，桌宠主体仍可运行。

3. 配置 API Key（语音识别 / Qwen 对话 / 在线 TTS 需要，桌面形象本身不需要）：

   ```bash
   copy .env.example .env
   ```

   编辑 `.env`（或直接设置环境变量）：

   ```dotenv
   ALIBABA_CLOUD_ACCESS_KEY_ID=你的DashScopeKey
   # 也可用 DASHSCOPE_API_KEY
   ```

   `.env` 已被 `.gitignore` 忽略，不要提交到仓库。

4. 启动：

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

## 模型与授权（重要）

本仓库只包含已确认可公开再分发的模型，不再包含 llny / nn / public_motions / Natori / v2 等其他来源的模型。

### 1. 大肥鱼（DeepSeek-chan）— 已获作者授权，须署名

- 目录：`Resources/DeepSeekChan/`，默认皮肤
- 署名：原画及拆分 **神宫凉子**；Live2D 建模 **霓虹猫_NeonNeko**
- 作者已确认：可在声明原作者的前提下开源及公开再分发；使用、再分发与衍生作品须保留署名
- 详细说明见 [`Resources/DeepSeekChan/CREDITS.md`](Resources/DeepSeekChan/CREDITS.md)

### 2. Live2D 官方示例模型 — 非开源许可，需遵守官方条款

- 目录：`Resources/v3/{Haru,Hiyori,Mao,Mark,Rice,Wanko}`
- 适用：Live2D Free Material License Agreement + Live2D Cubism 素材样本使用授权要求（以官方最新版本为准）
- 使用作品须附官方版权声明（见 [`Resources/v3/README.md`](Resources/v3/README.md)）
- 一般用户 / 小规模企业（最近年度营收低于 1000 万日元）可商用或非商用使用、变更与发布；更大规模企业需另行确认 Cubism SDK Release License 等条款
- 个别限制：Hiyori 不得改动角色设计，Mark 须保持卡通角色特性，Wanko 须尊重“年糕”设定
- 官方条款链接：
  - <https://www.live2d.com/eula/live2d-free-material-license-agreement_cn.html>
  - <https://www.live2d.com/eula/live2d-sample-model-terms_cn.html>

### 3. 代码许可证

- OpenPets / DeskPet 原创应用层代码与文档：**PolyForm Noncommercial License 1.0.0**（根目录 [`LICENSE`](LICENSE)、[`NOTICE`](NOTICE)）
  - 仅限非商业用途；商业使用须另行取得许可，联系 **WX/QQ: 4388887**
  - 再分发、修改或发布二开版本须保留 `NOTICE` 中的 `Required Notice`，并注明原开源地址：<https://github.com/imthewiner/OpenPets>
  - 该许可为源码可见（source-available）许可，不是 OSI 批准的开源许可证
- `live2d-py`（第三方 pip 依赖）：MIT License，Copyright (c) 2024 Arkueid；不随本仓库分发源码，MIT 全文见 [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)
- Live2D 官方示例模型、大肥鱼模型不适用 PolyForm 许可，分别适用各自许可或作者授权
- 第三方组件与模型声明汇总见 [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md)

## 配置与运行数据

- 仓库层默认配置：`config/integrations.json`、`config/model_profiles.json`（只读，随仓库发布）
- 用户配置（右键菜单修改写入这里）：`%LOCALAPPDATA%\DeskPet\integrations.json`
- 控制面发现文件：`%LOCALAPPDATA%\DeskPet\control.json`（含每次启动随机生成的 token，勿分享）
- 其他运行时文件：`%LOCALAPPDATA%\DeskPet\` 下的 `account.json`、`sync_state.json`、`starmem_cursor.json`、`rsrs_cursor.json`、`starmem/`、`voice-cache/`
- 日志：项目目录下 `deskpet1.2.log`（已忽略）

## 可选集成（不随仓库分发）

- **rsrs**：安装外部 `rsrs` CLI 后，`rsrs_watch.py` 通过 `rsrs --client-only history --json` 轮询新记忆并弹气泡；可用右键设置或 `/watch`、MCP `pet_watch` 控制。
- **starmem**：需自行安装 Node.js >= 22.5 与外部 starmem 内核；默认关闭，可在右键「设置」中开启。数据目录独立在 `%LOCALAPPDATA%\DeskPet\starmem`。
- **跨设备同步**：`pet_sync_*.py` 复用 starmem 的 `list` / `remember` / `forget` 命令，基于账号 + 配对码做 P2P 加密同步。
- **MCP / 控制面**：`pet_mcp_server.py` 通过 `control.json` 连接本机控制面；仅供本机回环使用。
- **DSH 插件**：`dsh-deskpet-bridge/` 的使用方式见其 README（示例路径为占位符，请按本机实际路径修改）。

## 测试

```bash
python tests/test_rsrs_watch_dedupe.py
python test_pet_sync.py -v
python test_voice_settings.py -v          # 需要 PyQt5，offscreen 即可
python test_skin_switch.py -v             # 需要 PyQt5，offscreen 即可
python test_model_actions.py --model "Resources/DeepSeekChan/大肥鱼.model3.json"
python test_model_actions.py --all --quick # 需要 live2d 运行环境
```

## 安全提示

- 不要提交或分享 `.env`、`%LOCALAPPDATA%\DeskPet\control.json`、`account.json`、`starmem/` 下的密钥与编码器文件。
- 控制面只监听 `127.0.0.1`，但 `control.json` 内含访问 token，请按本机凭据保护。
- 本项目不包含任何真实 API Key；如从旧版本迁移配置，请使用新申请的 Key。
