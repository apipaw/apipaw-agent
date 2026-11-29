"""
weight_guard.py —— 阶段二十七 P0 · 安全权重拉取防线

背景
----
云端允许**卖家自带模型**上架，卖家声明的权重来源（``source_ref``）可能是：

- ``self-hosted`` —— 权重只在卖家自己机器上（模式 A · 自托管）；
- 一个 Ollama tag（``qwen2.5:7b``）；
- 一个 ``.gguf`` / ``.safetensors`` 外链（模式 B · 公开分发）。

风险在于：来源字符串一旦被**原样**塞进 shell 命令、或被当成可执行载荷
（pickle 家族 ``.pkl/.pickle/.pt/.pth/.ckpt`` 加载即执行任意代码），
就等于把节点侧的执行权交给了云端。

因此这里加一层**与模型名校验（``ollama_local.validate_model_name``）完全
独立**的防线：

1. :func:`validate_weight_source` —— 校验「来源」字符串本身；
2. :func:`verify_weights_sha256` —— 校验「载荷」是否真的匹配云端给的摘要。

设计约束
--------
- **纯函数**：不联网、不读配置、不碰文件系统以外的东西 ⇒ 单测零依赖；
- **不做"聪明"的事**：只按白名单放行，认不出来的一律拒；
- **不吞异常**：本模块对外抛 :class:`ValueError`（调用方负责转成 400），
  摘要校验这种"要么对要么错"的场景则返回 ``bool``，绝不把异常带上去。
"""

from __future__ import annotations

import hashlib
import os
import re
from typing import Any, Optional, Tuple

#: 明确禁止的可执行权重后缀（pickle 家族 —— 反序列化即执行任意代码）。
#: 大小写不敏感（``.PKL`` 与 ``.pkl`` 一样危险）。
UNSAFE_WEIGHT_SUFFIXES = (
    ".pkl",
    ".pickle",
    ".pt",
    ".pth",
    ".ckpt",
)

#: 公开分发场景允许的权重后缀（纯数据格式，不含可执行语义）。
PUBLIC_WEIGHT_SUFFIXES = (
    ".gguf",
    ".safetensors",
)

#: ``.bin`` 只在**显式允许的公开分发场景**（``hosting_policy == "public_pull"``）
#: 且来源是 http(s) 外链时才放行 —— 有些模型确实就是 ``.bin``。
BIN_WEIGHT_SUFFIX = ".bin"

#: 自托管来源（模式 A）：权重不出卖家机器 ⇒ 合法且无需校验摘要。
SELF_HOSTED_SOURCE = "self-hosted"

#: 来源字符串的**字符白名单**：只允许这些字符出现在来源里。
#: 白名单之外的一切（含 shell 元字符 ``; | & $ ` ( ) { } [ ] < > ! * ? #``、
#: 引号、反斜杠、空白、换行）一律拒绝 —— 来源字符串**永远不进 shell**。
SAFE_SOURCE_CHARS = frozenset(
    "abcdefghijklmnopqrstuvwxyz"
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    "0123456789"
    "._:/@~+=,%-"
)

#: 来源字符串长度上限（超长必是异常输入）
MAX_SOURCE_LENGTH = 512

#: Ollama tag 的名字段：``名字`` 或 ``仓库主机[:端口]/名字/子目录`` 形态
_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]{0,127}$")
#: 仓库主机（可带端口），只在"多段路径"的首段出现
_HOST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.\-]{0,127}(?::[0-9]{1,5})?$")
#: 标签段：``名字:标签`` 里的标签
_TAG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-]{0,63}$")

#: 外链权重 URL：``http(s)://主机[:端口][/路径]``
#: —— 主机与路径都只用安全字符，``@`` / ``%`` / ``~`` / ``+`` / ``=`` / ``,``
#: 一律不认（它们在 URL 里有 userinfo / 编码 / 矩阵参数等歧义语义）。
_URL_RE = re.compile(
    r"^https?://[A-Za-z0-9.\-]+(?::[0-9]{1,5})?(?:/[A-Za-z0-9._\-/]*)?$"
)

#: 合法 SHA-256（64 位小写十六进制）
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

#: 计算摘要时的分块大小（1 MiB）—— 大权重文件**不得**一次性读进内存
_CHUNK_SIZE = 1024 * 1024


