# -*- coding: utf-8 -*-
"""ADB 自动检测 + 连接选择。

功能：
1. 自动找 adb.exe：PATH / 环境变量(ANDROID_HOME 等) / 注册表卸载项 /
   常见模拟器安装目录（MuMu、雷电、Nox、BlueStacks 等，扫描盘符根下的安装目录）。
2. 自动发现可连的 ADB 连接（host:port）：
   - adb devices 列出的设备
   - 模拟器进程（按 tasklist + netstat 找它们监听的 127.0.0.1 端口）并逐个探测
   - 常见模拟器 ADB 端口兜底探测
   每个候选都用真实 adb 握手验证，拿到型号/序列号。
3. choose_connection()：终端里列出候选让用户选编号（或直接输 host:port，回车=默认）。
4. setup()：一站式「检测 adb.exe → 检测连接 → 用户选择 → 写回 pvzauto.device」。

只依赖标准库 + pvzauto.adb_sock（已存在）。
"""

import csv
import io
import os
import re
import shutil
import socket
import string
import subprocess
import sys
import tempfile
import time
from pathlib import Path

CREATE_NO_WINDOW = 0x08000000
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 16384

# 常见模拟器 ADB 端口（兜底探测用）
COMMON_PORTS = [
    16384, 16416, 16448, 16480, 16512,          # MuMu 12/15 多开
    7555,                                       # MuMu 6 / 部分改版
    5555, 5557, 5559, 5561,                     # 雷电 / 蓝叠
    62001, 62025, 62026, 62027,                 # 夜神
    21503, 21513,                               # 逍遥
]

EMU_PROC_KEYWORDS = (
    "mumu", "nemu", "dnplayer", "ld9", "ldplayer", "nox", "hd-player",
    "bluestacks", "bstk", "memu", "xiaoyao", "ttplayer", "夜神", "雷电",
)

VENDOR_DIR_KEYWORDS = (
    "netease", "mumu", "ldplayer", "ldplayer9", "dnplayer", "nox", "bluestacks",
    "memu", "xiaoyao", "雷电", "夜神", "逍遥", "模拟器",
)


# ---------------------------------------------------------------- 进程执行
def _run_capture(args, timeout=10):
    """执行外部命令，返回 (returncode, stdout_bytes, stderr_bytes)。

    用临时文件而不是 PIPE：pythonw(无控制台) 下子进程可能继承管道句柄导致等 EOF 卡死。
    """
    fo = tempfile.TemporaryFile()
    fe = tempfile.TemporaryFile()
    try:
        p = subprocess.run(
            [str(a) for a in args], stdout=fo, stderr=fe,
            stdin=subprocess.DEVNULL, timeout=timeout,
            creationflags=CREATE_NO_WINDOW if os.name == "nt" else 0,
        )
        fo.seek(0)
        fe.seek(0)
        return p.returncode, fo.read(), fe.read()
    except Exception as e:  # 超时 / 文件不存在等
        return 1, b"", str(e).encode("utf-8", "ignore")
    finally:
        fo.close()
        fe.close()


def _run_text(args, timeout=10):
    rc, out, err = _run_capture(args, timeout)
    return rc, out.decode("utf-8", "ignore"), err.decode("utf-8", "ignore")


# ---------------------------------------------------------------- 找 adb.exe
def _dedup(items):
    seen = set()
    out = []
    for it in items:
        k = os.path.normcase(os.path.abspath(it)) if it else it
        if k and k not in seen:
            seen.add(k)
            out.append(it)
    return out


def _find_adb_under(root, max_depth=7, limit=8):
    """在 root 下搜 adb.exe，限深度、跳过无关大目录，最多找 limit 个。"""
    found = []
    root = str(root)
    if not os.path.isdir(root):
        return found
    skip = {"vms", "vm", "cache", "logs", "log", "node_modules", ".git",
            "screenshots", "screenshot", "resources", "res", "temp", "tmp"}
    base_depth = root.rstrip("\\/").count(os.sep)
    for dirpath, dirnames, filenames in os.walk(root):
        depth = dirpath.count(os.sep) - base_depth
        if depth >= max_depth:
            dirnames[:] = []
            continue
        dirnames[:] = [d for d in dirnames
                       if d.lower() not in skip and not d.startswith(".")]
        if "adb.exe" in (n.lower() for n in filenames):
            for n in filenames:
                if n.lower() == "adb.exe":
                    found.append(os.path.join(dirpath, n))
                    if len(found) >= limit:
                        return found
    return found


