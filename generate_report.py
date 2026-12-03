#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""用本机 LocModel (Qwen3.5-4B) 基于当日抓取的资讯生成复盘报告。

用法：
    python generate_report.py            # 生成当天报告
    python generate_report.py --dry-run  # 只打印提示词，不调用模型

产物：D:/Obsidian/Trae工作/A股资讯简要/YYYY-MM-DD.md
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
REPORT_DIR = Path(r"D:\Obsidian\Trae工作\A股资讯简要")
NEWS_JSON = DATA_DIR / "news.json"
NEWS_JS = DATA_DIR / "news.js"
BJ = timezone(timedelta(hours=8))

LLM_HOST = "127.0.0.1"
LLM_PORT = 8686
LLM_URL = f"http://{LLM_HOST}:{LLM_PORT}/v1/chat/completions"
LLM_HEALTH = f"http://{LLM_HOST}:{LLM_PORT}/health"
LLM_MODEL = r"D:\AI-Models\LLM\Qwen3.5-4B-Q4_K_M.gguf"
ENGINE_ROOT = Path(r"C:\Users\jxd_s\AppData\Local\LocModelData\engines")
ENGINE_LOG = ROOT / "llama-autostart.log"
MAX_TOKENS = 2200
START_TIMEOUT = 180

MODEL_ARGS = [
    "-m", LLM_MODEL,
    "-np", "1", "-fa", "off", "--jinja",
    "--load-mode", "none",
    "--fit", "on", "--fit-target", "1024", "--fit-ctx", "16384",
    "--cache-reuse", "256",
    "--host", LLM_HOST, "--port", str(LLM_PORT),
]

CAT_NAMES = {"flash": "快讯", "market": "市场", "stock": "个股", "ann": "公告", "report": "研报"}


def log(msg: str) -> None:
    print(f"{datetime.now(BJ).strftime('%H:%M:%S')} {msg}", flush=True)


def health_ok() -> bool:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(LLM_HEALTH, timeout=3) as resp:
            return resp.status == 200
    except Exception:
        return False


def find_engine() -> Path:
    """定位 llama-server.exe：优先用当前引擎目录，否则取最新的。"""
    preferred = ENGINE_ROOT / "b12914-vulkan" / "llama-server.exe"
    if preferred.exists():
        return preferred
    candidates = sorted(ENGINE_ROOT.glob("*/llama-server.exe"),
                        key=lambda p: p.stat().st_mtime, reverse=True)
    if not candidates:
        raise FileNotFoundError(f"未找到推理引擎: {ENGINE_ROOT}/*/llama-server.exe")
    return candidates[0]


def ensure_model():
    """确保模型服务可用。返回非 None 表示由本脚本拉起、用完需关闭的进程。"""
    if health_ok():
        log("模型服务已在运行，直接复用")
        return None

    exe = find_engine()
    log(f"检测到模型未运行，正在自动拉起: {exe}")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
    logf = ENGINE_LOG.open("a", encoding="utf-8", errors="replace")
    proc = subprocess.Popen([str(exe), *MODEL_ARGS], cwd=str(exe.parent),
                            stdout=logf, stderr=subprocess.STDOUT,
                            creationflags=flags, close_fds=True)

    deadline = time.time() + START_TIMEOUT
    while time.time() < deadline:
        if health_ok():
            log(f"模型加载完成，服务就绪（PID {proc.pid}）")
            return proc
        if proc.poll() is not None:
            raise RuntimeError(f"模型进程提前退出，退出码 {proc.returncode}，详见 {ENGINE_LOG}")
        time.sleep(2)
    proc.terminate()
    raise TimeoutError(f"模型启动超时（{START_TIMEOUT}s），详见 {ENGINE_LOG}")


def stop_model(proc) -> None:
    try:
        proc.terminate()
        proc.wait(timeout=10)
        log(f"已关闭自动拉起的模型服务（PID {proc.pid}）")
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass


def load_payload() -> dict:
    if NEWS_JSON.exists():
        return json.loads(NEWS_JSON.read_text(encoding="utf-8"))
    raw = NEWS_JS.read_text(encoding="utf-8")
    return json.loads(raw.split("=", 1)[1].strip().rstrip(";"))


def today_items(payload: dict) -> list[dict]:
    today = datetime.now(BJ).strftime("%Y-%m-%d")
    return [i for i in payload.get("items", []) if str(i.get("time", "")).startswith(today)]


