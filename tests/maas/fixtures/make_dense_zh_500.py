"""Build a synthetic 500-page Chinese field report, its table truth and a transport pack.

make OUT --font FILE needs ReportLab, Pillow and an embeddable Chinese TrueType font.
restore PACK PDF reconstructs precisely the same PDF using only Python 3.8+ stdlib.
Output names must be fresh. All fieldmaps are visible synthetic measurements.
"""

import argparse
import gzip
import hashlib
import json
import mmap
import struct
from pathlib import Path

PAGES = 500
WIDTH, HEIGHT = 448, 433
MAGIC = b"ZH500F02"
STATIONS = ("青禾", "柳溪", "松桥", "桂岭", "东浦", "竹泉", "南湾", "北塘")
PROBES = ("背景观测", "边坡复测", "渠岸采样", "桥下对照", "林带巡测", "水面观测")
LUT = [bytes(i // 2 + bias for i in range(256)) for bias in range(129)]


def fieldmap(page):
    """A narrow diagonal measurement ridge, a second band, and independent sensor noise."""
    data = hashlib.shake_256(f"field-sheet-v1/{page}".encode()).digest(WIDTH * HEIGHT)
    lines = []
    for y in range(HEIGHT):
        ridge = (page * 7 + y // 2) % WIDTH
        chunks = []
        for x in range(0, WIDTH, 16):
            distance = min(abs(x - ridge), WIDTH - abs(x - ridge))
            bias = 14 + max(0, 75 - distance) + ((page + y // 12 + x // 32) % 37)
            start = y * WIDTH + x
            chunks.append(data[start:start + 16].translate(LUT[bias]))
        lines.append(b"".join(chunks))
    return b"".join(lines)


def table_truth(page):
    # Every native three-page boundary has a table above/below the page break.
    continuation = page > 1 and page % 3 == 1
    paired = continuation or page % 3 == 0
    first_page = page - 1 if continuation else page
    table_id = f"T{first_page:03d}"
    rows = []
    for local in range(3):
        index = 3 * (page - 1) + local + 1
        rows.append({"sequence": f"{index:04d}", "label": STATIONS[index % 8] + PROBES[index % 6],
                     "station_code": f"S{(index * 37) % 10000:04d}",
                     "value": f"{120 + (index * 43) % 800}.{(index * 7) % 10}"})
    return dict(id=table_id, continuation=continuation, crosses_page_break=paired, rows=rows)


def paragraphs(page):
    station = STATIONS[(page - 1) % len(STATIONS)]
    process = PROBES[(page - 1) % len(PROBES)]
    first = (
        f"{station}站本轮开展{process}。记录员沿固定路径依次检查上游断面、岸边样带和下游比对点。"
        "先抄录仪器编号、读数时刻和现场天气，再由另一名人员复读一次。遇到误差超过平行样正常波动的点位，"
        "保留原始读数，在备注栏写清复测位置及原因，交接时同时移交两次记录。")
    second = (
        "上午先检查测杆刻度、接头和电池状态，用同一桶标准水样核对零点。随后按照路线从较干燥的区域走向积水区域，"
        "每到新断面先停留片刻，等探头与环境达到稳定后读取数值。同一断面的三个平行样沿横向分布，"
        "采样期间避免踩踏上游沉积物，防止扰动影响后面的观察。")
    third = (
        "整理人员对比灰度分布与手工读数。若连续高值区跨过两个相邻网格，优先核对原始采样时间和设备位置，"
        "再检查岸坡阴影、水面反光及局部积水的影响。单独一个亮点保留在明细中，待下一轮核查其重复性。"
        "图中坐标以本次观测的左上角为原点，横向为沿岸方向，纵向为横断面方向。")
    fourth = (
        "交班时将原始表、现场草图和复核意见放在同一份记录内。对编号缺失或位置互换的条目，联系当班记录员核实，"
        "核实以前保留签收时间和原始版本。后续统计按报告中的测点编号关联上下页，"
        "同一张登记表跨页时延续行号和单位。档案管理员按站点和轮次登记，以便抽查同一位置的变化。")
    sections = [("现场经过", first), ("采样方法", second), ("资料判读", third), ("复核交接", fourth)]
    return sections if page % 2 else [sections[i] for i in (1, 0, 2, 3)]


def draw_table(doc, table, top):
    line = 16
    xs = [42, 106, 296, 411, 552]
    doc.setFont("CJK", 11)
    title = "监测样本登记表 " + table["id"] + ("（续表）" if table["continuation"] else "")
    doc.drawString(xs[0], top, title)
    y = top - 8
    doc.setLineWidth(.45)
    doc.setFillColorRGB(.91, .94, .95)
    doc.rect(xs[0], y - line, xs[-1] - xs[0], line, stroke=0, fill=1)
    doc.setFillColorRGB(.1, .12, .13)
    rows = [["序号", "测点项目", "测点编号", "读数（毫克／升）"]]
    rows += [[r["sequence"], r["label"], r["station_code"], r["value"]] for r in table["rows"]]
    for i, row in enumerate(rows):
        doc.line(xs[0], y - i * line, xs[-1], y - i * line)
        for x, cell in zip(xs, row):
            doc.setFont("CJK" if any(ord(c) > 127 for c in cell) else "Helvetica", 9.5)
            doc.drawString(x + 5, y - i * line - 12, cell)
    bottom = y - len(rows) * line
    doc.line(xs[0], bottom, xs[-1], bottom)
    for x in xs:
        doc.line(x, y, x, bottom)


def draw_map(doc, page, pixels, y):
    from PIL import Image
    from reportlab.lib.utils import ImageReader

    # drawImage registers the object. Store its grayscale bytes verbatim; this
    # permits exact reconstruction of the measured PDF without moving 97 MB.
    with Image.frombytes("L", (WIDTH, HEIGHT), pixels) as image:
        doc.drawImage(ImageReader(image), 42, y, width=150, height=145)
    name = doc._doc.getXObjectName(doc._formsinuse[-1])
    obj = doc._doc.idToObject[name]
    assert (obj.width, obj.height, obj.colorSpace) == (WIDTH, HEIGHT, "DeviceGray")
    obj._filters = ()
    obj.streamContent = pixels
    doc.setFont("CJK", 10)
    doc.drawString(207, y + 103, "图　断面观测灰度分布")
    doc.drawString(207, y + 83, "浅色表示测点读数较高，深色表示读数较低。")
    doc.drawString(207, y + 64, "亮带为局部异常范围，请与登记表共同复核。")
    doc.drawString(207, y + 45, f"图像均值 {sum(pixels) / len(pixels):.2f}　灰度范围 0 至 255")


def make(directory, font_path):
    from reportlab import rl_config
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.pdfgen.canvas import Canvas

    directory.mkdir(parents=True, exist_ok=True)
    pdf, pack, truth = [directory / name for name in ("probe.pdf", "document.pack.gz", "truth.json")]
    if any(p.exists() for p in (pdf, pack, truth)):
        raise FileExistsError("Use fresh output names")
    rl_config.useA85 = 0
    pdfmetrics.registerFont(TTFont("CJK", str(font_path)))
    all_pages = []
    with pdf.open("xb") as output:
        doc = Canvas(output, pagesize=A4, pageCompression=1, invariant=True)
        doc.setTitle("Synthetic field observations: Chinese text and continued tables")
        for page in range(1, PAGES + 1):
            marker, check = f"RECORD {page:03d}", f"CHECK {(691 * page + 1973) % 10000:04d}"
            table = table_truth(page)
            doc.setFillColorRGB(.08, .1, .12)
            doc.setFont("Helvetica-Bold", 16)
            doc.drawString(42, 803, marker)
            doc.drawRightString(552, 803, check)
            doc.setFont("CJK", 18)
            doc.drawString(42, 772, STATIONS[(page - 1) % 8] + "站水环境断面观测报告")
            if table["continuation"]:
                draw_table(doc, table, 745)
            y = 645 if table["continuation"] else 737
            sections = paragraphs(page)
            for heading, body in sections:
                doc.setFont("CJK", 11.5)
                doc.drawString(42, y, heading)
                y -= 17
                doc.setFont("CJK", 10.5)
                for i in range(0, len(body), 46):
                    doc.drawString(42, y, body[i:i + 46])
                    y -= 14
                y -= 10
            draw_map(doc, page, fieldmap(page), y - 150)
            if not table["continuation"]:
                draw_table(doc, table, 120)
            all_pages.append(dict(number=page, marker=marker, check=check, table=table,
                                  body=[s[1] for s in sections]))
            doc.showPage()
        doc.save()
    if not 97_000_000 <= pdf.stat().st_size <= 100_000_000:
        raise ValueError(f"PDF outside target: {pdf.stat().st_size}")
    with truth.open("x", encoding="utf-8") as output:
        json.dump(dict(pages=all_pages, window_pages=3), output, ensure_ascii=False)
    make_pack(pdf, pack)


def make_pack(pdf, pack):
    with pdf.open("rb") as original, mmap.mmap(original.fileno(), 0, access=mmap.ACCESS_READ) as pdf_data:
        with pack.open("xb") as target, gzip.GzipFile(fileobj=target, mode="wb", mtime=0) as out:
            out.write(MAGIC + hashlib.sha256(pdf_data).digest())
            pos = 0
            for page in range(1, PAGES + 1):
                pixels = fieldmap(page)
                start = pdf_data.find(pixels[:64], pos)
                if start < 0 or pdf_data[start:start + len(pixels)] != pixels:
                    raise ValueError(f"Could not locate fieldmap {page}")
                out.write(struct.pack(">I", start - pos))
                out.write(pdf_data[pos:start])
                pos = start + len(pixels)
            out.write(pdf_data[pos:])


def restore(pack, pdf):
    with gzip.open(pack, "rb") as data:
        if data.read(len(MAGIC)) != MAGIC:
            raise ValueError("Invalid fixture pack")
        expected = data.read(32)
        digest = hashlib.sha256()
        with pdf.open("xb") as out:
            try:
                for page in range(1, PAGES + 1):
                    length, = struct.unpack(">I", data.read(4))
                    if length > 3_000_000:
                        raise ValueError("Invalid prefix")
                    prefix = data.read(length)
                    if len(prefix) != length:
                        raise ValueError("Truncated prefix")
                    for chunk in (prefix, fieldmap(page)):
                        out.write(chunk)
                        digest.update(chunk)
                tail = data.read(3_000_001)
                if len(tail) > 3_000_000:
                    raise ValueError("Invalid tail")
                out.write(tail)
                digest.update(tail)
                if digest.digest() != expected:
                    raise ValueError("PDF reconstruction digest mismatch")
            except BaseException:
                pdf.unlink()
                raise
        return digest.hexdigest()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    cmd = parser.add_subparsers(dest="command", required=True)
    builder = cmd.add_parser("make")
    builder.add_argument("directory", type=Path)
    builder.add_argument("--font", required=True, type=Path)
    restorer = cmd.add_parser("restore")
    restorer.add_argument("pack", type=Path)
    restorer.add_argument("pdf", type=Path)
    args = parser.parse_args()
    if args.command == "make":
        make(args.directory, args.font)
    else:
        print(restore(args.pack, args.pdf))
