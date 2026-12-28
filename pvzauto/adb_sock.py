"""极简 ADB 客户端：直接通过 TCP 和 MuMu 的 adbd (127.0.0.1:16384) 讲 adb 协议。

绕过 adb.exe —— 之前 pythonw 下调 adb.exe 会卡死 TimeoutExpired（原因复杂：
server 启动/handle 继承等）。这里直接 CNXN → OPEN(exec:... / shell:...) → WRTE → OKAY → CLSE。
"""
import socket
import struct
import zlib

A_CNXN = 0x4E584E43
A_AUTH = 0x48545541
A_OPEN = 0x4E45504F
A_OKAY = 0x59414B4F
A_CLSE = 0x45534C43
A_WRTE = 0x45545257

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 16384


class AdbSock:
    def __init__(self, host=DEFAULT_HOST, port=DEFAULT_PORT, timeout=15):
        self.s = socket.create_connection((host, port), timeout=timeout)
        self.s.settimeout(timeout)
        self._next = 1
        self._send(A_CNXN, 0x01000000, 1024 * 1024, b"host::\x00")
        cmd, a0, a1, data = self._recv()
        if cmd == A_AUTH:
            # 尝试免密（有的 adbd 要 AUTH 回复）；MuMu 一般直接 CNXN
            self._send(A_AUTH, 1, 0, b"")
            cmd, a0, a1, data = self._recv()
        if cmd != A_CNXN:
            raise RuntimeError("adb handshake failed: cmd=%x" % cmd)

    def _send(self, cmd, a0, a1, data=b""):
        hdr = struct.pack("<IIIIII", cmd, a0, a1, len(data),
                          zlib.crc32(data) & 0xFFFFFFFF, cmd ^ 0xFFFFFFFF)
        self.s.sendall(hdr + data)

    def _readn(self, n):
        buf = b""
        while len(buf) < n:
            d = self.s.recv(n - len(buf))
            if not d:
                raise ConnectionError("adb socket closed")
            buf += d
        return buf

    def _recv(self):
        hdr = self._readn(24)
        cmd, a0, a1, ln, crc, magic = struct.unpack("<IIIIII", hdr)
        data = self._readn(ln) if ln else b""
        return cmd, a0, a1, data

    def command(self, service: str) -> bytes:
        """service 例如 'exec:ls' / 'shell:echo hi' (不要结尾的 \\0)"""
        lid = self._next
        self._next += 1
        self._send(A_OPEN, lid, 0, service.encode() + b"\x00")
        out = b""
        while True:
            cmd, a0, a1, data = self._recv()
            if cmd == A_OKAY:
                continue
            if cmd == A_WRTE:
                out += data
                self._send(A_OKAY, lid, a0)
                continue
            if cmd == A_CLSE:
                try:
                    self._send(A_CLSE, lid, a0)
                except Exception:
                    pass
                break
            if cmd == A_CNXN:
                continue
            # unknown -> ignore
        return out

    def close(self):
        try:
            self.s.close()
        except Exception:
            pass


def exec_cmd(cmd: str, host=DEFAULT_HOST, port=DEFAULT_PORT, timeout=20) -> bytes:
    c = AdbSock(host, port, timeout)
    try:
        return c.command("exec:" + cmd)
    finally:
        c.close()


def shell_cmd(cmd: str, host=DEFAULT_HOST, port=DEFAULT_PORT, timeout=20) -> str:
    c = AdbSock(host, port, timeout)
    try:
        return c.command("shell:" + cmd).decode("utf-8", "ignore")
    finally:
        c.close()
