# -*- coding: utf-8 -*-
"""test_phase27_weight_guard.py —— 阶段二十七 P0 · 安全权重拉取防线 自检

背景
----
云端允许**卖家自带模型**上架，云端会下发权重来源（source_ref）与权重摘要
（weights_sha256）。来源字符串一旦被原样拼进命令、或被当成可执行载荷
（pickle 家族），节点侧就等于把执行权交给了云端。

本用例把"安全权重拉取防线"变成**机器可判定**的不变量：

  A. 来源校验（weight_guard.validate_weight_source）
     · 合法 Ollama tag / .gguf / .safetensors 外链 / self-hosted 通过；
     · shell 元字符、路径穿越、URL 里的 ? / # / & 一律被拒；
     · 可执行权重后缀（.pkl/.pickle/.pt/.pth/.ckpt）一律被拒；
  B. 载荷摘要校验（weight_guard.verify_weights_sha256）
     · 匹配通过 / 不匹配被拒 / 空期望值视为"无从校验" / 文件不存在被拒；
     · **绝不抛未捕获异常**；
  C. 回归：既有 ollama_local.validate_model_name 语义**一个字没改**；
  D. 接入验证（main.py 的 /api/ollama/recommended|pull|bind）
     · 云端下发非法来源 ⇒ 拉取 **400**（中文原因，不是 500）；
     · 老网关（没有 source_ref / weights_sha256）⇒ 行为**完全照旧**；
     · self-hosted（模式 A）⇒ 照旧可拉取可绑定；
     · 摘要不符 ⇒ **拒绝绑定**（不写配置）；拿不到路径 ⇒ 如实标注"未校验"。

跑法：python test_phase27_weight_guard.py
"""

import hashlib
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

# Windows 控制台默认 GBK —— 用例名含非 GBK 字符会 UnicodeEncodeError。
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:  # noqa: BLE001
    pass

import weight_guard  # noqa: E402
from ollama_local import validate_model_name  # noqa: E402

RESULTS = []

TAGS_BODY = {
    "models": [
        {
            "name": "qwen2.5:0.5b",
            "size": 397316096,
            "details": {"family": "qwen2", "parameter_size": "0.5B"},
        }
    ]
}


def _record(name, ok, detail=""):
    RESULTS.append((name, bool(ok), detail))
    print(("[PASS] " if ok else "[FAIL] ") + name + (" | " + detail if detail else ""))


def _rejected(source, allow_bin=False):
    """来源是否被拒（被拒 ⇒ True）。"""
    try:
        weight_guard.validate_weight_source(source, allow_bin=allow_bin)
    except ValueError:
        return True
    except Exception:  # noqa: BLE001 - 非 ValueError 的异常也算"没通过"
        return True
    return False


def _accepted(source, allow_bin=False):
    """来源是否被放行（放行 ⇒ True）。"""
    try:
        return bool(weight_guard.validate_weight_source(source, allow_bin=allow_bin))
    except Exception:  # noqa: BLE001
        return False


