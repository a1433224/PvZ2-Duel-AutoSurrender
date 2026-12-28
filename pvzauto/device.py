"""ADB access layer for MuMu + PvZ2 (CN) on this machine.

MuMu 12 runs the game on a dedicated Android display (logical id 6 on this
setup, SurfaceFlinger token differs).  Plain `screencap` grabs display 0 (the
launcher) and plain `input tap` also targets display 0 -- both MUST be told
which display to use.  Everything here resolves that dynamically.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

ADB = r"E:\MuMu\nx_main\adb.exe"
SERIAL = "127.0.0.1:16384"
PKG = "com.popcap.pvz2cthdbk"
GAME_PKG_PREFIX = "com.popcap.pvz2"   # 匹配所有服（...cthdbk / ...cthdbazhang 等）


def endpoint():
    """从 SERIAL 解析直连 (host, port)；非 TCP 序列号返回 None（走 adb.exe）。"""
    s = SERIAL or ""
    if ":" in s:
        host, port = s.rsplit(":", 1)
        try:
            return host, int(port)
        except ValueError:
            return None
    return None


def configure(adb_exe=None, serial=None):
    """运行时切换 adb.exe 路径 / 设备连接（由 adb_discovery.setup 调用）。"""
    global ADB, SERIAL
    if adb_exe:
        ADB = adb_exe
    if serial:
        SERIAL = serial
        globals()["_display_cache"] = None
    return ADB, SERIAL
ROOT = Path(__file__).resolve().parent.parent
SHOT_DIR = ROOT / "shots"
SHOT_DIR.mkdir(exist_ok=True)


CREATE_NO_WINDOW = 0x08000000


def _run(args, timeout=30):
    # CREATE_NO_WINDOW: 从 pythonw 调 adb 时不再闪黑色控制台窗口。
    # 用临时文件而不是 PIPE：pythonw(无控制台) 下 adb 起 server 时，server 会继承管道句柄，
    # subprocess.run 等 EOF 会一直卡到 timeout（实测 'adb devices' TimeoutExpired）。
    import tempfile
    fo = tempfile.TemporaryFile()
    fe = tempfile.TemporaryFile()
    try:
        p = subprocess.run([ADB, *map(str, args)], stdout=fo, stderr=fe,
                           stdin=subprocess.DEVNULL, timeout=timeout,
                           creationflags=CREATE_NO_WINDOW)
        fo.seek(0); fe.seek(0)
        return subprocess.CompletedProcess(p.args, p.returncode, fo.read(), fe.read())
    finally:
        fo.close(); fe.close()


def devices() -> list[str]:
    out = _run(["devices"]).stdout.decode("utf-8", "ignore")
    return [l.split("\t")[0] for l in out.splitlines()[1:] if "\tdevice" in l]


def shell(cmd: str, timeout: int = 30) -> str:
    """优先用极简 adb socket 客户端（不经 adb.exe，pythonw 下不卡）；失败才回退 adb.exe。"""
    ep = endpoint()
    if ep:
        try:
            from . import adb_sock
            return adb_sock.shell_cmd(cmd, ep[0], ep[1], timeout=min(timeout, 20))
        except Exception:
            pass
    r = _run(["-s", SERIAL, "shell", cmd], timeout=timeout)
    return r.stdout.decode("utf-8", "ignore")


_display_cache: tuple[int, int] | None = None


def cached_game_display() -> tuple[int, int]:
    """Cached (logical display, surfaceflinger token) — avoid 2 dumpsys calls per capture."""
    global _display_cache
    if _display_cache is None:
        _display_cache = find_game_display()
    return _display_cache


def find_game_display() -> tuple[int, int | None]:
    """Return (logical display id, surfaceflinger display token).

    新版本 MuMu(12/15) 游戏在主屏 display 0：直接 screencap / input 即可，token 返回 None；
    老版本 MuMu 游戏在独立 display（如 6）：返回其 SurfaceFlinger token，供 -d 使用。
    """
    wd = shell("dumpsys window displays")
    blocks = re.split(r"(?=^\s*Display: mDisplayId=)", wd, flags=re.M)
    logical = None
    for block in blocks:
        m = re.search(r"Display: mDisplayId=(\d+)", block)
        if m and GAME_PKG_PREFIX in block:
            logical = int(m.group(1))
            break
    if logical is None:
        raise RuntimeError("game display not found (PvZ2 not in foreground?)")
    if logical == 0:
        return 0, None
    dd = shell("dumpsys display")
    m = re.search(r"displayId=" + str(logical) + r",\s*uniqueId='local:(\d+)'", dd)
    if not m:
        raise RuntimeError("surfaceflinger display token not found")
    return logical, int(m.group(1))


def _screen_args_png(token):
    return ("screencap -p -d %d" % token) if token is not None else "screencap -p"


def _screen_args_raw(token):
    return ("screencap -d %d" % token) if token is not None else "screencap"


def grab():
    """Fast screenshot as BGR ndarray: raw screencap (no PNG encode) + cached display token."""
    import struct
    import numpy as np
    import cv2
    token = cached_game_display()[1]
    cmd = _screen_args_raw(token)
    ep = endpoint()
    try:
        if ep is None:
            raise RuntimeError("no tcp endpoint")
        from . import adb_sock
        data = adb_sock.exec_cmd(cmd, ep[0], ep[1])
    except Exception:
        r = _run(["-s", SERIAL, "exec-out", cmd], timeout=30)
        data = r.stdout
    w, h, _fmt = struct.unpack("<III", data[:12])
    arr = np.frombuffer(data[12:12 + w * h * 4], np.uint8).reshape(h, w, 4)
    return cv2.cvtColor(arr, cv2.COLOR_RGBA2BGR)


_UNSET = object()


def capture(path=None, logical: int | None = None, token=None):
    """Grab the game display as PNG bytes; optionally save to path."""
    if token is _UNSET:
        _, token = cached_game_display()
    cmd = _screen_args_png(token)
    ep = endpoint()
    try:
        if ep is None:
            raise RuntimeError("no tcp endpoint")
        from . import adb_sock
        data = adb_sock.exec_cmd(cmd, ep[0], ep[1])
    except Exception:
        r = _run(["-s", SERIAL, "exec-out", cmd], timeout=30)
        data = r.stdout
    if not data.startswith(b"\x89PNG"):
        raise RuntimeError(
            "screencap did not return PNG: " + data[:200].decode("utf-8", "ignore")
        )
    if path is not None:
        Path(path).write_bytes(data)
    return data


def tap(x: int, y: int, display: int | None = None):
    if display is None:
        display, _ = cached_game_display()
    shell(f"input -d {display} tap {int(x)} {int(y)}")


def swipe(x1: int, y1: int, x2: int, y2: int, duration_ms: int = 200,
          display: int | None = None):
    if display is None:
        display, _ = cached_game_display()
    shell(f"input -d {display} swipe {int(x1)} {int(y1)} {int(x2)} {int(y2)} {int(duration_ms)}")


def keyevent(key: str, display: int | None = None):
    if display is None:
        display, _ = cached_game_display()
    shell(f"input -d {display} keyevent {key}")
