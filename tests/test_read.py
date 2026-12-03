r"""Tests for gwb.files.read: numbering, windows, limits, binary and images."""

from __future__ import annotations

import base64
import re

import pytest

from gwb.constants import (
    BINARY_SNIFF_BYTES,
    IMAGE_MAX_BYTES,
    READ_MAX_BYTES,
    READ_MAX_LINES,
)
from gwb.files.paths import PathError
from gwb.files.read import read_file, sniff_image

#: 32-byte blob with a valid PNG signature (contains NUL bytes, as any
#: real PNG does, so the binary branch is taken).
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0dIHDR" + b"\x00" * 16

#: Small JPEG-flavoured blob: magic FF D8 FF plus NULs.
JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01" + b"\x00" * 6


def test_sniff_image_known_formats():
    assert sniff_image(b"\x89PNG\r\n\x1a\nrest") == "image/png"
    assert sniff_image(b"\xff\xd8\xff\xe0junk") == "image/jpeg"
    assert sniff_image(b"GIF87adata") == "image/gif"
    assert sniff_image(b"GIF89adata") == "image/gif"
    assert sniff_image(b"RIFF\x00\x00\x00\x00WEBPVP8L") == "image/webp"


def test_sniff_image_rejects_non_images():
    assert sniff_image(b"plain text file") is None
    assert sniff_image(b"") is None
    assert sniff_image(b"\x89PNG") is None  # truncated magic
    assert sniff_image(b"RIFF\x00\x00\x00\x00WAVEfmt ") is None  # RIFF, not WebP


def test_basic_text_numbering(tmp_path):
    f = tmp_path / "a.txt"
    f.write_bytes(b"one\ntwo\nthree\n")
    assert read_file(str(f)) == [{"type": "text", "text": "1\tone\n2\ttwo\n3\tthree"}]


def test_line_window(tmp_path):
    f = tmp_path / "w.txt"
    f.write_bytes(b"alpha\nbeta\ngamma\n")
    assert read_file(str(f), 2, 2, 0) == [{"type": "text", "text": "2\tbeta"}]


def test_byte_offset_continues_numbering(tmp_path):
    f = tmp_path / "w.txt"
    f.write_bytes(b"alpha\nbeta\ngamma\n")
    blocks = read_file(str(f), None, None, 6)  # past "alpha\n"
    assert blocks[0]["text"].startswith("2\tbeta")
    assert blocks[0]["text"] == "2\tbeta\n3\tgamma"


@pytest.mark.parametrize("args", [(0, 2, 0), (3, 2, 0), (None, None, -1), (None, 0, 0)])
def test_invalid_arguments_raise(tmp_path, args):
    f = tmp_path / "a.txt"
    f.write_bytes(b"x\n")
    with pytest.raises(PathError):
        read_file(str(f), *args)


def test_line_limit_truncation(tmp_path):
    f = tmp_path / "big.txt"
    f.write_bytes(b"".join(b"line%d\n" % i for i in range(1, 1001)))
    blocks = read_file(str(f))
    assert len(blocks) == 2
    first, second = blocks
    assert first["type"] == "text"
    assert first["text"].count("\n") == READ_MAX_LINES - 1
    assert first["text"].startswith("1\tline1\n2\tline2")
    assert first["text"].endswith(f"{READ_MAX_LINES}\tline{READ_MAX_LINES}")
    consumed = sum(len(b"line%d\n" % i) for i in range(1, READ_MAX_LINES + 1))
    assert second["text"] == (
        f"[truncated; continue with StartLine={READ_MAX_LINES + 1} "
        f"or ByteOffset={consumed}]"
    )


def test_exact_line_limit_not_truncated(tmp_path):
    f = tmp_path / "exact.txt"
    f.write_bytes(b"".join(b"L%d\n" % i for i in range(1, READ_MAX_LINES + 1)))
    blocks = read_file(str(f))
    assert len(blocks) == 1
    assert blocks[0]["text"].count("\n") == READ_MAX_LINES - 1


def test_start_line_window_with_limit(tmp_path):
    f = tmp_path / "n.txt"
    f.write_bytes(b"".join(b"L%d\n" % i for i in range(1, 1001)))
    # lines 799..1000 = 202 returned lines: EOF before any limit
    blocks = read_file(str(f), 799, None, 0)
    assert len(blocks) == 1
    lines = blocks[0]["text"].split("\n")
    assert lines[0] == "799\tL799"
    assert lines[-1] == "1000\tL1000"
    assert len(lines) == 202


