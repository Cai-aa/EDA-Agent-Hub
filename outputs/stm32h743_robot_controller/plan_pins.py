"""Check an STM32H743IIT6/LQFP176 board pin plan against ST DS12110 Rev 11.

This is an external pin-planning aid. It does not create EDA schematic or PCB data.
"""
import csv
import re
from pathlib import Path

root = Path(__file__).parent
with (root / "stm32h743_lqfp176_pins.csv").open(encoding="utf-8", newline="") as stream:
    by_name = {re.match(r"P[A-Z]\d+(?:_C)?", r["name"]).group(): r for r in csv.DictReader(stream)
               if re.match(r"P[A-Z]\d+(?:_C)?", r["name"])}

assigned = {}
rows = []


def add(net, pin, function="GPIO", group=""):
    if pin not in by_name:
        raise ValueError(f"{net}: {pin} absent from LQFP176")
    if pin in assigned:
        raise ValueError(f"pin collision: {pin} = {assigned[pin]} and {net}")
    info = by_name[pin]
    functions = info["alternate_functions"].replace(" ", "")
    extra = info["additional_functions"].replace(" ", "")
    if function not in ("GPIO", "ADC") and function not in functions:
        raise ValueError(f"{net}: {pin} lacks {function}; datasheet says {info['alternate_functions']}")
    if function == "ADC" and "ADC" not in extra:
        raise ValueError(f"{net}: {pin} lacks ADC input")
    assigned[pin] = net
    rows.append({"group": group, "net": net, "pin_name": pin,
                 "pin_number": info["pin"], "peripheral_function": function,
                 "datasheet_pdf_page": info["pdf_page"]})


data = {0: "PD14", 1: "PD15", 2: "PD0", 3: "PD1", 4: "PE7", 5: "PE8",
        6: "PE9", 7: "PE10", 8: "PE11", 9: "PE12", 10: "PE13", 11: "PE14",
        12: "PE15", 13: "PD8", 14: "PD9", 15: "PD10"}
for bit, pin in data.items():
    add(f"FMC_D{bit}", pin, f"FMC_D{bit}", "SDRAM")
address = ["PF0", "PF1", "PF2", "PF3", "PF4", "PF5", "PF12", "PF13",
           "PF14", "PF15", "PG0", "PG1", "PG2"]
for bit, pin in enumerate(address):
    add(f"FMC_A{bit}", pin, f"FMC_A{bit}", "SDRAM")
for net, pin, af in [
    ("FMC_BA0", "PG4", "FMC_BA0"), ("FMC_BA1", "PG5", "FMC_BA1"),
    ("SDRAM_CLK", "PG8", "FMC_SDCLK"), ("SDRAM_RAS_N", "PF11", "FMC_SDNRAS"),
    ("SDRAM_CAS_N", "PG15", "FMC_SDNCAS"), ("SDRAM_WE_N", "PC0", "FMC_SDNWE"),
    ("SDRAM_CKE", "PB5", "FMC_SDCKE1"), ("SDRAM_CS_N", "PB6", "FMC_SDNE1"),
    ("SDRAM_DQM0", "PE0", "FMC_NBL0"), ("SDRAM_DQM1", "PE1", "FMC_NBL1"),
]:
    add(net, pin, af, "SDRAM")

for net, pin, af in [
    ("QSPI_IO0", "PF8", "QUADSPI_BK1_IO0"),
    ("QSPI_IO1", "PF9", "QUADSPI_BK1_IO1"),
    ("QSPI_IO2", "PF7", "QUADSPI_BK1_IO2"),
    ("QSPI_IO3", "PF6", "QUADSPI_BK1_IO3"),
    ("QSPI_CLK", "PF10", "QUADSPI_CLK"),
    ("QSPI_CS_N", "PG6", "QUADSPI_BK1_NCS"),
]:
    add(net, pin, af, "QSPI")

for net, pin, af in [
    ("SD_D0", "PC8", "SDMMC1_D0"), ("SD_D1", "PC9", "SDMMC1_D1"),
    ("SD_D2", "PC10", "SDMMC1_D2"), ("SD_D3", "PC11", "SDMMC1_D3"),
    ("SD_CLK", "PC12", "SDMMC1_CK"), ("SD_CMD", "PD2", "SDMMC1_CMD"),
]:
    add(net, pin, af, "microSD")

for net, pin, af in [
    ("ETH_REF_CLK", "PA1", "ETH_RMII_REF_CLK"),
    ("ETH_MDC", "PC1", "ETH_MDC"), ("ETH_MDIO", "PA2", "ETH_MDIO"),
    ("ETH_CRS_DV", "PA7", "ETH_RMII_CRS_DV"),
    ("ETH_RXD0", "PC4", "ETH_RMII_RXD0"),
    ("ETH_RXD1", "PC5", "ETH_RMII_RXD1"),
    ("ETH_TX_EN", "PG11", "ETH_RMII_TX_EN"),
    ("ETH_TXD0", "PG13", "ETH_RMII_TXD0"),
    ("ETH_TXD1", "PG14", "ETH_RMII_TXD1"),
]:
    add(net, pin, af, "Ethernet")