def build_brief(items: list[dict], payload: dict) -> str:
    by_cat: dict[str, list[str]] = {}
    for item in items:
        cat = item.get("cat", "other")
        line = f"- [{item.get('time','')[11:16]}] {item.get('title','')}"
        if item.get("source"):
            line += f"（{item['source']}）"
        by_cat.setdefault(cat, []).append(line)

    parts = [f"数据生成时间：{payload.get('generated_at','')}",
             f"今日资讯 {len(items)} 条；库内 {payload.get('counts',{}).get('all',0)} 条"]
    watchlist = payload.get("watchlist") or []
    if watchlist:
        parts.append("自选股：" + "、".join(f"{w.get('code')} {w.get('name')}" for w in watchlist))
    for cat, label in CAT_NAMES.items():
        lines = by_cat.get(cat, [])
        if lines:
            parts.append(f"\n## {label}（{len(lines)} 条）\n" + "\n".join(lines[:30]))
    if by_cat.get("stock"):
        parts.append(f"\n（个股资讯仅展示前 30 条，共 {len(by_cat['stock'])} 条）")
    return "\n".join(parts)


def build_prompt(brief: str, date: str) -> str:
    return f"""你是一位 A 股市场资讯分析师。下面是 {date} 当天抓取的公开资讯标题清单。
请基于这些内容写一份中文盘后资讯复盘，要求：

1. 结构分四段：①今日要点（3-5条） ②市场与板块脉络 ③自选股相关动态 ④风险提示
2. 只使用下面给出的事实，不要编造任何数据、涨跌幅或事件；不确定的地方明确写"资讯未覆盖"。
3. 每条要点注明信息来源类别（快讯/市场/个股/公告/研报）或来源名称。
4. 不要给出买卖建议、目标价或涨跌预测，只做客观梳理。
5. 语言简洁，总字数控制在 700-1000 字。
6. 末尾加一行：本报告由本地模型基于公开资讯标题自动生成，不构成投资建议。

---
{brief}
---
"""


def call_llm(prompt: str) -> str:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    data = {
        "model": LLM_MODEL,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": MAX_TOKENS,
        "temperature": 0.6,
        "reasoning_effort": "none",  # Qwen3.5 思考模式会吃光 token，强制关闭
    }
    req = urllib.request.Request(
        LLM_URL,
        data=json.dumps(data).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with opener.open(req, timeout=900) as resp:
        result = json.load(resp)
    choice = result["choices"][0]["message"]
    content = choice.get("content") or ""
    if not content.strip():
        reasoning = choice.get("reasoning_content") or ""
        if reasoning.strip():
            return "（模型仅输出了思考过程，正文为空）\n\n" + reasoning
    return content


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="只打印提示词，不调用模型")
    parser.add_argument("--date", help="指定日期 YYYY-MM-DD，默认今天")
    args = parser.parse_args()

    payload = load_payload()
    date = args.date or datetime.now(BJ).strftime("%Y-%m-%d")
    items = today_items(payload)
    if not items:
        log(f"[WARN] {date} 没有资讯，跳过")
        return 0

    brief = build_brief(items, payload)
    prompt = build_prompt(brief, date)
    if args.dry_run:
        print(prompt)
        return 0

    spawned = None
    try:
        spawned = ensure_model()
    except Exception as exc:
        log(f"[ERR] 模型服务启动失败: {exc}")
        return 1

    log(f"调用 LocModel 生成 {date} 报告，输入 {len(items)} 条资讯……")
    try:
        content = call_llm(prompt)
    except Exception as exc:
        log(f"[ERR] 模型调用失败: {exc}")
        if spawned is not None:
            stop_model(spawned)
        return 1

    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    out = REPORT_DIR / f"{date}.md"
    header = (f"---\n"
              f"tags: [A股, 资讯复盘, 本地模型]\n"
              f"date: {date}\n"
              f"generated: {datetime.now(BJ).strftime('%Y-%m-%d %H:%M:%S')}\n"
              f"source: ashare-news\n"
              f"items: {len(items)}\n"
              f"---\n\n"
              f"# A股资讯复盘 · {date}\n\n"
              f"> 生成时间：{datetime.now(BJ).strftime('%Y-%m-%d %H:%M:%S')}  \n"
              f"> 数据来源：ashare-news 抓取（{payload.get('generated_at','')}）  \n"
              f"> 资讯条数：{len(items)} 条  \n"
              f"> 生成模型：LocModel / Qwen3.5-4B（本机）\n\n---\n\n")
    out.write_text(header + content.strip() + "\n", encoding="utf-8")
    log(f"报告已生成: {out} ({len(content)} 字)")
    if spawned is not None:
        stop_model(spawned)
    return 0


if __name__ == "__main__":
    sys.exit(main())
