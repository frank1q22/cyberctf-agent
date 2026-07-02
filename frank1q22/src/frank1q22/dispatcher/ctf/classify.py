"""Deterministic challenge classification for the initial project phase.

The web auto-probe seeds high-signal hints for HTTP origins. Non-web
challenges (pwn, reverse, crypto, forensics) currently start cold, which are
exactly the categories where autonomous agents are weakest. This module
generalizes the "auto-prompter" idea: from the ``origin`` string alone it
guesses the category and emits one concise opening hint with category-specific
first moves, written to the graph like any other hint.

It is intentionally a pure function over a string so it is cheap and testable.
HTTP/HTTPS origins are deferred to the richer web auto-probe (hint is None).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlparse

CLASSIFY_MARKER = "[classify:v1]"

_CRYPTO_PARAM_RE = re.compile(
    r"(?i)(-----BEGIN|\bRSA\b|\bAES\b|\bECC\b|\bn\s*[=:]\s*\d{20,}|\be\s*[=:]\s*\d+|"
    r"\bc\s*[=:]\s*\d{10,}|ciphertext|modulus)"
)
_HOST_PORT_RE = re.compile(r"^(?:nc\s+)?([A-Za-z0-9_.\-]+)\s*[:\s]\s*(\d{2,5})$")

# extension -> category
_EXT_CATEGORY: dict[str, str] = {
    ".elf": "pwn", ".bin": "pwn", ".so": "pwn", ".o": "pwn",
    ".exe": "rev", ".dll": "rev", ".apk": "rev", ".jar": "rev",
    ".pyc": "rev", ".class": "rev", ".wasm": "rev",
    ".py": "rev", ".js": "rev", ".c": "rev", ".cpp": "rev",
    ".go": "rev", ".rs": "rev", ".java": "rev",
    ".sage": "crypto",
    ".pcap": "forensics", ".pcapng": "forensics", ".cap": "forensics",
    ".zip": "forensics", ".tar": "forensics", ".gz": "forensics",
    ".7z": "forensics", ".rar": "forensics", ".img": "forensics",
    ".jpg": "forensics", ".jpeg": "forensics", ".png": "forensics",
    ".gif": "forensics", ".bmp": "forensics", ".wav": "forensics",
    ".mp3": "forensics", ".pdf": "forensics", ".docx": "forensics",
}

_HINTS: dict[str, str] = {
    "pwn": (
        "疑似 Pwn/二进制利用：先用 file/checksec 识别架构与保护(NX/Canary/PIE/RELRO)，"
        "用 strings 和反编译(Ghidra/objdump)定位危险函数(gets/read/scanf/printf)；"
        "用 pwntools 复现崩溃、求偏移，再据保护构造 ROP/ret2libc 或格式化字符串泄漏，"
        "最后验证拿到 shell 或读出 flag。把异常崩溃/泄漏当作正向信号记录。"
    ),
    "rev": (
        "疑似逆向：先 file 识别文件类型与是否加壳；用 Ghidra/IDA/objdump 静态定位校验逻辑"
        "(strcmp/关键跳转/算法常量)，或用 gdb 动态跟踪输入处理；必要时写求解脚本或用 angr 符号执行，"
        "还原并验证生成的 flag。"
    ),
    "crypto": (
        "疑似密码学：先提取全部参数(n/e/c、曲线、密文/IV/nonce、公钥)，识别算法与弱点"
        "(小 e/共模/Wiener/Hastad/弱 LCG/IV 复用/padding oracle)；用 sage/python 建模并在小样例验证思路，"
        "再对真实参数求解，最后还原 flag。"
    ),
    "forensics": (
        "疑似取证/隐写：先保留原始文件，用 file/binwalk/exiftool 识别封装与元数据；"
        "用 binwalk/foremost 提取内嵌数据，按类型深挖(图片→zsteg/steghide/stegsolve；"
        "流量→wireshark/tshark 追踪会话；磁盘/内存→volatility)，重建数据并定位 flag。"
    ),
    "service": (
        "疑似网络服务：先用 nc 连接观察 banner 与交互，再用 curl 判断是否为 HTTP；"
        "若是协议服务则逆向其交互协议，若是 pwn 服务则按二进制利用流程推进，并保留所有异常响应。"
    ),
    "misc": (
        "题型未能自动判定：先用 file/strings 识别 origin 的真实类型，枚举可见入口与线索，"
        "按证据归类到 web/pwn/rev/crypto/forensics 之后再深入，不要凭猜测下结论。"
    ),
}


@dataclass(slots=True)
class ClassifyResult:
    category: str
    hint: str | None


def classify_challenge(origin: str) -> ClassifyResult:
    text = (origin or "").strip()
    if not text:
        return ClassifyResult("misc", _marked(_HINTS["misc"]))

    # Explicit HTTP(S) is handled by the richer web auto-probe; do not duplicate.
    parsed = urlparse(text)
    if parsed.scheme in {"http", "https"} and parsed.netloc:
        return ClassifyResult("web", None)

    # File extensions take priority over the bare-domain heuristic so that
    # names like vuln.elf / task.sage are not mistaken for domains.
    category = _detect_extension_category(text)
    if category is not None:
        return ClassifyResult(category, _marked(_HINTS[category]))

    if _CRYPTO_PARAM_RE.search(text):
        return ClassifyResult("crypto", _marked(_HINTS["crypto"]))

    if _HOST_PORT_RE.match(text):
        return ClassifyResult("service", _marked(_HINTS["service"]))

    if text.startswith("www.") or re.match(r"^[A-Za-z0-9.\-]+\.[A-Za-z]{2,}(/|$)", text):
        return ClassifyResult("web", None)

    return ClassifyResult("misc", _marked(_HINTS["misc"]))


def _detect_extension_category(text: str) -> str | None:
    # Inspect every whitespace-separated token so multi-file origins still match.
    for token in re.split(r"[\s,]+", text):
        match = re.search(r"(\.[A-Za-z0-9]{1,6})(?:[)\]'\"]*)$", token)
        if not match:
            continue
        category = _EXT_CATEGORY.get(match.group(1).lower())
        if category is not None:
            return category
    return None


def _marked(hint: str) -> str:
    return f"{CLASSIFY_MARKER} {hint}"
