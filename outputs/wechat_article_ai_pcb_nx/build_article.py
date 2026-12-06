from __future__ import annotations

import base64
import html
from pathlib import Path

from docx import Document
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.section import WD_SECTION
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Cm, Pt, RGBColor


ROOT = Path(__file__).resolve().parent
ASSETS = ROOT / "assets"

TITLE = "AI自动完成PCB电路设计和对应外壳三维建模设计"
SUMMARY = "记录从安装KiCad MCP、完成5V/3.3V电源PCB设计，到利用NX生成对应上下壳和装配文件的完整过程。"

BLOCKS = [
    ("p", "这次我尝试让Codex分别连接KiCad和Siemens NX，从一条文字指令开始，完成电路设计、PCB布局布线、规则检查、三维模型导出，以及对应外壳的三维建模。最后得到了一套完整的KiCad工程、PCB三维模型、NX上下壳零件和装配文件。"),
    ("h2", "一、安装并配置KiCad MCP"),
    ("p", "我先使用GitHub上的KiCAD-MCP-Server项目，把它安装到本机，并将服务器启动命令加入Codex的全局MCP配置。项目地址是：https://github.com/mixelpixx/KiCAD-MCP-Server。"),
    ("p", "随后在KiCad 10的偏好设置中启用KiCad API，并确认KiCad自带的Python解释器路径能够被识别。完成配置后重启KiCad和Codex，让新的MCP连接生效。"),
    ("img", "01_kicad_api_settings.png", "KiCad 10中启用KiCad API并确认Python解释器"),
    ("p", "重新启动后，Codex可以直接在KiCad工程中创建和修改原理图、添加元器件、分配封装、设置网络、同步原理图与PCB、移动和排列器件、创建板框、完成PCB布线、执行ERC和DRC、保存工程文件，并导出PCB三维模型。后续操作不再需要逐项手工点击菜单，而是由我描述目标，Codex通过MCP调用KiCad完成。"),
    ("h2", "二、先做一个简单电路"),
    ("p", "连接确认后，我先让Codex创建一个简单电路，用它检查原理图、封装、PCB和三维查看这一整条流程是否能够正常工作。初版电路只放置了两针连接器J1、电阻R1和LED D1，并建立相应网络。"),
    ("p", "完成原理图后，Codex为器件分配封装，将器件同步到PCB，建立圆角矩形板框，再完成器件摆放和基础布线。KiCad的三维查看器能够正常显示电路板、焊盘、走线和器件模型，说明从MCP控制到PCB文件生成的流程已经跑通。"),
    ("img", "02_simple_pcb_3d.png", "用于验证流程的初版简单PCB三维效果"),
    ("h2", "三、把简单板扩展成5V和3.3V电源模块"),
    ("p", "确认基本流程可用后，我继续让Codex在原来的思路上增强电路功能。新版电路以5V输入和3.3V稳压输出为主，输入端增加500mA保险丝F1、SS14二极管D3和SMBJ5.0A器件D4，用于输入侧保护；稳压部分使用AMS1117-3.3，并在输入、输出两侧各放置一个10uF电容。"),
    ("p", "为了能够直接观察电源状态，板上增加了红色和绿色LED，并分别串联1k电阻。接口方面保留5V输入端J1，增加电源输出端J2，同时设置5V、3.3V和GND测试点。PCB四角加入M3安装孔，为后面的外壳固定预留位置。"),
    ("h2", "四、完成PCB布局、布线和检查"),
    ("p", "器件和网络确定后，Codex继续完成PCB布局。输入保护器件靠近输入端，稳压器和滤波电容放在中部，输出端和状态指示部分放在另一侧，测试点布置在便于探针接触的位置。板框最终确定为65 mm × 35 mm，四角采用圆角，并保留四个M3安装孔。"),
    ("p", "布局完成后，Codex根据+5V、+3V3、GND、VIN_RAW、VIN_FUSED和两路LED网络完成布线，并调整丝印文字和器件标号。最终运行KiCad DRC，报告显示0个违规、0个未连接焊盘和0个封装错误。"),
    ("img", "03_enhanced_pcb_2d.png", "完成布局和布线后的增强版5V/3.3V电源PCB"),
    ("h2", "五、导出PCB三维模型"),
    ("p", "PCB检查完成后，我让Codex从KiCad导出STEP三维模型。导出的文件为1_power_module.step，其中保留了板框、板厚、安装孔和器件空间位置。这个STEP文件随后作为NX外壳设计的尺寸参考。"),
    ("h2", "六、根据PCB尺寸设计NX外壳"),
    ("p", "接下来我把PCB的形状和安装信息交给NX MCP。外壳采用上下两件式结构，PCB位于下壳内部，顶盖从上方闭合。PCB外形为65 mm × 35 mm × 1.6 mm，外壳整体尺寸设计为72 mm × 42 mm × 20 mm，在电路板四周留出装配和壁厚空间。"),
    ("p", "下壳高度为8 mm，内部设置四个与PCB安装孔对应的支撑柱，支撑柱上设置2.7 mm盲孔。左右两侧根据输入、输出端子的位置开出接口窗口，窗口跨过上下壳分型位置，避免端子被壳体遮挡。"),
    ("img", "04_enclosure_base.png", "NX中生成的下壳，包含PCB支撑柱和端子开口"),
    ("p", "顶盖高度为12 mm，设置与下壳配合的定位边，并预留每侧0.30 mm的装配间隙。顶盖上有四个3.4 mm的M3通孔和6.4 mm的沉头空间，位置与下壳支撑柱保持一致。稳压器上方增加斜向散热孔，顶部还做了一个简单的下沉装饰面。"),
    ("img", "05_enclosure_lid.png", "NX中生成的顶盖，包含固定孔、定位边和散热孔"),
    ("p", "上下壳合并后，外壳包住PCB主体，端子从两侧窗口露出，安装孔和内部支撑位置保持对应。外壳造型以圆角矩形为主，没有增加复杂曲面，重点是先保证PCB能放入、端子可使用、顶盖能装配。"),
    ("img", "06_enclosure_closed.png", "上下壳合盖后的整体效果"),
    ("h2", "七、生成NX零件和装配文件"),
    ("p", "外壳几何完成后，Codex通过NX MCP生成下壳、顶盖和PCB参考件，并保存为NX可直接打开的PRT文件，同时保留STEP交换文件。最终文件包括power_module_enclosure_base.prt、power_module_enclosure_lid.prt、power_module_pcb_reference.prt和power_module_enclosure_assembly.prt。"),
    ("p", "几何检查中，下壳、顶盖和PCB参考件均为有效实体；上下壳之间没有实体相交，PCB与壳体也没有实体干涉。这个版本按首轮3D打印外壳处理，实际制造前仍需要根据打印机精度、螺钉规格和接线端子实物复核装配间隙。"),
    ("h2", "八、最后得到的结果"),
    ("p", "这次实际完成的内容包括KiCad MCP的安装和全局配置、简单电路的流程验证、5V/3.3V电源模块的PCB设计、DRC检查、PCB STEP模型导出，以及NX中的上下壳建模和装配文件生成。整个过程使用的核心方式都是先用文字说明要做什么，再由Codex通过对应MCP操作KiCad或NX，最后在软件中查看并检查生成结果。"),
]


