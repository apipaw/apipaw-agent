"""
web_ui.py — 本地配置面板（单文件 HTML）

设计目标：让完全不懂 JSON 的小白用户也能在浏览器里完成节点绑定，
不需要手动编辑 ``agent.config.json``。

约束：
- **单文件、零外部依赖**：不引 CDN、不引框架、不引构建流 —— 离线可用、
  安装包体积不增加（面板直接内联进本地 HTTP 响应）。
- 只与本机 127.0.0.1 的 Agent 通信，绝不外呼。

页面交互：
1. 载入时 ``GET /api/status`` 预填 Node ID、显示当前密钥是否已配置；
2. 提交时 ``POST /api/bind`` 写入配置并触发隧道平滑重连；
3. 提交后轮询 ``/api/status`` 刷新"云端连接"指示灯。
"""

from __future__ import annotations

from agent_config import AGENT_VERSION

UI_HTML = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>APIPaw 节点绑定</title>
<style>
  :root {
    --bg: #05070f;
    --bg-soft: #0a0f1d;
    --card: rgba(13, 20, 36, 0.92);
    --line: rgba(90, 180, 255, 0.16);
    --cyan: #35e0ff;
    --cyan-dim: rgba(53, 224, 255, 0.55);
    --violet: #8b7bff;
    --text: #e6f1ff;
    --muted: #8fa3c0;
    --ok: #35f0a0;
    --err: #ff5470;
  }

  * { box-sizing: border-box; }

  /* v1.0.19（真机 Bug A）：页面必须能滚动。
     旧写法把 html/body 的高度钉死成视口高度，并让 body 垂直居中：
     卡片总高（阶段十三~二十新增的 Mesh / Ollama / 黄金记忆区块）一旦超过
     视口高度，flex 居中会把卡片上半部分顶到**视口之外的负坐标**，
     滚动条拉到最顶也看不见 —— 于是标题、Node ID / Node Secret 输入框和
     「绑定节点」按钮全部消失，用户以为页面坏了。
     现在：内容矮时仍水平居中（.wrap 的 margin:auto），内容高时从顶部开始
     排版并让页面正常滚动，**任何分辨率下打开第一眼就是顶部**。 */
  html { min-height: 100%; }

  body {
    margin: 0;
    display: flex;
    align-items: flex-start;
    justify-content: center;
    padding: 32px 16px;
    min-height: 100vh;
    overflow-y: auto;
    background:
      radial-gradient(900px 600px at 15% -10%, rgba(53, 224, 255, 0.14), transparent 60%),
      radial-gradient(800px 520px at 100% 110%, rgba(139, 123, 255, 0.16), transparent 60%),
      var(--bg);
    color: var(--text);
    font-family: "Segoe UI", "Microsoft YaHei", -apple-system, BlinkMacSystemFont, sans-serif;
    -webkit-font-smoothing: antialiased;
  }

  /* 网格底纹 */
  body::before {
    content: "";
    position: fixed;
    inset: 0;
    background-image:
      linear-gradient(rgba(53, 224, 255, 0.045) 1px, transparent 1px),
      linear-gradient(90deg, rgba(53, 224, 255, 0.045) 1px, transparent 1px);
    background-size: 44px 44px;
    mask-image: radial-gradient(circle at 50% 40%, #000 0%, transparent 78%);
    pointer-events: none;
  }

  .wrap {
    position: relative;
    width: 100%;
    max-width: 460px;
    margin: 0 auto;          /* 内容矮时保持水平居中 */
    animation: rise 0.5s ease both;
  }

  @keyframes rise {
    from { opacity: 0; transform: translateY(14px); }
    to   { opacity: 1; transform: none; }
  }

  .panel {
    position: relative;
    padding: 34px 32px 28px;
    border: 1px solid var(--line);
    border-radius: 18px;
    background: var(--card);
    backdrop-filter: blur(14px);
    box-shadow:
      0 0 0 1px rgba(53, 224, 255, 0.05),
      0 24px 70px rgba(0, 0, 0, 0.55),
      inset 0 1px 0 rgba(255, 255, 255, 0.05);
  }

  .panel::after {
    content: "";
    position: absolute;
    inset: -1px;
    border-radius: 18px;
    padding: 1px;
    background: linear-gradient(140deg, var(--cyan), transparent 40%, transparent 60%, var(--violet));
    -webkit-mask: linear-gradient(#000 0 0) content-box, linear-gradient(#000 0 0);
    -webkit-mask-composite: xor;
    mask-composite: exclude;
    pointer-events: none;
  }

  .brand {
    display: flex;
    align-items: center;
    gap: 10px;
    margin-bottom: 4px;
  }

  .logo {
    width: 34px; height: 34px;
    border-radius: 9px;
    display: grid; place-items: center;
    background: linear-gradient(140deg, var(--cyan), var(--violet));
    color: #04121a;
    font-weight: 800;
    font-size: 15px;
    letter-spacing: -0.5px;
    box-shadow: 0 0 18px rgba(53, 224, 255, 0.45);
  }

  h1 {
    margin: 0;
    font-size: 20px;
    letter-spacing: 0.5px;
    font-weight: 650;
  }

  .sub {
    margin: 12px 0 26px;
    font-size: 13px;
    line-height: 1.7;
    color: var(--muted);
  }

  label {
    display: block;
    margin-bottom: 8px;
    font-size: 12px;
    letter-spacing: 1.4px;
    text-transform: uppercase;
    color: var(--cyan-dim);
  }

  .field { margin-bottom: 18px; }

  .row { display: flex; gap: 10px; align-items: center; }

  input[type="text"], input[type="password"] {
    flex: 1;
    width: 100%;
    padding: 12px 14px;
    border-radius: 10px;
    border: 1px solid var(--line);
    background: rgba(4, 9, 20, 0.85);
    color: var(--text);
    font-family: "Cascadia Mono", Consolas, "Courier New", monospace;
    font-size: 14px;
    letter-spacing: 0.4px;
    outline: none;
    transition: border-color .2s, box-shadow .2s;
  }

  input:focus {
    border-color: var(--cyan-dim);
    box-shadow: 0 0 0 3px rgba(53, 224, 255, 0.12);
  }

  input::placeholder { color: rgba(143, 163, 192, 0.45); }

  .ghost {
    flex: none;
    padding: 12px 14px;
    border-radius: 10px;
    border: 1px solid var(--line);
    background: rgba(53, 224, 255, 0.06);
    color: var(--cyan-dim);
    font-size: 12px;
    cursor: pointer;
    transition: background .2s, color .2s;
  }

  .ghost:hover { background: rgba(53, 224, 255, 0.14); color: var(--cyan); }

  button.primary {
    width: 100%;
    margin-top: 6px;
    padding: 13px;
    border: none;
    border-radius: 10px;
    background: linear-gradient(120deg, var(--cyan), #56b8ff 55%, var(--violet));
    color: #04121a;
    font-size: 14px;
    font-weight: 700;
    letter-spacing: 1.5px;
    cursor: pointer;
    transition: transform .12s, box-shadow .2s, opacity .2s;
    box-shadow: 0 8px 26px rgba(53, 224, 255, 0.22);
  }

  button.primary:hover:not(:disabled) { transform: translateY(-1px); box-shadow: 0 12px 32px rgba(53, 224, 255, 0.3); }
  button.primary:active:not(:disabled) { transform: translateY(0); }
  button.primary:disabled { opacity: .55; cursor: progress; }

  /* v1.0.19：URL 预填提示条（真机 Bug B）。
     位置放在**标题正下方** —— 旧版只把提示写进页面最底部的状态条，
     而卡片现在很长，用户根本滚不到那条消息。 */
  .prefill-banner {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    flex-wrap: wrap;
    margin-top: 14px;
    padding: 12px 14px;
    border: 1px solid rgba(53, 224, 255, .45);
    border-radius: 10px;
    background: rgba(53, 224, 255, .08);
    font-size: 13px;
    line-height: 1.6;
    color: var(--cyan);
  }

  .prefill-banner[hidden] { display: none; }

  .prefill-banner .prefill-text { flex: 1 1 190px; min-width: 0; }

  button.primary.small {
    width: auto;
    flex: 0 0 auto;
    margin-top: 0;
    padding: 9px 14px;
    font-size: 12px;
    letter-spacing: .5px;
  }

  .status {
    margin-top: 20px;
    padding: 13px 15px;
    border-radius: 10px;
    border: 1px solid var(--line);
    background: rgba(4, 9, 20, 0.6);
    font-size: 13px;
    line-height: 1.6;
    color: var(--muted);
    min-height: 20px;
    transition: border-color .2s, color .2s, background .2s;
  }

  .status.ok   { border-color: rgba(53, 240, 160, .45); color: var(--ok);   background: rgba(53, 240, 160, .07); }
  .status.err  { border-color: rgba(255, 84, 112, .45); color: var(--err);  background: rgba(255, 84, 112, .07); }
  .status.wait { border-color: rgba(53, 224, 255, .4);  color: var(--cyan); background: rgba(53, 224, 255, .06); }

  .meta {
    margin-top: 20px;
    padding-top: 16px;
    border-top: 1px solid var(--line);
    display: flex;
    align-items: center;
    justify-content: space-between;
    font-size: 12px;
    color: var(--muted);
  }

  /* 阶段十七 P2：GPU 温控徽标（≥75°C 高亮告警） */
  .gpu-thermal {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    color: var(--muted);
  }
  .gpu-thermal.hot { color: var(--err); font-weight: 700; }
  .gpu-thermal.warm { color: var(--cyan); }

  .dot {
    display: inline-block;
    width: 8px; height: 8px;
    border-radius: 50%;
    margin-right: 7px;
    background: #4a5a72;
    box-shadow: 0 0 8px currentColor;
    vertical-align: middle;
  }

  .dot.on  { background: var(--ok);  color: var(--ok);  animation: pulse 1.8s infinite; }
  .dot.off { background: var(--err); color: var(--err); }

  @keyframes pulse {
    0%, 100% { opacity: 1; }
    50%      { opacity: .45; }
  }

  .hint {
    margin-top: 10px;
    font-size: 11.5px;
    line-height: 1.65;
    color: rgba(143, 163, 192, 0.75);
  }

  /* 阶段七 P2：运行偏好区 */
  .section {
    margin-top: 26px;
    padding-top: 20px;
    border-top: 1px solid var(--line);
  }

  .section-title {
    font-size: 12px;
    letter-spacing: 1.6px;
    text-transform: uppercase;
    color: var(--cyan-dim);
    margin-bottom: 14px;
  }

  label.check {
    display: flex;
    align-items: flex-start;
    gap: 10px;
    margin-bottom: 0;
    font-size: 13px;
    letter-spacing: 0;
    text-transform: none;
    color: var(--text);
    cursor: pointer;
  }

  label.check input {
    margin-top: 2px;
    width: 16px;
    height: 16px;
    accent-color: var(--cyan);
    cursor: pointer;
  }

  .check-desc {
    display: block;
    margin-top: 4px;
    font-size: 11.5px;
    line-height: 1.6;
    color: var(--muted);
  }

  code {
    padding: 1px 5px;
    border-radius: 4px;
    background: rgba(53, 224, 255, 0.1);
    color: var(--cyan-dim);
    font-family: "Cascadia Mono", Consolas, monospace;
    font-size: 11.5px;
  }

  /* 阶段十三 P2：Ollama 模型管理区 */
  .ollama-list {
    margin-top: 10px;
    display: flex;
    flex-direction: column;
    gap: 8px;
  }

  .ollama-item {
    padding: 10px 12px;
    border-radius: 10px;
    border: 1px solid var(--line);
    background: rgba(4, 9, 20, 0.55);
    display: flex;
    align-items: center;
    gap: 10px;
  }

  .ollama-item.active { border-color: rgba(53, 240, 160, .5); }

  .ollama-info { flex: 1; min-width: 0; }

  .ollama-name {
    font-size: 13px;
    font-family: "Cascadia Mono", Consolas, monospace;
    color: var(--text);
    word-break: break-all;
  }

  .ollama-meta {
    margin-top: 3px;
    font-size: 11px;
    color: var(--muted);
    word-break: break-all;
  }

  button.mini {
    flex: none;
    padding: 7px 11px;
    border-radius: 8px;
    border: 1px solid var(--line);
    background: rgba(53, 224, 255, 0.08);
    color: var(--cyan-dim);
    font-size: 11.5px;
    cursor: pointer;
    transition: background .2s, color .2s;
  }

  button.mini:hover:not(:disabled) { background: rgba(53, 224, 255, 0.16); color: var(--cyan); }
  button.mini:disabled { opacity: .5; cursor: progress; }
</style>
</head>
<body>
  <div class="wrap">
    <div class="panel">
      <div class="brand">
        <div class="logo">AP</div>
        <h1>APIPaw 节点绑定</h1>
      </div>
      <p class="sub">
        把你从 APIPaw 控制台拿到的 <b>Node ID</b> 与 <b>Node Secret</b> 填到下面，
        保存后会自动写入本地配置并立即重新连接云端，<b>无需重启</b>。
      </p>

      <!-- v1.0.19（真机 Bug B）：URL 预填提示条 + 「立即保存绑定」快捷按钮 -->
      <div class="prefill-banner" id="prefillBanner" hidden>
        <span class="prefill-text" id="prefillText">已从链接预填节点凭证。</span>
        <button type="button" class="primary small" id="prefillBindBtn">立即保存绑定</button>
      </div>

      <div class="field">
        <label for="nodeId">Node ID</label>
        <input id="nodeId" type="text" placeholder="node_default_001" autocomplete="off" spellcheck="false" />
      </div>

      <div class="field">
        <label for="nodeSecret">Node Secret</label>
        <div class="row">
          <input id="nodeSecret" type="password" placeholder="apipaw_secret_..." autocomplete="off" spellcheck="false" />
          <button type="button" class="ghost" id="toggle">显示</button>
        </div>
      </div>

      <button class="primary" id="submit">绑 定 节 点</button>

      <div class="section">
        <div class="section-title">运行偏好</div>

        <div class="field">
          <label for="backendModel">本地推理模型（backend_model）</label>
          <input id="backendModel" type="text" placeholder="例如 qwen2.5:0.5b（留空 = 跟随派单载荷）" autocomplete="off" spellcheck="false" />
        </div>

        <div class="field">
          <label class="check" for="forceIdle">
            <input id="forceIdle" type="checkbox" />
            <span>
              强制待命模式（忽略键鼠活动全天候接单）
              <span class="check-desc">
                勾上后节点永远处于「挂机中」，即使你正在用键盘鼠标 —— 保存即生效，不必重启。
              </span>
            </span>
          </label>
        </div>

        <button class="primary" id="savePrefs">保存运行偏好</button>
        <div class="status" id="prefsStatus">偏好未改动</div>
      </div>

      <!-- 阶段二十 P0/P2：局域网 Pipeline Mesh 合体 + 多网关容灾 -->
      <div class="section">
        <div class="section-title">🔗 Pipeline Mesh 局域网多机显存合体</div>
        <div class="status" id="meshStatus">探测局域网协同节点…</div>

        <div class="field">
          <label for="meshPeers">协同节点列表（host:port，逗号分隔）</label>
          <input id="meshPeers" type="text" placeholder="192.168.1.102:52415, 192.168.1.103:52415" autocomplete="off" spellcheck="false" />
        </div>

        <div class="field">
          <label class="check" for="meshEnabled">
            <input id="meshEnabled" type="checkbox" />
            <span>
              启用多机张量切片合体
              <span class="check-desc">
                局域网内多台小显存 PC 按显存比例切分模型层（如 2×6GB 切 80 层为 L0-39 / L40-79），
                合成一台大显存节点承接高门槛模型。
              </span>
            </span>
          </label>
        </div>

        <div class="field">
          <label for="meshMode">分片模式</label>
          <input id="meshMode" type="text" placeholder="Pipeline Shards" autocomplete="off" spellcheck="false" />
        </div>

        <div class="field">
          <label for="meshRtt">合体 RTT 上限（毫秒）</label>
          <input id="meshRtt" type="text" placeholder="25" autocomplete="off" spellcheck="false" />
        </div>

        <div class="field">
          <label for="backupGateways">备用网关地址（逗号分隔）</label>
          <input id="backupGateways" type="text" placeholder="https://backup.apipaw.com" autocomplete="off" spellcheck="false" />
        </div>

        <button class="primary" id="saveMesh">保存并探测</button>
        <div class="status" id="meshSaveStatus">—</div>
        <div class="ollama-list" id="meshSplits"></div>
      </div>

      <!-- 阶段十三 P2：免命令行 Ollama 模型管理 -->
      <div class="section">
        <div class="section-title">本地 Ollama 模型管理 · 云端推荐一键同步</div>
        <div class="status" id="ollamaStatus">检测本机 Ollama…</div>
        <div class="ollama-list" id="localModels"></div>

        <div class="section-title" style="margin-top:20px">云端推荐模型</div>
        <div class="status" id="recStatus">读取云端推荐列表…</div>
        <div class="ollama-list" id="recModels"></div>
      </div>

      <!-- 阶段十五 P2：云端黄金记忆 ⇒ 本机一键合成进化模型 -->
      <div class="section">
        <div class="section-title">🧬 云端黄金记忆本地模型进化（One-Click Model Evolution）</div>
        <div class="status" id="evolveStatus">读取云端黄金记忆…</div>

        <div class="field">
          <label for="evolveBase">基准模型（Modelfile 的 FROM 行）</label>
          <input id="evolveBase" type="text" placeholder="qwen2.5:0.5b" autocomplete="off" spellcheck="false" />
        </div>

        <div class="field">
          <label for="evolveName">进化模型名（留空 = 自动推导）</label>
          <input id="evolveName" type="text" placeholder="qwen2.5-apipaw-golden:latest" autocomplete="off" spellcheck="false" />
        </div>

        <div class="field">
          <label class="check" for="evolveBind">
            <input id="evolveBind" type="checkbox" />
            <span>
              合成后立即设为当前接单模型
              <span class="check-desc">
                云端把黄金 Few-Shot 写进本机模型的 system / messages —— 零训练、零显卡，
                本机 Ollama 起来就能用。
              </span>
            </span>
          </label>
        </div>

        <button class="primary" id="evolveBtn">🧬 一键合成进化模型</button>
      </div>

      <div class="status" id="status">等待绑定…</div>

      <div class="meta">
        <span><span class="dot" id="dot"></span><span id="connText">云端连接：检测中</span></span>
        <span class="gpu-thermal" id="gpuThermal">GPU 温度：—</span>
        <span id="ver">Agent v__AGENT_VERSION__</span>
      </div>

      <div class="hint">
        提示：Node Secret 在控制台「节点管理」页获取，形如 <code>xxxx_xxxx_xxxx</code>。
        密钥仅保存在本机 <code>agent.config.json</code>，不会上传到除云端网关外的任何位置。
      </div>
    </div>
  </div>

<script>
(function () {
  var $ = function (id) { return document.getElementById(id); };
  var nodeIdEl = $("nodeId"), secretEl = $("nodeSecret"), statusEl = $("status");
  var submitEl = $("submit"), toggleEl = $("toggle"), dotEl = $("dot"), connText = $("connText");
  var backendModelEl = $("backendModel"), forceIdleEl = $("forceIdle");
  var savePrefsEl = $("savePrefs"), prefsStatusEl = $("prefsStatus");
  // 阶段二十 P0/P2：Pipeline Mesh 与多网关容灾
  var meshPeersEl = $("meshPeers"), meshEnabledEl = $("meshEnabled");
  var meshModeEl = $("meshMode"), meshRttEl = $("meshRtt");
  var backupGatewaysEl = $("backupGateways");
  var saveMeshEl = $("saveMesh"), meshSaveStatusEl = $("meshSaveStatus");
  var meshStatusEl = $("meshStatus"), meshSplitsEl = $("meshSplits");
  // v1.0.19（真机 Bug B）：URL 预填提示条 + 快捷绑定按钮
  var bannerEl = $("prefillBanner"), prefillTextEl = $("prefillText");
  var prefillBindBtn = $("prefillBindBtn");

  function say(text, kind) {
    statusEl.textContent = text;
    statusEl.className = "status" + (kind ? " " + kind : "");
  }

  function setConn(connected) {
    dotEl.className = "dot " + (connected ? "on" : "off");
    connText.textContent = connected ? "云端连接：已连接" : "云端连接：未连接";
  }

  // ── v1.0.19（真机 Bug B）：URL 参数预填 ──
  //   ⚠️ v1.0.20（阶段二十二 P1）：**取消了自动绑定** —— 只预填，不写盘。
  // 控制台「一键填入本机 Agent」给出的链接形如：
  //   http://127.0.0.1:52415/ui?node_id=xxx&node_secret=yyy
  // 真机反馈的三个问题，本版一并根治：
  //   ① node_secret 没被填进密码框 —— 旧版只对 node_id 做了提示，
  //      用户点「绑定节点」才报「请填写 Node Secret」；
  //   ② 随后的 /api/status 轮询把预填的 node_id 覆盖回旧配置
  //      （node_default_001）—— 现在用 hasUrlPrefill / userEdited 两个
  //      标志位**禁止轮询回写**用户正在编辑或刚预填的输入框；
  //   ③ 「绑定节点」按钮可能被 Bug A 顶出视口 —— 顶部提示条常驻
  //      「立即保存绑定」快捷按钮兜底。
  // ⚠️ v1.0.20 起**不再自动提交**：绑定必须由用户亲手点一次
  //    （否则钓鱼链接可以静默改掉本机节点归属）。
  // ⚠️ 不把 secret 写进控制台日志、不上报任何遥测（密钥只在本地表单里）。
  var hasUrlPrefill = false;   // 预填标志：禁止 /api/status 轮询覆盖输入框
  var userEdited = false;      // 用户手动改过：同样禁止轮询覆盖

  (function prefillFromQuery() {
    var params;
    try {
      params = new URLSearchParams(window.location.search || "");
    } catch (e) {
      return;
    }
    var qid = (params.get("node_id") || "").trim();
    var qsec = (params.get("node_secret") || "").trim();
    if (!qid && !qsec) { return; }

    // 两个字段**都**填：旧版只填 node_id，导致 secret 仍为空
    if (qid) { nodeIdEl.value = qid; }
    if (qsec) { secretEl.value = qsec; }
    hasUrlPrefill = true;

    // 顶部提示条（放在标题正下方，任何分辨率一眼可见）
    bannerEl.hidden = false;
    prefillTextEl.textContent = (qid && qsec)
      ? ("已从链接预填节点凭证（" + qid + "），点「立即保存绑定」即可完成绑定。")
      : ("已从链接预填 " + (qid ? "Node ID" : "Node Secret") + "，补齐另一个即可绑定。");

    // 顺手清掉地址栏里的明文密钥（避免留在浏览器历史里）
    try {
      var clean = window.location.pathname + window.location.hash;
      window.history.replaceState({}, document.title, clean);
    } catch (e) {}

    // 顶部优先：确保「标题 + 输入框 + 绑定按钮」落在视口内（配合 Bug A 修复）
    try { window.scrollTo(0, 0); } catch (e) {}

    // 底部状态条也留一句，方便用户滚到页面下方时仍能看到上下文
    say("已从链接预填节点凭证。", "ok");

    // ⚠️ 阶段二十二 P1 · **不再自动绑定**（旧版在这里直接 doBind(true)）
    //   旧行为：URL 里带了 node_id + node_secret ⇒ 页面加载后**自动**完成绑定。
    //   风险：任何能把用户带到 ``/ui?node_id=…&node_secret=…`` 的页面
    //   （钓鱼链接、聊天软件里的链接、被劫持的跳转）都能**静默改掉本机节点归属**，
    //   用户只会看到「节点好像没生效」却查不到原因。
    //   现在：只**预填 + 顶部提示条**，必须由用户亲手点「立即保存绑定」。
    //   （提示条与横幅都保留，见上方 bannerEl 逻辑。）
  })();

  // 用户手动改过输入框 ⇒ 轮询一律不得回写
  nodeIdEl.addEventListener("input", function () { userEdited = true; });
  secretEl.addEventListener("input", function () { userEdited = true; });

  function refresh() {
    return fetch("/api/status", { cache: "no-store" })
      .then(function (r) { return r.json(); })
      .then(function (s) {
        setConn(!!s.ws_connected);
        // ⚠️ 预填 / 用户编辑过的输入框**绝不**被轮询回写
        //（真机 Bug B：旧配置 node_default_001 会把刚预填的 node_id 顶掉）
        if (!hasUrlPrefill && !userEdited && !nodeIdEl.value && s.node_id) {
          nodeIdEl.value = s.node_id;
        }
        if (s.agent_version) { $("ver").textContent = "Agent v" + s.agent_version; }
        // 阶段十七 P2：GPU 温度 / 风扇转速（≥75°C 高亮告警，与云端口径一致）
        (function () {
          var el = $("gpuThermal");
          if (!el) return;
          var temp = s.gpu_temp_c, fan = s.gpu_fan_pct;
          if (temp === null || temp === undefined) {
            el.className = "gpu-thermal";
            el.textContent = "GPU 温度：不可读";
            return;
          }
          el.className = "gpu-thermal" + (temp >= 75 ? " hot" : (temp >= 65 ? " warm" : ""));
          el.textContent = "GPU 温度：" + Number(temp).toFixed(0) + "°C"
            + (fan === null || fan === undefined ? "" : " · 风扇 " + Number(fan).toFixed(0) + "%");
        })();
        // 阶段七 P2：预填运行偏好（只在用户没改过的时候覆盖，避免轮询打断输入）
        if (typeof s.backend_model === "string" && !backendModelEl.dataset.touched) {
          backendModelEl.value = s.backend_model;
        }
        if (typeof s.force_idle === "boolean" && !forceIdleEl.dataset.touched) {
          forceIdleEl.checked = s.force_idle;
        }
        // 阶段二十 P0/P2：预填 Mesh / 多网关容灾配置并渲染分片拓扑
        if (!meshPeersEl.dataset.touched && Array.isArray(s.mesh_peers)) {
          meshPeersEl.value = s.mesh_peers.join(", ");
        }
        if (typeof s.mesh_enabled === "boolean" && !meshEnabledEl.dataset.touched) {
          meshEnabledEl.checked = s.mesh_enabled;
        }
        if (!meshModeEl.dataset.touched && typeof s.mesh_mode === "string" && s.mesh_mode) {
          meshModeEl.value = s.mesh_mode;
        }
        if (!meshRttEl.dataset.touched && typeof s.mesh_max_rtt_ms === "number") {
          meshRttEl.value = String(s.mesh_max_rtt_ms);
        }
        if (!backupGatewaysEl.dataset.touched && Array.isArray(s.backup_gateway_urls)) {
          backupGatewaysEl.value = s.backup_gateway_urls.join(", ");
        }
        if (s.mesh) {
          renderMesh(Object.assign({}, s.mesh, s.gateway || {}));
        }
        return s;
      })
      .catch(function () { setConn(false); });
  }

  toggleEl.addEventListener("click", function () {
    var hidden = secretEl.type === "password";
    secretEl.type = hidden ? "text" : "password";
    toggleEl.textContent = hidden ? "隐藏" : "显示";
  });

  // ── 绑定流程（v1.0.19：抽成 doBind，供「绑定节点」按钮与
  //    预填提示条的「立即保存绑定」按钮、以及 URL 自动绑定共用）──
  function doBind(auto) {
    var nodeId = (nodeIdEl.value || "").trim();
    var secret = (secretEl.value || "").trim();
    if (!nodeId) { say("请填写 Node ID", "err"); nodeIdEl.focus(); return; }
    if (!secret) { say("请填写 Node Secret", "err"); secretEl.focus(); return; }

    submitEl.disabled = true;
    say(auto ? "已从链接自动绑定中…" : "正在保存配置并重新连接云端…", "wait");

    fetch("/api/bind", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ node_id: nodeId, node_secret: secret })
    })
      .then(function (r) { return r.json().then(function (j) { return { ok: r.ok, body: j }; }); })
      .then(function (res) {
        if (!res.ok || !res.body || !res.body.ok) {
          say((res.body && res.body.message) || "绑定失败，请检查填写内容", "err");
          return;
        }
        if (res.body.connected) {
          say("绑定成功，节点已连上云端 (" + res.body.node_id + ")", "ok");
          secretEl.value = "";
          bannerEl.hidden = true;
        } else {
          say("配置已保存，正在用新凭证重连云端…（稍候即可生效）", "wait");
        }
        setTimeout(refresh, 1200);
      })
      .catch(function (e) {
        say("请求失败：" + e.message, "err");
      })
      .finally(function () { submitEl.disabled = false; });
  }

  submitEl.addEventListener("click", function () { doBind(false); });
  // v1.0.19：预填提示条旁的快捷按钮（顶部，用户不必再往下找「绑定节点」）
  prefillBindBtn.addEventListener("click", function () { doBind(false); });

  // ── 运行偏好（阶段七 P2）：保存即生效 ──
  function sayPrefs(text, kind) {
    prefsStatusEl.textContent = text;
    prefsStatusEl.className = "status" + (kind ? " " + kind : "");
  }

  backendModelEl.addEventListener("input", function () { backendModelEl.dataset.touched = "1"; });
  forceIdleEl.addEventListener("change", function () { forceIdleEl.dataset.touched = "1"; });

  savePrefsEl.addEventListener("click", function () {
    savePrefsEl.disabled = true;
    sayPrefs("正在保存…", "wait");

    fetch("/api/prefs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        backend_model: (backendModelEl.value || "").trim(),
        force_idle: !!forceIdleEl.checked
      })
    })
      .then(function (r) { return r.json().then(function (j) { return { ok: r.ok, body: j }; }); })
      .then(function (res) {
        if (!res.ok || !res.body || !res.body.ok) {
          sayPrefs((res.body && res.body.message) || "保存失败", "err");
          return;
        }
        sayPrefs("已保存并生效（当前状态：" + (res.body.state || "-") + "）", "ok");
      })
      .catch(function (e) {
        sayPrefs("请求失败：" + e.message, "err");
      })
      .finally(function () { savePrefsEl.disabled = false; });
  });

  // ── 阶段二十 P0/P2：Pipeline Mesh 合体 + 多网关容灾 ──
  function sayMesh(text, kind) {
    meshSaveStatusEl.textContent = text;
    meshSaveStatusEl.className = "status" + (kind ? " " + kind : "");
  }

  function renderMesh(mesh) {
    if (!mesh) { return; }
    var enabled = !!mesh.mesh_enabled;
    var peers = mesh.mesh_peers_count || 0;
    var vram = Number(mesh.cluster_vram_gb || 0);
    var shards = mesh.mesh_shards || 0;
    var rtt = Number(mesh.mesh_rtt_ms || 0);
    var lines = [];
    if (enabled && shards > 0) {
      lines.push("✅ 合体中：" + shards + " 节点 · 聚合显存 " + vram.toFixed(1)
        + " GB · 局域网 RTT " + rtt.toFixed(1) + " ms");
    } else if (enabled) {
      lines.push("⏳ 已启用但尚未组成合规集群（未探测到 RTT < 上限的协同节点）");
    } else {
      lines.push("⛔ 合体未启用");
    }
    if (mesh.rejected_peers && mesh.rejected_peers.length) {
      lines.push("⚠️ 已剔除节点：" + mesh.rejected_peers.length + " 个（不可达 / RTT 超限 / 显存未知）");
    }
    if (mesh.gateway_url) {
      lines.push((mesh.gateway_is_backup ? "🔀 当前运行在备用网关：" : "🌐 当前网关：")
        + mesh.gateway_url
        + (mesh.gateway_count > 1 ? "（共 " + mesh.gateway_count + " 个候选）" : ""));
    }
    meshStatusEl.textContent = lines.join(" ｜ ") || "—";
    meshStatusEl.className = "status" + (enabled && shards > 0 ? " ok" : "");

    var splits = mesh.layer_splits || [];
    var html = "";
    for (var i = 0; i < splits.length; i++) {
      var sp = splits[i];
      html += '<div class="ollama-item"><span>' + (sp.label || ("节点 " + (i + 1)))
        + ' · ' + (sp.layer_start !== undefined
            ? ("L" + sp.layer_start + "-" + sp.layer_end)
            : (sp.layers !== undefined ? (sp.layers + " 层") : "—"))
        + ' · ' + Number(sp.vram_gb || 0).toFixed(1) + ' GB'
        + (sp.rtt_ms !== undefined && sp.rtt_ms !== null
            ? ' · RTT ' + Number(sp.rtt_ms).toFixed(1) + ' ms' : "")
        + '</span></div>';
    }
    meshSplitsEl.innerHTML = html || '<div class="ollama-item"><span>暂无分片方案</span></div>';
  }

  meshPeersEl.addEventListener("input", function () { meshPeersEl.dataset.touched = "1"; });
  meshEnabledEl.addEventListener("change", function () { meshEnabledEl.dataset.touched = "1"; });
  meshModeEl.addEventListener("input", function () { meshModeEl.dataset.touched = "1"; });
  meshRttEl.addEventListener("input", function () { meshRttEl.dataset.touched = "1"; });
  backupGatewaysEl.addEventListener("input", function () { backupGatewaysEl.dataset.touched = "1"; });

  function splitList(text) {
    var out = [];
    var parts = String(text || "").split(/[,;\n\r]+/);
    for (var i = 0; i < parts.length; i++) {
      var p = parts[i].trim();
      if (p) { out.push(p); }
    }
    return out;
  }

  saveMeshEl.addEventListener("click", function () {
    saveMeshEl.disabled = true;
    sayMesh("正在保存并探测局域网协同节点…", "wait");

    var rtt = parseFloat(meshRttEl.value || "");
    var body = {
      mesh_peers: splitList(meshPeersEl.value),
      mesh_enabled: !!meshEnabledEl.checked,
      mesh_mode: (meshModeEl.value || "").trim() || "Pipeline Shards",
      backup_gateway_urls: splitList(backupGatewaysEl.value)
    };
    if (!isNaN(rtt)) { body.mesh_max_rtt_ms = rtt; }

    fetch("/api/mesh/prefs", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body)
    })
      .then(function (r) { return r.json().then(function (j) { return { ok: r.ok, body: j }; }); })
      .then(function (res) {
        if (!res.ok || !res.body || !res.body.ok) {
          sayMesh((res.body && res.body.message) || "保存失败", "err");
          return;
        }
        renderMesh(res.body.mesh);
        sayMesh("已保存并生效", "ok");
      })
      .catch(function (e) {
        sayMesh("请求失败：" + e.message, "err");
      })
      .finally(function () { saveMeshEl.disabled = false; });
  });

  // ── 阶段十三 P2：免命令行 Ollama 模型管理 ──
  // 本机已装模型 + 云端推荐列表，一键「拉取并绑定」/「设为当前接单模型」。
  var ollamaStatusEl = $("ollamaStatus"), localModelsEl = $("localModels");
  var recStatusEl = $("recStatus"), recModelsEl = $("recModels");
  var pullTimer = null;
  var installedNames = {};
  var lastPullState = "";

  function sayOllama(text, kind) {
    ollamaStatusEl.textContent = text;
    ollamaStatusEl.className = "status" + (kind ? " " + kind : "");
  }

  function sayRec(text, kind) {
    recStatusEl.textContent = text;
    recStatusEl.className = "status" + (kind ? " " + kind : "");
  }

  function fmtSize(bytes) {
    var n = Number(bytes || 0);
    if (!n) { return ""; }
    if (n >= 1073741824) { return (n / 1073741824).toFixed(2) + " GB"; }
    if (n >= 1048576) { return (n / 1048576).toFixed(1) + " MB"; }
    return Math.round(n / 1024) + " KB";
  }

  function mkBtn(text, disabled, onClick) {
    var btn = document.createElement("button");
    btn.className = "mini";
    btn.textContent = text;
    btn.disabled = !!disabled;
    btn.addEventListener("click", onClick);
    return btn;
  }

  // 阶段二十七 P0：如实回显权重校验结论（"未校验"绝不装作"已校验"）
  function weightNote(body) {
    var wc = (body && body.weight_check) || null;
    if (!wc) { return ""; }
    if (wc.status === "verified") { return " · 权重摘要已核对通过"; }
    if (wc.status === "skipped") { return " · 权重未校验（拿不到权重文件路径）"; }
    if (wc.status === "not_required") { return ""; }
    return " · 权重校验：" + (wc.status || "");
  }

  function bindModel(model, btn, meta) {
    btn.disabled = true;
    var wm = meta || {};
    fetch("/api/ollama/bind", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        model: model,
        source_ref: wm.source_ref || "",
        weights_sha256: wm.weights_sha256 || ""
      })
    })
      .then(function (r) { return r.json().then(function (j) { return { ok: r.ok, body: j }; }); })
      .then(function (res) {
        if (!res.ok || !res.body || !res.body.ok) {
          sayOllama((res.body && res.body.message) || "绑定失败", "err");
          btn.disabled = false;
          return;
        }
        sayOllama("已设为当前接单模型：" + model + "（下一次派单立即生效）" + weightNote(res.body), "ok");
        loadOllama();
      })
      .catch(function (e) { sayOllama("请求失败：" + e.message, "err"); btn.disabled = false; });
  }

  function pullModel(model, btn, meta) {
    btn.disabled = true;
    var wm = meta || {};
    sayOllama("已触发拉取 " + model + "（后台下载，可离开本页）…", "wait");
    fetch("/api/ollama/pull", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        model: model,
        source_ref: wm.source_ref || "",
        weights_sha256: wm.weights_sha256 || ""
      })
    })
      .then(function (r) { return r.json().then(function (j) { return { ok: r.ok, body: j }; }); })
      .then(function (res) {
        if (!res.ok || !res.body || !res.body.ok) {
          sayOllama((res.body && res.body.message) || "拉取失败", "err");
          btn.disabled = false;
          return;
        }
        sayOllama("正在拉取 " + model + "…" + weightNote(res.body), "wait");
        startPullPoll();
      })
      .catch(function (e) { sayOllama("请求失败：" + e.message, "err"); btn.disabled = false; });
  }

  function startPullPoll() {
    if (pullTimer) { clearInterval(pullTimer); }
    pullTimer = setInterval(function () {
      loadOllama();
    }, 2500);
  }

  function renderLocal(models, current) {
    localModelsEl.innerHTML = "";
    installedNames = {};
    if (!models.length) {
      var empty = document.createElement("div");
      empty.className = "ollama-item";
      var ei = document.createElement("div");
      ei.className = "ollama-info";
      var en = document.createElement("div");
      en.className = "ollama-name";
      en.textContent = "本机暂无已装模型";
      var em = document.createElement("div");
      em.className = "ollama-meta";
      em.textContent = "从下方「云端推荐模型」一键拉取即可";
      ei.appendChild(en);
      ei.appendChild(em);
      empty.appendChild(ei);
      localModelsEl.appendChild(empty);
      return;
    }
    models.forEach(function (m) {
      var name = String(m.name || "");
      if (!name) { return; }
      installedNames[name] = true;
      var isCur = (name === current);
      var row = document.createElement("div");
      row.className = "ollama-item" + (isCur ? " active" : "");
      var info = document.createElement("div");
      info.className = "ollama-info";
      var nm = document.createElement("div");
      nm.className = "ollama-name";
      nm.textContent = name + (isCur ? "  · 当前接单模型" : "");
      var meta = document.createElement("div");
      meta.className = "ollama-meta";
      meta.textContent = [
        m.parameter_size || "",
        m.family || "",
        fmtSize(m.size)
      ].filter(Boolean).join(" · ");
      info.appendChild(nm);
      info.appendChild(meta);
      row.appendChild(info);
      row.appendChild(mkBtn(isCur ? "当前模型" : "设为当前接单模型", isCur, function () {
        bindModel(name, this);
      }));
      localModelsEl.appendChild(row);
    });
  }

  function loadOllama() {
    return fetch("/api/ollama/tags", { cache: "no-store" })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        var models = d.models || [];
        var pull = d.pull || {};
        if (d.online) {
          sayOllama("本机 Ollama 在线（" + (d.base_url || "") + "）· 已装 " + models.length + " 个模型", "ok");
        } else {
          sayOllama("本机 Ollama 未运行：" + (d.error || "未连接 127.0.0.1:11434") + "（装好 Ollama 后自动识别）", "err");
        }
        if (pull.state === "running") {
          sayOllama("正在拉取 " + (pull.model || "") + "：" + (pull.status || "…") +
                    "（" + (pull.completed || 0) + "/" + (pull.total || 0) + "）", "wait");
          startPullPoll();
        } else if (pull.state === "error" && pull.state !== lastPullState) {
          sayOllama("拉取失败：" + (pull.error || "未知错误"), "err");
        } else if (pull.state === "done" && pull.state !== lastPullState) {
          sayOllama("拉取完成：" + (pull.model || "") + "（已自动设为当前接单模型）", "ok");
        }
        lastPullState = String(pull.state || "");
        renderLocal(models, String(d.current_model || ""));
      })
      .catch(function (e) { sayOllama("读取本机模型失败：" + e.message, "err"); });
  }

  function loadRecommended() {
    return fetch("/api/ollama/recommended", { cache: "no-store" })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        var items = d.models || [];
        if (!d.ok) { sayRec(d.error || "读取云端推荐列表失败", "err"); return; }
        recModelsEl.innerHTML = "";
        if (!items.length) {
          sayRec("云端暂未上架推荐模型", "wait");
          return;
        }
        sayRec("云端推荐 " + items.length + " 个模型（在线供应多的排前面）", "ok");
        items.forEach(function (m) {
          var mid = String(m.model_id || "");
          if (!mid) { return; }
          var row = document.createElement("div");
          row.className = "ollama-item";
          var info = document.createElement("div");
          info.className = "ollama-info";
          var nm = document.createElement("div");
          nm.className = "ollama-name";
          nm.textContent = String(m.display_name || mid);
          var meta = document.createElement("div");
          meta.className = "ollama-meta";
          var metaText = [
            mid,
            "在线节点 " + (m.online_nodes || 0),
            "最低显存 " + (m.min_vram_gb || 0) + "GB",
            "输入 $" + (m.prompt_price_per_1k || 0) + "/1k",
            "输出 $" + (m.completion_price_per_1k || 0) + "/1k"
          ].join(" · ");
          // 阶段二十七 P0：来源非法 ⇒ 按钮禁用并如实标注原因
          var rejected = String(m.source_status || "") === "rejected";
          if (rejected) {
            metaText += " · 权重来源非法（已拒绝拉取）：" + String(m.source_reason || "");
          } else if (String(m.source_status || "") === "ok") {
            metaText += " · 权重来源已校验";
          }
          meta.textContent = metaText;
          info.appendChild(nm);
          info.appendChild(meta);
          row.appendChild(info);
          var wmeta = {
            source_ref: String(m.source_ref || ""),
            weights_sha256: String(m.weights_sha256 || "")
          };
          if (installedNames[mid]) {
            row.appendChild(mkBtn("设为当前接单模型", rejected, function () {
              bindModel(mid, this, wmeta);
            }));
          } else {
            row.appendChild(mkBtn("一键拉取并绑定", rejected, function () {
              pullModel(mid, this, wmeta);
            }));
          }
          recModelsEl.appendChild(row);
        });
      })
      .catch(function (e) { sayRec("读取云端推荐列表失败：" + e.message, "err"); });
  }

  // ── 阶段十五 P2：云端黄金记忆 ⇒ 本机一键合成进化模型 ──
  var evolveStatusEl = $("evolveStatus"), evolveBtnEl = $("evolveBtn");
  var evolveBaseEl = $("evolveBase"), evolveNameEl = $("evolveName");
  var evolveBindEl = $("evolveBind");

  function sayEvolve(text, kind) {
    evolveStatusEl.textContent = text;
    evolveStatusEl.className = "status" + (kind ? " " + kind : "");
  }

  function loadGoldenSummary() {
    return fetch("/api/ollama/golden-summary", { cache: "no-store" })
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (!d.ok) { sayEvolve("读取云端黄金记忆失败：" + (d.error || "未知错误"), "err"); return; }
        sayEvolve("云端黄金记忆 " + (d.golden_count || 0) + " 条 · 语料池 " + (d.pool_total || 0) + " 条", "ok");
      })
      .catch(function (e) { sayEvolve("读取云端黄金记忆失败：" + e.message, "err"); });
  }

  function evolveModel() {
    evolveBtnEl.disabled = true;
    sayEvolve("正在拉取云端黄金记忆并在本机合成…", "wait");
    fetch("/api/ollama/evolve", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        base_model: evolveBaseEl.value.trim(),
        name: evolveNameEl.value.trim(),
        bind: !!evolveBindEl.checked
      })
    })
      .then(function (r) { return r.json().then(function (j) { return { ok: r.ok, body: j }; }); })
      .then(function (res) {
        var b = res.body || {};
        if (!b.ok) {
          sayEvolve(b.message || "合成失败", "err");
          evolveBtnEl.disabled = false;
          return;
        }
        sayEvolve("✓ " + (b.message || "合成完成") + "（黄金范例 " +
                  (b.few_shot_messages || 0) + " 条 · 云端黄金 " +
                  (b.golden_count || 0) + " 条）", "ok");
        evolveBtnEl.disabled = false;
        loadOllama();
      })
      .catch(function (e) {
        sayEvolve("合成请求失败：" + e.message, "err");
        evolveBtnEl.disabled = false;
      });
  }

  evolveBtnEl.addEventListener("click", evolveModel);

  refresh();
  setInterval(refresh, 5000);
  loadOllama();
  loadRecommended();
  loadGoldenSummary();
  setInterval(function () { loadOllama(); loadRecommended(); loadGoldenSummary(); }, 15000);
})();
</script>
</body>
</html>
"""

# 版本号由 agent_config 单点维护，避免面板显示与 /health 上报不一致
UI_HTML = UI_HTML.replace("__AGENT_VERSION__", AGENT_VERSION)

__all__ = ["UI_HTML"]
