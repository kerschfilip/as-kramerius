"""Sekvenční klient ke klientskému API Krameria 7.

Šetrnost k cizímu produkčnímu serveru je závazná, a obě aplikace ji drží jinak:
`asjournals-v2` pauzou před každým požadavkem a diskovou cache, `asbooks` limitem
rychlosti při stahování PDF a opakováním jen v procesech na pozadí. Klient proto
žádnou politiku nevnucuje — dostane ji jako `Politeness`, cache i watchdog jsou
volitelné a ve výchozím stavu vypnuté.

Nikdy neběží paralelně: jeden `httpx.Client`, žádné asyncio.
"""
from __future__ import annotations

import json
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import httpx

from .urls import API_PREFIX, normalize_base_url

DEFAULT_TIMEOUT = 30.0
PDF_TIMEOUT = 300.0


class KrameriusError(RuntimeError):
    """Požadavek na Kramerius se nepodařilo dokončit.

    Nese stav odpovědi i to, jestli šlo o přechodnou potíž, protože volající se
    podle toho rozhoduje: staví z toho hlášení pro obsluhu a řídí, jestli má cenu
    zkusit znovu. Bez těchto údajů by musel sahat na `__cause__`.

    `transient` je `True`, když se požadavek opakovat dal (429, 5xx, chyba
    přenosu) a pokusy se vyčerpaly; `False`, když se opakovat nemá (404 a jiné
    chyby na straně dotazu).
    """

    def __init__(
        self,
        message: str,
        *,
        response: httpx.Response | None = None,
        transient: bool = False,
    ) -> None:
        super().__init__(message)
        self.response = response
        self.transient = transient

    @property
    def status(self) -> int | None:
        """Stavový kód odpovědi, pokud nějaká přišla."""
        return self.response.status_code if self.response is not None else None


@dataclass(frozen=True)
class Politeness:
    """Jak šetrně se chovat ke Krameriu.

    `retries=0` znamená nezkoušet znovu — tak chodí požadavky obsluhující čtenáře na
    webu, kteří nemají na co čekat. Procesy na pozadí (worker, noční synchronizace)
    dostanou vyšší hodnoty.
    """

    delay: float = 0.0
    """Pauza v sekundách před každým požadavkem."""

    retries: int = 0
    """Kolikrát navíc zkusit požadavek po 429/5xx/chybě přenosu."""

    backoff: float = 1.0
    """První čekání mezi pokusy; dál se zdvojuje (`backoff * 2**pokus`)."""

    respect_retry_after: bool = True
    """Čekat aspoň tolik, kolik řekne hlavička `Retry-After`."""

    max_bytes_per_second: float = 0.0
    """Strop rychlosti stahování PDF; 0 = bez limitu."""


class Watchdog(Protocol):
    """Hlášení dlouhých čekání hlídači běhu procesu (v `asbooks` `worker_health`).

    Bez něj by watchdog zabil worker, který legitimně čeká na pomalý Kramerius.
    """

    def expect_wait(self, seconds: float) -> None:
        """Ohlásí, že se teď bude čekat až `seconds` sekund."""

    def progress(self, seconds: float = 0.0, *, force: bool = False) -> None:
        """Potvrdí, že proces žije, a případně posune očekávané čekání."""


class Cache(Protocol):
    """Úložiště odpovědí metadat. PDF se necachuje nikdy."""

    def get(self, key: str) -> bytes | None: ...

    def set(self, key: str, value: bytes) -> None: ...


class DiskCache:
    """Cache na disk, jeden soubor na PID a endpoint."""

    def __init__(self, directory: Path | str) -> None:
        self.directory = Path(directory)

    def _path(self, key: str) -> Path:
        pid, _, endpoint = key.partition("/")
        return self.directory / pid.replace(":", "_") / f"{endpoint}.cache"

    def get(self, key: str) -> bytes | None:
        path = self._path(key)
        return path.read_bytes() if path.exists() else None

    def set(self, key: str, value: bytes) -> None:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(value)


