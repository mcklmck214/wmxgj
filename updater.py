#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
无名小工具 · 检查更新与下载（Beta 0.9.1）
仅使用标准库：读取最新 Release、选择安装包、下载并准备替换。
"""

import json
import os
import re
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
import uuid


class UpdateError(Exception):
    """检查或下载更新失败。"""


def version_key(text):
    """从 'Beta 0.9.1' / 'v0.9.1' 中取出 (0, 9, 1)。"""
    match = re.search(r"(\d+(?:\.\d+)*)", str(text or ""))
    if not match:
        return ()
    return tuple(int(part) for part in match.group(1).split("."))


def is_newer(latest, current):
    """比较版本号；缺失的段按 0 处理。"""
    left = version_key(latest)
    right = version_key(current)
    if not left or not right:
        return False
    length = max(len(left), len(right))
    left = left + (0,) * (length - len(left))
    right = right + (0,) * (length - len(right))
    return left > right


def fetch_latest(repo, timeout=10):
    """读取 GitHub 最新 Release。"""
    url = "https://api.github.com/repos/%s/releases/latest" % repo
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": "wmxgj-updater",
            "Accept": "application/vnd.github+json",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        raise UpdateError("HTTP %s" % exc.code)
    except urllib.error.URLError as exc:
        raise UpdateError(str(exc.reason))
    except (ValueError, OSError) as exc:
        raise UpdateError(str(exc))


def pick_asset(release, platform=None, prefer_lite=False):
    """按当前系统挑选安装包，找不到返回 None。"""
    assets = release.get("assets") or []
    platform = platform or sys.platform
    if platform.startswith("win"):
        candidates = [
            asset for asset in assets
            if asset.get("name", "").lower().endswith(".exe")
        ]
    elif platform.startswith("linux"):
        names = [(asset, asset.get("name", "").lower()) for asset in assets]
        wanted = "linux-lite" if prefer_lite else "linux-full"
        candidates = [asset for asset, name in names if wanted in name]
        if not candidates:
            candidates = [
                asset for asset, name in names
                if "linux" in name and not name.endswith(".txt")
            ]
    else:
        candidates = []
    return candidates[0] if candidates else None


def format_bytes(size):
    """把字节数格式化为易读文本。"""
    try:
        size = float(size)
    except (TypeError, ValueError):
        return "0 B"
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            if unit == "B":
                return "%d %s" % (int(size), unit)
            return "%.1f %s" % (size, unit)
        size /= 1024.0
    return "%.1f GB" % size


def update_folder():
    """下载目录：系统临时目录下的 wmxgj_update。"""
    path = os.path.join(tempfile.gettempdir(), "wmxgj_update")
    try:
        os.makedirs(path, exist_ok=True)
    except OSError as exc:
        raise UpdateError(str(exc))
    return path


def download_asset(url, dest, progress=None, cancel=None, chunk=65536):
    """下载到 dest，先写 .part 再原子替换；返回最终路径。"""
    folder = os.path.dirname(dest)
    if folder:
        os.makedirs(folder, exist_ok=True)
    part = dest + ".part"
    request = urllib.request.Request(
        url, headers={"User-Agent": "wmxgj-updater"})
    done = 0
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            try:
                total = int(response.headers.get("Content-Length") or 0)
            except (TypeError, ValueError):
                total = 0
            with open(part, "wb") as output:
                while True:
                    if cancel is not None and cancel.is_set():
                        raise UpdateError("cancelled")
                    block = response.read(chunk)
                    if not block:
                        break
                    output.write(block)
                    done += len(block)
                    if progress is not None:
                        progress(done, total)
        os.replace(part, dest)
        return dest
    except urllib.error.HTTPError as exc:
        raise UpdateError("HTTP %s" % exc.code)
    except urllib.error.URLError as exc:
        raise UpdateError(str(exc.reason))
    except Exception:
        try:
            if os.path.exists(part):
                os.remove(part)
        except OSError:
            pass
        raise


def _ps_quote(path):
    return "'%s'" % path.replace("'", "''")


def schedule_windows_replace(download, target):
    """用独立 PowerShell 进程等待退出后覆盖并重启，兼容中文路径。"""
    script_path = os.path.join(
        tempfile.gettempdir(), "wmxgj_update_%s.ps1" % uuid.uuid4().hex)
    lines = [
        "Start-Sleep -Seconds 2",
        "try {",
        "  Copy-Item -LiteralPath %s -Destination %s -Force -ErrorAction Stop"
        % (_ps_quote(download), _ps_quote(target)),
        "} catch {",
        "}",
        "Start-Process -FilePath %s" % _ps_quote(target),
        "Remove-Item -LiteralPath $MyInvocation.MyCommand.Path -Force -ErrorAction SilentlyContinue",
    ]
    try:
        with open(script_path, "w", encoding="utf-8-sig") as script:
            script.write("\r\n".join(lines) + "\r\n")
    except OSError as exc:
        raise UpdateError(str(exc))
    flags = 0
    if hasattr(subprocess, "CREATE_NO_WINDOW"):
        flags |= subprocess.CREATE_NO_WINDOW
    if hasattr(subprocess, "CREATE_NEW_PROCESS_GROUP"):
        flags |= subprocess.CREATE_NEW_PROCESS_GROUP
    try:
        subprocess.Popen(
            [
                "powershell.exe",
                "-NoLogo",
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy", "Bypass",
                "-File", script_path,
            ],
            close_fds=True,
            creationflags=flags,
            cwd=tempfile.gettempdir(),
        )
    except OSError as exc:
        raise UpdateError(str(exc))
    return script_path


def replace_linux(download, target):
    """Linux 下覆盖正在运行的 ELF，保留可执行权限。"""
    try:
        mode = os.stat(target).st_mode
        os.chmod(download, mode | 0o100)
        os.replace(download, target)
    except OSError as exc:
        raise UpdateError(str(exc))
