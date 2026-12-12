# 嘉立创 EDA 专业版 / EasyEDA Pro MCP

独立 Python stdio MCP 包，与 KiCad、ADS 平级。**默认只读；V1 受控写入须明确启用。**
默认纯 Python 安装零 Node 依赖；仅在显式启用 V2 `gateway` 兼容轨时按需使用内置固定版零依赖
Node.js >= 20 本地 Loopback Bridge（`bridge/`，严禁静默 `npx latest`）。不使用第三方
`easyeda` CLI，不以 GUI、任意 JS 或 shell 兜底，不自动安装扩展、注册 MCP 或修改用户配置。

[English](README.md) · [架构](ARCHITECTURE.md) · [兼容矩阵](docs/compatibility.md) ·
[工具](docs/tool-inventory.md) · [实测证据](docs/validation.md)

## 已上线与未覆盖边界

- 23 个工具、2 个资源；精确绑定工程、会话、文档及 connection epoch。
- Windows **JLCEDA 4.1.128.eafc08c8** 真机校准：官方 CLI/MCP、原理图 Source 对象与
  引脚几何、`eda.sch_Netlist` 权威网表、原生原理图 DRC、库检索/回读、**原生 PCB 只读**
  （器件/焊盘/图层/板框/铜线过孔覆铜飞线摘要、有界局部空间焊盘窗口
  `easyeda_inspect_pcb_pad_neighborhood`、未连飞线观测与 DRC 交叉核对
  `easyeda_inspect_pcb_open_connections`、不可变布线会话历史
  `easyeda_get_pcb_routing_history`、原生 `eda.pcb_Drc.checkDetailed` 与基线 Delta、
  以及跨文档原理图-PCB 网表一致性核对）及双工程隔离。
  其他原生 profile 安全拒绝；旧 3.x 不启动，版本号不等于写入能力授权。
- 真实文件夹工程的 `.eprj3` 是目录内的 **JSON 清单文件**；支持 `.esch2/.epcb2/.epan2/.ecfg`
  厂商头/对象载荷记录、DOCHEAD 分段、删除原子、键式 PAD_NET 身份及原理图单位。
  自有数组夹具兼容保留；未认证的位置数组/其他类型继续 opaque，**不宣称完整格式覆盖**。
- 已上线 **十项受控写入动作**（均走 preview → apply(confirm=true) → save →
  落盘/就绪 Barrier → 受控关页重开 → fresh 回读与全工程原子核验，并在关闭整个编辑器
  会话重开后复核）：
  - 原理图四项：`set_component_properties`、`move_component`、`place_component`、
    `connect_pins`；
  - PCB 布局与同步两项：`move_pcb_component`（未锁定未连铜皮封装移动/旋转/顶底翻面）
    与 `sync_schematic_to_pcb`（无头无弹窗 `importChanges` 与全量一致性核验）；
  - PCB 受控布线、铺铜与会话回溯四项：
    - **route_pcb_net**：100% 独立 Python 确定性有界算力预算（`work_budget`）2 层
      正交/45° A* 路径规划器，支持强类型 `advice`（层偏置、避让区、线宽/间距/过孔规则）、
      闭合板框边距与禁盘中孔守卫、失败或原生 DRC 拒收时输出结构化 `stuck_report`
      （`boxed_in`/`no_legal_path`/`drc_violation`/`layer_limit`/`out_of_budget`/
      `unsupported_topology` + `blocker_nets`）；默认 `verify_mode="refuse"` 写入后立刻跑
      原生 `pcb_Drc.checkDetailed` 基线 Delta，新增 1 条 DRC 即立刻回滚；支持 `commit=false` 干跑。
    - **pour_pcb_copper**：实测无弹窗 `pcb_PrimitivePour.create` +
      `rebuildCopperRegionsByLayer`，支持顶/底层板框内缩或显式多边形铺铜、DRC Delta 拒收
      回滚与 `.epcb2` `POUR`/`POURED` 落盘核验。
    - **rip_pcb_net** 与 **rollback_routing_state**：不可变追加式会话历史
      （`rt-0000`..`rt-NNNN`），铁律保护板内既有预布与锁定铜皮，严禁删除或篡改非本会话图元。
