"""PDF -> markdown + figure extraction via Mathpix (`mpx`) with local Docling fallback.

IRON RULE: Claude never reads a raw PDF. This module is the only path from a PDF to text,
and it always produces markdown plus local cropped figures under `<paper_dir>/figures/`.

Backend order:
  1. Mathpix CLI (`mpx convert`, when available on PATH and authenticated): highest reliability
     on display LaTeX equations and noisy historical ADS scans; downloads every Mathpix CDN
     figure locally into `<out_path.parent>/figures/` and rewrites links to relative paths.
  2. Local Docling fallback (`docling`): runs with `generate_picture_images=True` and
     `do_formula_enrichment=True` so equations and cropped figures are preserved offline.
"""

from __future__ import annotations

import os
import pty
import re
import select
import shutil
import subprocess
import sys
from pathlib import Path

import httpx

_MATHPIX_URL_RE = re.compile(r"https://cdn\.mathpix\.com/[^\s\)\}\"\']+")


def _download_mathpix_figures(markdown: str, figures_dir: Path) -> tuple[str, int]:
    """Download every Mathpix CDN figure URL to figures_dir and rewrite links to local paths."""
    urls = list(dict.fromkeys(_MATHPIX_URL_RE.findall(markdown)))
    if not urls:
        return markdown, 0

    figures_dir.mkdir(parents=True, exist_ok=True)
    updated = markdown
    saved = 0

    with httpx.Client(follow_redirects=True, timeout=30.0) as client:
        for idx, url in enumerate(urls, 1):
            base_url = url.split("?", 1)[0]
            ext = Path(base_url).suffix.lower()
            if ext not in {".png", ".jpg", ".jpeg", ".webp", ".gif"}:
                ext = ".jpg"
            fname = f"fig_{idx:02d}{ext}"
            dest = figures_dir / fname
            try:
                resp = client.get(url)
                if resp.status_code == 200 and len(resp.content) > 256:
                    dest.write_bytes(resp.content)
                    updated = updated.replace(url, f"figures/{fname}")
                    saved += 1
            except httpx.HTTPError as exc:
                print(f"[convert] warning: failed to fetch figure {idx}: {exc}", file=sys.stderr, flush=True)

    return updated, saved


def _extract_braced(text: str, open_brace_idx: int) -> tuple[str, int] | None:
    """Return (inner_content, end_idx_exclusive) for a balanced `{...}` starting at open_brace_idx."""
    if open_brace_idx >= len(text) or text[open_brace_idx] != "{":
        return None
    depth = 0
    i = open_brace_idx
    while i < len(text):
        ch = text[i]
        if ch == "\\" and i + 1 < len(text):
            i += 2
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[open_brace_idx + 1 : i], i + 1
        i += 1
    return None


def _replace_braced_cmd(text: str, cmd_pattern: str, formatter) -> str:
    """Replace `\\cmd{...}` using balanced-brace matching so nested math (`\\Omega_{M}`, `L_{X}`) never breaks."""
    rx = re.compile(cmd_pattern)
    out: list[str] = []
    pos = 0
    while True:
        m = rx.search(text, pos)
        if not m:
            out.append(text[pos:])
            break
        brace_start = m.end() - 1  # pattern must end with `\{`
        extracted = _extract_braced(text, brace_start)
        if extracted is None:
            out.append(text[pos : m.end()])
            pos = m.end()
            continue
        inner, end_idx = extracted
        out.append(text[pos : m.start()])
        out.append(formatter(inner))
        pos = end_idx
    return "".join(out)