def _vendor_dirs():
    """常见模拟器可能装在这些目录。"""
    dirs = []
    if os.name == "nt":
        pf = os.environ.get("ProgramFiles", r"C:\Program Files")
        pf86 = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
        pfw = os.environ.get("ProgramW6432", pf)
        bases = [pf, pf86, pfw, os.environ.get("ProgramData", ""),
                 os.environ.get("LOCALAPPDATA", ""), os.environ.get("APPDATA", "")]
        # 盘符根下的 Program Files 及「厂商」目录（模拟器经常装在 D:/E: 自定义盘）
        for drv in string.ascii_uppercase:
            r = drv + ":\\"
            if not os.path.isdir(r):
                continue
            bases.append(os.path.join(r, "Program Files"))
            bases.append(os.path.join(r, "Program Files (x86)"))
            # 盘符根下的厂商目录（Netease、MuMu、LDPlayer 等）
            try:
                for name in os.listdir(r):
                    p = os.path.join(r, name)
                    if os.path.isdir(p) and any(k in name.lower() for k in VENDOR_DIR_KEYWORDS):
                        bases.append(p)
            except OSError:
                pass
        seen = set()
        for b in bases:
            if not b or not os.path.isdir(b):
                continue
            nb = os.path.normcase(os.path.abspath(b))
            if nb in seen:
                continue
            seen.add(nb)
            if os.path.basename(b.rstrip("\\/")).lower().startswith("program files") or \
                    os.path.basename(b.rstrip("\\/")).lower() in ("programdata", "local", "roaming"):
                # 大目录只进入厂商子目录
                try:
                    subs = os.listdir(b)
                except OSError:
                    continue
                for s in subs:
                    if any(k in s.lower() for k in VENDOR_DIR_KEYWORDS):
                        dirs.append(os.path.join(b, s))
            else:
                dirs.append(b)
    return _dedup(dirs)


