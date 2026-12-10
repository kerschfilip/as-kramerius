"""Klient ke klientskému API Krameria 7, sdílený mezi AS Books a AS Journals."""
from .client import (
    DEFAULT_TIMEOUT,
    PDF_TIMEOUT,
    Cache,
    DiskCache,
    KrameriusClient,
    KrameriusError,
    Politeness,
    Watchdog,
    is_transient,
)
from .urls import (
    API_PREFIX,
    PID_RE,
    api_url,
    collection_url,
    extract_pid,
    normalize_base_url,
    pdf_url,
    preview_url,
    thumb_url,
    view_url,
)

__version__ = "0.1.0"

__all__ = [
    "API_PREFIX",
    "DEFAULT_TIMEOUT",
    "PDF_TIMEOUT",
    "PID_RE",
    "Cache",
    "DiskCache",
    "KrameriusClient",
    "KrameriusError",
    "Politeness",
    "Watchdog",
    "__version__",
    "api_url",
    "collection_url",
    "extract_pid",
    "is_transient",
    "normalize_base_url",
    "pdf_url",
    "preview_url",
    "thumb_url",
    "view_url",
]
