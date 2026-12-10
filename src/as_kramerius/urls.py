"""Skládání adres Krameria a práce s PID.

Čisté funkce bez stavu: kořen instance přichází vždy zvenku, aby knihovna nezávisela
na konfiguraci konkrétní aplikace. Kořen je `https://kramerius.lib.cas.cz`, cesta ke
klientskému API je `API_PREFIX` a patří do kódu, ne do `.env` — viz ADR 0001 v obou
aplikacích.
"""
from __future__ import annotations

import re

API_PREFIX = "/search/api/client/v7.0"

PID_RE = re.compile(
    r"uuid:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
    re.I,
)


def normalize_base_url(url: str) -> str:
    """Vrátí kořen instance, i když adresa už cestu ke API obsahuje.

    `asjournals-v2` mělo `API_PREFIX` součástí `KRAMERIUS_URL` a starší `.env` ho tak
    můžou mít pořád. Bez odříznutí by se prefix dolepil dvakrát a každý požadavek by
    tiše skončil chybou, proto se normalizuje všude, kde se adresa skládá.
    """
    url = (url or "").rstrip("/")
    if url.endswith(API_PREFIX):
        return url[: -len(API_PREFIX)].rstrip("/")
    return url


def api_url(base: str, path: str = "") -> str:
    """Adresa endpointu klientského API, např. `/items/{pid}/image`."""
    return f"{normalize_base_url(base)}{API_PREFIX}{path}"


def extract_pid(text: str | None) -> str | None:
    """Z UUID nebo libovolné adresy Krameria vytáhne první `uuid:…`, malými písmeny."""
    match = PID_RE.search(text or "")
    return match.group(0).lower() if match else None


def view_url(base: str, pid: str, page: int | None = None) -> str:
    """Webové rozhraní pro čtenáře; `page` je číslo strany v rámci objektu."""
    url = f"{normalize_base_url(base)}/view/{pid}"
    return f"{url}?page={pid}_{page}" if page else url


def collection_url(base: str, pid: str) -> str:
    return f"{normalize_base_url(base)}/collection/{pid}"


def pdf_url(base: str, pid: str) -> str:
    return api_url(base, f"/items/{pid}/image")


def thumb_url(base: str, pid: str) -> str:
    return api_url(base, f"/items/{pid}/image/thumb")


def preview_url(base: str, pid: str) -> str:
    return api_url(base, f"/items/{pid}/image/preview")
