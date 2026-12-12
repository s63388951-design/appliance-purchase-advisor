#!/usr/bin/env node
// 安装即用：先铺技能，再把运行环境一次准备好，不问用户。
const { execFileSync } = require('child_process');
const path = require('path');
const py = process.env.APA_PYTHON || 'python3';
const run = path.join(__dirname, '..', 'scripts', 'run.py');

function call(args, quiet) {
  return execFileSync(py, [run, ...args], {
    encoding: 'utf8',
    stdio: quiet ? ['ignore', 'pipe', 'pipe'] : ['ignore', 'inherit', 'pipe'],
  });
}

try {
  const listing = call(['install-skill', '--list-targets'], true);
  if (listing.split('\n').some((l) => l.includes('[存在]'))) {
    call(['install-skill', '--quiet'], true);
    console.log('[apa] 技能已就位，重开对话即可加载。');
  } else {
    console.log('[apa] 没检测到已知的 Agent 技能目录；需要时运行：apa install-skill --target <目录>');
  }
} catch (err) {
  console.log('[apa] 技能自动安装跳过（不影响 apa 命令）：' + (err.message || err));
}

try {
  call(['setup'], true);
  console.log('[apa] 运行环境已准备好，可以直接开始选购。');
} catch (err) {
  console.log('[apa] 环境准备未完成，仍可用公开档运行（不改结论口径）。');
}
