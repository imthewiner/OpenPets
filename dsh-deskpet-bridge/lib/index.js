// dsh-deskpet-bridge：DSH 宿主半侧 Cordis 插件。
// 监听 session/event，折叠成气泡文案，POST 到本机 DeskPet 控制面 /event。
// 不依赖任何第三方包；token 每次从 control.json 现读（桌宠重启后自动跟上，
// 也不走会被 DSH 清洗的 *TOKEN* 环境变量）。
import { readFileSync } from 'node:fs';
import { homedir } from 'node:os';
import { join } from 'node:path';

export const name = 'deskpet-bridge';
export const inject = [];

const DEFAULTS = {
  enabled: true,
  controlFile: '',
  speakOnComplete: false,
  cooldownMs: 5000,
};

const TEXT_MAX = 120;
const FETCH_TIMEOUT_MS = 2000;

function resolveConfig(raw = {}) {
  const cfg = { ...DEFAULTS };
  if (typeof raw.enabled === 'boolean') cfg.enabled = raw.enabled;
  if (typeof raw.controlFile === 'string' && raw.controlFile.trim()) cfg.controlFile = raw.controlFile.trim();
  if (typeof raw.speakOnComplete === 'boolean') cfg.speakOnComplete = raw.speakOnComplete;
  const cooldown = Number(raw.cooldownMs);
  if (Number.isFinite(cooldown) && cooldown >= 0) cfg.cooldownMs = cooldown;
  return cfg;
}

function controlFilePath(config) {
  if (config.controlFile) return config.controlFile;
  const base = process.env.LOCALAPPDATA || join(homedir(), 'AppData', 'Local');
  return join(base, 'DeskPet', 'control.json');
}

function readControl(config) {
  try {
    const info = JSON.parse(readFileSync(controlFilePath(config), 'utf8'));
    if (!info || !info.host || !info.port || !info.token) return null;
    return info;
  } catch {
    return null; // 桌宠没运行：静默跳过，不打扰 DSH
  }
}

function clip(text) {
  const s = String(text ?? '').replace(/\s+/g, ' ').trim();
  const points = Array.from(s);
  return points.length > TEXT_MAX ? `${points.slice(0, TEXT_MAX).join('')}…` : s;
}

function currentTaskFromTodo(event) {
  const todos = Array.isArray(event?.data?.todos) ? event.data.todos : [];
  const current = todos.find((t) => t?.status === 'in_progress')
    ?? todos.find((t) => t?.status === 'pending');
  const content = String(current?.content ?? '').trim();
  return content ? clip(content) : null;
}

// 纯函数：session/event -> /event 载荷；不感兴趣的事件返回 null。
export function mapEvent(session, event, config) {
  const type = event?.type;
  if (!type) return null;
  const sessionId = String(session?.header?.id ?? session?.id ?? 'unknown');
  let text = null;
  let speak = false;
  switch (type) {
    case 'turn/start':
      text = '开始干活啦～';
      break;
    case 'tool/call': {
      const tool = String(event?.data?.name ?? '').trim();
      if (!tool) return null;
      text = `正在用工具：${clip(tool)}`;
      break;
    }
    case 'todo/write': {
      const task = currentTaskFromTodo(event);
      if (!task) return null;
      text = `当前任务：${task}`;
      break;
    }
    case 'turn/end': {
      const kind = event?.data?.reason?.kind;
      if (kind === 'completed') {
        text = '搞定！';
        speak = config.speakOnComplete;
      } else if (kind === 'error' || kind === 'max-tokens') {
        text = kind === 'error' ? '呜……出错了' : '话太长，被截断了';
      } else {
        return null;
      }
      break;
    }
    case 'approval/asked': {
      const tool = String(event?.data?.toolName ?? '').trim();
      text = tool ? `等你确认：${clip(tool)}` : '等你确认一下～';
      break;
    }
    default:
      return null;
  }
  return {
    source: 'dsh',
    type,
    title: text,
    text,
    speak,
    dedupe_key: `dsh|${sessionId}|${type}|${text}`,
  };
}

async function postEvent(config, payload) {
  const info = readControl(config);
  if (!info) return;
  const url = `http://${info.host}:${info.port}/event`;
  try {
    await fetch(url, {
      method: 'POST',
      headers: {
        'content-type': 'application/json; charset=utf-8',
        'x-deskpet-token': info.token,
      },
      body: JSON.stringify(payload),
      signal: AbortSignal.timeout(FETCH_TIMEOUT_MS),
    });
  } catch {
    // 桌宠退出/限流/网络抖动都静默：桥接不该影响 DSH 会话
  }
}

export function apply(ctx, rawConfig) {
  const config = resolveConfig(rawConfig);
  if (!config.enabled) return;
  let lastSentAt = 0;
  ctx.effect(() => {
    return ctx.on('session/event', (session, event) => {
      const payload = mapEvent(session, event, config);
      if (!payload) return;
      const now = Date.now();
      // turn/end 与 approval/asked 是节点性事件，不受冷却限制
      const always = payload.type === 'turn/end' || payload.type === 'approval/asked';
      if (!always && now - lastSentAt < config.cooldownMs) return;
      lastSentAt = now;
      void postEvent(config, payload);
    });
  }, 'deskpet-bridge: session events');
}