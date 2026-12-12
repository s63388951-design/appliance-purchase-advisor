"""流程透明化：每一步都留下可读、可审计的轨迹。

设计要点
--------
1. **stage id 稳定**（L0–L4 / S1–S3）。宿主 UI 可以据此渲染固定顺序的检查清单，
   而不是把模型临时写的一句话当成进度条。
2. **双通道**：人读走 echo（带缩进的实时日志），机读走 trace（JSON Lines）。
   两套内容同源，不会出现"日志说成功、报告说降级"的分叉。
3. **每个 stage 必有一个终态**（done / fail / skip）。没有终态就是流程卡住，
   这一点由 `unfinished()` 暴露出来，交给调用方兜底。

禁止：在这里写业务判断。progress 只负责"记录发生了什么"。
"""
from __future__ import annotations

import json
import os
import sys
import time
from datetime import datetime
from typing import Any

# 漏斗阶段定义。顺序即执行顺序，宿主可据此画进度条。
STAGE_SPEC: list[tuple[str, str]] = [
    ("S1", "需求澄清"),
    ("L0", "需求解析"),
    ("L1", "广撒网"),
    ("L2", "硬筛"),
    ("L3", "软排序"),
    ("L4", "候选清单"),
    ("P1", "用户选型"),
]

_INDEX = {sid: i + 1 for i, (sid, _) in enumerate(STAGE_SPEC)}
_LABEL = dict(STAGE_SPEC)

_TERMINAL = ("done", "fail", "skip", "wait")

# 终端配色只在真的是 tty 时启用，重定向到文件时不污染内容
_TTY = sys.stdout.isatty() if hasattr(sys.stdout, "isatty") else False
_DIM = "\033[2m" if _TTY else ""
_BOLD = "\033[1m" if _TTY else ""
_OFF = "\033[0m" if _TTY else ""
_GREEN = "\033[32m" if _TTY else ""
_RED = "\033[31m" if _TTY else ""
_YELLOW = "\033[33m" if _TTY else ""


