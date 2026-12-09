# KiCad MCP

[English](README.md)

通过本地 MCP 在已打开的 KiCad 编辑器中逐步绘制，也可审查已保存的工程和导出制造资料。

## 安装与配置

安装 Python 3.11 或更高版本及 KiCad 10，在本目录创建独立环境。`ipc` 可选依赖提供 PCB 编辑器连接。

~~~powershell
uv venv --python 3.13
uv pip install --python .\.venv\Scripts\python.exe -e '.[ipc]'
~~~

在 Codex 配置中添加独立条目，并替换成你的实际路径。

~~~toml
[mcp_servers.kicad_native]
command = 'E:\Code\EDA-Agent-Hub\MCP\KiCad\.venv\Scripts\kicad-agent-mcp.exe'

[mcp_servers.kicad_native.env]
KICAD_MCP_WORKSPACE = 'E:\Designs'
KICAD_MCP_CLI = 'C:\Program Files\KiCad\10.0\bin\kicad-cli.exe'
~~~

重启 MCP 客户端后生效。使用实时工具（或显式调用 `connect_live_editor`）时，服务会先探测本机已运行的 KiCad IPC 会话：若目标工程已打开则直接连接；若本机尚未启动 KiCad，或当前 KiCad 打开的是其他工程 / 仅打开了工程管理器，则默认自动检查并启用对应版本 `kicad_common.json` 中的 `api.enable_server`，拉起同版本编辑器打开目标文档并等待 IPC 就绪后连接（已有实例占用默认 socket 时自动使用隔离的临时 socket 目录避免冲突）。可通过环境变量调整行为：

- `KICAD_MCP_AUTO_LAUNCH`：默认 `true`，设为 `false` 禁用自动拉起。
- `KICAD_MCP_LAUNCH_TIMEOUT`：默认 `30`（秒），等待拉起编辑器 IPC 就绪的超时时间。
- `KICAD_MCP_PCB_EDITOR` / `KICAD_MCP_SCH_EDITOR`：可选显式指定 `pcbnew` / `eeschema` 路径，默认从 `KICAD_MCP_CLI` 同目录推导。
- `KICAD_MCP_PCB_SOCKET` / `KICAD_MCP_SCH_SOCKET` / `KICAD_API_SOCKET`：多实例或无头模式下显式绑定目标 IPC 地址；显式绑定时不会额外拉起 GUI。服务始终会核对打开的文档路径。

## 实时绘制

PCB 实时工具使用 KiCad 10 或更新版的 IPC。原理图实时工具需要具备原理图 IPC 的 KiCad 11 开发版及相匹配的官方开发绑定。要试用原理图，可另建一个环境并安装本项目和固定的官方开发绑定。

~~~powershell
uv venv .venv-live --python 3.13
uv pip install --python .\.venv-live\Scripts\python.exe -e .
uv pip install --python .\.venv-live\Scripts\python.exe 'kicad-python @ git+https://gitlab.com/kicad/code/kicad-python.git@224f78a1db4e5ba2dfbd3b1ff52b4e2cad145733'
~~~

给该环境配置独立 MCP 条目，将启动程序改为 `.venv-live\Scripts\kicad-agent-mcp.exe`，并将 `KICAD_MCP_CLI` 指到同版本 KiCad 的 CLI。两个编辑器分别运行时，可用 `KICAD_MCP_SCH_SOCKET` 和 `KICAD_MCP_PCB_SOCKET` 指定各自的 IPC 地址，例如 `ipc://C:\...\kicad\api.sock`。

本工作区的 `.venv-live` 已安装 `kicad-python 0.10.0.dev0`，KiCad `10.99.0-7244-g261e1b10f3` 解包在 `.runtime/ki-7244`。用该目录下的 `bin/kicad.exe` 打开测试工程，同目录的 `bin/kicad-cli.exe` 用于校验。轻量包可使用已安装的符号库与封装库。

1. 打开目标原理图，用 `place_live_schematic_symbol` 在根图纸逐个放置库符号，用 `set_live_schematic_fields` 填写器件值或指定封装。给 `inspect_live_schematic` 传器件位号，回读准确的引脚坐标，再用 `add_live_schematic_wires` 画电气线段。坐标单位为 mm，传入十进制字符串，例如 `{"x_mm":"63.5","y_mm":"50.8"}`。
2. 保存原理图，在 KiCad 用 **从原理图更新 PCB（F8）** 导入封装和网络。对已在板上的封装用 `move_live_footprint` 逐个布局。`inspect_live_pcb_pads` 返回焊盘的绝对坐标和网络。
3. 用 `add_live_pcb_tracks` 在已有网络上逐段提交铜线。传入两个端点会画一段线。设置适用的铜层和线宽，完成后用原生 DRC 核验间距和连通性。

每次绘制调用对应一个可撤销的 KiCad 步骤。想逐步观看时，顺序执行工具，每次提交后查看画布。用 KiCad 的保存命令或 `save_live_document` 明确保存后，再跑网表检查、ERC、DRC 和一致性检查。实时铜线工具执行指定路径，复杂网络的路径规划由 Agent 或布线器提供。

