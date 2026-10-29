"""只靠標準函式庫的 RESP2 client，只夠 worker 的探針用。

為什麼不用 valkey／redis-py：探針跑在 worker 自己的容器裡，與 worker 共用同一份 CFS CPU 配額。
worker 忙（OCR／embedding）時整個 cgroup 被節流，探針這個新行程只能分到同組 runnable 執行緒中的一小份。
`import valkey` 要幾百毫秒的 CPU，在節流下實測 1.4～6.9 秒（prod，worker 89 個執行緒、95% 的 CFS 週期被節流），
探針逾時是 10 秒、連續 3 次失敗就 SIGKILL，結果是忙碌中的 worker 被存活探針殺掉、進行中的任務被腰斬。
同樣的 AUTH／SELECT／SMEMBERS 用 socket 直接講 RESP，同一個容器實測 0.19～0.40 秒。
"""

import socket


class RespError(Exception):
    """伺服器回的錯誤（-ERR ...）。"""


class Client:
    def __init__(self, host, port=6379, db=0, password=None, timeout=5.0):
        self._sock = socket.create_connection((host, port), timeout=timeout)
        self._sock.settimeout(timeout)
        self._reader = self._sock.makefile("rb")
        if password:
            self.execute("AUTH", password)
        if db:
            self.execute("SELECT", str(db))

    def execute(self, *args):
        out = [b"*%d\r\n" % len(args)]
        for arg in args:
            data = arg if isinstance(arg, bytes) else str(arg).encode()
            out.append(b"$%d\r\n%s\r\n" % (len(data), data))
        self._sock.sendall(b"".join(out))
        return self._read()

    def _read(self):
        line = self._reader.readline()
        if not line:
            raise ConnectionError("連線被對方關閉")
        kind, rest = line[:1], line[1:-2]
        if kind == b"+":
            return rest.decode()
        if kind == b"-":
            raise RespError(rest.decode())
        if kind == b":":
            return int(rest)
        if kind == b"$":
            size = int(rest)
            if size < 0:
                return None
            return self._reader.read(size + 2)[:-2].decode()
        if kind == b"*":
            count = int(rest)
            return None if count < 0 else [self._read() for _ in range(count)]
        raise ValueError(f"看不懂的 RESP 回應：{line!r}")

    def smembers(self, key):
        return self.execute("SMEMBERS", key) or []

    def zrevrange_with_scores(self, key, start, stop):
        """回傳 [(member, score)]；RESP2 的 WITHSCORES 是攤平的 [member, score, member, score…]。"""
        flat = self.execute("ZREVRANGE", key, start, stop, "WITHSCORES") or []
        return [(flat[i], float(flat[i + 1])) for i in range(0, len(flat) - 1, 2)]

    def close(self):
        self._reader.close()
        self._sock.close()