- **制造包导出与独立校验闭环**（`easyeda_build_fabrication_package`，`effect="artifact_write"`）：
  可在 `read_only` 模式下安全执行且**零改动源工程**（导出前后全工程 SHA-256 哈希严格一致）。
  仅输出至受沙箱约束的 `EASYEDA_MCP_ARTIFACT_ROOT`（或工作区安全子目录，绝不写入源工程目录），
  前置校核未保存脏改动与原生 PCB DRC + 原理图-PCB 一致性门禁，无头导出真实 Gerber +
  Excellon 钻孔归档、UTF-16LE TSV BOM、UTF-16LE TSV 贴片坐标（CPL）及可选 3D STEP，
  经 Zip-Slip / 压缩炸弹安全解压与独立 Python 解析器逐项校验，最终生成逐文件 SHA-256
  `manifest.json` 并原子发布（`verified` 与 `diagnostic_only` 严格隔离；绝不自动下单或上传）。
- **可选 V2 Gateway 兼容轨（只读诊断/审查）**：仅对接官方 `easyeda/eext-run-api-gateway`
  协议（`127.0.0.1:49620–49629`），支持通过 `EASYEDA_MCP_GATEWAY_URL` +
  `EASYEDA_MCP_GATEWAY_TOKEN` 连接已有本地 Bridge，或显式配置
  `EASYEDA_MCP_TRANSPORT=gateway` + `EASYEDA_MCP_GATEWAY_SPAWN=1` 受控拉起内置固定版零依赖
  Node.js >= 20 Bridge（`MCP/EasyEDA/bridge/server.mjs`，单会话 Bearer Token 鉴权，
  参见 [Bridge 配置示例](examples/bridge_config.example.json)）。全部查询通过审核过的固定
  只读 `eda.*` 模板 + JSON 参数序列化执行，完整支持原理图/PCB/权威网表/库/DRC/Parity/Delta
  只读审查，严禁跨轨漂移。真实本地 Node Bridge + 模拟官方扩展 WS 协议端到端已实测通过；
  **真实 V3.2+ 桌面/网页版宿主仍标注为 `unverified`**（提供 `EASYEDA_MCP_GATEWAY_LIVE_TEST=1`
  显式真机联调入口），且 **Gateway 轨全部设计写入、保存/重载及制造包落盘均保守返回
  `UNSUPPORTED_CAPABILITY`**。
- **已连网/已连铜皮器件移动、已锁定 PCB 封装移动、跨页连线、多单元器件放置/连线、
  厂商黑盒自动布线（`submit_routing_job` / `autoRouting`）、4 层及以上内电层布线、
  原生拼板读写、Gateway 轨写入/保存/制造包落盘与外部自动下单/上传** 仍为 `UNSUPPORTED_CAPABILITY`。

权威连通性唯一来源是 `eda.sch_Netlist`；离线标签与几何不证明连通、NC 或 ERC/DRC 通过。
Delta 审查区分历史、新增、已解决问题；截断、不可用或范围不匹配时保持 incomplete/unavailable。

## 安装

Python >=3.11，在 `MCP/EasyEDA` 中：

```powershell
uv venv --python 3.11
uv pip install --python .venv/Scripts/python.exe -e ".[dev]"
$env:EASYEDA_MCP_WORKSPACE = "C:/明确允许访问的工作区"
$env:EASYEDA_MCP_MODE = "read_only"
.venv/Scripts/easyeda-agent-mcp
```

也可使用 venv + pip；锁定安装为 `uv sync --extra dev --frozen`。Unix 使用 `.venv/bin/`，
但其原生宿主尚未真机认证。不要混用 KiCad/ADS 虚拟环境。
手工合并 [客户端示例](examples/codex_config.example.toml)；`.env.example` 不会自动加载。
工作区必须存在且明确配置，不默认开放主目录。

## 只读使用

1. detect_environment/get_capabilities；发现阶段不启动工程。
2. offline 枚举保存工程，参数可为 `.eprj3` 文件夹、唯一清单所在目录或清单路径。
3. native 需明确 `EASYEDA_MCP_NATIVE_MCP=1` 并指定 `transport="native"`，只枚举已有会话。
   CLI 返回会话不代表工程已就绪；不能把冷启动未就绪误当空工程。
4. list_documents 后精确 bind。绑定不切页；原生读取发现当前页/工程不匹配时拒绝，绝不替你切页。
5. inspect/query/review 使用 binding；审查端点明确 page/component/pin/unit/net。
   原生空网名 `""` 表示未分配网络，不推断为 NC。review 的可选 `baseline` 用于 Delta。
6. 离线 Diff 始终 authoritative=false；原生读取覆盖当前页元件/引脚与官方网表，
   不冒充全绘图图元 schema 或完整 PCB 检查。

## V1 当前工程受控写入