def _registry_vendor_dirs():
    dirs = []
    if os.name != "nt":
        return dirs
    try:
        import winreg
    except Exception:
        return dirs
    for hive in (winreg.HKEY_LOCAL_MACHINE, winreg.HKEY_CURRENT_USER):
        for sub in (r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall",
                    r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"):
            try:
                root = winreg.OpenKey(hive, sub)
            except OSError:
                continue
            try:
                n = winreg.QueryInfoKey(root)[0]
            except OSError:
                continue
            for i in range(n):
                try:
                    name = winreg.EnumKey(root, i)
                    k = winreg.OpenKey(root, name)
                except OSError:
                    continue
                try:
                    for vname in ("InstallLocation", "DisplayIcon", "UninstallString", "InstallDir"):
                        try:
                            val, _ = winreg.QueryValueEx(k, vname)
                        except OSError:
                            continue
                        val = str(val).strip('"')
                        if not val:
                            continue
                        p = val.split(",")[0].strip('"')
                        if os.path.isfile(p):
                            p = os.path.dirname(p)
                        if os.path.isdir(p):
                            dirs.append(p)
                finally:
                    try:
                        winreg.CloseKey(k)
                    except Exception:
                        pass
            try:
                winreg.CloseKey(root)
            except Exception:
                pass
    return _dedup(dirs)


def find_adb_candidates():
    """按优先级返回可能存在的 adb.exe 路径列表（只返回确实存在的文件）。"""
    cands = []
    # 1) PATH
    w = shutil.which("adb")
    if w:
        cands.append(w)
    # 2) 环境变量 / Android SDK 默认位置
    for env in ("ANDROID_HOME", "ANDROID_SDK_ROOT", "ANDROID_SDK_HOME"):
        b = os.environ.get(env)
        if b:
            cands.append(os.path.join(b, "platform-tools", "adb.exe"))
            cands.append(os.path.join(b, "adb.exe"))
    la = os.environ.get("LOCALAPPDATA", "")
    for p in (os.path.join(la, "Android", "Sdk", "platform-tools", "adb.exe"),
              os.path.join(os.environ.get("USERPROFILE", ""), "AppData", "Local",
                           "Android", "Sdk", "platform-tools", "adb.exe")):
        cands.append(p)
    # 3) 注册表里登记的安装目录
    for d in _registry_vendor_dirs():
        cands.extend(_find_adb_under(d, max_depth=5, limit=3))
    # 4) 常见厂商目录
    for d in _vendor_dirs():
        cands.extend(_find_adb_under(d, max_depth=7, limit=3))
    # 只保留存在的文件
    out = []
    for c in _dedup(cands):
        if c and os.path.isfile(c):
            out.append(c)
    return out


def adb_version(adb_exe):
    """返回 adb version 首行；失败返回 None。"""
    if not adb_exe:
        return None
    rc, out, err = _run_text([adb_exe, "version"], timeout=8)
    if rc != 0:
        return None
    txt = out or err
    for line in txt.splitlines():
        line = line.strip()
        if line:
            return line
    return None


def find_adb_exe(candidates=None, out_fn=None):
    """自动挑选一个可用的 adb.exe；找不到返回 None。"""
    cands = candidates if candidates is not None else find_adb_candidates()
    if out_fn and cands:
        out_fn("检测到 %d 个 adb.exe：" % len(cands))
        for i, c in enumerate(cands, 1):
            out_fn("  [%d] %s" % (i, c))
    # 优先带 adb version 校验能跑的
    for c in cands:
        if adb_version(c):
            return c
    return cands[0] if cands else None


# ---------------------------------------------------------------- 找连接
def _norm_host(h):
    h = h.strip()
    if h in ("*", "0.0.0.0"):
        return "127.0.0.1"
    if h.startswith("[") and h.endswith("]"):
        h = h[1:-1]
    if h in ("::", "::1", "0:0:0:0:0:0:0:1"):
        return "127.0.0.1"
    return h


def _parse_adb_devices(text):
    """解析 `adb devices` 输出（去掉 * daemon 行和表头）。"""
    serials = []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("*") or line.startswith("List of devices"):
            continue
        parts = line.split()
        if len(parts) >= 2 and parts[1] in ("device", "offline", "unauthorized"):
            if parts[1] == "device":
                serials.append(parts[0])
    return serials


def _tasklist():
    """返回 {pid: 进程名}。"""
    out = {}
    if os.name != "nt":
        return out
    rc, txt, err = _run_text(["tasklist", "/fo", "csv", "/nh"], timeout=10)
    for row in csv.reader(io.StringIO(txt)):
        if len(row) >= 2:
            try:
                out[int(row[1])] = row[0]
            except ValueError:
                pass
    return out


def _netstat_listen_ports():
    """返回 {port: [(pid, host), ...]}（只看 LISTENING）。"""
    res = {}
    if os.name != "nt":
        return res
    rc, txt, err = _run_text(["netstat", "-ano", "-p", "tcp"], timeout=10)
    for line in txt.splitlines():
        m = re.match(r"^\s*TCP\s+(\S+):(\d+)\s+\S+\s+LISTENING\s+(\d+)\s*$", line)
        if not m:
            continue
        host, port, pid = _norm_host(m.group(1)), int(m.group(2)), int(m.group(3))
        res.setdefault(port, []).append((pid, host))
    return res


def probe_adb_endpoint(host, port, timeout=0.35):
    """真实连一下 adb 端口并做握手+取设备信息；不是 ADB 返回 None。"""
    try:
        from pvzauto.adb_sock import AdbSock
    except Exception:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        from pvzauto.adb_sock import AdbSock
    try:
        c = AdbSock(host, int(port), timeout=timeout)
    except Exception:
        return None
    try:
        model = c.command("shell:getprop ro.product.model").decode("utf-8", "ignore").strip()
        serialno = c.command("shell:getprop ro.serialno").decode("utf-8", "ignore").strip()
        return {"model": model, "serialno": serialno}
    except Exception:
        return None
    finally:
        try:
            c.close()
        except Exception:
            pass


def discover_connections(adb_exe=None, include_common_ports=True, out_fn=None,
                         probe_timeout=0.35):
    """返回可用的 ADB 连接列表（dict: serial/host/port/source/process/model）。

    探测并行进行 + 短超时，避免本机未开放端口每个都要等 2 秒。
    """
    found = {}   # serial -> dict
    order = []

    def add(host, port, source, process=""):
        host = _norm_host(host)
        port = int(port)
        serial = "%s:%d" % (host, port)
        info = found.get(serial)
        if info is None:
            info = {"serial": serial, "host": host, "port": port,
                    "source": [], "process": process, "model": "", "serialno": "",
                    "ok": False}
            found[serial] = info
            order.append(serial)
        if source and source not in info["source"]:
            info["source"].append(source)
        if process and not info["process"]:
            info["process"] = process
        return info

    # 1) adb devices
    if adb_exe:
        rc, out, err = _run_text([adb_exe, "devices"], timeout=10)
        for s in _parse_adb_devices(out):
            if ":" in s:
                host, port = s.rsplit(":", 1)
                try:
                    info = add(host, int(port), "adb devices")
                    info["via_adb"] = True
                except ValueError:
                    pass
            else:
                # emulator-5554 / USB 序列号：走 adb.exe，不走直连 socket
                if s not in found:
                    found[s] = {"serial": s, "host": None, "port": None,
                                "source": ["adb devices"], "process": "", "model": "",
                                "serialno": "", "ok": True, "tcp": False}
                    order.append(s)

    # 2) 模拟器进程监听的端口
    procs = _tasklist()
    emu_pids = {pid: name for pid, name in procs.items()
                if any(k in name.lower() for k in EMU_PROC_KEYWORDS)}
    ports_map = _netstat_listen_ports()
    if emu_pids:
        for port, pids in ports_map.items():
            for pid, host in pids:
                name = emu_pids.get(pid)
                if name:
                    add(host, port, "模拟器进程", process=name)

    # 3) 常见端口兜底
    if include_common_ports:
        for port in COMMON_PORTS:
            add(DEFAULT_HOST, port, "常见端口探测")

    # 并行探测所有 TCP 候选
    tcp_serial = [s for s in order if found[s].get("tcp", True) and found[s].get("port")]
    if tcp_serial:
        try:
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=min(16, len(tcp_serial))) as ex:
                futs = {ex.submit(probe_adb_endpoint, found[s]["host"], found[s]["port"],
                                  probe_timeout): s for s in tcp_serial}
                for fut, s in futs.items():
                    info = found[s]
                    try:
                        p = fut.result(timeout=probe_timeout + 3)
                    except Exception:
                        p = None
                    if p:
                        info["model"] = p.get("model", "")
                        info["serialno"] = p.get("serialno", "")
                        info["ok"] = True
        except Exception:
            for s in tcp_serial:
                info = found[s]
                p = probe_adb_endpoint(info["host"], info["port"], probe_timeout)
                if p:
                    info["model"] = p.get("model", "")
                    info["serialno"] = p.get("serialno", "")
                    info["ok"] = True

    # 只保留探测通过的（adb devices 明确列出的也保留：socket 不行时还能回退 adb.exe）
    conns = [found[s] for s in order if found[s].get("ok") or found[s].get("via_adb")]

    # 同一台模拟器可能占着多个端口（如 MuMu 的 16384/5555/7555），
    # 且都回同样的 型号（serials 为空时）→ 按 (进程, 型号) 去重，保留第一个（通常来自 adb devices）。
    dedup = []
    seen = {}
    for c in conns:
        if not c.get("serialno"):
            key = (c.get("process") or "", c.get("model") or "")
            if key != ("", "") and key in seen:
                info = seen[key]
                for src in c.get("source") or []:
                    if src not in info["source"]:
                        info["source"].append(src)
                continue
            seen[key] = c
        dedup.append(c)
    return dedup