def is_transient(error: Exception) -> bool:
    """Má se požadavek zkusit znovu? 429, všechna 5xx a chyby přenosu (timeouty)."""
    if isinstance(error, httpx.HTTPStatusError):
        status = error.response.status_code
        return status == 429 or status >= 500
    return isinstance(error, httpx.TransportError)


class KrameriusClient:
    """Čtecí klient; `base_url` je kořen instance, cestu ke API dolepuje sám."""

    def __init__(
        self,
        base_url: str,
        *,
        politeness: Politeness | None = None,
        cache: Cache | None = None,
        watchdog: Watchdog | None = None,
        user_agent: str = "as-kramerius/0.2",
        timeout: float = DEFAULT_TIMEOUT,
        pdf_timeout: float = PDF_TIMEOUT,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = normalize_base_url(base_url)
        self.api_url = f"{self.base_url}{API_PREFIX}"
        self.politeness = politeness or Politeness()
        self.cache = cache
        self.watchdog = watchdog
        self.timeout = timeout
        self.pdf_timeout = pdf_timeout
        self._client = httpx.Client(
            timeout=timeout,
            transport=transport,
            follow_redirects=True,
            headers={"User-Agent": user_agent},
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> KrameriusClient:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    # --- metadata ---------------------------------------------------------

    def get_structure(self, pid: str, *, refresh: bool = False) -> dict:
        """`/items/{pid}/info/structure` — model objektu a jeho potomci."""
        raw = self._get(f"{pid}/structure", f"/items/{pid}/info/structure", refresh=refresh)
        return json.loads(raw)

    def get_info(self, pid: str, *, refresh: bool = False) -> dict:
        """`/items/{pid}/info` — licence a dostupnost dat."""
        raw = self._get(f"{pid}/info", f"/items/{pid}/info", refresh=refresh)
        return json.loads(raw)

    def get_mods(self, pid: str, *, refresh: bool = False) -> bytes:
        """`/items/{pid}/metadata/mods` — syrové MODS XML."""
        return self._get(f"{pid}/mods", f"/items/{pid}/metadata/mods", refresh=refresh)

    def search(
        self,
        query: str,
        *,
        fl: str | None = None,
        rows: int = 100,
        start: int = 0,
        sort: str | None = None,
        refresh: bool = False,
    ) -> dict:
        """`/search` — dotaz do Solru. Vrací celou odpověď, včetně `response`."""
        params: dict[str, object] = {"q": query, "rows": rows, "start": start, "wt": "json"}
        if fl:
            params["fl"] = fl
        if sort:
            params["sort"] = sort
        key = f"_search/{abs(hash((query, fl, rows, start, sort)))}"
        raw = self._get(key, "/search", params=params, refresh=refresh)
        return json.loads(raw)

    # --- PDF (nikdy z cache) ---------------------------------------------

    def iter_pdf(self, pid: str) -> Iterator[bytes]:
        """Streamuje PDF po blocích a hlídá `max_bytes_per_second`.

        Opakování pokrývá jen navázání spojení: jakmile začnou chodit data, případný
        další pokus by musel stahovat znovu od začátku, a to si vůči Krameriu
        nedovolíme. Celý pokus opakují `read_pdf()` a `download_pdf()`.
        """
        limit = self.politeness.max_bytes_per_second
        started = time.monotonic()
        done = 0
        with self._stream_pdf(pid) as response:
            for chunk in response.iter_bytes():
                done += len(chunk)
                ahead = max(0.0, done / limit - (time.monotonic() - started)) if limit else 0.0
                if self.watchdog:
                    self.watchdog.progress(self.pdf_timeout + ahead)
                if ahead:
                    time.sleep(ahead)
                yield chunk

    def read_pdf(self, pid: str, *, max_bytes: int | None = None) -> tuple[int, bytes | None]:
        """PDF do paměti. Nad `max_bytes` vrátí jen velikost a `None` místo obsahu."""
        return self._retrying(lambda: self._read_pdf_once(pid, max_bytes))

    def download_pdf(self, pid: str, dest: Path) -> Path:
        """PDF do souboru. Zapisuje do `.part` a přesune až hotové."""
        return self._retrying(lambda: self._download_pdf_once(pid, dest))

    def _read_pdf_once(self, pid: str, max_bytes: int | None) -> tuple[int, bytes | None]:
        content = bytearray()
        for chunk in self.iter_pdf(pid):
            content.extend(chunk)
            if max_bytes is not None and len(content) > max_bytes:
                return len(content), None
        return len(content), bytes(content)

    def _download_pdf_once(self, pid: str, dest: Path) -> Path:
        dest = Path(dest)
        tmp = dest.with_name(f"{dest.name}.{uuid.uuid4().hex}.part")
        try:
            with open(tmp, "wb") as handle:
                for chunk in self.iter_pdf(pid):
                    handle.write(chunk)
            tmp.replace(dest)
        finally:
            tmp.unlink(missing_ok=True)
        return dest

    def _stream_pdf(self, pid: str):
        url = f"{self.api_url}/items/{pid}/image"

        def open_stream():
            self._wait_before_request(self.pdf_timeout)
            stream = self._client.stream(
                "GET", url, timeout=httpx.Timeout(self.pdf_timeout, connect=5.0)
            )
            response = stream.__enter__()
            try:
                response.raise_for_status()
            except httpx.HTTPStatusError:
                stream.__exit__(None, None, None)
                raise
            if self.watchdog:
                self.watchdog.progress(self.pdf_timeout, force=True)
            return _Stream(stream, response)

        return self._retrying(open_stream)

    # --- vnitřnosti -------------------------------------------------------

    def _get(
        self,
        cache_key: str,
        path: str,
        *,
        params: dict | None = None,
        refresh: bool = False,
    ) -> bytes:
        if self.cache is not None and not refresh:
            cached = self.cache.get(cache_key)
            if cached is not None:
                return cached

        content = self._retrying(lambda: self._request(path, params=params))

        if self.cache is not None:
            self.cache.set(cache_key, content)
        return content

    def _request(self, path: str, *, params: dict | None = None) -> bytes:
        self._wait_before_request(self.timeout)
        response = self._client.get(f"{self.api_url}{path}", params=params)
        response.raise_for_status()
        return response.content

    def _wait_before_request(self, expected: float) -> None:
        if self.watchdog:
            self.watchdog.expect_wait(expected * 2)
        if self.politeness.delay:
            time.sleep(self.politeness.delay)

    def _retrying(self, call):
        """Zavolá `call`; na 429/5xx/chybě přenosu počká a zkusí znovu."""
        attempts = self.politeness.retries
        for attempt in range(attempts + 1):
            try:
                return call()
            except (httpx.HTTPStatusError, httpx.TransportError) as error:
                transient = is_transient(error)
                if attempt == attempts or not transient:
                    raise KrameriusError(
                        str(error),
                        response=getattr(error, "response", None),
                        transient=transient,
                    ) from error
                wait = self._wait_for(error, attempt)
                if self.watchdog:
                    self.watchdog.expect_wait(wait)
                time.sleep(wait)
        raise AssertionError("nedosažitelné")

    def _wait_for(self, error: Exception, attempt: int) -> float:
        wait = self.politeness.backoff * 2**attempt
        if not self.politeness.respect_retry_after:
            return wait
        if not isinstance(error, httpx.HTTPStatusError):
            return wait
        header = error.response.headers.get("Retry-After")
        if header and header.strip().isdigit():
            return max(wait, float(header.strip()))
        return wait


class _Stream:
    """Drží otevřený `httpx` stream, aby se dal použít jako kontextový manažer."""

    def __init__(self, stream, response: httpx.Response) -> None:
        self._stream = stream
        self._response = response

    def __enter__(self) -> httpx.Response:
        return self._response

    def __exit__(self, *exc_info) -> None:
        self._stream.__exit__(*exc_info)

    def iter_bytes(self) -> Iterator[bytes]:
        return self._response.iter_bytes()