def _bad_char_detail(text: str) -> str:
    """返回第一个非法字符的可读描述（用于报错文案）。"""
    for ch in text:
        if ch not in SAFE_SOURCE_CHARS:
            if ch == " ":
                return "空格"
            if ch in "\r\n\t":
                return "空白/换行"
            return repr(ch)
    return ""


def _split_source_tag(text: str) -> Tuple[str, str]:
    """把 ``名字[:标签]`` 拆开。

    标签取**最后一个** ``:`` 之后、且**不含 ``/``** 的那一段 ——
    这样 ``registry.example.com:5000/ns/model:v1`` 能正确拆成
    ``registry.example.com:5000/ns/model`` + ``v1``，
    而 ``ns/model:tag/extra`` 不会被误拆（拆了标签段就含 ``/`` ⇒ 不是标签）。
    """
    idx = text.rfind(":")
    if idx > 0 and "/" not in text[idx + 1:]:
        return text[:idx], text[idx + 1:]
    return text, ""


def _is_safe_source_base(base: str) -> bool:
    """判断 Ollama tag 的**名字段**是否合法。

    - 非空、长度 ≤ 160、不含 ``..``；
    - 不能以 ``/`` 开头或结尾；
    - 单段：只允许字母数字与 ``. _ -``；
    - 多段（命名空间 / 仓库主机）：首段可带 ``:端口``（仓库主机），
      其余每段只允许字母数字与 ``. _ -``。
    """
    if not base or len(base) > 160:
        return False
    if ".." in base:
        return False
    if base.startswith("/") or base.endswith("/"):
        return False
    segments = base.split("/")
    for index, segment in enumerate(segments):
        if index == 0 and len(segments) > 1:
            if not _HOST_RE.match(segment):
                return False
            continue
        if not _NAME_RE.match(segment):
            return False
    return True


def is_safe_ollama_tag(name: Any) -> bool:
    """判断 ``name`` 是否是**合法**的 Ollama tag（不抛异常版）。

    规则：

    - 非空、长度 ≤ 160；
    - 不含 ``..``（路径穿越）；
    - 不能以 ``/`` 开头或结尾；
    - 名字段只允许字母数字与 ``. _ -``（多段时首段可以是 ``仓库主机:端口``）；
    - ``:标签`` 段只允许字母数字与 ``. _ -``（且非空）。

    ⚠️ 这是**来源层**的判定，与 :func:`ollama_local.validate_model_name`
    （模型名层）语义相近但**互不影响** —— 本函数不抛异常，只给结论。
    """
    text = str(name or "").strip()
    if not text or len(text) > 160:
        return False
    base, tag = _split_source_tag(text)
    if not _is_safe_source_base(base):
        return False
    if tag and not _TAG_RE.match(tag):
        return False
    return True


def _url_path(text: str) -> str:
    """取出 URL 的路径部分（不含主机）。"""
    rest = text.split("://", 1)[1]
    if "/" not in rest:
        return ""
    return rest.split("/", 1)[1]


