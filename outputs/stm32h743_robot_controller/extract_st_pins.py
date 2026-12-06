import csv
import re
from pathlib import Path

import pdfplumber

root = Path(__file__).parent
source = root / "stm32h742xi_datasheet.pdf"
with pdfplumber.open(source) as pdf:
    for package_size, column in [(144, 2), (176, 5)]:
        pins = {}
        for page_index in range(63, 90):
            for table in pdf.pages[page_index].extract_tables():
                for row in table:
                    if len(row) < 14 or not row[column] or not row[8]:
                        continue
                    number = str(row[column]).strip()
                    if not re.fullmatch(r"\d{1,3}(?:\(\d+\))?", number):
                        continue
                    number = int(number.split("(")[0])
                    if not 1 <= number <= package_size:
                        continue
                    item = {
                        "pin": number,
                        "name": " ".join(str(row[8]).split()),
                        "alternate_functions": " ".join(str(row[12] or "").split()),
                        "additional_functions": " ".join(str(row[13] or "").split()),
                        "pdf_page": page_index + 1,
                    }
                    if number in pins and pins[number] != item:
                        raise ValueError(f"conflicting {package_size}-pin {number}: {pins[number]} vs {item}")
                    pins[number] = item
        if len(pins) != package_size or set(pins) != set(range(1, package_size + 1)):
            missing = set(range(1, package_size + 1)) - set(pins)
            raise ValueError(f"incomplete LQFP{package_size}: {len(pins)} pins, missing {missing}")
        with (root / f"stm32h743_lqfp{package_size}_pins.csv").open("w", newline="", encoding="utf-8") as stream:
            writer = csv.DictWriter(stream, fieldnames=list(next(iter(pins.values()))))
            writer.writeheader()
            writer.writerows(pins[index] for index in sorted(pins))
        print(f"Extracted {len(pins)} numbered LQFP{package_size} pins from ST DS12110 Rev 11")
