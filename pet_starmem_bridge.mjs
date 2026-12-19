#!/usr/bin/env node
/**
 * DeskPet ↔ starmem 的 stdio NDJSON 桥。
 *
 * 只做三件事：把一行 JSON 请求翻译成 starmem kernel 的 argv、调 runCommand、
 * 把结果按信封写回去。不开端口、不要 token、不发布 npm，进程随桌宠起停。
 *
 * 请求（每行一条）：
 *   {"id": 1, "argv": ["recall", "我什么时候写代码", "--limit", "3", "--lexical"]}
 *   {"id": 2, "op": "ping"}
 *   {"id": 3, "op": "shutdown"}
 *
 * 应答（每行一条，形状与 starmem CLI --json 一致）：
 *   {"id": 1, "ok": true,  "data": {...}}
 *   {"id": 1, "ok": false, "error": {"code": "E_...", "message": "..."}}
 *
 * 启动参数：
 *   --kernel <path/to/starmem/kernel/src/index.js>   必填（或用 DESKPET_STARMEM_KERNEL）
 *   --home   <dir>                                   可选；给了就注入每条命令的 --home
 *
 * 约束：stdout 只许出现 JSON 行，任何库里的 console 输出一律改道 stderr，
 * 否则 Python 侧的按行解码会被日志行打断。
 */

import { createInterface } from 'node:readline';
import { existsSync } from 'node:fs';
import { dirname, join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';

const write = (line) => {
  try {
    process.stdout.write(`${line}\n`);
  } catch {
    /* stdout 已关闭，桥也该退了 */
  }
};
const reply = (obj) => write(JSON.stringify(obj));

console.log = (...parts) => process.stderr.write(`${parts.join(' ')}\n`);
console.info = console.log;
console.warn = console.log;
console.debug = console.log;

/** 桥只放行这一组命令：读、写记忆、初始化与体检。
 *  forget 只为跨设备同步的「跟随删除」策略开口子（需 --yes 才会真删），
 *  默认策略是保留，日常聊天不会走到这里。 */
const ALLOWED = new Set([
  'init',
  'remember',
  'recall',
  'list',
  'show',
  'card',
  'axes',
  'status',
  'doctor',
  'metadata',
  'chain',
  'forget',
]);

function cliOption(name) {
  const index = process.argv.indexOf(`--${name}`);
  if (index < 0 || index + 1 >= process.argv.length) return '';
  const value = process.argv[index + 1];
  return typeof value === 'string' && !value.startsWith('--') ? value : '';
}

const home = cliOption('home').trim();
const kernelArg = cliOption('kernel').trim() || String(process.env.DESKPET_STARMEM_KERNEL || '').trim();
const kernelEntry = kernelArg ? resolve(kernelArg) : '';

if (!kernelEntry || !existsSync(kernelEntry)) {
  reply({
    ok: false,
    id: null,
    error: {
      code: 'E_BRIDGE_KERNEL',
      message: `找不到 starmem kernel：${kernelEntry || '(未指定)'}；用 --kernel 或 DESKPET_STARMEM_KERNEL 指到 kernel/src/index.js`,
    },
  });
  process.exit(2);
}

let kernel;
try {
  kernel = await import(pathToFileURL(kernelEntry).href);
} catch (error) {
  reply({
    ok: false,
    id: null,
    error: {
      code: 'E_BRIDGE_IMPORT',
      message: `导入 starmem kernel 失败：${error instanceof Error ? error.message : String(error)}`,
    },
  });
  process.exit(2);
}

// validateFlags 只从 cli.js 导出，index.js 没有；拿不到就跳过校验（runCommand 仍会拒未知命令）。
let validateFlags = null;
try {
  const cliModule = await import(pathToFileURL(join(dirname(kernelEntry), 'cli.js')).href);
  if (typeof cliModule.validateFlags === 'function') validateFlags = cliModule.validateFlags;
} catch {
  validateFlags = null;
}

const withHome = (argv) => {
  const full = argv.slice();
  // parseArgv 把 --home 当全局选项，追加到末尾即可，位置参数不受影响。
  if (home) full.push('--home', home);
  return full;
};

async function runOne(request) {
  if (!request || typeof request !== 'object' || Array.isArray(request)) {
    return { id: null, ok: false, error: { code: 'E_BRIDGE_PROTOCOL', message: '请求必须是 JSON 对象' } };
  }
  const id = request.id === undefined ? null : request.id;
  const op = request.op;

  if (op === 'ping') {
    return {
      id,
      ok: true,
      data: { pid: process.pid, node: process.version, home: home || null, kernel: kernelEntry },
    };
  }
  if (op) {
    return { id, ok: false, error: { code: 'E_BRIDGE_PROTOCOL', message: `未知 op：${op}` } };
  }

  const argv = Array.isArray(request.argv) ? request.argv.map(String) : null;
  if (!argv || argv.length === 0) {
    return { id, ok: false, error: { code: 'E_BRIDGE_PROTOCOL', message: '缺少 argv' } };
  }
  const command = argv[0];
  if (!ALLOWED.has(command)) {
    return {
      id,
      ok: false,
      error: { code: 'E_BRIDGE_DENIED', message: `桥不接受命令：${command}（可用：${[...ALLOWED].join('/')}）` },
    };
  }

  try {
    const parsed = kernel.parseArgv(withHome(argv));
    if (validateFlags) validateFlags(command, parsed);
    const result = await kernel.runCommand(parsed);
    return { id, ok: true, data: result && result.data !== undefined ? result.data : null };
  } catch (error) {
    const code = error && typeof error.code === 'string' ? error.code : 'E_INTERNAL';
    const message = error instanceof Error ? error.message : String(error);
    return { id, ok: false, error: { code, message } };
  }
}

// 串行执行：一条命令一次开库，顺序化能避免自己跟自己抢写锁。
let chain = Promise.resolve();
const rl = createInterface({ input: process.stdin, crlfDelay: Infinity });

rl.on('line', (line) => {
  const text = line.trim();
  if (!text) return;
  chain = chain
    .then(async () => {
      let request;
      try {
        request = JSON.parse(text);
      } catch (error) {
        reply({
          id: null,
          ok: false,
          error: { code: 'E_BRIDGE_JSON', message: `请求不是合法 JSON：${error instanceof Error ? error.message : text.slice(0, 80)}` },
        });
        return;
      }
      if (request && request.op === 'shutdown') {
        reply({ id: request.id === undefined ? null : request.id, ok: true, data: { bye: true } });
        setTimeout(() => process.exit(0), 20);
        return;
      }
      reply(await runOne(request));
    })
    .catch((error) => {
      reply({
        id: null,
        ok: false,
        error: { code: 'E_INTERNAL', message: error instanceof Error ? error.message : String(error) },
      });
    });
});

// stdin 关闭 = 桌宠退出，桥跟着走。
rl.on('close', () => {
  chain.finally(() => process.exit(0));
});

for (const signal of ['SIGINT', 'SIGTERM', 'SIGHUP']) {
  try {
    process.on(signal, () => process.exit(0));
  } catch {
    /* 某些信号在 Windows 上不可注册 */
  }
}