def test_binary_file_reports_size(tmp_path):
    f = tmp_path / "b.bin"
    f.write_bytes(b"\x00\x01\x02" * 10)
    assert read_file(str(f)) == [{"type": "text", "text": "[binary file, 30 bytes]"}]


def test_png_inlined_as_image(tmp_path):
    f = tmp_path / "img.png"
    f.write_bytes(PNG)
    blocks = read_file(str(f))
    assert blocks[0] == {
        "type": "image",
        "data": base64.b64encode(PNG).decode("ascii"),
        "mimeType": "image/png",
    }
    assert blocks[1] == {"type": "text", "text": "[image image/png, 32 bytes]"}


def test_jpeg_inlined_as_image(tmp_path):
    f = tmp_path / "img.jpg"
    f.write_bytes(JPEG)
    blocks = read_file(str(f))
    assert blocks[0]["type"] == "image"
    assert blocks[0]["mimeType"] == "image/jpeg"
    assert blocks[0]["data"] == base64.b64encode(JPEG).decode("ascii")


def test_text_content_with_png_extension_reads_as_text(tmp_path):
    # Magic validation: the .png extension alone must not turn a NUL-free
    # file into an image, and no "[image" block may appear.
    f = tmp_path / "fake.png"
    f.write_bytes(b"just text, not binary data\n")
    assert read_file(str(f)) == [{"type": "text", "text": "1\tjust text, not binary data"}]


def test_directory_rejected(tmp_path):
    with pytest.raises(PathError, match="directory"):
        read_file(str(tmp_path))


def test_missing_file_wrapped(tmp_path):
    with pytest.raises(PathError, match="cannot read"):
        read_file(str(tmp_path / "nope.txt"))


def test_oversize_file_rejected_before_reading(tmp_path, monkeypatch):
    monkeypatch.setattr("gwb.files.read.READ_FILE_MAX_BYTES", 16)
    f = tmp_path / "big.txt"
    f.write_bytes(b"this is more than sixteen bytes\n")
    with pytest.raises(PathError, match="read limit"):
        read_file(str(f))


def test_byte_limit_truncation(tmp_path):
    f = tmp_path / "wide.txt"
    f.write_bytes((b"x" * 300 + b"\n") * 200)
    blocks = read_file(str(f))
    assert len(blocks) == 2
    assert len(blocks[0]["text"].encode("utf-8")) <= READ_MAX_BYTES
    # 151 lines of 301 bytes fit the returned-text budget; the 152nd does not.
    assert blocks[1]["text"] == (
        "[truncated; continue with StartLine=152 or ByteOffset=45451]"
    )
    resumed = read_file(str(f), None, None, 45451)
    assert resumed[0]["text"].startswith("152\t" + "x" * 300)


def test_single_oversized_line_returns_capped_slice_and_progresses(tmp_path):
    # One 50 KB line (like minified JSON): the line alone exceeds the
    # returned-text budget, so the old behavior was a hint of
    # "StartLine=1 or ByteOffset=0" whose follow-up reproduced the call
    # byte-identically -- a livelock.  Now the call returns a capped
    # slice of the line plus a ByteOffset-only hint that advances past
    # the returned part.
    f = tmp_path / "minified.json"
    line = b"x" * (50 * 1024)
    f.write_bytes(line + b"\n")
    blocks = read_file(str(f))
    assert len(blocks) == 2
    content, hint = blocks[0]["text"], blocks[1]["text"]
    assert content.startswith("1\tx")
    assert len(content.encode("utf-8")) <= READ_MAX_BYTES
    assert len(content) < 2 + len(line)  # capped, never the whole line
    m = re.fullmatch(r"\[truncated; continue with ByteOffset=(\d+)\]", hint)
    assert m, hint
    off = int(m.group(1))
    assert 0 < off < len(line)  # the hint moves past the returned bytes
    # Following it returns the REMAINING part of that same line, which
    # is the rest of the file: EOF, no further truncation.
    assert read_file(str(f), None, None, off) == [
        {"type": "text", "text": "1\t" + "x" * (len(line) - off)}
    ]
    # No livelock: following the ByteOffset hints strictly advances and
    # reaches EOF within two resumes.
    offset, seen = 0, {0}
    resumes = 0
    while True:
        blocks = read_file(str(f), None, None, offset)
        hint = next(
            (b["text"] for b in blocks if b["text"].startswith("[truncated")), None
        )
        if hint is None:
            break  # EOF reached
        offset = int(re.search(r"ByteOffset=(\d+)", hint).group(1))
        assert offset not in seen  # every resume made progress
        seen.add(offset)
        resumes += 1
        assert resumes <= 2, "the hints must reach EOF within two resumes"