def _normalize_mathpix_to_katex_md(markdown: str) -> str:
    """Normalize Mathpix LaTeX-flavored markdown into standard KaTeX-friendly Markdown.

    - Converts display `\\[ ... \\]` -> `$$\\n...\\n$$`
    - Converts inline `\\( ... \\)` -> `$...$`
    - Converts `\\title{}`, `\\author{}`, `\\section*{}`, `\\subsection*{}`, `\\begin{abstract}`,
      and `\\begin{figure}...\\includegraphics{...}\\caption{...}\\end{figure}` using balanced-brace
      parsing so nested subscripts like `$\\Omega_{M}$` or `$L_{X}$` are never truncated.
    """
    text = markdown

    # 1. Display math \[ ... \] -> $$\n...\n$$
    text = re.sub(
        r"\\\[([\s\S]*?)\\\]",
        lambda m: f"\n$$\n{m.group(1).strip()}\n$$\n",
        text,
    )
    # 2. Inline math \( ... \) -> $...$
    text = re.sub(
        r"\\\((.+?)\\\)",
        lambda m: f"${m.group(1).strip()}$",
        text,
        flags=re.S,
    )

    # 3. Title / Author / Abstract / Section headings (balanced-brace safe!)
    text = _replace_braced_cmd(text, r"\\title\s*\{", lambda s: f"# {' '.join(s.split())}\n")
    text = _replace_braced_cmd(text, r"\\author\s*\{", lambda s: f"*{' '.join(s.split())}*\n")
    text = re.sub(
        r"\\begin\{abstract\}\s*([\s\S]*?)\s*\\end\{abstract\}",
        lambda m: f"\n## Abstract\n\n{m.group(1).strip()}\n",
        text,
    )
    text = _replace_braced_cmd(text, r"\\section\*?\s*\{", lambda s: f"## {' '.join(s.split())}")
    text = _replace_braced_cmd(text, r"\\subsection\*?\s*\{", lambda s: f"### {' '.join(s.split())}")
    text = _replace_braced_cmd(text, r"\\subsubsection\*?\s*\{", lambda s: f"#### {' '.join(s.split())}")

    # 4. Figure blocks -> standard Markdown image + caption (balanced-brace safe!)
    def _fig_replace(match: re.Match[str]) -> str:
        body = match.group(1)
        img_m = re.search(r"\\includegraphics(?:\[[^\]]*\])?\{([^}]+)\}", body)
        cap_m = re.search(r"\\caption\s*\{", body)
        parts: list[str] = []
        if img_m:
            parts.append(f"![]({img_m.group(1).strip()})")
        if cap_m:
            ext = _extract_braced(body, cap_m.end() - 1)
            if ext:
                cap = " ".join(ext[0].strip().split())
                parts.append(f"*{cap}*")
        return "\n\n" + "\n\n".join(parts) + "\n\n" if parts else ""

    text = re.sub(r"\\begin\{figure\*?\}([\s\S]*?)\\end\{figure\*?\}", _fig_replace, text)

    # Collapse excessive blank lines
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip() + "\n"


def _run_mpx_with_pty(cmd: list[str], timeout: float = 300.0) -> tuple[int, str]:
    """Run `mpx` attached to a PTY so Node's `process.stdout.clearLine()` never crashes."""
    master_fd, slave_fd = pty.openpty()
    chunks: list[bytes] = []
    try:
        proc = subprocess.Popen(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=slave_fd,
            stderr=slave_fd,
            close_fds=True,
        )
        os.close(slave_fd)
        slave_fd = -1
        deadline = os.times().elapsed + timeout
        while True:
            remaining = max(0.05, deadline - os.times().elapsed)
            ready, _, _ = select.select([master_fd], [], [], min(0.5, remaining))
            if ready:
                try:
                    data = os.read(master_fd, 4096)
                    if not data:
                        break
                    chunks.append(data)
                except OSError:
                    break
            if proc.poll() is not None:
                # Drain any trailing buffered bytes
                while select.select([master_fd], [], [], 0.05)[0]:
                    try:
                        data = os.read(master_fd, 4096)
                        if not data:
                            break
                        chunks.append(data)
                    except OSError:
                        break
                break
            if os.times().elapsed >= deadline:
                proc.kill()
                raise TimeoutError(f"mpx convert timed out after {timeout}s")
        rc = proc.wait()
        return rc, b"".join(chunks).decode("utf-8", errors="replace")
    finally:
        if slave_fd >= 0:
            os.close(slave_fd)
        os.close(master_fd)


