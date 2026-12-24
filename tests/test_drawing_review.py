import json
import pytest

from tender.cli import main
from tender.config import work_dir
from tender.assemble.pipeline import run_assemble
from tender.edits import applied, open_edits, set_row, save_edits, transfer_saved
from tender.edited_export import build_edited_xlsx
from tender.schema import Position, PositionList, SourceRef, save_positions
from tender.safe_store import PENDING, DRAWING_REVIEWS


@pytest.fixture
def sample(tmp_path,monkeypatch):
    monkeypatch.setenv("TENDER_DATA_DIR",str(tmp_path))
    wd = work_dir("example")
    wd.mkdir(parents=True)
    src = SourceRef(file="other.pdf",page=7,row=22,table=2,snippet="PDFium · 3. Материалы · 8 | Труба")
    p = Position(name="Труба",unit="м",quantity=12.5,sources=[src])
    q = p.model_copy(deep=True)
    q.name="Труба стальная"
    q.sources[0].row=23
    save_positions(wd/"positions.json", PositionList(tender="example",origin="pipeline",positions=[p,q]))
    run_assemble("example")
    return wd, ["drawing-conflict","--tender","example","--file","other.pdf","--page","7",
                "--table","2","--row","22","--book","notes.xlsx","--sheet","Заявка",
                "--book-row","3","--author","Иван","--unit","м","--quantity","18"]


@pytest.mark.parametrize("option,value",[("--quantity","12,5"),("--quantity","nan"),
    ("--quantity","-1"),("--unit","кг"),("--page","2"),("--author"," "),("--book-row","0")])
def test_invalid_review(sample,option,value):
    wd,args=sample
    args[args.index(option)+1]=value
    assert main(args)==1
    assert not (wd/DRAWING_REVIEWS).exists() and not (wd/PENDING).exists()


def test_review_and_transfer(sample):
    wd,args=sample
    ps,e,_=open_edits(wd)
    assert ps[0].quantity==12.5
    e=set_row(e,0,ps[0],after=ps[0].model_copy(update={"note":"сохранить"}))
    save_edits(wd/"edits.json",e)
    assert main(args)==main(args)==0
    assert len(json.loads((wd/DRAWING_REVIEWS).read_bytes()))==1
    with pytest.raises(ValueError):
        build_edited_xlsx("example")
    run_assemble("example")
    transfer_saved(wd)
    ps,e,stale=open_edits(wd)
    assert not stale and ps[1].quantity==12.5 and not ps[1].qty_conflict
    p=applied(ps[0],e.rows[0])
    assert p.quantity is None and p.qty_conflict and len(p.sources)==2
    assert all(t in p.note for t in ("notes.xlsx","сохранить","12.5 м","18 м"))
    with pytest.raises(ValueError):
        set_row(e,0,ps[0],checked=True)
    with pytest.raises(ValueError):
        set_row(e,0,ps[0],after=ps[0].model_copy(update={"quantity":18}))
    original=(wd/"result.json").read_bytes()
    run_assemble("example")
    assert (wd/"result.json").read_bytes()==original


def test_source_changed(sample):
    wd,args=sample
    assert main(args)==0
    path=wd/"positions.json"
    path.write_text(path.read_text().replace("Труба","Кабель"))
    with pytest.raises(ValueError,match="Источник"):
        run_assemble("example")
    assert (wd/PENDING).exists()


def test_ambiguous(sample):
    wd,args=sample
    path=wd/"positions.json"
    obj=json.loads(path.read_bytes())
    obj["positions"]*=2
    path.write_text(json.dumps(obj))
    assert main(args)==1
    assert not (wd/DRAWING_REVIEWS).exists()