for net, pin, af, group in [
    ("USB_DM", "PA11", "OTG_FS_DM", "USB"),
    ("USB_DP", "PA12", "OTG_FS_DP", "USB"),
    ("CAN1_RX", "PB8", "FDCAN1_RX", "CAN-FD"),
    ("CAN1_TX", "PB9", "FDCAN1_TX", "CAN-FD"),
    ("CAN2_RX", "PB12", "FDCAN2_RX", "CAN-FD"),
    ("CAN2_TX", "PB13", "FDCAN2_TX", "CAN-FD"),
    ("SWDIO", "PA13", "JTMS-SWDIO", "Debug"),
    ("SWCLK", "PA14", "JTCK-SWCLK", "Debug"),
]:
    add(net, pin, af, group)

# TIM2, TIM3, TIM4 and TIM5 CH1/CH2 operate in encoder mode.
for group, triples in [
    ("ENC1", [("A", "PA15", "TIM2_CH1"), ("B", "PB3", "TIM2_CH2"), ("Z", "PB4", "GPIO")]),
    ("ENC2", [("A", "PC6", "TIM3_CH1"), ("B", "PC7", "TIM3_CH2"), ("Z", "PG10", "GPIO")]),
    ("ENC3", [("A", "PD12", "TIM4_CH1"), ("B", "PD13", "TIM4_CH2"), ("Z", "PD3", "GPIO")]),
    ("ENC4", [("A", "PH10", "TIM5_CH1"), ("B", "PH11", "TIM5_CH2"), ("Z", "PH12", "GPIO")]),
]:
    for label, pin, af in triples:
        add(f"{group}_{label}", pin, af, "Encoder")

for index, pin, af in [
    (1, "PI5", "TIM8_CH1"), (2, "PI6", "TIM8_CH2"), (3, "PI7", "TIM8_CH3"),
    (4, "PH6", "TIM12_CH1"), (5, "PH9", "TIM12_CH2"),
    (6, "PE5", "TIM15_CH1"), (7, "PE6", "TIM15_CH2"),
    (8, "PA8", "TIM1_CH1"),
]:
    add(f"PWM{index}", pin, af, "PWM")

for index, pin in enumerate(["PC2_C", "PC3_C", "PA0", "PA3", "PA4", "PA5", "PA6", "PB0"], 1):
    add(f"ADC_IN{index}", pin, "ADC", "ADC")

for net, pin, af, group in [
    ("DBG_TX", "PB14", "USART1_TX", "Debug UART"),
    ("DBG_RX", "PB15", "USART1_RX", "Debug UART"),
    ("RS485_1_TX", "PD5", "USART2_TX", "RS485"),
    ("RS485_1_RX", "PD6", "USART2_RX", "RS485"),
    ("RS485_2_TX", "PH13", "UART4_TX", "RS485"),
    ("RS485_2_RX", "PH14", "UART4_RX", "RS485"),
    ("UART_EXT_TX", "PB10", "USART3_TX", "UART expansion"),
    ("UART_EXT_RX", "PB11", "USART3_RX", "UART expansion"),
    ("SPI_SCK", "PI1", "SPI2_SCK", "SPI expansion"),
    ("SPI_MISO", "PI2", "SPI2_MISO", "SPI expansion"),
    ("SPI_MOSI", "PI3", "SPI2_MOSI", "SPI expansion"),
    ("SPI_CS_N", "PI0", "GPIO", "SPI expansion"),
    ("I2C_SCL", "PH7", "I2C3_SCL", "I2C / EEPROM"),
    ("I2C_SDA", "PH8", "I2C3_SDA", "I2C / EEPROM"),
]:
    add(net, pin, af, group)

# A and B nets of both RS485 links use the external transceivers; one GPIO per link drives DE and /RE.
for net, pin in [("RS485_1_DE", "PD4"), ("RS485_2_DE", "PH15"),
                 ("SD_DETECT", "PG7"), ("PHY_RESET_N", "PG12"),
                 ("USB_VBUS_SENSE", "PA10")]:
    add(net, pin, "GPIO", "Control")
add("VIN_MON", "PB1", "ADC", "Power monitor")

# Deliberately reserve the remaining free GPIOs for 8 digital inputs and 8 low-side output gates.
free = [pin for pin in by_name if pin not in assigned and pin not in
        {"PC13", "PC14", "PC15", "PH0", "PH1", "PA9", "PI8", "PI9"}]
if len(free) < 16:
    raise ValueError(f"only {len(free)} GPIOs available for 16 digital I/O channels")
for index, pin in enumerate(free[:8], 1):
    add(f"DI{index}", pin, "GPIO", "Digital input")
for index, pin in enumerate(free[8:16], 1):
    add(f"DO{index}", pin, "GPIO", "Digital output")

with (root / "stm32h743iit6_pin_assignment.csv").open("w", newline="", encoding="utf-8") as stream:
    writer = csv.DictWriter(stream, fieldnames=list(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
print(f"Assigned {len(rows)} unique GPIO pins; {len(by_name)-len(rows)} unassigned GPIO pins")
print("Remaining:", ", ".join(pin for pin in by_name if pin not in assigned))
