"""mcp-ads-arxiv: local astrophysics paper library MCP server."""

import os as _os

__version__ = "0.1.0"

# NASA ADS is now served as SciX (https://scixplorer.org). Same API, same tokens.
# These defaults must be set before mcp_server_ads.config is first imported, which reads
# ADS_API_URL at import time; the package __init__ runs before any submodule import.
SCIX_BASE_URL = "https://scixplorer.org"
SCIX_TOKEN_URL = "https://scixplorer.org/user/settings/token"

_os.environ.setdefault("ADS_API_URL", SCIX_BASE_URL)
# Accept SCIX_API_TOKEN as an alias; ADS_API_TOKEN wins if both are set.
if not _os.environ.get("ADS_API_TOKEN") and _os.environ.get("SCIX_API_TOKEN"):
    _os.environ["ADS_API_TOKEN"] = _os.environ["SCIX_API_TOKEN"]
