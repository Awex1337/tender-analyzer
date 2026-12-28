"""Локальные программы печатают списки и данные, как настоящие утилиты."""

import io
import json
import sys
import zipfile
import zlib
from pathlib import Path

import pytest

from tender.ingest import unpack
from tender.ingest.pipeline import build_inventory


@pytest.fixture
def package(tmp_path, monkeypatch):
    tools = tmp_path / "tools"
    tools.mkdir()
    monkeypatch.setenv("PATH", str(tools))
    root = tmp_path / "files"
    root.mkdir()
    (root / "том.rar").write_bytes(b"original")
    return root


def program(root, tool, body):
    exe = root.parent / "tools" / tool
    exe.write_text(f"""#!{sys.executable} -B
import os, sys, time
from pathlib import Path
args = sys.argv[1:]
assert sys.stdin.buffer.read() == b""
with Path({str(root.parent / 'log')!r}).open("a") as log:
    print({tool!r}, Path.cwd(), file=log)
{body}
""")
    exe.chmod(0o700)


def calls(root):
    return [line.split(" ", 1)[0] for line in (root.parent / "log").read_text().splitlines()]


def listing(name="Папка/Лист.txt", size=4, kind="File", crc=None):
    fields = f"        Name: {name}\n        Type: {kind}\n        Size: {size}\n"
    if crc is not None:
        fields += f"       CRC32: {crc:08X}\n"
    return fields


def unrar(root, data=b"test", info=None, action=""):
    if info is None:
        info = listing(crc=zlib.crc32(b"test"))
    program(root, "unrar", f"""
assert "-p-" in args and "-cfg-" in args
if args[0] == "lt":
    print("Details: RAR 1.5\\n")
    print({info!r})
else:
    assert args[0] == "p"
    sys.stdout.buffer.write({data!r})
    sys.stdout.buffer.flush()
    {action}
""")


def unar(root, name="Папка/Лист.txt", data=b"test"):
    report = {"lsarContents": [{"XADFileName": name, "XADFileSize": len(data)}]}
    program(root, "lsar", f"print({json.dumps(report)!r})")
    program(root, "unar", f"""
assert args[args.index("-o")+1] == "-" and "-nr" in args
sys.stdout.buffer.write({data!r})
""")


def seven(root):
    program(root, "7z", """
if args[0] == "l":
    print("Type = 7z\\n----------\\nPath = Папка/Лист.txt\\nSize = 4")
else:
    assert "-so" in args
    sys.stdout.buffer.write(b"test")
""")


def test_inventory_from_unrar(package):
    unrar(package)
    unar(package)
    inventory = build_inventory(package, package.parent / "work", "demo")
    records = {record.path: record for record in inventory.documents}
    member = "том__unpacked/Папка/Лист.txt"
    assert set(records) == {"том.rar", member}
    assert "unrar (первая попытка)" in records["том.rar"].warnings[0]
    assert (package.parent / "work/files" / member).read_bytes() == b"test"
    assert (package / "том.rar").read_bytes() == b"original"
    assert calls(package) == ["unrar", "unrar"]


@pytest.mark.parametrize("tool", ["unar", "7z"])
@pytest.mark.parametrize("ext", ["rar", "7z"])
def test_available_tools(package, tool, ext):
    name = f"том.{ext}"
    (package / "том.rar").rename(package / name)
    if ext == "7z":
        unrar(package)
    if tool == "unar":
        unar(package)
    seven(package)
    message, = unpack.unpack_all(package)[name]
    assert f"программой {tool}" in message
    assert ("unrar отсутствует" in message) == (ext == "rar")
    assert calls(package) == (["lsar", "unar"] if tool == "unar" else ["7z", "7z"])
    assert (package / "том__unpacked/Папка/Лист.txt").read_bytes() == b"test"


def test_clean_retry_after_partial_exit(package):
    unrar(package, b"ba", action="""Path("lost.zip").write_bytes(b"junk")
    print("Unsupported method", file=sys.stderr)
    sys.exit(2)""")
    unar(package)
    seven(package)
    message, = unpack.unpack_all(package, max_total_bytes=4)["том.rar"]
    assert "unar (резерв" in message and "метод сжатия" in message
    assert calls(package) == ["unrar", "unrar", "lsar", "unar"]
    folders = [line.split(" ", 1)[1] for line in (package.parent / "log").read_text().splitlines()]
    assert folders[0] != folders[2] and not any(Path(p).exists() for p in folders)
    assert {p.name for p in package.rglob("*") if p.is_file()} == {"том.rar", "Лист.txt"}
    assert (package / "том__unpacked/Папка/Лист.txt").read_bytes() == b"test"


