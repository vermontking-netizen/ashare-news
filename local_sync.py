#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""本机定时抓取 + 推送到 GitHub（替代不稳定的 GitHub Actions 定时任务）。

前置条件：
  1. 在 .secrets/github_token 中存放 Personal Access Token（仅 repo 权限）
  2. git remote origin 指向 https://github.com/<user>/<repo>.git

用法：
  python local_sync.py          # 抓取 + 提交 + 推送
  python local_sync.py --fetch-only   # 只抓取，不推送（测试用）
  python local_sync.py --report       # 抓取后额外用 LocModel 生成当日报告
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TOKEN_FILE = ROOT / ".secrets" / "github_token"
LOG_FILE = ROOT / "local_sync.log"
BJ = timezone(timedelta(hours=8))

# Windows 定时任务把 stdout 重定向到文件时默认用 GBK 编码。
# 抓取源偶发非 UTF-8 字符，经 errors="replace" 变成 U+FFFD，
# 打印到 GBK 控制台会抛 UnicodeEncodeError 并中断整个流程。
# 强制 stdout/stderr 用 UTF-8 + backslashreplace，保证日志永不因编码崩溃。
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="backslashreplace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace")


def log(msg: str) -> None:
    line = f"{datetime.now(BJ).strftime('%Y-%m-%d %H:%M:%S')} {msg}"
    try:
        print(line, flush=True)
    except UnicodeEncodeError:
        print(line.encode("ascii", "backslashreplace").decode("ascii"), flush=True)
    try:
        with LOG_FILE.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def run(cmd: list[str], *, cwd: Path, check: bool = True) -> subprocess.CompletedProcess:
    # 强制子进程用 UTF-8 输出（pythonw 下环境可能带 GBK 代码页），避免日志乱码
    import os
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, check=check,
                          encoding="utf-8", errors="replace", env=env)


def git(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return run(["git", *args], cwd=ROOT, check=check)


def read_token() -> str:
    if not TOKEN_FILE.exists():
        raise FileNotFoundError(f"未找到令牌文件: {TOKEN_FILE}")
    token = TOKEN_FILE.read_text(encoding="utf-8").strip()
    if not token.startswith("ghp_") and not token.startswith("github_pat_"):
        raise ValueError("令牌格式不正确（应以 ghp_ 或 github_pat_ 开头）")
    return token


def setup_remote(token: str) -> None:
    url = git("remote", "get-url", "origin", check=False).stdout.strip()
    if "github.com/" not in url:
        raise ValueError(f"origin 不是 GitHub 地址: {url}")
    host_and_path = url.split("github.com/", 1)[1].removesuffix(".git")
    if "@" in host_and_path:
        raise ValueError("origin 含用户名，可能已内嵌凭证")
    authed = f"https://x-access-token:{token}@github.com/{host_and_path}.git"
    git("remote", "set-url", "origin", authed)
    log("已配置带令牌的 remote")


def restore_remote() -> None:
    url = git("remote", "get-url", "origin", check=False).stdout.strip()
    if "x-access-token" in url:
        host_and_path = url.split("github.com/", 1)[1].removesuffix(".git")
        git("remote", "set-url", "origin", f"https://github.com/{host_and_path}.git")
        log("已还原 remote 为公开地址")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--fetch-only", action="store_true", help="只抓取，不推送")
    parser.add_argument("--report", action="store_true", help="抓取后生成报告（较慢）")
    args = parser.parse_args()

    log("=== 本机同步开始 ===")

    # 1. 抓取
    res = run([sys.executable, "fetch_news.py"], cwd=ROOT, check=False)
    log(res.stdout.strip()[-500:] or "(无输出)")
    if res.returncode != 0:
        log(f"[ERR] 抓取失败，退出码 {res.returncode}")
        return 1

    # 2. 可选：生成报告
    if args.report:
        rep = run([sys.executable, "generate_report.py"], cwd=ROOT, check=False)
        log(rep.stdout.strip()[-500:] or "(无输出)")
        if rep.returncode != 0:
            log("[WARN] 报告生成失败，不影响数据推送")

    if args.fetch_only:
        log("仅抓取模式，跳过推送")
        return 0

    # 3. 令牌与 remote
    token = read_token()
    setup_remote(token)
    try:
        git("add", "-A", check=False)

        status = git("status", "--porcelain")
        if not status.stdout.strip():
            log("没有新内容，跳过提交")
            return 0

        msg = f"chore: 本机更新资讯快照 {datetime.now(BJ).strftime('%Y-%m-%dT%H:%M:%S+08:00')}"
        commit = git("commit", "-m", msg, check=False)
        if commit.returncode != 0:
            log(f"[ERR] 提交失败: {commit.stderr.strip()[-600:]}")
            return 1
        log("已提交本地变更")

        # 推送前同步远程（GitHub Actions 可能也在推），rebase 避免 non-fast-forward
        fetch = git("fetch", "origin", "main", check=False)
        if fetch.returncode != 0:
            log(f"[ERR] 拉取远程失败: {fetch.stderr.strip()[-400:]}")
            return 1
        rebase = git("rebase", "-X", "ours", "origin/main", check=False)
        if rebase.returncode != 0:
            git("rebase", "--abort", check=False)
            log(f"[ERR] rebase 冲突，已回滚: {rebase.stderr.strip()[-500:]}")
            return 1
        log("已同步远程变更")

        push = git("push", "origin", "HEAD:main", check=False)
        if push.returncode != 0:
            log(f"[ERR] 推送失败: {push.stderr.strip()[-600:]}")
            return 1
        log("推送成功，GitHub Pages 将自动重建")
    finally:
        restore_remote()

    log("=== 同步完成 ===")
    return 0


if __name__ == "__main__":
    # pythonw 无窗口运行时 stderr 无人接，顶层异常写进日志文件便于排查
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception:
        import traceback
        try:
            with LOG_FILE.open("a", encoding="utf-8") as f:
                f.write(f"{datetime.now(BJ).strftime('%Y-%m-%d %H:%M:%S')} [FATAL] 未捕获异常:\n")
                f.write(traceback.format_exc() + "\n")
        except Exception:
            pass
        sys.exit(1)
