# MCU FMC 连线恢复点（2026-09-23）

工程 `STM32H743机器人工控制板`，页 `02_MCU_CORE`（UUID `3e24c0902a3e2962`）。本文件只是参数与现场状态记录；任何原理图变更都须经 EasyEDA typed CLI 执行，并在每次超时后回读。

## 已回读状态

- U1:68=FMC_D4、69=FMC_D5、70=FMC_D6。
- U1:73（FMC_D7）为空：旧 netport `41caea25486b93b3` 与 stub `485161dee7c8f1e0` 已被 typed `sch disconnect` 删除；重连命令在预读取阶段超时，最终脚位回读为空。
- U1:74=FMC_D8、75=FMC_D9。U1:75 写命令报超时，但随后脚位回读已连接，切勿直接重放。
- U1:76/77/78（FMC_D10/D11/D12）未连接。其余 FMC 地址及控制脚也尚未连接。
- 最近一次完整 `sch check` 在删除 U1:73 之前报告 3 处 netport 视觉重叠：D7/D4、D8/D5、D9/D6。删除 D7 后至少 D8/D5、D9/D6 待修，仍须重新运行检查取得事实结果。

## 顶边标记修复参数

U1 顶边针脚 y=205，离开芯片方向在 CLI 中是 `--direction down`（终点 y 减小），标记需 `--rotation 0`。以下 offset 仅是待测布局参数，不代表已写入或已验证：

| 引脚 | 网络 | 操作 | 建议 offset | 预期标记 y |
| --- | --- | --- | ---: | ---: |
| U1:73 | FMC_D7 | connect | 170 | 35 |
| U1:74 | FMC_D8 | disconnect 后 connect | 50 | 155 |
| U1:75 | FMC_D9 | disconnect 后 connect | 65 | 140 |
| U1:76 | FMC_D10 | connect | 95 | 110 |
| U1:77 | FMC_D11 | connect | 125 | 80 |
| U1:78 | FMC_D12 | connect | 155 | 50 |

已有 D4/D5/D6 标记高度约 125/95/65；上表把近邻标签在 y 方向错开至少 15 个单位。实际标记宽度与图框边界必须通过每次 `sch check` 的 `markerOverlaps` 和 `titleblockOverlaps` 回读确认。处理顺序：确认 health 单窗口与脚位现态，逐脚改动，失败先读取 pin/flag/wire，成功后 `sch check` 与 `sch bridge-check`，最后 `sch save`、typed reload、再回读。

## 连接器故障门槛

CLI/daemon/connector 均 v1.5.2，宿主 EasyEDA Pro 3.2.186。用户截图显示扩展已启用且允许外部交互，但日志出现 `liveness lost: 3 pings unanswered -> reconnect`。`schematic.components.list` 曾多次无响应直到 150 秒超时，含 `sch check` 后续几何读取及单脚 `sch connect` 的预读取。独立 `sch list` 有时又能成功。依 skill 的持续回读失败红线，须在宿主完整重启并稳定复测前停止现场写入。