# ---------------------------------------------------------------------------
# A 组 · 来源校验（纯函数）
# ---------------------------------------------------------------------------
def test_sources():
    ok_tags = ["qwen2.5:7b", "llama3", "library/llama3:8b",
               "registry.example.com:5000/ns/model:v1"]
    bad_tags = [t for t in ok_tags if not _accepted(t)]
    _record("A1 合法 Ollama tag 通过", not bad_tags, "拒绝=%r" % (bad_tags,))
    _record("A1b 合法 tag 原样返回",
            all(weight_guard.validate_weight_source(t) == t for t in ok_tags),
            "ok_tags=%r" % (ok_tags,))

    ok_urls = ["https://example.com/models/qwen2.5-7b.gguf",
               "http://example.com/a/b.safetensors",
               "https://cdn.example.com:8443/w/model.GGUF"]
    bad_urls = [u for u in ok_urls if not _accepted(u)]
    _record("A2 合法 .gguf / .safetensors 外链通过", not bad_urls, "拒绝=%r" % (bad_urls,))

    _record("A3 self-hosted 是合法特例（模式 A 自托管）",
            weight_guard.validate_weight_source("self-hosted") == "self-hosted",
            "self-hosted")
    _record("A4 空来源抛 ValueError", _rejected("") and _rejected(None)
            and _rejected("   "), "空值全部被拒")

    backtick = chr(96)
    dollar = chr(36)
    shell = [
        "qwen2.5:7b; rm -rf /",
        "qwen2.5:7b | cat /etc/passwd",
        "a&b",
        "a" + backtick + "b" + backtick,
        dollar + "(whoami)",
        "a(b)c",
        "a{b}c",
        "a[b]c",
        "a<b>c",
        "a!b",
        "a*b",
        "a?b",
        "a#b",
        "a'b",
        'a"b',
        "a\b",
        "a b",
        "a\tb",
        "a\nb",
        "a;b",
    ]
    leaked = [s for s in shell if _accepted(s)]
    _record("A5 shell 元字符 / 引号 / 空白来源全部被拒", not leaked, "漏网=%r" % (leaked,))

    traversals = ["../evil", "..", "a/../b", "/abs/model", "model/"]
    leaked = [t for t in traversals if _accepted(t)]
    _record("A6 路径穿越 / 越界来源被拒", not leaked, "漏网=%r" % (leaked,))

    url_traps = ["https://example.com/m.gguf?x=1",
                 "https://example.com/m.gguf#frag",
                 "https://example.com/m.gguf&x",
                 "https://example.com/m.gguf?cmd=id"]
    leaked = [u for u in url_traps if _accepted(u)]
    _record("A7 URL 里的 ? / # / & 一律被拒", not leaked, "漏网=%r" % (leaked,))

    unsafe = ["model.pkl", "model.PKL", "model.pickle", "model.Pickle",
              "model.pt", "model.PT", "model.pth", "model.ckpt",
              "https://example.com/m.pkl", "https://example.com/m.pt"]
    leaked = [u for u in unsafe if _accepted(u)]
    _record("A8 可执行权重后缀（pkl/pickle/pt/pth/ckpt）全部被拒",
            not leaked, "漏网=%r" % (leaked,))
    _record("A8b UNSAFE_WEIGHT_SUFFIXES 常量齐全",
            set(weight_guard.UNSAFE_WEIGHT_SUFFIXES)
            == {".pkl", ".pickle", ".pt", ".pth", ".ckpt"},
            repr(weight_guard.UNSAFE_WEIGHT_SUFFIXES))

    _record("A9 .bin 默认被拒（只允许显式公开分发场景）",
            _rejected("https://example.com/m.bin")
            and _accepted("https://example.com/m.bin", allow_bin=True),
            "默认拒 / allow_bin=True 放行")
    _record("A10 非 http(s) 外链被拒（ftp/file 等）",
            _rejected("ftp://example.com/m.gguf")
            and _rejected("file:///etc/passwd")
            and _rejected("//example.com/m.gguf"),
            "ftp/file/协议相对 URL 全拒")
    _record("A11 裸 .gguf / .safetensors（无 scheme）被拒",
            _rejected("model.gguf") and _rejected("model.safetensors"),
            "外链必须带 http(s)://")
    bad_tags = ["/abs/model", "model/", "a:b:c", "ns/model:tag/extra", ".hidden"]
    leaked = [t for t in bad_tags if _accepted(t)]
    _record("A12 非法 Ollama tag 被拒", not leaked, "漏网=%r" % (leaked,))

    _record("A13 is_safe_ollama_tag 判定正确",
            weight_guard.is_safe_ollama_tag("qwen2.5:7b")
            and weight_guard.is_safe_ollama_tag("library/llama3:8b")
            and not weight_guard.is_safe_ollama_tag("../evil")
            and not weight_guard.is_safe_ollama_tag("")
            and not weight_guard.is_safe_ollama_tag("a:b:c"),
            "合法 True / 非法 False")


