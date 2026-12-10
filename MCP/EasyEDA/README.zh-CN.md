# 嘉立创 EDA 专业版 / EasyEDA Pro MCP：只读 MVP

与 KiCad、ADS 平级的独立 Python stdio MCP 包。**不引入 Node 强依赖，不执行第三方
`easyeda` CLI，不自动安装扩展、修改客户端配置或注册 MCP。**

[English](README.md) · [架构](ARCHITECTURE.md) · [真机兼容证据](docs/compatibility.md)
· [工具清单](docs/tool-inventory.md) · [离线格式覆盖](docs/offline-format.md)

## 已实现与证据边界

- 16 个固定工具、2 个资源：环境发现、目标绑定、限量官方文档检索、强类型原生只读适配器、
  离线工程检查与语义 Diff、权威网表审查引擎。
- `.eprj3` **文件夹**中的 `.esch2/.epcb2/.epan2` 按行流式解析、按 DOCHEAD 分段，
  未知/位置参数记录保留为 opaque，SHA-256 清单读前/读后核验。
- 语义解释仅有**自有最小对象载荷夹具**验证；不是完整官方格式支持。未知 DOCHEAD
  版本、位置参数布局、raw 单位保持不完整，不猜字段、不猜连通、不回写。
- 本机实测发现 **JLCEDA Pro 3.2.186**，低于原生 CLI 基线；原生只读/官方网表/检查均
  **unverified**。原生子 MCP 的固定 profile 是内部适配契约，不伪称未经验证的官方签名。
  不匹配即拒绝，后续仍需 V4 真机冻结/验证映射。
- 唯一权威连通性来源为 **`eda.sch_Netlist`**。离线 net 标签、导线和几何不能冒充
  真连接、NC 或原生 ERC/DRC 通过。

## 安装与手工配置

Python >=3.11，在 `MCP/EasyEDA` 中运行：

```powershell
uv venv --python 3.11
uv pip install --python .venv/Scripts/python.exe -e ".[dev]"
$env:EASYEDA_MCP_WORKSPACE = "C:/明确允许访问的工作区"
$env:EASYEDA_MCP_MODE = "read_only"
.venv/Scripts/easyeda-agent-mcp
```

也可使用 `python -m venv .venv` + pip。macOS/Linux 使用 `.venv/bin/python` 和
`.venv/bin/easyeda-agent-mcp`。锁定安装可用 `uv sync --extra dev --frozen`。
不依赖 KiCad/ADS 包；不要在其虚拟环境里混装。

手工合并 [Codex 配置示例](examples/codex_config.example.toml)；`.env.example` 仅作说明，
不会自动加载或修改。工作区必须显式配置且已经存在，不默认开放用户主目录。

## 离线只读流程

1. `easyeda_detect_environment` / `easyeda_get_capabilities` 区分注册工具与真实可用能力。
2. `easyeda_list_sessions(project="工程.eprj3", transport="offline")` 枚举工作区内工程；
   `easyeda_list_documents(session_id=...)` 获取页身份。
3. `easyeda_bind_target(session_id=..., document_id=...)` 返回 `binding_id`。只改变服务端
   路由，不切换编辑器页面；多个工程/页面不允许猜测目标。
4. 用 binding 调用 inspect；用 `easyeda_compare_designs(before=..., after=...)` 比较
   属性、几何、静态网络声明、实体增删及 opaque 变化。记录重排不产生语义噪声。
5. 审查端点必须包含 page/component/pin/unit/net。缺少原生网表或检查时返回
   `unavailable/incomplete`，不是 `passed`。空结果不等于无引脚、不连通或 NC。

保存版、live 与 offline 数据不混用；绑定固定通路和连接 epoch，失败不静默跨轨。

## 原生探针

```powershell
.venv/Scripts/python probe_environment.py
```

优先显式绝对路径 `EASYEDA_MCP_CLI`，再查注册表 InstallLocation、PATH/标准目录、macOS
.app 或 Linux PATH。只识别官方 `lceda-pro` / `easyeda-pro` 名称，拒绝通用第三方
`easyeda` 和 Windows cmd/bat 包装脚本。发现阶段不执行客户端。

为避免旧 Electron 的 `--help` 打开 GUI，**只有被动版本元数据证明 V4.1.70+ 才执行
help/search/doc**；未知/旧版本直接拒绝。三级自省为 help → search → 按需 doc api/format，
参数必须由真实帮助确认，返回有界并分页；完整文档不灌入上下文。

探针不启动 `--mcp`、GUI、Gateway 或工程。原生子进程连接需要另行显式设置
`EASYEDA_MCP_NATIVE_MCP=1`（默认关闭）并选择 native；未知工具/schema、原始 JS/eval
入口全部关闭。开发初期在本机旧版上的一次 `--help` 超时及修复过程如实记录在
[兼容性文档](docs/compatibility.md)，不能说成严格无启动的成功真机探针。

## 已拍板的四项边界

1. 首版为原生只读诊断/权威网表审查 + 离线解析/Diff；**所有设计写入、save、reload、
   求解动作在 MVP 均策略拒绝或不注册，`confirm=true` 也不能越权**。
2. 未来原生受控写入基线为完整能力探针验证的 **V4.1.118+**；V4.1.70+ 先按能力只读，
   Gateway 环境逐项验证后解锁，不靠版本号承诺全功能。
3. Python 主包 + 可选固定版本 Node Bridge 保留到 **V2**，同时再推进外部布线/完整制造包。
4. **V1 由 MCP 传 `confirm=true` 直接改当前工程**，无需独立外部审批系统，也不限可丢弃
   副本；但必须保留 `preview_id`、目标文档绑定、基线修订校验与
   **save → Barrier → reload → fresh readback** 防错闭环。当前只是契约，尚未开放写入。

路径防越界（含 symlink/reparse/UNC/ADS）、固定 argv、无 shell、超时/大小限制、日志脱敏
用于约束 Agent 接口，不宣称可防御已控制同一用户主机的攻击者或原子目录替换攻击。

## 无 EDA 测试

```powershell
.venv/Scripts/python -m pytest -q
.venv/Scripts/python stdio_smoke.py
.venv/Scripts/python probe_environment.py
```

冒烟使用真实 stdio MCP 客户端：initialize、tools/resources、两个 resource 读取、夹具离线
工具调用、未知参数拒绝和输入哈希不变。Fake 原生协议测试不算现场验证。

[原创渐进式 Skill](skills/easyeda-project-workflow/SKILL.md) 按任务读取 connect/review/
schematic/pcb/offline 等参考，不复制机器上已有的第三方 Skill。