def image_data_uri(path: Path) -> str:
    mime = "image/png"
    return f"data:{mime};base64,{base64.b64encode(path.read_bytes()).decode('ascii')}"


def build_html() -> None:
    parts = []
    for block in BLOCKS:
        kind = block[0]
        if kind == "p":
            parts.append(f"<p>{html.escape(block[1])}</p>")
        elif kind == "h2":
            parts.append(f"<h2>{html.escape(block[1])}</h2>")
        elif kind == "img":
            filename, caption = block[1], block[2]
            uri = image_data_uri(ASSETS / filename)
            parts.append(
                '<figure>'
                f'<img src="{uri}" alt="{html.escape(caption)}">'
                f'<figcaption>{html.escape(caption)}</figcaption>'
                '</figure>'
            )

    page = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(TITLE)}</title>
<style>
body {{ margin: 0; background: #f4f4f4; color: #222; font-family: -apple-system,BlinkMacSystemFont,"Segoe UI","Microsoft YaHei",Arial,sans-serif; }}
article {{ box-sizing: border-box; max-width: 760px; margin: 24px auto; padding: 42px 52px; background: #fff; }}
h1 {{ margin: 0 0 28px; color: #111; font-size: 30px; line-height: 1.35; font-weight: 700; }}
h2 {{ margin: 38px 0 16px; padding-left: 12px; border-left: 4px solid #256b45; color: #183f2c; font-size: 21px; line-height: 1.5; }}
p {{ margin: 0 0 18px; font-size: 16px; line-height: 1.95; text-align: justify; letter-spacing: 0.02em; }}
figure {{ margin: 24px 0 30px; }}
img {{ display: block; width: 100%; height: auto; border-radius: 4px; }}
figcaption {{ margin-top: 9px; color: #777; font-size: 13px; line-height: 1.6; text-align: center; }}
.summary {{ margin-bottom: 28px; padding: 13px 16px; background: #f4f7f5; color: #555; font-size: 14px; line-height: 1.8; }}
@media (max-width: 700px) {{ article {{ margin: 0; padding: 28px 20px; }} h1 {{ font-size: 25px; }} }}
</style>
</head>
<body>
<article>
<h1>{html.escape(TITLE)}</h1>
<div class="summary">{html.escape(SUMMARY)}</div>
{''.join(parts)}
</article>
</body>
</html>
"""
    (ROOT / f"{TITLE}.html").write_text(page, encoding="utf-8")


def set_cell_shading(paragraph, fill: str) -> None:
    p_pr = paragraph._p.get_or_add_pPr()
    shd = OxmlElement("w:shd")
    shd.set(qn("w:fill"), fill)
    p_pr.append(shd)


def build_docx() -> None:
    doc = Document()
    section = doc.sections[0]
    section.top_margin = Cm(2.0)
    section.bottom_margin = Cm(2.0)
    section.left_margin = Cm(2.4)
    section.right_margin = Cm(2.4)

    styles = doc.styles
    normal = styles["Normal"]
    normal.font.name = "Microsoft YaHei"
    normal._element.rPr.rFonts.set(qn("w:eastAsia"), "微软雅黑")
    normal.font.size = Pt(11.5)
    normal.paragraph_format.line_spacing = 1.6
    normal.paragraph_format.space_after = Pt(9)

    title = doc.add_paragraph()
    title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    run = title.add_run(TITLE)
    run.bold = True
    run.font.name = "Microsoft YaHei"
    run._element.rPr.rFonts.set(qn("w:eastAsia"), "微软雅黑")
    run.font.size = Pt(22)
    run.font.color.rgb = RGBColor(20, 20, 20)
    title.paragraph_format.space_after = Pt(18)

    summary = doc.add_paragraph()
    summary.paragraph_format.left_indent = Cm(0.45)
    summary.paragraph_format.right_indent = Cm(0.45)
    summary.paragraph_format.space_before = Pt(3)
    summary.paragraph_format.space_after = Pt(16)
    set_cell_shading(summary, "F1F5F2")
    r = summary.add_run(SUMMARY)
    r.font.size = Pt(10.5)
    r.font.color.rgb = RGBColor(80, 80, 80)

    for block in BLOCKS:
        kind = block[0]
        if kind == "h2":
            p = doc.add_paragraph()
            p.paragraph_format.space_before = Pt(15)
            p.paragraph_format.space_after = Pt(8)
            r = p.add_run(block[1])
            r.bold = True
            r.font.size = Pt(15)
            r.font.color.rgb = RGBColor(30, 91, 58)
        elif kind == "p":
            p = doc.add_paragraph(block[1])
            p.alignment = WD_ALIGN_PARAGRAPH.JUSTIFY
            p.paragraph_format.first_line_indent = Cm(0.74)
        elif kind == "img":
            filename, caption = block[1], block[2]
            p = doc.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p.paragraph_format.space_before = Pt(7)
            p.paragraph_format.space_after = Pt(3)
            p.add_run().add_picture(str(ASSETS / filename), width=Cm(15.5))
            cap = doc.add_paragraph()
            cap.alignment = WD_ALIGN_PARAGRAPH.CENTER
            cap.paragraph_format.space_after = Pt(10)
            r = cap.add_run(caption)
            r.italic = True
            r.font.size = Pt(9)
            r.font.color.rgb = RGBColor(115, 115, 115)

    props = doc.core_properties
    props.title = TITLE
    props.subject = SUMMARY
    props.keywords = "Codex, MCP, KiCad, PCB, NX, UG, 外壳设计"
    doc.save(ROOT / f"{TITLE}.docx")


def build_markdown() -> None:
    lines = [f"# {TITLE}", "", f"> {SUMMARY}", ""]
    for block in BLOCKS:
        if block[0] == "h2":
            lines.extend([f"## {block[1]}", ""])
        elif block[0] == "p":
            lines.extend([block[1], ""])
        elif block[0] == "img":
            lines.extend([f"![{block[2]}](assets/{block[1]})", f"*{block[2]}*", ""])
    (ROOT / f"{TITLE}.md").write_text("\n".join(lines), encoding="utf-8")


if __name__ == "__main__":
    build_html()
    build_docx()
    build_markdown()
    print(f"Created article package in: {ROOT}")