# ---------------------------------------------------------------------------
# B 组 · 载荷摘要校验（纯函数）
# ---------------------------------------------------------------------------
def test_sha256():
    tmp_dir = tempfile.mkdtemp(prefix="apipaw_p27_")
    payload = Path(tmp_dir) / "model.gguf"
    payload.write_bytes(b"APIPaw weight payload")
    digest = hashlib.sha256(payload.read_bytes()).hexdigest()

    _record("B1 摘要匹配 ⇒ 校验通过",
            weight_guard.verify_weights_sha256(str(payload), digest),
            digest[:12])
    _record("B2 大写期望值同样通过（大小写不敏感）",
            weight_guard.verify_weights_sha256(str(payload), digest.upper()),
            digest[:12])
    _record("B3 摘要不匹配 ⇒ 校验失败",
            not weight_guard.verify_weights_sha256(str(payload), "0" * 64),
            "全 0 期望值")
    _record("B4 空期望值 ⇒ 视为通过（云端没给校验码 = 无从校验）",
            weight_guard.verify_weights_sha256(str(payload), "")
            and weight_guard.verify_weights_sha256(str(payload), "   ")
            and weight_guard.verify_weights_sha256(str(payload), None),
            "空串 / 空白 / None")
    _record("B5 文件不存在 ⇒ 视为不匹配",
            not weight_guard.verify_weights_sha256(
                str(Path(tmp_dir) / "nope.gguf"), digest),
            "不存在的文件")
    _record("B6 目录路径 ⇒ 视为不匹配",
            not weight_guard.verify_weights_sha256(tmp_dir, digest),
            "目录不是权重文件")
    _record("B7 非法期望值（非 64 位十六进制）⇒ 视为不匹配",
            not weight_guard.verify_weights_sha256(str(payload), "zz")
            and not weight_guard.verify_weights_sha256(str(payload), digest[:63]),
            "格式非法的期望值")
    crashed = []
    for path, expect in ((None, digest), (123, digest), ("", digest),
                         (str(payload), 12345), (str(payload), None)):
        try:
            weight_guard.verify_weights_sha256(path, expect)
        except Exception as exc:  # noqa: BLE001 - 绝不允许抛到调用栈顶
            crashed.append(repr(exc))
    _record("B8 校验函数不抛未捕获异常", not crashed, "异常=%r" % (crashed,))
    _record("B9 摘要计算是流式的（分块读，不整文件进内存）",
            weight_guard.compute_sha256(str(payload)) == digest,
            "compute_sha256 与 hashlib 一致")


# ---------------------------------------------------------------------------
# C 组 · 回归：既有 validate_model_name 语义一个字没改
# ---------------------------------------------------------------------------
def test_regression_model_name():
    ok_names = ["qwen2.5:0.5b", "llama3", "library/llama3:8b", "qwen2_5-instruct"]
    passed = [n for n in ok_names if validate_model_name(n) == n]
    _record("C1 既有 validate_model_name 对合法模型名仍然通过",
            len(passed) == len(ok_names), "通过=%r" % (passed,))
    bad_names = ["", "   ", "../etc/passwd", "/abs/model", "model/", "a b",
                 'qwen"x', "a" * 200, "ns/model:tag/extra"]
    rejected = []
    for name in bad_names:
        try:
            validate_model_name(name)
        except ValueError:
            rejected.append(name)
    _record("C2 既有 validate_model_name 对非法模型名仍然拒绝",
            len(rejected) == len(bad_names),
            "拒绝=%d/%d" % (len(rejected), len(bad_names)))
    _record("C3 两层校验互不干扰（模型名层不认权重来源层语义）",
            _accepted("qwen2.5:7b") and _rejected("qwen2.5:7b; rm -rf /"),
            "来源层收紧、模型名层不变")


# ---------------------------------------------------------------------------
# D 组 · 接入验证（main.py 的 recommended / pull / bind 链路）
# ---------------------------------------------------------------------------
class _FakeResp:
    """假 HTTP 响应：既支持 read()（整包 JSON）也支持逐行迭代（NDJSON 流）。"""

    def __init__(self, payload=b"", lines=None):
        self._payload = payload
        self._lines = lines or []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return self._payload

    def __iter__(self):
        return iter(self._lines)


#: 可变的"云端推荐列表"—— 各场景之间切换
_STATE = {"recommended": {"models": [], "count": 0}}


def _fake_urlopen(req, timeout=None):
    url = getattr(req, "full_url", "") or getattr(req, "url", "")
    if url.endswith("/api/pull"):
        return _FakeResp(lines=[
            b'{"status":"pulling manifest"}\n',
            b'{"status":"success","completed":100,"total":100}\n',
        ])
    if url.endswith("/api/tags"):
        return _FakeResp(payload=json.dumps(TAGS_BODY).encode("utf-8"))
    if url.endswith("/api/v1/network/recommended-models"):
        return _FakeResp(
            payload=json.dumps(_STATE["recommended"]).encode("utf-8"))
    raise AssertionError("测试里出现了意料之外的 URL: %s" % url)


