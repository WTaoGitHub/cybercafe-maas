"""Build the synthetic PDF used to check Unlimited-OCR-2 page windows.

Run with Pillow: python -B make_document_window_probe.py OUT.pdf --pages 6 --blank 5
Pages carry distinct RECORD and CHECK values. Pages 3 and 4 have one table row
each. For a blank page, expect its original page number and no layout blocks.
"""

import argparse
from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


def proof_pdf(count, blank=None):
    font = ImageFont.load_default(size=36)
    table_font = ImageFont.load_default(size=24)
    images = []
    try:
        for number in range(1, count + 1):
            image = Image.new('RGB', (640, 840), 'white')
            images.append(image)
            if number == blank:
                continue
            draw = ImageDraw.Draw(image)
            draw.text((50, 65), f'RECORD {8100 + number}', font=font, fill='black')
            draw.text((50, 135), f'CHECK {5402 + number * 11}', font=font, fill='black')
            draw.text((50, 205), 'Quarterly service report', font=table_font, fill='black')
            if number in (3, 4):
                draw.rectangle((48, 280, 540, 390), outline='black', width=2)
                draw.line((48, 330, 540, 330), fill='black', width=2)
                draw.line((280, 280, 280, 390), fill='black', width=2)
                draw.text((65, 292), 'Item number', font=table_font, fill='black')
                draw.text((300, 292), 'Amount', font=table_font, fill='black')
                draw.text((65, 342), f'ROW {3200 + number}', font=table_font, fill='black')
                draw.text((300, 342), f'{109 + number}.25', font=table_font, fill='black')
        output = BytesIO()
        images[0].save(output, format='PDF', append_images=images[1:], save_all=True, resolution=100)
        return output.getvalue()
    finally:
        for image in images:
            image.close()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('output', type=Path)
    parser.add_argument('--pages', type=int, choices=(3, 4, 6), required=True)
    parser.add_argument('--blank', type=int)
    args = parser.parse_args()
    if args.blank is not None and not 1 <= args.blank <= args.pages:
        parser.error('--blank must be within the selected document')
    with args.output.open('xb') as stream:
        stream.write(proof_pdf(args.pages, args.blank))