## 使用

1. 用 `get_kicad_environment` 和 `inspect_project` 检查工作区内的 `.kicad_pro`，例如 `Demo/Demo.kicad_pro`，并获取原理图符号和封装 UUID。
2. 用 `query_schematic_nets` 按器件位号或网络名精确查询引脚连接。用 `check_design` 对已保存的文件执行 ERC、DRC 或带原理图一致性检查的 DRC。
3. 用 `inspect_live_board` 读回打开的 PCB，用 `select_live_footprint` 按 UUID 在编辑器中选中封装。实时位置可包含尚未保存的修改。
4. 用 `preview_project_change` 预览修改。移动封装的参数为 `{"operation":"move_footprint","uuid":"…","x_mm":"32.5","y_mm":"24"}`。修改器件值的参数为 `{"operation":"set_symbol_value","uuid":"…","value":"4.7k"}`。
5. 将同一修改和预览返回的 `source_revision`、`preview_id` 传给 `stage_project_change`。在 KiCad 打开返回的 `candidate_project` 进行复核。JSON 报告随副本保存，规则发现和检查执行错误分别返回。

副本编辑适用于使用标准库表的单页工程。移动封装只改变 X/Y 坐标，原有铜线保留在原坐标，移动后可能需要重布线。修改器件值会更新指定原理图符号的 Value 字段。原理图与 PCB 同步、布线及投板前工程复核目前在 KiCad 中完成。

## 原理图与 PCB 审查

- `review_saved_design` 运行原生 ERC，整工程范围还运行带原理图一致性检查的 DRC。可传入 `pin_expectations`，例如 `[{"reference":"R1","pin":"1","expected_net":"/SIGNAL"}]`。工具回读实际网名，返回规则发现、检查错误和所检查的文件修订。网名使用 KiCad 导出的完整名称。
- `compare_schematic_connectivity` 对比两个已保存工程，按位号和脚号返回新增、移除和改变网络的端点。通过 `next_offset` 继续读取。连接差异反映原理图网表成员，PCB 连通性由原生 DRC 检查。
- [KiCad 工程审查 Skill](skills/kicad-project-review/SKILL.md) 将这两个工具组织成 Agent 审查流程。[公开项目参考与许可记录](docs/upstream-integration.md)

## 准备制造交付文件

1. 保存原理图和 PCB，向 `audit_bom` 传入工程路径。它按位号提示缺少器件值、封装、数据手册、制造商名称或 MPN，也会标记同一制造商料号对应不同器件值或封装的情况。工具使用 KiCad 默认变体，筛除 DNP 和标记为不计入 BOM 的符号。制造商和料号默认读取 `Manufacturer` 和 `MPN`，可用 `manufacturer_field` 和 `mpn_field` 指定项目字段。
2. 向 `build_fabrication_package` 传入同一工程路径。如果要锁定已经审查过的版本，同时传入 `review_saved_design` 在整工程模式下返回的 `source_revision`。未排除的 ERC、DRC 错误和关键原理图与 PCB 不一致项会拦截打包。其他发现和已排除项仍保留在原生报告中。
3. 在工程旁的 `kicad-fabrication-*` 目录获取 ZIP。包内包含启用的铜层、板框和启用的阻焊、锡膏、丝印 Gerber，独立的 Excellon 金属化和非金属化孔文件，毫米单位的双面坐标 CSV、BOM 及其审计结果、原生 JSON 检查报告。清单记录保存的工程修订、KiCad 版本和各交付文件的 SHA-256。

ZIP 用于本地交接。下单前复核 BOM 提示，并按板厂和装配要求确认交付资料。

## 验证

~~~powershell
$env:KICAD_MCP_TEST_CLI = 'C:\Program Files\KiCad\10.0\bin\kicad-cli.exe'
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
~~~

原生测试使用独立的 stdio MCP 会话和临时 KiCad 工程。文件修改及路径约束测试可离线运行。

`tests/test_live_workflow.py` 用真实的 KiCad IPC 核验放置、连线、封装移动、加线及显式保存。设置 `KICAD_MCP_IPC_TEST_CLI` 指向新版 CLI 后可运行无头 PCB 用例，再设置 `KICAD_MCP_IPC_TEST_SCHEMATIC=1` 可运行原理图用例；设置 `KICAD_MCP_GUI_TEST_CLI` 可运行实机 GUI 自动拉起、直连复用与多工程切换用例。轻量版还可通过 `KICAD_MCP_IPC_DEVICE_LIBRARY` 指向现有的 `Device.kicad_sym`。桌面验收也通过同版的 Eeschema 和 PCB 编辑器运行了 MCP 放符号、连线、移动和画铜线。

实现依据 KiCad 的公开接口与文件规范。IPC 使用官方 MIT 许可的 `kicad-python`，CLI 使用单独安装的 KiCad。 [官方接口与依赖清单](README.md#implementation-sources)