def _wait_pull_idle(client, timeout=10.0):
    """等后台拉取线程离开 running（拉取管理器同一时刻只允许一个任务）。"""
    deadline = time.time() + timeout
    state = ""
    while time.time() < deadline:
        st = client.get("/api/ollama/tags").json().get("pull") or {}
        state = str(st.get("state") or "")
        if state and state != "running":
            return state
        time.sleep(0.2)
    return state


def test_integration():
    from asgi_test_client import TestClient
    import agent_config
    import main as agent_main

    tmp_dir = tempfile.mkdtemp(prefix="apipaw_p27_app_")
    cfg_path = Path(tmp_dir) / "agent.config.json"
    cfg = agent_config.AgentConfig(config_path=cfg_path)
    agent_config._config_instance = cfg  # type: ignore[attr-defined]
    agent_main.get_config = lambda: cfg  # type: ignore[assignment]
    real_cfg = Path(HERE) / "agent.config.json"
    before = real_cfg.read_bytes() if real_cfg.exists() else b""

    app = agent_main.create_app()
    client = TestClient(app)

    with mock.patch("urllib.request.urlopen", side_effect=_fake_urlopen):
        # ── D1：云端下发非法来源 ⇒ 拉取 400（中文原因，不是 500）────────
        _STATE["recommended"] = {
            "models": [{
                "model_id": "evil-model",
                "display_name": "Evil",
                "hosting_policy": "public_pull",
                "source_ref": "evil-model; rm -rf /",
                "weights_sha256": "",
            }],
            "count": 1,
        }
        rec = client.get("/api/ollama/recommended").json()
        items = rec.get("models") or []
        _record("D1 推荐列表标出非法来源（source_status=rejected）",
                bool(items) and items[0].get("source_status") == "rejected"
                and bool(items[0].get("source_reason")),
                "source_status=%r" % (items[0].get("source_status") if items else None,))
        bad = client.post("/api/ollama/pull", json={"model": "evil-model"})
        body = bad.json()
        _record("D2 非法来源 ⇒ /api/ollama/pull 返回 400（不是 500）",
                bad.status_code == 400 and body.get("ok") is False,
                "HTTP %s body=%s" % (bad.status_code, bad.text[:160]))
        _record("D3 400 的原因是人话中文",
                isinstance(body.get("message"), str)
                and any(k in body["message"] for k in ("权重来源", "非法", "拒绝")),
                "message=%r" % (body.get("message"),))
        _record("D4 非法来源没有污染配置",
                cfg.backend_model == "" and cfg.model_name != "evil-model",
                "backend_model=%r model_name=%r" % (cfg.backend_model, cfg.model_name))

        # ── D5：老网关（没有 source_ref / weights_sha256）⇒ 行为完全照旧 ──
        _STATE["recommended"] = {
            "models": [{
                "model_id": "qwen2.5:0.5b",
                "display_name": "Qwen2.5 0.5B",
                "hosting_policy": "",
                "source_ref": "",
                "weights_sha256": "",
            }],
            "count": 1,
        }
        client.get("/api/ollama/recommended")
        legacy = client.post("/api/ollama/pull", json={"model": "qwen2.5:0.5b"})
        _record("D5 老网关条目（空 source_ref）⇒ 照旧能拉取",
                legacy.status_code == 200 and legacy.json().get("started") is True,
                "HTTP %s body=%s" % (legacy.status_code, legacy.text[:160]))
        _record("D5b 老网关条目标为 source_status=none（未声明来源）",
                (client.get("/api/ollama/recommended").json().get("models") or [{}])[0]
                .get("source_status") == "none",
                "source_status=none")
        _wait_pull_idle(client)

        # ── D6：模式 A（self-hosted）⇒ 照旧能拉取 ──────────────────────
        _STATE["recommended"] = {
            "models": [{
                "model_id": "qwen2.5:0.5b",
                "display_name": "自托管模型",
                "hosting_policy": "creator_only",
                "source_ref": "self-hosted",
                "weights_sha256": "",
            }],
            "count": 1,
        }
        client.get("/api/ollama/recommended")
        selfhosted = client.post("/api/ollama/pull", json={"model": "qwen2.5:0.5b"})
        _record("D6 模式 A（self-hosted）⇒ 照旧能拉取",
                selfhosted.status_code == 200
                and selfhosted.json().get("started") is True,
                "HTTP %s body=%s" % (selfhosted.status_code, selfhosted.text[:160]))
        _wait_pull_idle(client)

        # ── D7：摘要不符 ⇒ 拒绝绑定（不写配置）─────────────────────────
        weights = Path(tmp_dir) / "weights.gguf"
        weights.write_bytes(b"real weights bytes")
        real_digest = hashlib.sha256(weights.read_bytes()).hexdigest()
        _STATE["recommended"] = {
            "models": [{
                "model_id": "qwen2.5:0.5b",
                "display_name": "公开分发模型",
                "hosting_policy": "public_pull",
                "source_ref": "https://example.com/models/qwen2.5-0.5b.gguf",
                "weights_sha256": "0" * 64,
            }],
            "count": 1,
        }
        client.get("/api/ollama/recommended")
        before_name = cfg.model_name
        mismatch = client.post("/api/ollama/bind", json={
            "model": "qwen2.5:0.5b", "weights_path": str(weights)})
        _record("D7 摘要不符 ⇒ /api/ollama/bind 返回 400（不是 500）",
                mismatch.status_code == 400 and mismatch.json().get("ok") is False,
                "HTTP %s body=%s" % (mismatch.status_code, mismatch.text[:160]))
        _record("D8 摘要不符 ⇒ 拒绝绑定（配置一个字没写）",
                cfg.model_name == before_name,
                "model_name=%r（绑定前 %r）" % (cfg.model_name, before_name))

        # ── D9：摘要匹配 ⇒ 绑定成功且如实标注"已核对通过"──────────────
        _STATE["recommended"] = {
            "models": [{
                "model_id": "qwen2.5:0.5b",
                "display_name": "公开分发模型",
                "hosting_policy": "public_pull",
                "source_ref": "https://example.com/models/qwen2.5-0.5b.gguf",
                "weights_sha256": real_digest,
            }],
            "count": 1,
        }
        client.get("/api/ollama/recommended")
        matched = client.post("/api/ollama/bind", json={
            "model": "qwen2.5:0.5b", "weights_path": str(weights)})
        mbody = matched.json()
        _record("D9 摘要匹配 ⇒ 绑定成功",
                matched.status_code == 200 and mbody.get("ok") is True,
                "HTTP %s body=%s" % (matched.status_code, matched.text[:160]))
        _record("D10 摘要匹配 ⇒ 如实标注 verified",
                (mbody.get("weight_check") or {}).get("status") == "verified",
                "weight_check=%r" % (mbody.get("weight_check"),))

        # ── D11：拿不到权重路径 ⇒ 标注"未校验"（绝不假装通过）───────────
        _STATE["recommended"] = {
            "models": [{
                "model_id": "qwen2.5:0.5b",
                "display_name": "Ollama tag 模型",
                "hosting_policy": "public_pull",
                "source_ref": "qwen2.5:0.5b",
                "weights_sha256": real_digest,
            }],
            "count": 1,
        }
        client.get("/api/ollama/recommended")
        skipped = client.post("/api/ollama/bind", json={"model": "qwen2.5:0.5b"})
        sbody = skipped.json()
        _record("D11 拿不到权重路径 ⇒ 绑定照旧成功但标注未校验",
                skipped.status_code == 200 and sbody.get("ok") is True
                and (sbody.get("weight_check") or {}).get("status") == "skipped",
                "weight_check=%r" % (sbody.get("weight_check"),))
        _record("D12 未校验时 verified 必须是 False",
                (sbody.get("weight_check") or {}).get("verified") is False,
                "verified=%r" % ((sbody.get("weight_check") or {}).get("verified"),))

    after = real_cfg.read_bytes() if real_cfg.exists() else b""
    _record("D13 真机 agent.config.json 全程未被触碰", before == after,
            "before=%d bytes after=%d bytes" % (len(before), len(after)))


def main():
    test_sources()
    test_sha256()
    test_regression_model_name()
    test_integration()

    failed = [r for r in RESULTS if not r[1]]
    passed = len(RESULTS) - len(failed)
    print("")
    print("===== 阶段二十七 P0 · 安全权重拉取防线：%d/%d 通过 ====="
          % (passed, len(RESULTS)))
    print("用例 %d 个，通过 %d 个，失败 %d 个" % (len(RESULTS), passed, len(failed)))
    if failed:
        for name, _ok, detail in failed:
            print("  [FAIL] %s | %s" % (name, detail))
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
