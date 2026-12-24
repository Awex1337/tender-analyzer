"""Проверка текстового слоя листов, отмеченных как сканы."""
import re
from contextlib import closing

import pdfplumber
import pypdfium2 as pdfium

from tender.schema import Position, SourceRef


def decode(text):
    # Некоторые CAD-шрифты записывают два байта UTF-8 одним кодом Unicode.
    def unpack(m):
        return ord(m[0]).to_bytes(2, "big").decode("utf8")
    return " ".join(re.sub("[\ud080-\ud0bf\ud180-\ud1bf]", unpack, text)
                    .replace("\x02", "").split())


def quantity(cell):
    if re.fullmatch(r"\d{1,12}(?:[.,]\d+)?", cell):
        return float(cell.replace(",", "."))


def read_grid(path, filename, page, warnings):
    with closing(pdfium.PdfDocument(str(path))) as doc:
        sheet = doc[page-1]
        text = sheet.get_textpage()
        raw = text.get_text_bounded()
        if not re.search("[\ud080-\ud0bf\ud180-\ud1bf]", raw):
            return []
        with pdfplumber.open(str(path)) as pdf:
            layer = pdf.pages[page-1]
            if sheet.get_rotation() or abs(layer.height-sheet.get_height()) > 1:
                return []

            def cell(box):
                if not box:
                    return ""
                x, y, right, bottom = box
                pad = min(2.5, (bottom-y)/6)
                return decode(text.get_text_bounded(x+1, layer.height-bottom+pad,
                                                    right-1, layer.height-y-pad))

            out = []
            for num, grid in enumerate(layer.find_tables(), 1):
                if len(grid.rows) < 3:
                    continue
                cols = [i for i,c in enumerate(grid.rows[0].cells) if c]
                if len(cols) != 9:
                    continue
                def values(row):
                    return [cell(row.cells[i]) for i in cols]
                header = values(grid.rows[0])
                if not all(h.lower().replace("-", "").startswith(k) for h,k in zip(
                        header, ("поз", "наимен", "тип", "код", "завод", "единиц",
                                 "количество", "масса", "примеч"))):
                    continue
                if values(grid.rows[1]) != list("123456789"):
                    continue
                section = ""
                for line, row in enumerate(grid.rows[2:], 3):
                    data = values(row)
                    pos,name,mark,code,maker,unit,count,mass,note = data
                    if not pos and re.match(r"^\d+\.\s+\D", name):
                        section = name
                        continue
                    where = f"{filename}, с. {page}, табл. {num}, ряд {line}"
                    if not re.fullmatch(r"\d+(?:\.\d+)*",pos) or not name:
                        if name or count or (pos and len(pos) < 30):
                            warnings.append(f"{where} — проверить строку {' | '.join(data)}")
                        continue
                    if not section or re.search("демонтаж|снимаем|работы|услуги",section,re.I):
                        warnings.append(f"{where} — проверить раздел {section} и строку {data}")
                        continue
                    q = quantity(count)
                    if q is None or not unit:
                        q = None
                        warnings.append(f"{where} — проверить графы 6 и 7")
                    src = SourceRef(file=filename,page=page,table=num,row=line,
                                    snippet=f"PDFium · {section} · " + " | ".join(data))
                    out.append(Position(name=name, mark=mark or code or None, section=section,
                        quantity=q, unit=unit.rstrip(".") or None, unit_raw=unit or None,
                        characteristics=" · ".join(filter(None,[code if mark else "",maker])) or None,
                        note=" · ".join(filter(None,[note, "Проверить количество" if q is None else ""])) or None,
                        confidence=.6, sources=[src]))
            return out


def review_scans(doc):
    """Не менять тип и ручной выбор документа из-за одного имени файла."""
    if (not doc.relevant and doc.scan_pages and not doc.duplicate_of
            and doc.doc_type.value == "UNKNOWN" and doc.status == "ok"
            and re.search(r"(?i)(?:^|[._ /-])КР(?:\d|[._ -]|$)", doc.path)):
        return (f"{doc.path} — КР вне автоматического разбора. Проверить спецификации "
                "на страницах " + ", ".join(map(str, doc.scan_pages)))


def node_warning(src):
    row = src.snippet or ""
    hit = re.search(r"\bУзел\s+(\d+[А-Я])\b", row, re.I)
    if hit:
        mark = row.partition("|")[0].strip()
        message = f"{src.file}, с. {src.page}, ряд {src.row} — количество узлов, состав отдельно"
        if mark and mark.upper() != hit[1].upper():
            message += f". Проверить {mark} / {hit[1]}"
        return message
