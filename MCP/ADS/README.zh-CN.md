# Keysight ADS MCP

这是一个面向 Keysight Advanced Design System 的安全、可复现 MCP Server。0.5 版组合了四条执行路径：

- Codex 通过 MCP Python SDK 2.x/stdio 发现并调用工具；
- Keysight EDA Toolbox 与 `hpeesofsim` 负责无界面电路仿真和数据集读取；
- ADS Python Addon 通过本机桥接编辑原理图/Layout、控制 ADS/DDS UI，并管理正在运行的工作区。
- ADS xxPro/EMPro Worker 异步运行已经配置好的 Momentum 或 FEM 分析，并导出 Touchstone/ADS Dataset 结果。

服务端不开放任意 Python、AEL、Shell 或无限制文件系统执行。

## 已验证目标

当前实现面向 Windows 上的 Advanced Design System 2026 Update 1。ADS 自带的 Python 3.13 只运行 Keysight Worker；MCP Server 使用独立 Python 虚拟环境。

## 安装

```powershell
Set-Location 'C:\path\to\EDA-Agent-Hub\MCP\ADS'
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

若注册表未识别 ADS，请指定安装目录：

```powershell
$env:ADS_INSTALL_ROOT = 'G:\Program Files\Keysight\ADS2026_Update1'
$env:PYTHONPATH = 'src'
.\.venv\Scripts\python.exe .\probe_environment.py
```

## 注册到 Codex

下面的脚本会生成含随机令牌的 `.runtime\bridge_config.json`，并注册 stdio MCP：

```powershell
.\register_codex_mcp.ps1 -InstallRoot 'G:\Program Files\Keysight\ADS2026_Update1'
```

`.runtime` 已被 Git 忽略。MCP Server 与 ADS Addon 会自动读取同一份主机、端口、令牌和工作区配置。手工配置示例位于 `examples\codex_config.example.toml`。修改 MCP 注册后需重启 Codex。

## 安装 ADS 内部 Addon

1. 关闭 ADS 后执行 `& '<ADS 安装目录>\tools\python\python.exe' .\ads_addon\install_addon.py`，然后启动 ADS；也可以在已打开的 ADS Python Console 中运行同一脚本；
2. 在 Codex 中调用 `ads_bridge_ping`。

在 ADS 内运行时，安装脚本使用官方 `keysight.ads.de.app.Addon` API；离线运行时，只更新用户 `eesof_addons.xml` 中同名条目并保留其他 Addon。桥接只监听回环地址，使用共享随机令牌，并通过 ADS/Qt 主线程执行数据库调用。需要卸载时，可在 ADS 内外运行 `ads_addon\uninstall_addon.py`。

## 最小真实仿真

在 Codex 中依次调用：

1. `ads_detect_environment`
2. `ads_create_voltage_divider_example`
3. 使用返回的网表和数据集名称调用 `ads_submit_circuit_simulation`
4. 轮询 `ads_get_job_status`
5. 检查 `ads_tail_job_log` 和 `ads_list_job_artifacts`
6. 对生成的 `.ds` 文件调用 `ads_dataset_info` 和 `ads_read_dataset_trace`

分压器网表来自 ADS 随附的 EDA Toolbox 官方示例。进程完成不代表射频设计指标达标，必须读取目标变量并验证结果。

## 工具分组

| 分组 | 工具 |
|---|---|
| 环境 | `ads_detect_environment`、`ads_detect_em_runtime` |
| 工作区文件 | `ads_generate_netlist`、`ads_archive_workspace`、`ads_unarchive_workspace` |
| 电路任务 | `ads_submit_circuit_simulation`、`ads_get_job_status`、`ads_list_jobs`、`ads_tail_job_log`、`ads_cancel_job`、`ads_list_job_artifacts` |
| 结果读取与验收 | `ads_dataset_info`、`ads_read_dataset_trace`、`ads_evaluate_rf_metrics` |
| 扫描与优化 | `ads_sweep_netlist_parameters`、`ads_optimize_netlist_parameters` |
| 实时工作区 | `ads_bridge_ping`、`ads_bridge_session_info`、`ads_bridge_workspace_info`、`ads_bridge_list_cells`、`ads_bridge_create_workspace`、`ads_bridge_open_workspace`、`ads_bridge_close_workspace` |
| 原理图/Layout | `ads_bridge_design_info`、`ads_bridge_validate_design`、`ads_bridge_open_design_window`、`ads_bridge_create_design`、`ads_bridge_edit_schematic`、`ads_bridge_place_component`、`ads_bridge_add_wire`、`ads_bridge_set_instance_parameters`、`ads_bridge_add_simulation_controller`、`ads_bridge_generate_layout` |
| ADS 界面 | `ads_bridge_list_windows`、`ads_bridge_manage_window`、`ads_bridge_list_ui_actions`、`ads_bridge_trigger_ui_action`、`ads_bridge_click_button` |
| EM 作业 | `ads_submit_em_simulation`、`ads_get_em_job_status`、`ads_list_em_jobs`、`ads_tail_em_job_log`、`ads_cancel_em_job`、`ads_list_em_job_artifacts`、`ads_get_em_result`、`ads_read_em_sparameter` |
| EM 界面触发 | `ads_bridge_run_em_simulation`（Momentum、RFPro、FEM） |
| Data Display | `ads_bridge_data_display_info`、`ads_bridge_data_display_save`、`ads_bridge_data_display_export_image` |
| 示例 | `ads_create_voltage_divider_example` |

## 原理图批量编辑

`ads_bridge_edit_schematic` 在一次 ADS 主线程操作中接收 `components`、`wires`、`parameter_updates` 和 `delete_instances`。目标可设为当前原理图，也可显式指定 `library/cell/view`。元件主单元使用 `{library, cell, view}`，坐标使用 ADS 用户单位 `[x, y]`。连线既可直接给出 `points`，也可用 `{from: {instance, pin/pin_index}, to: {...}, via: [...]}` 按元件引脚自动取连接点。

调用 `ads_bridge_open_design_window(library, cell, view)` 可打开并激活已有的 ADS Library:Cell:View。若要让绘图过程自动显示窗口，请在 `ads_bridge_edit_schematic`、`ads_bridge_place_component`、`ads_bridge_add_wire`、`ads_bridge_set_instance_parameters` 或 `ads_bridge_add_simulation_controller` 中同时传入指定的 `library`、`cell`、`view` 和 `open_window=true`。Addon 会在 ADS Qt 主线程通过应用层 API 先打开设计，再编辑同一个可见 DesignContext。

扫描与网格优化使用网表中的 `{{parameter}}` 占位符；每个 case 保存在独立目录中，可按数据集 block/variable 的 `first`、`last`、`min`、`max` 或 `mean` 指标选择最优结果。

## RF 指标验收与设计检查

`ads_evaluate_rf_metrics` 对 `.ds` 数据集中的指定频段执行有界评估。单变量指标支持 `magnitude`、`db`/`gain_db`、`phase_deg`、`real`、`imag`、`vswr`、`return_loss_db`、`insertion_loss_db` 和 `group_delay_ns`；四个 S 参数联合计算支持 `stability_k` 和 `stability_mu`。每个指标可设置 `<`、`<=`、`>`、`>=`、`between` 或 `outside` 目标，默认要求频段内所有点通过，也可对 `first`、`last`、`min`、`max` 或 `mean` 汇总值判定。

```json
{
  "dataset_path": "jobs/example/amplifier.ds",
  "block": "SP1.SP",
  "metrics": [
    {
      "name": "S11_spec",
      "kind": "db",
      "variable": "S[1,1]",
      "frequency_min": 2400000000,
      "frequency_max": 2500000000,
      "reduction": "max",
      "goal": {"operator": "<=", "target": -10, "scope": "all"}
    }
  ]
}
```

`ads_bridge_validate_design` 是只读检查。`rules` 可要求 schematic/layout、最少实例数、网络、地、仿真控制器、指定实例和指定非空参数。结果包含稳定的错误代码、上下文和 Pass/Fail；它不替代电气连通性、仿真收敛或指标验证。

## 异步 EM 求解闭环

`ads_submit_em_simulation` 使用 ADS 2026 随附的 xxPro/EMPro Python API 加载指定 `workspace/library/cell/view`，选择已有分析并在独立进程中运行。它不会重写基板、端口、网格或扫频设置；`engine` 声明期望的已配置分析类型，Worker 会在求解前核对实际 simulator。提交会产生外部求解和许可证占用，因此必须显式传入 `confirm=true`。

推荐顺序：

1. `ads_detect_em_runtime` 只读确认 xxPro/EMPro 运行时；
2. `ads_submit_em_simulation(..., engine="momentum"|"fem", confirm=true)`；
3. 轮询 `ads_get_em_job_status`，必要时查看日志或取消；
4. 仅在状态为 `COMPLETED` 后调用 `ads_get_em_result`；
5. 用 `ads_read_em_sparameter` 读取指定 `S[row,column]`，再验证带宽、回波损耗、插损等工程目标。

`COMPLETED` 的判据是 EM Worker 正常退出、`CircuitResults` 可读取且 Touchstone 文件成功导出。内置读取器支持有界的 Touchstone 1.x S 参数（RI/MA/DB）；Touchstone 2.x 暂不解析。进程完成仍不等于设计指标达标。

## 安全边界与当前限制

- 项目、网表、数据集、归档和结果路径必须位于 `ADS_MCP_WORKSPACE` 内；
- 实时写操作必须配置令牌；关闭或强制替换当前工作区必须传入确认短语 `CLOSE_CURRENT_WORKSPACE`；
- 长时间电路和 EM 仿真使用独立任务目录，支持状态、日志、产物清单和取消；
- 数据集读取限制返回点数，复数使用 `{real, imag}` 表示；
- RF 指标评估同样受 `ADS_MCP_MAX_RESULT_POINTS` 限制；超过上限会拒绝判定，避免把截断数据误报为全频段通过；
- 外部 Worker 会保留 `ADS_LICENSE_FILE`；若未设置，则自动探测标准位置的 Keysight `agileesofd.lic` 并作为 `ADS_LICENSE_FILE` 传入。MCP 不读取或返回许可证正文；
- 菜单、按钮、Layout 生成和 EM 启动必须显式传入 `confirm=true`；歧义动作默认拒绝执行；
- `ads_bridge_run_em_simulation` 只在活动视图中触发 Momentum/RFPro/FEM 界面动作；异步 EM 作业工具则跟踪进程并要求成功导出 S 参数。两者都不替代工程指标验收；
- Data Display PNG 导出截取 DDS 的真实页面窗口，因此要求 DDS 可启动并且目标页面可正常渲染；
- 未执行真实求解前，环境探测不会宣称许可证可用。

## 验证

```powershell
$env:PYTHONPATH = 'src'
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m compileall -q src tests ads_addon
.\.venv\Scripts\python.exe .\stdio_smoke.py
.\.venv\Scripts\python.exe .\live_bridge_smoke.py
& '<ADS 安装目录>\tools\python\python.exe' .\live_design_e2e.py
$env:ADS_INSTALL_ROOT = 'G:\Program Files\Keysight\ADS2026_Update1'
.\.venv\Scripts\python.exe .\circuit_e2e_smoke.py
```

`live_bridge_smoke.py` 要求 ADS 已启动并加载 Addon。它会通过一个全新的 stdio MCP 会话验证令牌握手、
活动工作区、可写库以及库中的单元/视图。若工作区有多个可写库，可通过
`ADS_MCP_SMOKE_LIBRARY` 指定要检查的库。

协议和信任边界详见 `ARCHITECTURE.md`。
