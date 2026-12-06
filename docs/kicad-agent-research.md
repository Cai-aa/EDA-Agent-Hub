# KiCad Agent 技术调研

调研日期为 2026-12-04。本文以 KiCad 官方文档、上游代码与项目自行披露的测试为依据。本轮本地核验是只读探测，闭环用例是拟议验收方案。

## 结论

先用现有 MCP 完成一个可重复的 KiCad 项目闭环。给 Agent 提供器件、引脚和网络的语义查询，把写操作变成可预览的结构化计划，最后用 KiCad 自己的读回和 ERC/DRC 判定结果。第一版以 Windows 上的 KiCad 10 为基线。在线 PCB 编辑走官方 IPC，原理图编辑走受控文件路径，检查和导出走 `kicad-cli`。MCP 负责把这些能力交给 Codex 等客户端，工程逻辑也应能脱离 Agent 在回归测试里运行。

## 同领域项目怎么做

| 项目 | 查到的实现 | 对本项目的启发 |
| --- | --- | --- |
| **Seeed Studio `kicad-mcp-server`** | 以原理图、PCB、网表分析为主，支持引脚级连通追踪，调用 `kicad-cli` 导出原理图网表和跑检查。原理图写入基于 S-expression，项目把这部分标为实验性，并明确列出连线可能没有形成电气连接、外部修改需要重开编辑器的问题。 | 首先给 Agent 通顺的项目摘要、Pin→Net→Pin 查询和规则报告。每次连线后用 KiCad 导出的网表核对端点集合。 [项目工具与编辑限制](https://github.com/Seeed-Studio/kicad-mcp-server#available-tools-reference) |
| **Konnect** | 用 Rust 单二进制和 KiCad 插件交付。打开的 PCB 走 IPC，原理图走 S-expression 引擎及原子写入，检查与导出交给 CLI，MCP 工具组按需载入。GitHub 显示项目于 2026-11-02 归档，代码标注 AGPL-3.0。 | 参考后端划分和分组暴露工具。采用源码前单独评估维护与许可成本。 [仓库、架构和许可](https://github.com/mixelpixx/Konnect) · [IPC 与原理图模块](https://github.com/mixelpixx/Konnect/tree/main/crates) |
| **`nmlsports/kicad-mcp`** | 常规 Python MCP 调 CLI 与 XML 网表，以独立 KiCad Python worker 查询磁盘 PCB，通过官方 `kicad-python` 改打开的板。用器件、区域、网络、间距等查询代替整板文件上下文，并区分实时状态与已保存文件。它提供了代码按 UUID 检测某些具体 KiCad 10.0.x 构建下的 IPC 往返元数据丢失。项目披露实测是 macOS 上的 10.0.6。 | 参考其紧凑查询、会话定位和 Undo 范围。Windows 上按目标 KiCad 小版本重测，重点比较封装 UUID、单元映射、焊盘制造属性及三维模型等未请求修改的数据。 [架构和实测范围](https://github.com/nmlsports/kicad-mcp#architecture) · [保存前后比较代码](https://github.com/nmlsports/kicad-mcp/blob/main/kicad_mcp/pcbfile.py) |
| **`nevenfo/kicad-agentic-mcp`** | 从 Konnect 派生，新增类型化计划、项目索引、引用检查、修订和幂等检查、快照回滚及验证证据。项目公布了 Windows 小规模对照回归的环境、输入和裁判，并区分简单原理图工作流与实机 PCB 工作流。 | 将自然语言规划与执行分开，用回归用例检验是否达到工程意图。上游自测适合参考测试设计，其对照结果仅对应所列版本和场景。 [设计说明](https://github.com/nevenfo/kicad-agentic-mcp) · [计划、状态、证据模块](https://github.com/nevenfo/kicad-agentic-mcp/tree/agentic/main/crates) · [PCB 实机评测](https://github.com/nevenfo/kicad-agentic-mcp/blob/agentic/main/docs/benchmark-pcb-live-v2.md) |
| **CopperMCP** | 用定点整数几何描述 PCB 区域，以带基础修订的候选方案承载布局或布线提案，在隔离副本上跑真实 KiCad DRC。项目将其标为 MVP-alpha，公开说明自动布线仅验证了专用夹具，在线写入接口当前仍返回 `capability_not_implemented`。 | 可借鉴其候选方案、约束绑定和验证证据来做自动布局或布线。但第一版可以从固定位置、固定走线及明确的原生操作做起。 [能力及其证据范围](https://github.com/seunghyukchoe/copper-mcp#what-it-can-do-today) |

华秋工程师的 KiCon 演讲也把取数上下文放在核心位置，其集成获取活动原理图、网表和用户选中对象，用于限定模型所看的设计范围。这个思路可以先用于本项目的只读查询。 [KiCon 演讲](https://www.youtube.com/watch?v=zt1Q-8t2Mfk) · [演讲材料](https://www.nextpcb.com/uploads/attach/blog/12.%20Ethan%20Chien%20-%20Context%20Engineering%20in%20AI-Powered%20KiCad%20Automation.pdf#page=6)

## KiCad 原生接口和版本边界

- **实时 PCB。** KiCad 9/10 的 IPC 需要正在运行的 GUI，只在 PCB 编辑器提供插件支持。Windows 采用命名管道，可能存在多个实例。建议用官方 `kicad-python`（`kipy`）绑定到目标工程和板，调用后读回对象，再保存及验证。官方支持由 `begin_commit` 分组、`push_commit` 提交到一个撤销步骤。该步骤之外仍需要单独检查磁盘保存、工程修订和原理图状态。 [IPC 官方说明](https://dev-docs.kicad.org/en/apis-and-binding/ipc-api/for-addon-developers/) · [官方 Board 绑定文档](https://docs.kicad.org/kicad-python-0.7.1/board.html)
- **原理图。** Windows KiCad 10 基线下，适配器按已发布的 `.kicad_sch` S-expression 规范处理工程副本或关闭的文件，修改后用原生 CLI 读回网表与 ERC，必要时重开 GUI。应保留已有 UUID、层级路径、实例数据及未修改节点，并在目标版本上做打开、保存、重读回归。开发文档列出 KiCad 11 新增无界面 IPC、绘图导出及原理图编辑器插件，项目方将 11 的发布列为 2027 年首要工作。建议保持适配器可换，并把生产能力绑定到当前实测小版本。 [原理图格式](https://dev-docs.kicad.org/en/file-formats/sexpr-schematic/) · [IPC 官方说明](https://dev-docs.kicad.org/en/apis-and-binding/ipc-api/for-addon-developers/) · [KiCad 年末公告](https://www.kicad.org/blog/2026/12/2026-End-of-Year-Fund-Drive-The-Year-Our-Contributors-Doubled/)
- **检查与交付。** `kicad-cli sch erc --format json --exit-code-violations ...` 执行电气规则检查，`pcb drc --format json --schematic-parity --exit-code-violations ...` 检查 PCB 设计规则及原理图一致性。`sch export netlist --format kicadxml ...` 可复算引脚连通，CLI 还可产出预览和制造文件。保留报告及被检查的工程修订。当工程存在已有违规，先记录基线、查看新增违规。规则检查还应配合预期网络和器件约束，用原理图与器件数据手册进行工程复核。 [KiCad 10 CLI 手册](https://docs.kicad.org/10.0/en/cli/cli.html)

## 当前工作区的复用机会

- 本轮探测显示，Codex 注册的 `mcp_servers.kicad` 指向 `E:/Code/CAE-Agent-Hub/MCP/KiCAD-MCP-Server/dist/index.js`。本地包为 `kicad-mcp` 2.7.0，标注 MIT。配置的 CLI 回报 10.0.1，伴随沙箱内创建文档目录的权限提示，未执行项目检查。只读工具 `get_backend_state` 和 `check_kicad_ui` 回报 SWIG 后端、IPC 未连接、UI 未运行、未加载工程或板。这套后端可用来做第一轮调用对照。建议用官方已发布的 10.0.8 建立新的 Windows 基准，并保留 10.0.1 的兼容性记录。 [KiCad 10.0.8 发布公告](https://www.kicad.org/blog/2026/10/KiCad-10.0.8-Release/)
- 本地 `sync_schematic_to_board` 实现以 `(ref, pad)` 匹配网表，直接保存 PCB 文件，未匹配的焊盘保持原状态。一般同步场景需要单独验证，尤其是原理图把已连接的引脚改为 NC 或改接另一个网络时。建议比较完整的保存前后引脚网络映射、KiCad 一致性报告和无关对象。源码位于 `E:/Code/CAE-Agent-Hub/MCP/KiCAD-MCP-Server/python/commands/schematic_handlers.py:3182`。
- `MCP/easyeda-agent/README.md` 已有结构化动作、确定性执行与验收、按电路块构建的流程，可以复用动作设计及证据返回方式。工作区已有的电源模块案例记录可参考。本轮在 `outputs` 中只找到相关历史文章和 CAD 产物，未找到其原生 KiCad 工程。 [EasyEDA 实现说明](../MCP/easyeda-agent/README.md#L23) · [历史电源模块案例](../outputs/wechat_article_ai_pcb_nx/AI自动完成PCB电路设计和对应外壳三维建模设计.md#L11)

## 第一版实施与验收

1. **连接与基线。** 只读探测产出 KiCad 版本、CLI 路径、目标工程、打开的 PCB、会话标识、已保存工程修订及可用能力。可用项目摘要、pin/net 和区域查询核对实际板。用现有 MCP 跑同一夹具，记录能复用的动作和缺口。有缺口时补薄的 Python stdio 适配层，通过 `kipy` 及 `kicad-cli` 直接调用对应能力。
2. **单一可重复用例。** 以小型低压两层板做第一份样例。找回历史电源模块的原生工程后，再从中提取一个小电路块。事先标出器件 `lib_id`、封装、预期 pin→net 集合、待改器件和放置目标。让 Agent 完成原理图小改、PCB 小改并保存。若 PCB 来自预置引脚映射和已有布局，结果明确记录来源及同步方式。
3. **有范围的修改。** `plan_changes` 先验证器件 UUID、引脚和网络是否存在，按工程修订生成预览。`apply_changes` 检查目标会话和修订后应用单批，回读变化。遇到多实例、磁盘与会话不一致、编辑器占用或后端不支持时，返回可诊断状态。原理图写入使用工程副本加修订检查，避免覆盖编辑器里的未保存内容。
4. **独立验收。** 在保存、重读之后核对预期 pin→net 集合、PCB 封装坐标和方向、未修改对象、ERC、DRC 与原理图一致性。设置负例验证错误板、过期修订、意外不连通、残留旧网络和规则冲突能被识别，验证撤销或恢复能还原目标修订。报告同时记录版本、工程路径、目标对象、变更摘要和原生报告路径。
5. **工程复核。** 第一版交付可定位、可复现的 KiCad 操作与验证结果。投板前的选型、额定值、电源和热设计、SI/PI、EMC、可制造性及 DFM 由相应工程师根据具体产品和板厂要求复核。
