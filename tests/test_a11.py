import json

import pytest
from tender.assemble.drawing import apply_reviews
from tender.pdf.alternate import quantity, node_warning, review_scans
from tender.schema import Position, SourceRef
from tender.ingest.inventory import DocumentRecord
from tender.extract.pdf_spec import TableContext, table_positions, extract
from tender.pdf.table import RawTable
from tender.llm.client import LLMUnavailable


@pytest.mark.parametrize("value,expected", [("4х2",None),("А-10",None),("",None),
                                             ("1/2",None),("0",0),("1,5",1.5)])
def test_cell(value,expected):
    assert quantity(value)==expected


def test_component_warning():
    msg = node_warning(SourceRef(file="drawing.pdf",page=8,row=3,snippet="7Л | Узел 2Л"))
    assert "7Л / 2Л" in msg and "с. 8" in msg
    assert not node_warning(SourceRef(file="a",snippet="Гайка М12"))


def test_unselected(tmp_path):
    d=DocumentRecord(path="X-КР_02.pdf",sha256="abc",size=9,ext=".pdf",pages=2,scan_pages=[2])
    assert "2" in review_scans(d)
    d.relevant=True
    assert not review_scans(d)
    class Broken:
        def page(self,*args):
            raise RuntimeError("ошибка модели")
    d.spec_pages=[2]
    r=extract(d,tmp_path/"missing.pdf",ocr=Broken())
    assert not r.positions and "ошибка модели" in str(r.warnings) and "2" in str(r.warnings)


@pytest.mark.parametrize("offline",[True,False])
def test_model_number_in_mark(offline):
    class Client:
        def extract_json(self,system,user,schema,model):
            if offline:
                raise LLMUnavailable("offline")
            return model.model_validate(dict(rows=[dict(row_ids=["r1"],name="Щит ЩР-25",
                quantity=25,mark=None,gost=None,unit="шт",note=None,category=None)]))
    table=RawTable(page=3,header=["Наименование","Кол.","Ед."],roles={"name":0,"qty":1,"unit":2},
                   rows=[["Щит ЩР-25","по месту","шт"]],ruled=True)
    r=table_positions(table,TableContext(doc_path="t.pdf",page=3,table_no=2),Client())
    assert r.positions[0].quantity is None and r.warnings


def test_review_only_blocks(tmp_path):
    ref=SourceRef(file="x.pdf",page=1,row=4,snippet="PDFium · 1. Кабели · 1 | Кабель")
    x=Position(name="Кабель",unit="м",quantity=8,sources=[ref])
    reg=tmp_path/"r.json"
    reg.write_text(json.dumps([dict(source=ref.model_dump(exclude_none=True),
        reference=dict(file="b.xlsx",sheet="Мат",row=10),value="9 м")]))
    apply_reviews([x],[],reg)
    assert x.quantity is None and x.qty_conflict and len(x.sources)==2
