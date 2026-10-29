"""LiteLLM 行程啟動時強制 DNS／連線只走 IPv4。

Python 若在 sys.path 上找到 sitecustomize.py 會在 interpreter 啟動時自動
import（site.py），早於 openai SDK／httpx 第一次 getaddrinfo。掛進
PYTHONPATH=/etc/litellm-ipv4，見 deployment.yaml。

叢集 pod 沒有全域 IPv6（只有 fe80）。上游 DNS 含 AAAA 時，getaddrinfo 回
AAAA-only、或客戶端先連 AAAA 卻沒有 IPv6 路由時，openai SDK 丟 Connection
error。LiteLLM 映成 HTTP 500 InternalServerError OpenAIException，
Fallbacks=None → backend classify fail_closed → 使用者卡片「這次無法完成查詢」。

官方 k8s probe 維持 /health/liveliness + /health/readiness（只探 DB），
不要把 readiness 指去 /health?model=default——全域 primary 掛掉時會把
backup 也一起摘掉。不要用 cooldown／靜默 vendor fallback 當這件事的主修法。
"""

import socket

_orig_getaddrinfo = socket.getaddrinfo


def _ipv4_only_getaddrinfo(host, port, family=0, type=0, proto=0, flags=0):
    # family 一律 AF_INET：AAAA 從不進入結果，也不走「先 AAAA 再 fallback」。
    return _orig_getaddrinfo(host, port, socket.AF_INET, type, proto, flags)


if not getattr(_orig_getaddrinfo, "_chepb_force_ipv4", False):
    _ipv4_only_getaddrinfo._chepb_force_ipv4 = True
    socket.getaddrinfo = _ipv4_only_getaddrinfo