def test_refuse_lost_member_on_retry(package):
    unrar(package, b"test", listing() + "\n" + listing("other.txt"))
    unar(package)
    message, = unpack.unpack_all(package)["том.rar"]
    assert "неполная" in message and "ранее найденные" in message
    assert list(package.iterdir()) == [package / "том.rar"]


@pytest.mark.parametrize(("content", "reason"), [
    (b"", "неполная"), (b"te", "неполная"), (b"fake", "контрольная сумма"),
    (b"test!", "больше указанного"),
])
def test_zero_exit_not_enough(package, content, reason):
    unrar(package, content)
    assert reason in unpack.unpack_all(package)["том.rar"][0]
    assert list(package.iterdir()) == [package / "том.rar"]


def test_all_failed(package):
    for tool, text in [("unrar", "Unsupported method"), ("lsar", "Archive parsing failed"),
                       ("7z", "Unexpected end of archive")]:
        program(package, tool, f"sys.exit({text!r})")
    program(package, "unar", "sys.exit(1)")
    message, = unpack.unpack_all(package)["том.rar"]
    assert all(word in message for word in ("не распакован", "метод", "разобрать", "повреждения"))
    assert calls(package) == ["unrar", "lsar", "7z"]
    assert list(package.iterdir()) == [package / "том.rar"]


@pytest.mark.parametrize(("info", "reason"), [
    (listing() + "       Flags: encrypted ", "пароль"),
    ("Details: RAR 1.5, volume\n\n" + listing(), "многотомный"),
    (listing("../x"), "небезопасный"), (listing("a\\..\\x"), "небезопасный"),
    (listing("/outside"), "небезопасный"), (listing("C:/x"), "небезопасный"),
    (listing(kind="Unix symbolic link"), "ссылка"),
    (listing() + "\n" + listing(), "совпадение"),
])
def test_no_extraction_or_retry_after_refusal(package, info, reason):
    unrar(package, info=info)
    unar(package)
    assert reason in unpack.unpack_all(package)["том.rar"][0]
    assert calls(package) == ["unrar"]
    assert list(package.iterdir()) == [package / "том.rar"]


def test_empty_archive(package):
    unrar(package, info="Details: RAR 1.5")
    assert "список файлов пуст" in unpack.unpack_all(package)["том.rar"][0]
    assert calls(package) == ["unrar"]


@pytest.mark.parametrize("link", [False, True])
def test_never_overwrite_existing_target(package, link):
    target = package / "том__unpacked"
    if link:
        target.symlink_to(package.parent)
    original = target / "Папка/Лист.txt"
    original.parent.mkdir(parents=True)
    original.write_bytes(b"original")
    unrar(package)
    assert "совпадение" in unpack.unpack_all(package)["том.rar"][0]
    assert original.read_bytes() == b"original"
    assert not (package.parent / "log").exists()


@pytest.mark.parametrize("declared", [2, 4])
def test_global_limit_prevents_retry(package, declared):
    with zipfile.ZipFile(package / "a.zip", "w") as zf:
        zf.writestr("x.txt", b"123")
    unrar(package, info=listing(size=declared))
    unar(package)
    with pytest.raises(unpack.UnpackError, match="лимит"):
        unpack.unpack_all(package, max_total_bytes=6)
    assert calls(package) == ["unrar"] * (2 if declared == 2 else 1)
    assert not (package / "том__unpacked").exists()


def test_nested_zip_depth(package):
    content = io.BytesIO()
    with zipfile.ZipFile(content, "w") as zf:
        zf.writestr("лист.txt", b"test")
    data = content.getvalue()
    unrar(package, data, listing("часть.zip", len(data)))
    messages = unpack.unpack_all(package, max_depth=1)
    assert "глубина" in messages["том__unpacked/часть.zip"][0]
    assert not (package / "том__unpacked/часть__unpacked").exists()


def test_timeout_and_cleanup(package, monkeypatch):
    monkeypatch.setattr(unpack, "_EXTERNAL_TIMEOUT", 0.5)
    unrar(package, b"te", action="time.sleep(20)")
    unar(package)
    message, = unpack.unpack_all(package)["том.rar"]
    assert "таймаут" in message and "unar (резерв" in message
    assert not list(package.glob(".unpack-*"))


