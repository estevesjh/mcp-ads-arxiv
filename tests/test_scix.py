"""SciX migration: base-URL default, token alias, and resolver-based PDF links (offline)."""

import importlib
import os
import subprocess
import sys

import httpx

from mcp_ads_arxiv import ads


def _fresh_env(**extra: str) -> dict[str, str]:
    env = {k: v for k, v in os.environ.items()
           if k not in ("ADS_API_URL", "ADS_API_TOKEN", "SCIX_API_TOKEN")}
    env.update(extra)
    return env


def _probe(env: dict[str, str]) -> list[str]:
    code = (
        "import os, mcp_ads_arxiv\n"
        "from mcp_server_ads.config import ADS_API_URL\n"
        "print(ADS_API_URL); print(os.environ.get('ADS_API_TOKEN', ''))"
    )
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True,
                         text=True, check=True)
    return out.stdout.splitlines()


def test_default_base_url_is_scix():
    url, _ = _probe(_fresh_env())
    assert url == "https://scixplorer.org"


def test_ads_api_url_override_respected():
    url, _ = _probe(_fresh_env(ADS_API_URL="https://api.adsabs.harvard.edu"))
    assert url == "https://api.adsabs.harvard.edu"


def test_scix_token_alias():
    _, tok = _probe(_fresh_env(SCIX_API_TOKEN="scix-tok"))
    assert tok == "scix-tok"


def test_ads_token_wins_over_alias():
    _, tok = _probe(_fresh_env(SCIX_API_TOKEN="scix-tok", ADS_API_TOKEN="ads-tok"))
    assert tok == "ads-tok"


def test_pdf_urls_without_token_is_arxiv_only():
    assert list(ads.pdf_urls("2016A&A...594A..13P", "1502.01589")) == [
        "https://arxiv.org/pdf/1502.01589"
    ]


def test_pdf_urls_uses_resolver(monkeypatch):
    monkeypatch.setenv("ADS_API_TOKEN", "t")
    calls = []

    def fake_get(url, headers, timeout):
        calls.append(url)
        links = {
            "EPRINT_PDF": "https://arxiv.org/pdf/1502.01589",  # duplicate of arXiv: dropped
            "PUB_PDF": "https://www.aanda.org/10.1051/0004-6361/201525830/pdf",
        }
        kind = url.rsplit("/", 1)[-1]
        return httpx.Response(200, json={"link": links[kind]})

    monkeypatch.setattr(ads.httpx, "get", fake_get)
    urls = list(ads.pdf_urls("2016A&A...594A..13P", "1502.01589"))
    assert urls == [
        "https://arxiv.org/pdf/1502.01589",
        "https://www.aanda.org/10.1051/0004-6361/201525830/pdf",
    ]
    # Bibcode must be URL-encoded ('&' would otherwise split the path).
    assert all("2016A%26A...594A..13P" in u for u in calls)
    assert calls[0].endswith("/v1/resolver/2016A%26A...594A..13P/EPRINT_PDF")


def test_resolver_error_yields_nothing(monkeypatch):
    monkeypatch.setenv("ADS_API_TOKEN", "t")
    monkeypatch.setattr(ads.httpx, "get",
                        lambda url, headers, timeout: httpx.Response(404, json={}))
    assert list(ads.pdf_urls("2016A&A...594A..13P")) == []


def test_pdf_urls_is_lazy(monkeypatch):
    """No resolver call if the caller stops after the arXiv PDF."""
    monkeypatch.setenv("ADS_API_TOKEN", "t")

    def boom(*a, **k):
        raise AssertionError("resolver should not be called")

    monkeypatch.setattr(ads.httpx, "get", boom)
    it = ads.pdf_urls("X", "1502.01589")
    assert next(it) == "https://arxiv.org/pdf/1502.01589"


def test_reimport_safe():
    importlib.reload(importlib.import_module("mcp_ads_arxiv"))