# ---------------------------------------------------------------- 用户选择
def format_connection(c, default_serial=None):
    """一行说明。"""
    tag = "  <默认>" if default_serial and c["serial"] == default_serial else ""
    label = []
    if c.get("process"):
        label.append(c["process"])
    if c.get("model"):
        label.append("型号:" + c["model"])
    if c.get("source"):
        label.append("来源:" + ",".join(c["source"]))
    return "%s  %s%s" % (c["serial"], "  ".join(label), tag)


def choose_connection(conns, default_serial=None, input_fn=None, out_fn=None,
                      max_tries=5):
    """终端选择连接。返回选中的连接 dict；无可用连接时提示手动输入 host:port。"""
    input_fn = input_fn or input
    out_fn = out_fn or print
    if not conns:
        out_fn("未自动检测到可用的 ADB 连接。")
        for i in range(max_tries):
            try:
                s = input_fn("请手动输入 ADB 连接 host:port（直接回车用 127.0.0.1:%d）: " % DEFAULT_PORT).strip()
            except EOFError:
                s = ""
            if not s:
                s = "%s:%d" % (DEFAULT_HOST, DEFAULT_PORT)
            if ":" not in s:
                s = "%s:%s" % (DEFAULT_HOST, s)
            host, port = s.rsplit(":", 1)
            try:
                port = int(port)
            except ValueError:
                out_fn("端口不对，重输。")
                continue
            out_fn("正在测试 %s:%d ..." % (_norm_host(host), port))
            p = probe_adb_endpoint(_norm_host(host), port, timeout=1.5)
            if p:
                return {"serial": "%s:%d" % (_norm_host(host), port), "host": _norm_host(host),
                        "port": port, "source": ["手动输入"], "process": "", "model": p.get("model", ""),
                        "serialno": p.get("serialno", ""), "ok": True}
            out_fn("连不上 / 不是 ADB 端口，再试一次。")
        return None

    default_idx = 0
    for i, c in enumerate(conns):
        if default_serial:
            if c["serial"] == default_serial:
                default_idx = i
                break
    out_fn("检测到 %d 个可用 ADB 连接：" % len(conns))
    for i, c in enumerate(conns, 1):
        mark = "  <- 默认" if i - 1 == default_idx else ""
        out_fn("  [%d] %s%s" % (i, format_connection(c), mark))

    if len(conns) == 1:
        out_fn("只有一个连接，自动选择 [1] %s" % conns[0]["serial"])
        return conns[0]

    for _ in range(max_tries):
        try:
            s = input_fn("请选择连接编号 [1-%d，回车=%d]（也可直接输入 host:port）: "
                         % (len(conns), default_idx + 1)).strip()
        except EOFError:
            s = ""
        if not s:
            return conns[default_idx]
        if s.isdigit():
            idx = int(s)
            if 1 <= idx <= len(conns):
                return conns[idx - 1]
            out_fn("编号超出范围。")
            continue
        # 直接输入 host:port
        if ":" not in s:
            s = "%s:%s" % (DEFAULT_HOST, s)
        host, port = s.rsplit(":", 1)
        try:
            port = int(port)
        except ValueError:
            out_fn("端口不对。")
            continue
        p = probe_adb_endpoint(_norm_host(host), port, timeout=1.5)
        if p:
            return {"serial": "%s:%d" % (_norm_host(host), port), "host": _norm_host(host),
                    "port": port, "source": ["手动输入"], "process": "", "model": p.get("model", ""),
                    "serialno": p.get("serialno", ""), "ok": True}
        out_fn("连不上 / 不是 ADB 端口。")
    return None