class Progress:
    """一次执行的进度记录器。

    典型用法：
        pg = Progress(trace_path="out/trace.jsonl")
        pg.begin("L0")
        pg.info("L0", "识别到品类 空调")
        pg.end("L0", "关键词 6 组")
        ...
        pg.unfinished()      # 应为空
    """

    def __init__(
        self,
        echo: bool = True,
        stream: Any = None,
        trace_path: str | None = None,
        quiet: bool = False,
    ) -> None:
        self.echo = echo and not quiet
        self.stream = stream or sys.stdout
        self.trace_path = trace_path
        self.events: list[dict[str, Any]] = []
        self._t0 = time.time()
        self._stage_t0: dict[str, float] = {}
        self._terminal: dict[str, str] = {}
        self._seq = 0

    # ------------------------------------------------------------ 记录
    def _emit(self, stage: str, event: str, msg: str = "", data: dict | None = None) -> dict:
        self._seq += 1
        now = time.time()
        elapsed = int((now - self._stage_t0.get(stage, self._t0)) * 1000)
        ev = {
            "seq": self._seq,
            "stage": stage,
            "event": event,
            "msg": msg,
            "data": data or {},
            "elapsed_ms": elapsed if event in _TERMINAL else None,
            "at": datetime.now().astimezone().isoformat(timespec="seconds"),
        }
        self.events.append(ev)
        if event in _TERMINAL:
            self._terminal[stage] = event
        self._write(ev)
        return ev

    def _write(self, ev: dict[str, Any]) -> None:
        if self.trace_path:
            try:
                os.makedirs(os.path.dirname(os.path.abspath(self.trace_path)), exist_ok=True)
                with open(self.trace_path, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps(ev, ensure_ascii=False) + "\n")
            except OSError:
                pass                                    # 落盘失败不影响主流程

    # ------------------------------------------------------------ 阶段
    def begin(self, stage: str, note: str = "", **data: Any) -> None:
        self._stage_t0[stage] = time.time()
        idx = _INDEX.get(stage, 0)
        total = len(STAGE_SPEC)
        head = f"{_BOLD}[{idx}/{total}] {stage} {_LABEL.get(stage, '')}{_OFF}"
        if note:
            head += f" · {note}"
        self._line(head)
        self._emit(stage, "start", note, data)

    def info(self, stage: str, msg: str, **data: Any) -> None:
        self._line(f"      {_DIM}·{_OFF} {msg}")
        self._emit(stage, "info", msg, data)

    def metric(self, stage: str, name: str, value: Any, note: str = "") -> None:
        tail = f"（{note}）" if note else ""
        self._line(f"      {_DIM}·{_OFF} {name} = {value}{tail}")
        self._emit(stage, "metric", f"{name}={value}", {"name": name, "value": value, "note": note})

    def end(self, stage: str, summary: str = "", **data: Any) -> None:
        ms = int((time.time() - self._stage_t0.get(stage, self._t0)) * 1000)
        tail = f" · {summary}" if summary else ""
        self._line(f"      {_GREEN}✓{_OFF}{tail} · 用时 {_fmt_ms(ms)}")
        ev = self._emit(stage, "done", summary, {**data, "elapsed_ms": ms})
        ev["elapsed_ms"] = ms

    def fail(self, stage: str, reason: str, recoverable: bool = False, **data: Any) -> None:
        tag = "可恢复" if recoverable else "失败"
        self._line(f"      {_RED}✗ {tag}{_OFF} · {reason}")
        self._emit(stage, "fail", reason, {**data, "recoverable": recoverable})

    def wait(self, stage: str, reason: str, **data: Any) -> None:
        """流程在此暂停，等待用户动作（选型 / 扫码）。不算失败，也不算完成。"""
        self._line(f"      {_YELLOW}… 等待用户{_OFF} · {reason}")
        self._emit(stage, "wait", reason, data)

    def skip(self, stage: str, reason: str, **data: Any) -> None:
        self._line(f"      {_YELLOW}– 跳过{_OFF} · {reason}")
        self._emit(stage, "skip", reason, data)

    def warn(self, msg: str, stage: str = "-") -> None:
        self._line(f"      {_YELLOW}!{_OFF} {msg}")
        self._emit(stage, "warn", msg)

    # ------------------------------------------------------------ 查询
    def state(self, stage: str) -> str:
        return self._terminal.get(stage, "running")

    def unfinished(self) -> list[str]:
        return [sid for sid, _ in STAGE_SPEC if sid in self._stage_t0 and sid not in self._terminal]

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_elapsed_ms": int((time.time() - self._t0) * 1000),
            "stages": [
                {"id": sid, "label": label, "state": self.state(sid)}
                for sid, label in STAGE_SPEC
                if sid in self._stage_t0
            ],
            "events": self.events,
            "unfinished": self.unfinished(),
        }

    def render_markdown(self) -> str:
        """给报告用的可读版轨迹。"""
        lines = ["## 执行轨迹", "", "| # | 阶段 | 结果 | 摘要 | 用时 |", "|---|---|---|---|---|"]
        for sid, label in STAGE_SPEC:
            if sid not in self._stage_t0:
                continue
            evs = [e for e in self.events if e["stage"] == sid]
            term = next((e for e in reversed(evs) if e["event"] in _TERMINAL), None)
            if not term:
                lines.append(f"| {_INDEX[sid]} | {sid} {label} | 未完成 | — | — |")
                continue
            state = {"done": "完成", "fail": "失败", "skip": "跳过", "wait": "等待用户"}[term["event"]]
            ms = term.get("elapsed_ms")
            lines.append(
                f"| {_INDEX[sid]} | {sid} {label} | {state} | {term['msg'] or '—'} | "
                f"{_fmt_ms(ms) if ms is not None else '—'} |"
            )
        return "\n".join(lines)

    # ------------------------------------------------------------ 内部
    def _line(self, text: str) -> None:
        if self.echo:
            print(text, file=self.stream, flush=True)


def _fmt_ms(ms: int | None) -> str:
    if ms is None:
        return "—"
    if ms < 1000:
        return f"{ms}ms"
    if ms < 60000:
        return f"{ms / 1000:.1f}s"
    return f"{ms // 60000}m{(ms % 60000) // 1000}s"


def stage_plan() -> list[dict[str, str]]:
    """给宿主渲染「这次会做哪几步」用——在动手之前就能展示。"""
    return [{"id": sid, "label": label, "index": i + 1} for i, (sid, label) in enumerate(STAGE_SPEC)]