```powershell
$env:EASYEDA_MCP_MODE = "controlled_write"
$env:EASYEDA_MCP_NATIVE_MCP = "1"
```

支持 `confirm=true` **直接改当前工程**，不要求外部审批系统，也不强制只能改副本；但必须：

1. `easyeda_preview_change(binding_id, operation)` 生成 preview_id、target_digest、
   base_revision、完整操作 Hash、epoch、预期差异及五分钟有效期，不修改工程。
   支持四项操作：
   - 属性：`{"action":"set_component_properties","component_id":"真实图元ID","properties":{"Value":"12k"}}`
   - 移动：`{"action":"move_component","component_id":"未连网图元ID","x":310,"y":110}`（原生 **0.01 inch** 单位）
   - 放置：`{"action":"place_component","library_uuid":"查库库ID","device_uuid":"查库器件ID","x":440,"y":220,"rotation":90,"designator":"SW1"}`
   - 连线：`{"action":"connect_pins","from_pin":{"component_id":"器件A","pin":"2"},"to_pin":{"component_id":"器件B","pin":"1"},"net":"NET_LINK"}`
   - PCB 移动/旋转/翻面：`{"action":"move_pcb_component","component_id":"未锁定未连铜皮PCB器件ID","x":25.4,"y":25.4,"unit":"mm","rotation":90,"layer":"bottom"}`
   - 原理图→PCB 同步：`{"action":"sync_schematic_to_pcb"}`（需先在原理图页采集权威 `easyeda_query_schematic_nets`）
   - PCB 受控布线：`{"action":"route_pcb_net","net":"MCP_TEST","advice":{"allowed_layers":["top","bottom"],"work_budget":25000},"verify_mode":"refuse","commit":true}`
   - PCB 受控铺铜：`{"action":"pour_pcb_copper","net":"GND","layer":"bottom","inset_mm":0.5,"verify_mode":"refuse","commit":true}`
   - 会话拆线与回溯：`{"action":"rip_pcb_net","net":"MCP_TEST","include_pours":true}` / `{"action":"rollback_routing_state","state_id":"rt-0001"}`
2. `easyeda_apply_change` 提交同一 binding、preview_id、target_digest、base_revision 及
   **严格布尔值 confirm=true**。写前重查 live 与全工程文件修订，验证目标/页/epoch/有效期/
   单次消费/操作 Hash，同工程文档的别名绑定共享串行锁。
3. `easyeda_save_and_verify` 再提交相同字段与确认：显式 save → 官方落盘 Barrier →
   官方画布 Barrier → 受控关页重开 → 无缓存 Source/官方网表与全工程原子复核。
   所有 opaque 内容也纳入计划外变更检查；持久化成功不等于 DRC 通过。
4. 写超时/断线进入 **OUTCOME_UNKNOWN**，绝不自动重试，整个服务的后续写入（含其他
   文档排队请求与 save）均阻断；Barrier/回读不一致为 **PERSISTENCE_UNVERIFIED**。
   同工程其他写入不能与尚未验证的全工程基线重叠。阻断状态目前仅驻留进程内；不得以重启
   绕过未知结果，应先调查实际工程，再明确建立新基线。

Source 属性是整表覆盖：禁止改库绑定/器件身份保留字段；preview 披露会在目标上实体化的
继承属性。V1 只认证工作区内本地文件夹工程，不认证云端落盘。原生没有修订 CAS/事务，
因此写入期间必须停止同用户 GUI/其他进程并发编辑；undo 不是事务保证。

## 验证

```powershell
.venv/Scripts/python probe_environment.py
.venv/Scripts/python -m pytest -q
.venv/Scripts/python stdio_smoke.py
# 真机测试双重显式启用；只操作自动创建并清理的临时副本：
$env:EASYEDA_MCP_LIVE_TEST = "1"
$env:EASYEDA_MCP_MODE = "controlled_write"
.venv/Scripts/python -m pytest tests/test_live_workflow.py -q -s
```

探针仅限 help/search/定向 doc，不启动 MCP 或工程；原生 MCP 使用真实 `--mcp stdio`。
上游只提供通用 help/discover/call，本包仅在内部以固定模板适配，绝不将通用入口或任意 JS
暴露给 Agent。路径门禁拒绝 traversal/UNC/ADS/link/reparse，哈希检查普通源漂移；
这不是抵御已控制同一账户攻击者的 OS 沙箱。

[原创渐进式 Skill](skills/easyeda-project-workflow/SKILL.md)。只做本地提交，不 push、不建 PR、
不操作远端，不改 KiCad/ADS。