def test_interrupt_cleans_staging(package, monkeypatch):
    unrar(package)

    def interrupt(*args):
        raise KeyboardInterrupt

    monkeypatch.setattr(unpack, "_write_stream", interrupt)
    with pytest.raises(KeyboardInterrupt):
        unpack.unpack_all(package)
    assert list(package.iterdir()) == [package / "том.rar"]


def test_third_extractor_checks_crc_even_when_its_list_omits_it(package):
    unrar(package, b"ba")
    unar(package, data=b"fake")
    seven(package)
    message, = unpack.unpack_all(package)["том.rar"]
    assert "7z (резерв" in message and "контрольная сумма" in message
    assert calls(package) == ["unrar", "unrar", "lsar", "unar", "7z", "7z"]
    assert (package / "том__unpacked/Папка/Лист.txt").read_bytes() == b"test"


def test_rar_inside_zip(package):
    (package / "том.rar").unlink()
    with zipfile.ZipFile(package / "пакет.zip", "w") as stream:
        stream.writestr("том.rar", b"original")
    unrar(package)
    messages = unpack.unpack_all(package)
    assert list(messages) == ["пакет__unpacked/том.rar"]
    assert (package / "пакет__unpacked/том__unpacked/Папка/Лист.txt").read_bytes() == b"test"


def test_7z_header_password_on_stdout(package):
    program(package, "7z", 'print("Enter password (will not be echoed):"); sys.exit(255)')
    assert "нужен пароль" in unpack.unpack_all(package)["том.rar"][0]
    assert calls(package) == ["7z"]


def test_missing_lsar_skips_unar(package):
    program(package, "unar", "sys.exit(1)")
    seven(package)
    message, = unpack.unpack_all(package)["том.rar"]
    assert "7z (резерв" in message and "отсутствует lsar" in message
    assert calls(package) == ["7z", "7z"]


def test_7z_retries_when_lsar_cannot_print_dates(package):
    (package / "том.rar").rename(package / "том.7z")
    program(package, "lsar", """
print('{"lsarContents": [{"XADLastModificationDate": ')
sys.exit("Unable to determine current user name")
""")
    program(package, "unar", "sys.exit(1)")
    seven(package)
    message, = unpack.unpack_all(package)["том.7z"]
    assert "7z (резерв" in message and "определить пользователя" in message
    assert calls(package) == ["lsar", "7z", "7z"]
    assert (package / "том__unpacked/Папка/Лист.txt").read_bytes() == b"test"


@pytest.mark.parametrize(("checksum", "content", "valid"), [
    (2286445522, b"123", True),
    (2286445522, b"124", False),
    (0, b"123", False),
    (None, b"123", True),
])
def test_lsar_rar5_crc(package, checksum, content, valid):
    item = {"XADFileName": "test.txt", "XADFileSize": 3, "RAR5Flags": 0}
    if checksum is not None:
        item.update(RAR5CRC32=checksum, RAR5Flags=4)
    report = {"lsarFormatName": "RAR 5", "lsarContents": [item]}
    program(package, "lsar", f"print({json.dumps(report)!r})")
    program(package, "unar", f"sys.stdout.buffer.write({content!r})")
    message, = unpack.unpack_all(package)["том.rar"]
    target = package / "том__unpacked"
    assert calls(package) == ["lsar", "unar"]
    if valid:
        assert (target / "test.txt").read_bytes() == content
        assert "Проверьте полноту" in message
    else:
        assert "контрольная сумма" in message and not target.exists()


@pytest.mark.parametrize(("symbolic", "hard", "mode", "valid"), [
    ("", "", "-rw-r--r--", True),
    ("other", "", "-rw-r--r--", False),
    ("", "other", "-rw-r--r--", False),
    ("", "", "lrwxrwxrwx", False),
    ("", "", "prw-r--r--", False),
])
def test_7z_rar5_link_values(package, symbolic, hard, mode, valid):
    listing = (
        "Type = Rar5\n----------\nPath = test.txt\nFolder = -\nSize = 3\n"
        f"Attributes =  {mode}\nCRC = 884863D2\nSymbolic Link = {symbolic}\n"
        f"Hard Link = {hard}\nCopy Link = \nVolume Index = \nChecksum = \nNT Security = "
    )
    program(package, "7z", f"""
if args[0] == "l":
    print({listing!r})
else:
    sys.stdout.buffer.write(b"123")
""")
    message, = unpack.unpack_all(package)["том.rar"]
    if valid:
        assert (package / "том__unpacked/test.txt").read_bytes() == b"123"
    else:
        assert "ссылка" in message and calls(package) == ["7z"]
        assert not (package / "том__unpacked").exists()