def _convert_via_mathpix(pdf_path: Path, out_path: Path) -> Path:
    """Convert PDF to markdown + local cropped figures via the `mpx` CLI."""
    mpx_bin = os.environ.get("MATHPIX_CLI") or shutil.which("mpx")
    if not mpx_bin:
        raise RuntimeError("Mathpix CLI (`mpx`) not found on PATH.")

    out_path.parent.mkdir(parents=True, exist_ok=True)
    print(f"[convert] mathpix (mpx): {pdf_path.name} -> markdown + figures ...", file=sys.stderr, flush=True)
    rc, output = _run_mpx_with_pty([mpx_bin, "convert", str(pdf_path), str(out_path)], timeout=300.0)
    if rc != 0 or not out_path.is_file() or out_path.stat().st_size < 100:
        err = output.strip()[-400:]
        raise RuntimeError(f"mpx convert failed (rc={rc}): {err}")

    raw_md = out_path.read_text(encoding="utf-8", errors="ignore")
    figures_dir = out_path.parent / "figures"
    rewritten_md, n_figs = _download_mathpix_figures(raw_md, figures_dir)
    clean_md = _normalize_mathpix_to_katex_md(rewritten_md)
    out_path.write_text(clean_md, encoding="utf-8")
    print(
        f"[convert] wrote {out_path} via mathpix ({len(clean_md.split())} words, {n_figs} figures)",
        file=sys.stderr,
        flush=True,
    )
    return out_path


def _convert_via_docling(pdf_path: Path, out_path: Path) -> Path:
    """Convert PDF to markdown + local figures via Docling with formula & picture enrichment."""
    print(f"[convert] docling: {pdf_path.name} -> markdown + figures ...", file=sys.stderr, flush=True)
    try:
        from docling.datamodel.base_models import InputFormat
        from docling.datamodel.pipeline_options import PdfPipelineOptions
        from docling.document_converter import DocumentConverter, PdfFormatOption
        from docling_core.types.doc import ImageRefMode
    except ImportError:
        raise RuntimeError(
            "Neither Mathpix (`mpx`) nor `docling` is available. Install docling with: "
            "pip install 'mcp-ads-arxiv[pdf]' or install/login to Mathpix CLI (`mpx`)."
        )

    opts = PdfPipelineOptions(
        generate_picture_images=True,
        images_scale=2.0,
        do_formula_enrichment=True,
    )
    converter = DocumentConverter(
        format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=opts)}
    )
    result = converter.convert(str(pdf_path))
    out_path.parent.mkdir(parents=True, exist_ok=True)
    figures_dir = out_path.parent / "figures"
    figures_dir.mkdir(parents=True, exist_ok=True)
    result.document.save_as_markdown(
        out_path,
        artifacts_dir=figures_dir,
        image_mode=ImageRefMode.REFERENCED,
    )
    n_figs = len([f for f in figures_dir.iterdir() if f.is_file()]) if figures_dir.exists() else 0
    print(f"[convert] wrote {out_path} via docling ({n_figs} figures)", file=sys.stderr, flush=True)
    return out_path


def pdf_to_markdown(pdf_path: Path, out_path: Path, backend: str = "auto") -> Path:
    """Convert a local PDF to markdown (and save extracted figures to `<out_path.parent>/figures/`).

    `backend`: `"auto"` (Mathpix `mpx` first, Docling fallback), `"mathpix"`, or `"docling"`.
    Override globally via `MCP_ADS_PDF_BACKEND=mathpix|docling|auto`.
    """
    chosen = (os.environ.get("MCP_ADS_PDF_BACKEND") or backend).strip().lower()

    if chosen == "mathpix":
        return _convert_via_mathpix(pdf_path, out_path)
    if chosen == "docling":
        return _convert_via_docling(pdf_path, out_path)

    # Default "auto": prefer Mathpix (`mpx`) for superior LaTeX equations & figure crops,
    # falling back seamlessly to local Docling if `mpx` is unavailable or fails.
    if os.environ.get("MATHPIX_CLI") or shutil.which("mpx"):
        try:
            return _convert_via_mathpix(pdf_path, out_path)
        except Exception as exc:
            print(f"[convert] mathpix failed ({exc}); falling back to docling ...", file=sys.stderr, flush=True)

    return _convert_via_docling(pdf_path, out_path)
