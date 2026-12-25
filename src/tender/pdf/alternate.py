"""Предупреждения о сканах и узлах, строгое чтение количества."""
import re


def quantity(cell):
    if re.fullmatch(r"\d{1,12}(?:[.,]\d+)?", cell):
        return float(cell.replace(",", "."))


def review_scans(doc):
    """Не менять тип и ручной выбор документа из-за одного имени файла."""
    if ((not doc.relevant or doc.jobs_only) and doc.scan_pages and not doc.duplicate_of
            and doc.doc_type.value in ("UNKNOWN", "PROJECT_SECTION") and doc.status == "ok"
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
