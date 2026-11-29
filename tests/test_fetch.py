import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import fetch  # noqa: E402

BOOK = """Contents
Second Meditation 3
Third Meditation 9

Meditations
René Descartes

First Meditation
Some years ago I was struck by how many false things I had believed.

Meditations
René Descartes

Second Meditation:
The nature of the human mind
Yesterday's meditation raised doubts.

I will suppose, then, that everything I see is fictitious.

But this 'I' that must exist.

Meditations
René Descartes

By a 'body' I understand whatever has a definite shape.

Third Meditation:
Concerning God.
"""


def test_strip_running_lines_removes_headers_and_page_numbers():
    text = "Meditations\nRené Descartes\nbody text one\n12\nMeditations\nRené Descartes\nbody text two\n13\nMeditations\nRené Descartes\nend."
    out = fetch.strip_running_lines(text)
    assert "Meditations" not in out and "René Descartes" not in out
    assert "12" not in out.split("\n")
    assert "body text one" in out and "end." in out


def test_best_start_skips_contents_entry_and_picks_real_heading():
    m = fetch.best_start(r"(?m)^Second Meditation", BOOK)
    assert m is not None
    assert BOOK[m.start():m.start() + 40].startswith("Second Meditation:\nThe nature")


def test_cut_with_start_and_end_anchors():
    text, info = fetch.cut(BOOK, {"start": r"(?m)^Second Meditation:", "end": r"By a .body. I understand"})
    assert info["start_found"] and info["end_found"]
    assert text.startswith("Second Meditation:")
    assert "By a 'body'" not in text and "fictitious" in text


def test_cut_section_with_paragraph_count():
    text, info = fetch.cut(BOOK, {"section": "Second Meditation", "paragraphs": "1-1"})
    assert info["start_found"]
    assert "fictitious" in text and "But this 'I'" not in text


def test_cut_pages():
    pages = ["cover", "page two text", "page three text", "page four"]
    text, info = fetch.cut("", {"pages": "2-3"}, pages)
    assert text == "page two text\n\npage three text"
    assert info["pages"] == "2-3"


def test_cut_all_and_cap():
    long = "word " * 20000
    text, info = fetch.cut(long, "all")
    assert info["truncated"] and len(text) <= fetch.MAX_EXCERPT_CHARS


def test_stephanus_anchors():
    plato = "[514a] And now, I said, compare. [514b] They are chained. [517a] Returned with ruined eyes. [517b] This entire allegory\n\n[517c] must be related."
    text, info = fetch.cut(plato, {"stephanus": "514a-517a"})
    assert info["start_found"] and info["end_found"]
    assert text.startswith("[514a]") and "[517a] Returned" in text and "[517c]" not in text


def test_range_label_prefers_explicit_label():
    assert fetch.range_label({"pages": "9-27", "label": "Chapters 1–2"}) == "Chapters 1–2"
    assert fetch.range_label({"stephanus": "514a-517a"}) == "Stephanus 514a-517a"
    assert fetch.range_label("all") == "whole text"


def test_html_text_handles_nested_lists_and_drops_nav(tmp_path):
    p = tmp_path / "x.html"
    p.write_text("""<html><body><nav><a href='#'>Skip</a></nav><main>
    <h1>Guide</h1><ul><li>Outer item<ul><li>Inner item</li></ul></li></ul>
    <p>Real paragraph here.</p></main><script>var x=1;</script></body></html>""")
    t = fetch.html_text(p)
    assert "Skip" not in t and "var x" not in t
    assert t.count("Inner item") == 1 and "Outer item" in t and "Real paragraph here." in t


def test_child_links_keeps_direct_children_in_order(tmp_path):
    base = "https://example.org/book/01%3A_Chapter"
    p = tmp_path / "c.html"
    p.write_text(f"""<a href='{base}/1.02%3A_B'>b</a><a href='{base}/1.01%3A_A'>a</a>
    <a href='{base}/1.01%3A_A#frag'>a again</a><a href='{base}/1.01%3A_A/deep'>deep</a><a href='https://example.org/other'>o</a>""")
    kids = fetch.child_links(p, base)
    assert kids == [f"{base}/1.02%3A_B", f"{base}/1.01%3A_A"]


def test_to_html_marks_headings_and_paragraphs():
    out = fetch.to_html("Short Heading\n\nA long paragraph that goes on for a while and ends with a full stop.", "T", "https://x", "pages 1-2", False)
    assert "<h5>Short Heading</h5>" in out and "<p>A long paragraph" in out and "Open the original" in out
