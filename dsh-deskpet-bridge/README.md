# dsh-deskpet-bridge

把 DSH 的会话事件转发给本机 DeskPet（live2d-py 大肥鱼）控制面，让桌宠对
DSH 的工作状态自动做出反应：开始干活、正在用什么工具、当前任务、搞定/出错、
等待确认。

- 宿主半侧 Cordis 插件，纯 ESM + Node 内置模块 + 全局 `fetch`，零运行时依赖。
- 只连 `127.0.0.1` 上的 DeskPet 控制面；token 每次从
  `%LOCALAPPDATA%\DeskPet\control.json` 现读（桌宠重启自动跟上；不走会被
  DSH 清洗的 `*TOKEN*` 环境变量）。
- 桌宠没运行时静默跳过；POST 失败/限流不影响 DSH 会话。

## 事件映射

| DSH 事件 | 桌宠气泡 | 备注 |
|---|---|---|
| `turn/start` | 开始干活啦～ | 受冷却限制 |
| `tool/call` | 正在用工具：<名字> | 受冷却限制（默认 5s） |
| `todo/write` | 当前任务：<in_progress 项> | 受冷却限制 |
| `turn/end` completed | 搞定！ | 可选 TTS（`speakOnComplete`） |
| `turn/end` error/max-tokens | 呜……出错了 / 话太长，被截断了 | 不受冷却限制 |
| `approval/asked` | 等你确认：<工具名> | 不受冷却限制 |

同一会话同文案 5 秒内由桌宠侧再去重一次（`dedupe_key` 含会话 id）。

## 安装（本机 link 方式）

1. 在 DSH profile 的 `package.json`（例如 `~/.dsh/profiles/web/package.json`）
   的 `dependencies` 里加一行：

   ```json
   "dsh-deskpet-bridge": "link:C:/path/to/OpenPets/dsh-deskpet-bridge"
   ```

   并把 `"dsh-deskpet-bridge"` 加进 `dsh.profile.bundles` 数组。

2. 在该 profile 目录里执行 `pnpm install`，然后重启 DSH。
   bundle patch（`cordis.patch.yml`）会自动把插件行插进配置树。

3. 想改开关/冷却，直接在 profile 的 `cordis.patch.yml` 里按 id 覆盖：

   ```yaml
   - id: dsh-deskpet-bridge
     name: dsh-deskpet-bridge
     config:
       speakOnComplete: true
       cooldownMs: 8000
   ```

> 注意：本目录只是交付物，未自动挂进任何 DSH profile；按上面步骤手动安装。

## 配置项

| 键 | 默认 | 说明 |
|---|---|---|
| `enabled` | `true` | 总开关 |
| `controlFile` | `''` | control.json 路径；空 = `%LOCALAPPDATA%\DeskPet\control.json` |
| `speakOnComplete` | `false` | 完成时是否 TTS 发声 |
| `cooldownMs` | `5000` | 高频事件（tool/call、todo/write、turn/start）最小间隔 |

## 配套：把 DeskPet 作为 MCP 服务器挂进 DSH（路径 A）

桥接插件负责“自动反应”；若还想让 DSH 模型主动指挥桌宠（说话/动作/表情），
用 DSH 自带的 `@deepseek-ai/dsh-mcp-client` 注册 DeskPet，二选一：

stdio（桌宠运行时桥才连得上，桌宠未运行时工具会报友好错误）：

```yaml
- insert:
    - id: deskpet-mcp
      name: '@deepseek-ai/dsh-mcp-client'
      config:
        serverName: deskpet
        transport: stdio
        command: C:\path\to\python.exe
        args:
          - C:\path\to\OpenPets\pet_mcp_server.py
        cwd: C:\path\to\OpenPets
        env:
          PYTHONIOENCODING: utf-8
```

streamable-http（直连控制面，无需子进程；会话 id 由 initialize 自动发放）：

```yaml
- insert:
    - id: deskpet-mcp
      name: '@deepseek-ai/dsh-mcp-client'
      config:
        serverName: deskpet
        transport: streamable-http
        url: http://127.0.0.1:17340/mcp
        headers:
          X-DeskPet-Token: <control.json 里的 token>
```

> **DSH 里优先用 stdio**：控制面 token 每次桌宠启动都会轮换，streamable-http
> 的静态 headers 在桌宠重启后就失效，需要重新从
> `%LOCALAPPDATA%\DeskPet\control.json` 抄 token；而 DSH 的 `!!js` 表达式
> 作用域里没有 `require`/fs，读不了文件。stdio 桥自己现读 control.json，
> 没有这个问题。streamable-http 更适合能动态管理鉴权头的客户端。

挂载后模型可见工具：`mcp__deskpet__pet_say / pet_speak / pet_motion /
pet_expression / pet_effect / pet_status / pet_events_since / pet_watch`。