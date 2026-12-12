#!/usr/bin/env node
// 转调 Python 引擎：引擎本身纯 stdlib，只要机器上有 python3。
const { spawn } = require('child_process');
const path = require('path');
const py = process.env.APA_PYTHON || 'python3';
const runner = path.join(__dirname, '..', 'scripts', 'run.py');
const child = spawn(py, [runner, ...process.argv.slice(2)], { stdio: 'inherit' });
child.on('exit', (code) => process.exit(code === null ? 1 : code));
child.on('error', (err) => {
  console.error('[apa] 找不到 python3：', err.message);
  process.exit(127);
});
