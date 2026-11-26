"""Tests for PDF -> Markdown + figure extraction (`convert.py`)."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

import pytest

from mcp_ads_arxiv import convert


def test_download_mathpix_figures_rewrites_links_locally(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    url1 = "https://cdn.mathpix.com/cropped/abc-3.jpg?height=800&width=800"
    url2 = "https://cdn.mathpix.com/cropped/abc-4.png?height=600&width=700"
    md = (
        "\\begin{figure}\n"
        f"\\includegraphics{{{url1}}}\n"
        "\\end{figure}\n"
        f"![fig]({url2})\n"
    )

    fake_resp = MagicMock()
    fake_resp.status_code = 200
    fake_resp.content = b"\xff\xd8\xff" + b"0" * 512

    fake_client = MagicMock()
    fake_client.__enter__.return_value = fake_client
    fake_client.__exit__.return_value = False
    fake_client.get.return_value = fake_resp

    monkeypatch.setattr(convert.httpx, "Client", lambda **kwargs: fake_client)

    figs_dir = tmp_path / "figures"
    rewritten, n_saved = convert._download_mathpix_figures(md, figs_dir)
    assert n_saved == 2
    assert (figs_dir / "fig_01.jpg").is_file()
    assert (figs_dir / "fig_02.png").is_file()
    assert "figures/fig_01.jpg" in rewritten
    assert "figures/fig_02.png" in rewritten
    assert "cdn.mathpix.com" not in rewritten


def test_pdf_to_markdown_prefers_mathpix_and_falls_back_to_docling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pdf = tmp_path / "original.pdf"
    pdf.write_bytes(b"%PDF-1.4\n")
    out = tmp_path / "paper.md"
    calls: list[str] = []

    monkeypatch.delenv("MCP_ADS_PDF_BACKEND", raising=False)
    monkeypatch.setattr(convert.shutil, "which", lambda name: "/opt/homebrew/bin/mpx")

    def fake_mpx(p: Path, o: Path) -> Path:
        calls.append("mathpix")
        raise RuntimeError("quota exceeded")

    def fake_docling(p: Path, o: Path) -> Path:
        calls.append("docling")
        o.write_text("# Fallback\n", encoding="utf-8")
        return o

    monkeypatch.setattr(convert, "_convert_via_mathpix", fake_mpx)
    monkeypatch.setattr(convert, "_convert_via_docling", fake_docling)

    res = convert.pdf_to_markdown(pdf, out)
    assert res == out
    assert calls == ["mathpix", "docling"]


def test_normalize_mathpix_to_katex_md() -> None:
    raw = (
        "\\title{\nTest Paper\n}\n"
        "\\section*{1 INTRODUCTION}\n"
        "We measure \\( r \\) and \\(M_{200}\\).\n"
        "\\[\n\\Delta\\Sigma(R) = \\bar{\\Sigma}(<R) - \\Sigma(R)\n\\]\n"
        "\\begin{figure}\n"
        "\\includegraphics[max width=\\textwidth]{figures/fig_01.jpg}\n"
        "\\caption{Figure 1. Profile for \\(z = 0.3\\).}\n"
        "\\end{figure}\n"
    )
    out = convert._normalize_mathpix_to_katex_md(raw)
    assert "\\(" not in out and "\\)" not in out
    assert "\\[" not in out and "\\]" not in out
    assert "$r$" in out and "$M_{200}$" in out
    assert "$$\n\\Delta\\Sigma(R) = \\bar{\\Sigma}(<R) - \\Sigma(R)\n$$" in out
    assert "## 1 INTRODUCTION" in out
    assert "![](figures/fig_01.jpg)" in out
    assert "*Figure 1. Profile for $z = 0.3$.*" in out


def test_normalize_mathpix_preserves_nested_braces_in_headings() -> None:
    raw = (
        "\\title{\nMeasuring \\(\\Omega_{M}\\) with RDCS\n}\n"
        "\\author{\nS. Borgani \\({}^{1}\\)\n}\n"
        "\\subsection*{2.2 Modeling the \\(L_{X}\\) distribution}\n"
    )
    out = convert._normalize_mathpix_to_katex_md(raw)
    assert "# Measuring $\\Omega_{M}$ with RDCS" in out
    assert "*S. Borgani ${}^{1}$*" in out
    assert "### 2.2 Modeling the $L_{X}$ distribution" in out
