# STM32H743 工业/机器人控制板：设计基线（2026-09-23）

状态：**进行中，禁止下单**。这是选型、引脚与工艺约束的工作底稿；EasyEDA 工程中的原理图和 PCB 尚未完成，未通过 ERC/DRC。

## 嘉立创工艺与活动

- 目标 95 × 80 mm、真 6 层、1.6 mm、绿油、沉金、5 片、单片出货、不选阻抗控制制造服务、不用盲埋孔/HDI。嘉立创 [6 层优惠券规则](https://www.jlc.com/portal/q7i37576.html)列出这些条件，并明确禁止空白层冒充真 6 层。
- [优惠券分类说明](https://www.jlc.com/portal/server_guide_37587.html)于 2026-09-15 更新：6 层嘉立创 EDA 专用券要求 EDA 设计文件、订单工艺条件与晒单条件。账号持券、历史晒单和订单审核未核实，故不能保证免费资格。
- [JLCPCB PCBA 能力](https://jlcpcb.com/capabilities/pcb-assembly-capabilities)：经济型支持 6 层、1.6 mm、绿油/沉金、单面贴装；标准型可双面贴装。按任务的 L6 元件要求规划少量底面器件，故以标准型双面贴装为当前目标；最终 PCB、BOM/CPL 和实际订单需再次核实。
- [6 层标准叠层说明](https://jlcpcb.com/6-layer-pcb)可作为层功能参考；实际物理介质与铜厚需在布线前核对订单选用的标准 stackup。L1 元件/高速短线、L2 连续 GND、L3 FMC/密集信号、L4 分区电源与少量低速信号、L5 连续 GND、L6 低速/接口信号。L3/L4 的功能性布线与双地参考平面使六层承担实际用途。

## 关键架构决策

- MCU 选 **STM32H743IIT6 / LQFP176 / C89597**。原偏好 STM32H743ZIT6 / LQFP144 / C114408 仍有库存，但在 FMC、RMII、SDMMC、QSPI 和双 FDCAN 已固定后，144 脚要同时提供 4 路硬件编码器、8 路硬件 PWM、8 路直连 ADC 和多路 UART 的余量很小。176 脚方案通过 ST 原厂 DS12110 Rev 11 的逐脚 AF 检查，保留全部目标接口且仍为可检修的 LQFP。该器件实时库存 390（查询时），需下单前复查。
- SDRAM 选 **Winbond W9825G6KH-6I / 256 Mbit / 16 bit / TSOP54 / C97572**，32 MiB，工业温级。FMC 使用 SDRAM bank 1（PB5/6 为 CKE/CS），以避开 PC4/5 的 RMII RXD0/1 复用冲突。
- QSPI NOR 选 **Winbond W25Q128JVSIQ / 128 Mbit / SOIC8 / C97521**。256 Mbit WSON 备选库存少、封装更难返修；128 Mbit 满足原规格下限。
- 100BASE-TX PHY 选 **LAN8720AI-CP-TR / C17146**，工业温级 -40~+85°C；原 LAN8720A-CP-TR / C45223 的库属性为 0~+85°C，已在 EasyEDA 里替换，替换时 U4 尚无连线。RMII TX_EN 选 PG11、TXD0/1 选 PG13/14，使 PB10/11 可用于 USART3 扩展口，PB12/13 可用于 FDCAN2。
- 两路 CAN-FD 收发器候选 **TI TCAN1042VDRQ1 / C485806**，由 5 V 供电并使用 3.3 V VIO；须核对 VIO 引脚、保护器件、120 Ω 可选终端和数据手册应用电路。
- 两路 RS485 收发器候选 **MaxLinear SP3485EN-L/TR / C8963**；5 V 转 3.3 V 供电链采用 **TI TPS54360BDDAR / C524806** 加 **Silergy SY8089AAAC / C78988**。TPS54360B 的 9–24 V 输入保护、补偿、电感饱和及热设计仍需按数据手册计算，不能照搬示例参数。
- EEPROM 候选 **AT24C256C-SSHL-T / C6482**。I²C3 同时提供 EEPROM 和扩展口。
- 精确引脚计划见 `stm32h743iit6_pin_assignment.csv`，由 `plan_pins.py` 逐项验证 AF 与重复占脚。ST 数据表提取结果见 `stm32h743_lqfp176_pins.csv`。这些是规划证据，尚未证明原理图网络或实际电气连接正确。

## 已查关键料库存快照

下表由 easyeda-agent skill 的 `parts-select.py --online --qty 5` 查询嘉立创 SMT 目录，日期 2026-09-23；库存随时变化。`Basic/Extended` 是器件库级别，**不是**经济型/标准型整板装配服务。所有料号还需与最终 BOM 的封装、耐温、装配方式逐个对账。

| 功能 | 厂商 MPN | LCSC | 当时库存 | 库别 |
| --- | --- | --- | ---: | --- |
| MCU | ST STM32H743IIT6 | C89597 | 390 | Extended |
| SDRAM | Winbond W9825G6KH-6I | C97572 | 2875 | Extended |
| QSPI NOR | Winbond W25Q128JVSIQ | C97521 | 47963 | Basic |
| RMII PHY | Microchip LAN8720A-CP-TR | C45223 | 35282 | Extended |
| 工业温级 RMII PHY（现选） | Microchip LAN8720AI-CP-TR | C17146 | 26920 | Extended |
| CAN-FD ×2 | TI TCAN1042VDRQ1 | C485806 | 2580 | Extended |
| RS485 ×2 | MaxLinear SP3485EN-L/TR | C8963 | 315821 | Basic |
| 5 V Buck | TI TPS54360BDDAR | C524806 | 59803 | Extended |
| 3.3 V Buck | Silergy SY8089AAAC | C78988 | 54988 | Extended |
| EEPROM | Microchip AT24C256C-SSHL-T | C6482 | 41839 | Extended |
| microSD 卡座（带 CD） | SOFNG TF-015 | C113206 | 25952 | Extended |

## 尚待完成的门槛

1. 逐件补齐接口连接器、磁性件、TVS、时钟、电源电感/电容、MOSFET、运放/缓冲、端子与无源件的 SMT 目录与数据手册核对；计算供电、热、电压额定与 95% 贴片覆盖率。
2. 在 EasyEDA 的 12 张原理图页完成所有器件及真实连线，按 STM32H743、Winbond SDRAM 和 PHY 官方资料审核特殊引脚、时序与电源；ERC Error = 0 且逐条处理 warning。
3. 建立 95 × 80 mm 真 6 层 PCB；完成布局、关键路由、参考地、布线长度/差分、电源铜与 DRC Error = 0；保存并重载回读。
4. 3D、二次 SMT 库存、免费券订单条件和制造文件审查；Gerber/钻孔/BOM/CPL/装配图 RefDes 一致后才能评价可投产性。

## EasyEDA 工程事实

- 工程 UUID `9410c9bdc221854a2a872c3a4f222fd83b585ff9aefed279cae6924755801508`，工程名“STM32H743机器人工控制板”。
- 已通过 typed EasyEDA CLI 创建/回读 12 张模块原理图页；PCB1 关联到同一 schematic document。
- `02_MCU_CORE` 页 U1 已放置 **STM32H743IIT6 / C89597**，并更换为 A3 图纸。QSPI 六线与 SDMMC1 六线加卡检测共 13 个 MCU 脚，以及 FMC_D0/D1/D4/D5/D6/D8/D9/D13/D15 共 9 个 FMC 数据脚已连接。最新逐脚回读：U1:73（计划 FMC_D7）为空、U1:74=FMC_D8、U1:75=FMC_D9。U1:73 的旧标记/短线因视觉重叠经 typed `sch disconnect` 完整删除，重连时连接器在预读取阶段超时，故未落地；MCU 页随后 `sch save` 回执 `saved=true`。MCU 页一次完整 `sch check` 曾报告 3 处视觉 marker 重叠（D7/D4、D8/D5、D9/D6），删除 D7 后尚未获得完整复检，至少 D8/D5 与 D9/D6 的重叠待修。
- `03_SDRAM` 页 U2 W9825G6KH-6I/C97572 已放置。Winbond 原厂数据手册（W9825G6KH Rev A03）的 54 脚定义与 EasyEDA 符号逐脚核对；16 根 DQ、13 根地址、10 根控制、14 个电源/地脚已通过 typed CLI 连接并逐脚回读到计划网络，NC 40 脚已标注 no-connect。该页曾保存成功；最近一次 `sch check` 报 0 异网/重复网标/交叉线，但 marker-geometry 子检查因连接器无响应而被跳过，不能视为完整通过。外围去耦、时序和整板 ERC 尚未完成。
- `04_FLASH_SD` 页 U3 W25Q128JVSIQ/C97521 与 J1 TF-015/C113206 已放置。U3 的 8 脚、J1 的 13 脚均已通过 typed CLI 连接，逐脚回读到 QSPI、SDMMC、+3V3 和 GND 网络；J1 的 CD 开关极性尚需以实物/可靠原厂图核实。单页检查为 0 异网、0 重复网标，但 J1 相邻地脚的两个 GND 标记有 1 处视觉重叠；该页图签未填，外围上拉、ESD、去耦尚未完成。
- `05_ETHERNET` 页 U4 LAN8720AI-CP-TR/C17146 已放置并保存；`07_CAN_FD` 页 U5/U6 TCAN1042VDRQ1/C485806 已放置并保存；`08_RS485` 页 U7/U8 SP3485EN-L/TR/C8963 已放置并保存；`01_SYSTEM_POWER` 页 U9 TPS54360BDDAR/C524806 与 U10 SY8089AAAC/C78988 已放置并保存。上述器件仍未完成外围和实际连线。
- 连接器偶发重连和超时：多个写入命令超时但回读显示已落地。任何后续失败都先用 `sch list --include-pins`、单页 `sch check` 与保存/重载回读判断，不能直接重放。当前未运行完整 ERC，PCB 仍空白。
- 2026-09-23 约 05:11 UTC：`sch check` 在 SDRAM 页和 MCU 页持续出现内部 `schematic.components.list failed: connector did not respond`，每次耗时约 150 秒且跳过 marker-geometry；A3 MCU 页保存、重载和 `sch list` 可正常工作。依 easyeda-agent skill 的现场写入红线，暂停后续 live 写入，先修复或稳定 typed 校验回读，再继续连接/布局。此前 `sch bridge-check` 在 SDRAM 页读取 53 个 wire trees，报 0 bridge/0 orphan，但不能代替未执行的几何检查或整板 ERC。
- 2026-09-23 约 05:49 UTC：用户要求继续后复测，CLI/daemon/connector 同为 v1.5.2、EasyEDA Pro 3.2.186、health 单窗口。MCU 页无 `--page` 的 `sch check` 曾成功；SDRAM 页即使单独 `sch list --include-bbox --include-pins` 成功，`sch check` 仍在后续 `schematic.components.list` 读操作卡满 150 秒。MCU 端新增 3 根顶边数据线后，下一根 U1:73 的 typed `sch connect` 在预读取阶段因同一错误失败，独立回读也随即卡满 150 秒；后来保存成功，最终回读 U1:68/69/70 已连接、U1:73 未连接。按 Skill 持续回读失败红线，再次暂停现场写入。官方 GitHub Releases 当前 latest 仍为 v1.5.2，升级无解；需恢复宿主/连接器的稳定响应后才能继续。
- 2026-09-23 约 06:07 UTC：用户提供的 EasyEDA 扩展管理器截图显示连接器 v1.5.2 已启用、允许外部交互已勾选，底部日志出现 `liveness lost: 3 pings unanswered -> reconnect`。重连后 health 单窗口且 MCU 页 `sch check` 曾成功，但后续 U1:75 连接命令超时、回读显示已落地；U1:73 经 typed disconnect 后重连又因 `schematic.components.list failed: connector did not respond` 卡满约 150 秒，回读为空并已保存。连接器权限并非缺项，持续心跳丢失与读请求挂起仍未解决。依 Skill 红线再次暂停 live 写入；不重放任何超时命令。