# ---------------------------------------------------------------- 写回 device
def activate(adb_exe, conn):
    """把检测/选择结果写回 pvzauto.device（及 adb_sock 默认值）。"""
    from pvzauto import device, adb_sock
    if adb_exe:
        device.ADB = adb_exe
    if conn and conn.get("serial"):
        device.SERIAL = conn["serial"]
        if conn.get("host"):
            adb_sock.DEFAULT_HOST = conn["host"]
            adb_sock.DEFAULT_PORT = int(conn["port"])
        # 让缓存失效（切换模拟器后要重新找游戏所在 display）
        device._display_cache = None
    return device.ADB, device.SERIAL


def setup(adb_exe=None, interactive=True, input_fn=None, out_fn=None,
          default_serial=None):
    """一站式：检测 adb.exe → 检测连接 → 用户选择 → 写回 device。

    返回 (adb_exe, connection)；失败返回 (adb_exe_or_None, None)。
    """
    out_fn = out_fn or print
    input_fn = input_fn or input
    if adb_exe is None:
        adb_exe = find_adb_exe(out_fn=out_fn)
    if adb_exe:
        ver = adb_version(adb_exe)
        out_fn("使用 adb：%s%s" % (adb_exe, ("  (" + ver + ")") if ver else ""))
    else:
        out_fn("未找到 adb.exe，将用直连 socket 探测连接。")
    conns = discover_connections(adb_exe, out_fn=out_fn)
    if default_serial is None:
        from pvzauto import device as _device
        default_serial = getattr(_device, "SERIAL", None) or (DEFAULT_HOST + ":" + str(DEFAULT_PORT))
    if interactive:
        conn = choose_connection(conns, default_serial=default_serial,
                                 input_fn=input_fn, out_fn=out_fn)
    else:
        conn = None
        for c in conns:
            if c["serial"] == default_serial:
                conn = c
                break
        if conn is None and conns:
            conn = conns[0]
        if conn is None:
            conn = {"serial": default_serial, "host": DEFAULT_HOST, "port": DEFAULT_PORT,
                    "source": [], "process": "", "model": "", "serialno": "", "ok": False}
        out_fn("非交互模式，使用默认连接：%s" % conn["serial"])
    if conn is None:
        out_fn("没有选择连接，退出。")
        return adb_exe, None
    adb_exe, serial = activate(adb_exe, conn)
    out_fn("已选择：%s%s" % (serial, ("  型号:" + conn["model"]) if conn.get("model") else ""))
    return adb_exe, conn


if __name__ == "__main__":
    setup(interactive=("--no-input" not in sys.argv))

