# KiCad MCP 与 Skill 的上游参考

调研日期为 2026-12-05。当前路线是基于 KiCad 官方接口独立实现。下文记录所借鉴的功能设计、验证方法及上游公开版本的许可声明。

## 可落地的做法

| 上游 | 可借鉴的做法与取舍 | 查到的许可 |
| --- | --- | --- |
| **`aklofas/kicad-happy`** | 将 Agent 审查流程和结构化事实提取结合，按可用证据区分工程文件读回、数据手册和启发式结论。第一版 Skill 可采用这一原则组织本项目的审查输出。复杂电源拓扑、EMC、SPICE 和器件采购各有独立证据要求，先保留独立入口。 | MIT，仓库有版权及许可全文。 [上游 Skill](https://github.com/aklofas/kicad-happy/blob/main/skills/kicad/SKILL.md) · [LICENSE](https://github.com/aklofas/kicad-happy/blob/main/LICENSE) |
| **Seeed Studio `kicad-mcp-server`** | 把网表导出和引脚级追踪组合起来。按位号和引脚返回网络、同网端点及原生来源。其原理图写入仍属实验性，上游提到看似连接的线可能并未形成电气连通，因此写入回归应检查目标引脚的实际网络。 | README 和包元数据都声明 MIT。本轮未查到单独的许可全文。 [工具与编辑限制](https://github.com/Seeed-Studio/kicad-mcp-server#available-tools-reference) · [包元数据](https://github.com/Seeed-Studio/kicad-mcp-server/blob/main/pyproject.toml) |
| **ProductOfAmerica `mcp-server-kicad`** | 上游 2026 年 10 月进入维护模式。自测在同一公共设计上的六项单次修改各跑三遍，插件完成 3/18，直接使用编码 Agent 完成 18/18。一组连续 20 次板上修改双方都完成，插件会话上下文约为对照的 1.8 倍。夹具未随报告发布，结果仅覆盖该设计、模型与配置。这里可借鉴原生网表、板文件、ERC 和 DRC 的裁判机制，用直接 CLI 作基线，再衡量 MCP 是否增加可靠性。 | 当前 README 声明 GPL-3.0-or-later，至 0.20.1 的发行版为 MIT。 [维护说明及自测](https://github.com/ProductOfAmerica/mcp-server-kicad#why-maintenance-mode) · [许可声明](https://github.com/ProductOfAmerica/mcp-server-kicad#license) · [现有验证 Skill](https://github.com/ProductOfAmerica/mcp-server-kicad/blob/main/skills/verification/SKILL.md) |
| **HackInvent `kicad-mcp`** | 插件用官方 `kicad-python` 绑定打开的 PCB，还提供 stdio 模式及按 socket 选择实例。实时读取与检查最后保存的文件有明确边界。其 README 将项目标为 alpha，测试使用模拟编辑器，公开说明真实界面验证仍待完成。保留该做法供下一步进行 Windows 实时会话验证。 | README、GitHub 许可标识和仓库文件清单显示 MIT。 [架构及验证范围](https://github.com/HackInvent/kicad-mcp#architecture-and-references) · [LICENSE](https://github.com/HackInvent/kicad-mcp/blob/main/LICENSE) |
| **`nevenfo/kicad-agentic-mcp`** | 通过类型化计划、项目修订、引用校验和回滚约束修改，并用 KiCad 读回裁定。第一版只读审查可先记录输入修订和命令证据，等写入时再加入变更预览、修订检查和撤销。 | AGPL-3.0。 [上游架构](https://github.com/nevenfo/kicad-agentic-mcp) · [LICENSE](https://github.com/nevenfo/kicad-agentic-mcp/blob/agentic/main/LICENSE) |
| **CopperMCP** | 给候选结果绑定原始板修订，按范围返回几何，在隔离副本运行真实 KiCad DRC。项目给出的在线写入能力仍未实现，可参考其修订绑定和证据模式，布局与布线暂留到后续实测。 | Apache-2.0。 [能力与限制](https://github.com/seunghyukchoe/copper-mcp#what-it-can-do-today) · [LICENSE](https://github.com/seunghyukchoe/copper-mcp/blob/main/LICENSE) |

## 已融入 v0.2.0

项目新增 `review_saved_design`、`compare_schematic_connectivity` 和原创的 [KiCad 工程审查 Skill](../skills/kicad-project-review/SKILL.md)。工具调用 KiCad 原生 CLI，按保存的工程输入记录修订，并在复核结束时检查输入是否变化。网表差异按位号和引脚给出实际的前后网名。

## 首个验证用例

准备一份有原理图和 PCB 的小型两层板，并保存两份输入状态。第一份原理图和 PCB 配对一致。第二份仅在原理图把已连接的引脚移到另一个网络，同时保留原 PCB。分别直接运行 `kicad-cli` 和通过 MCP 审查，比较原理图 XML 网表的目标引脚端点、原生 ERC、开启原理图一致性检查的 DRC，以及审查前后工程文件的摘要。第二份必须能显示原理图网络已变更，PCB 仍有原先的连接。增加一组 CLI 执行故障，让工具明确区分检查失败与发现违规。KiCad 文档说明了启用 `--exit-code-violations` 后原生检查的退出码 5 含义。 [KiCad 10 CLI 手册](https://docs.kicad.org/10.0/en/cli/cli.html)

下一步可在可丢弃的项目副本上做一次实时封装移动。先按工程与板绑定 IPC 会话，修改一个未锁定的封装，在编辑器读回坐标，保存重开后复查坐标、同板其他对象及原生 DRC。以实际成功的目标 KiCad 构建为依据，再扩展可写动作。 [KiCad 官方 IPC 说明](https://dev-docs.kicad.org/en/apis-and-binding/ipc-api/for-addon-developers/)

## BOM 审计与本地制造交付包

截至 2026-12-06 核对了以下三个指定项目。这里记录功能设计来源，项目通过 KiCad 官方接口和自有代码实现。

- **`mixelpixx/KiCAD-MCP-Server`（MIT）。** 上游把 Gerber、钻孔、贴片坐标和原理图 BOM 作为专门的原生 CLI 导出。可沿用这类参数边界，从同一已保存修订运行所需命令，逐项核对文件清单、非空结果与哈希。上游发行说明曾修复 Gerber 返回路径与实际写入不一致的问题。 [原生导出清单](https://github.com/mixelpixx/KiCAD-MCP-Server/blob/main/docs/TOOL_INVENTORY.md) · [发行说明](https://github.com/mixelpixx/KiCAD-MCP-Server/releases) · [LICENSE](https://github.com/mixelpixx/KiCAD-MCP-Server/blob/main/LICENSE)
- **`oaslananka/kicad-mcp-pro`（项目自有源码 AGPL-3.0-only）。** 上游分别定义项目检查、制造包导出、机器可读证据与清单，正式发布包依赖整个项目检查结果。本项目可借鉴这条因果链，将原生 ERC、DRC 与原理图一致性结果绑定到被导出的工程修订，记录实际生成文件及 SHA-256。上游的板厂 DFM、放行审批与交付服务仅作设计参考。 [上游发布流程](https://github.com/oaslananka/kicad-mcp-pro/blob/main/docs/development/architecture.md) · [证据和清单工具](https://github.com/oaslananka/kicad-mcp-pro/blob/main/docs/tools-reference.generated.md) · [许可声明](https://github.com/oaslananka/kicad-mcp-pro#license)
- **`aklofas/kicad-happy`（MIT）。** 上游 BOM Skill 以位号、值、封装、MPN、制造商、Datasheet 和 DNP 等字段串起审查与采购。本项目使用 KiCad 原生 BOM 导出，按位号报告字段缺失和同一料号对应不同器件值或封装，并识别不装配状态。 [BOM Skill](https://github.com/aklofas/kicad-happy/blob/main/skills/bom/SKILL.md) · [LICENSE](https://github.com/aklofas/kicad-happy/blob/main/LICENSE)

v0.4.0 已实现 `audit_bom` 和 `build_fabrication_package`。测试覆盖四层板制造包、清单逐项哈希复算、旧修订拦截和网络不一致拦截。板厂定制规则和装配坐标的工程复核由实际接收方完成。 [KiCad 10 原生导出命令](https://docs.kicad.org/10.0/en/cli/cli.html)