def test_oversized_line_after_a_normal_line_still_progresses(tmp_path):
    # Multi-line truncation keeps its existing shape (stop before the
    # line that would overflow, StartLine/ByteOffset hint); the resume
    # then caps the oversized line itself, and every hint advances.
    f = tmp_path / "mixed.txt"
    big = b"y" * (50 * 1024)
    f.write_bytes(b"short\n" + big + b"\n")
    blocks = read_file(str(f))
    assert len(blocks) == 2
    assert blocks[0]["text"] == "1\tshort"
    m = re.search(r"StartLine=(\d+) or ByteOffset=(\d+)", blocks[1]["text"])
    assert m and int(m.group(1)) == 2 and int(m.group(2)) == 6
    # resume: the oversized line alone is capped
    blocks = read_file(str(f), None, None, 6)
    assert blocks[0]["text"].startswith("2\ty")
    assert len(blocks[0]["text"].encode("utf-8")) <= READ_MAX_BYTES
    off = int(re.search(r"ByteOffset=(\d+)", blocks[1]["text"]).group(1))
    assert off > 6
    # and the rest of the line completes the file
    assert read_file(str(f), None, None, off) == [
        {"type": "text", "text": "2\t" + "y" * (len(big) + 6 - off)}
    ]


def test_oversize_image_not_inlined(tmp_path):
    f = tmp_path / "big.png"
    blob = b"\x89PNG\r\n\x1a\n" + b"\x00" + b"x" * IMAGE_MAX_BYTES
    f.write_bytes(blob)
    assert read_file(str(f)) == [
        {"type": "text", "text": f"[binary file, {len(blob)} bytes]"}
    ]


def test_image_at_size_limit_inlined(tmp_path):
    f = tmp_path / "edge.png"
    blob = b"\x89PNG\r\n\x1a\n\x00" + b"x" * (IMAGE_MAX_BYTES - 9)
    assert len(blob) == IMAGE_MAX_BYTES
    f.write_bytes(blob)
    blocks = read_file(str(f))
    assert blocks[0]["type"] == "image"
    assert blocks[0]["data"] == base64.b64encode(blob).decode("ascii")
    assert blocks[1]["text"] == f"[image image/png, {IMAGE_MAX_BYTES} bytes]"


def test_bom_stripped(tmp_path):
    f = tmp_path / "bom.txt"
    f.write_bytes(b"\xef\xbb\xbfhello\nworld\n")
    assert read_file(str(f)) == [{"type": "text", "text": "1\thello\n2\tworld"}]


def test_crlf_line_endings(tmp_path):
    f = tmp_path / "crlf.txt"
    f.write_bytes(b"a\r\nb\r\n")
    assert read_file(str(f)) == [{"type": "text", "text": "1\ta\n2\tb"}]


def test_last_line_without_newline(tmp_path):
    f = tmp_path / "tail.txt"
    f.write_bytes(b"a\nb")
    assert read_file(str(f)) == [{"type": "text", "text": "1\ta\n2\tb"}]


def test_empty_file(tmp_path):
    f = tmp_path / "e.txt"
    f.write_bytes(b"")
    assert read_file(str(f)) == [{"type": "text", "text": ""}]


def test_start_line_beyond_eof(tmp_path):
    f = tmp_path / "s.txt"
    f.write_bytes(b"a\nb\n")
    assert read_file(str(f), 5, None, 0) == [{"type": "text", "text": ""}]


def test_nul_beyond_sniff_window_is_text(tmp_path):
    f = tmp_path / "late.txt"
    f.write_bytes(b"start\n" + b"a" * (BINARY_SNIFF_BYTES + 100) + b"\x00end\n")
    blocks = read_file(str(f))
    assert blocks[0]["type"] == "text"
    assert blocks[0]["text"].startswith("1\tstart\n2\t")