def validate_weight_source(source: Any, allow_bin: bool = False) -> str:
    """校验权重来源合法性，返回**规范化**后的来源；不合法抛 :class:`ValueError`。

    规则（阶段二十七 P0）：

    - 空值 ⇒ 抛错（调用方按"没给来源"处理）；
    - ``self-hosted`` ⇒ 合法特例（自托管，权重不出机器）；
    - 字符白名单：只允许 ``A-Za-z0-9._:/@~+=,%-`` —— shell 元字符、引号、
      反斜杠、空白一律拒绝（URL 里的 ``?`` / ``#`` / ``&`` 同样拒绝，
      它们能被用来拼命令参数）；
    - 禁止可执行权重后缀（:data:`UNSAFE_WEIGHT_SUFFIXES`）；
    - 只接受两种形态：
      ① Ollama tag（``name`` 或 ``name:tag``，可含 ``/`` 命名空间）；
      ② ``http(s)://`` 外链，且路径必须以 ``.gguf`` / ``.safetensors`` 结尾
      （``.bin`` 仅在 ``allow_bin=True`` 时放行）；
      ③ ``self-hosted``（自托管）。

    :param source: 云端下发的来源字符串（任何类型都吃得下，``None`` 视为空）。
    :param allow_bin: 是否允许 ``.bin`` 外链（调用方按
        ``hosting_policy == "public_pull"`` 传 ``True``）。
    :raises ValueError: 来源非法。
    """
    text = str(source or "").strip()
    if not text:
        raise ValueError("权重来源为空")
    if len(text) > MAX_SOURCE_LENGTH:
        raise ValueError("权重来源过长（上限 %d 字符）" % MAX_SOURCE_LENGTH)
    if text.lower() == SELF_HOSTED_SOURCE:
        return SELF_HOSTED_SOURCE

    detail = _bad_char_detail(text)
    if detail:
        raise ValueError("权重来源含非法字符（%s）" % detail)
    if ".." in text:
        raise ValueError("权重来源非法：不允许出现 '..'")
    if text.startswith("/") or text.endswith("/"):
        raise ValueError("权重来源非法：不能以 '/' 开头或结尾")

    lower = text.lower()
    for suffix in UNSAFE_WEIGHT_SUFFIXES:
        if lower.endswith(suffix):
            raise ValueError(
                "权重来源非法：禁止可执行权重格式 %s（加载即执行任意代码）"
                % suffix)

    if lower.startswith("http://") or lower.startswith("https://"):
        # ── 形态 ②：公开分发外链 ──
        if not _URL_RE.match(text):
            raise ValueError("权重 URL 非法：只允许 http/https + 主机 + 路径")
        path = _url_path(text)
        if not path:
            raise ValueError("权重 URL 非法：缺少文件路径")
        if path.lower().endswith(BIN_WEIGHT_SUFFIX):
            if not allow_bin:
                raise ValueError(
                    "权重来源非法：.bin 只允许出现在公开分发（public_pull）的外链")
        elif not path.lower().endswith(PUBLIC_WEIGHT_SUFFIXES):
            raise ValueError(
                "权重 URL 非法：只允许 %s 外链"
                % " / ".join(PUBLIC_WEIGHT_SUFFIXES))
        return text

    # ── 形态 ①：Ollama tag ──
    if lower.endswith(PUBLIC_WEIGHT_SUFFIXES) or lower.endswith(BIN_WEIGHT_SUFFIX):
        raise ValueError(
            "权重来源非法：外链权重必须以 http:// 或 https:// 开头")
    if not is_safe_ollama_tag(text):
        raise ValueError("权重来源非法：不是合法的 Ollama tag")
    return text


def compute_sha256(payload_path: str) -> Optional[str]:
    """流式计算文件的 SHA-256（小写十六进制）；失败返回 ``None``。

    ⚠️ 分块读（1 MiB 一块）—— 权重动辄几 GB，**绝不能**一次性读进内存。
    """
    path = str(payload_path or "").strip()
    if not path:
        return None
    digest = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            while True:
                chunk = fh.read(_CHUNK_SIZE)
                if not chunk:
                    break
                digest.update(chunk)
    except Exception:  # noqa: BLE001 - 读不了就当"没有摘要"
        return None
    return digest.hexdigest()


def verify_weights_sha256(payload_path: str, expected: str) -> bool:
    """校验权重文件的 SHA-256 是否等于云端下发的 ``expected``。

    - ``expected`` 为空 ⇒ 返回 ``True``（云端没给校验码 ⇒ 无从校验，
      **不算失败**；调用方负责在响应里如实标注"未校验"）；
    - 文件不存在 / 读失败 ⇒ 返回 ``False``；
    - 大小写不敏感比较；
    - **本函数绝不抛异常到调用栈顶**（一切失败都归一到 ``False``）。
    """
    try:
        want = str(expected or "").strip().lower()
        if not want:
            return True
        if not _SHA256_RE.match(want):
            return False
        actual = compute_sha256(payload_path)
        if not actual:
            return False
        return actual == want
    except Exception:  # noqa: BLE001 - 校验失败就是"不通过"，不许炸调用栈
        return False


__all__ = [
    "UNSAFE_WEIGHT_SUFFIXES",
    "PUBLIC_WEIGHT_SUFFIXES",
    "BIN_WEIGHT_SUFFIX",
    "SELF_HOSTED_SOURCE",
    "SAFE_SOURCE_CHARS",
    "MAX_SOURCE_LENGTH",
    "is_safe_ollama_tag",
    "validate_weight_source",
    "compute_sha256",
    "verify_weights_sha256",
]
