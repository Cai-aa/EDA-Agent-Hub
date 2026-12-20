# EDA Agent Hub

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

通过 AI Agent 驱动桌面 EDA 工具进行电路设计、布局布线、原生检查和制造导出。

| 模块 | 文档 |
| --- | --- |
| KiCad | 实时绘制原理图、PCB 布局走线、设计审查、BOM 和制造包。[中文](MCP/KiCad/README.zh-CN.md) · [English](MCP/KiCad/README.md) |
| Keysight ADS | ADS 桌面连接、电路和版图操作、仿真任务与结果检查。[中文](MCP/ADS/README.zh-CN.md) · [English](MCP/ADS/README.md) |
| EasyEDA Pro / 嘉立创 EDA 专业版 | 默认只读、权威网表/Delta 审查与真实 `.eprj3` 解析/Diff；4.1.128 受控属性修改/未连网器件移动，preview/confirm/持久化闭环。[中文](MCP/EasyEDA/README.zh-CN.md) · [English](MCP/EasyEDA/README.md) |

## 获取项目 / Clone

```powershell
git clone https://github.com/Cai-aa/EDA-Agent-Hub.git
```

各模块的 README 提供依赖安装、桌面应用连接和 MCP 客户端配置。 / See each module's README for its dependencies, desktop connection and MCP client configuration.

## 示例与研究 / Examples and research

- [STM32H743 机器人控制器](outputs/stm32h743_robot_controller/DESIGN_BASELINE.md)
- [NX 电源模块外壳](outputs/nx_power_module_enclosure/CAD_BRIEF.md)
- [PCB 与外壳设计文章](outputs/wechat_article_ai_pcb_nx/AI自动完成PCB电路设计和对应外壳三维建模设计.md)
- [KiCad Agent 调研](docs/kicad-agent-research.md)

## 开源协议 / License

本项目采用 [MIT License](LICENSE) 开源。 / This project is licensed under the [MIT License](LICENSE).
