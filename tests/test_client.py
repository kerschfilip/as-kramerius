"""Testy nad `httpx.MockTransport` — žádná síť, žádné skutečné čekání."""
import httpx
import pytest

from as_kramerius import DiskCache, KrameriusClient, KrameriusError, Politeness

ROOT = "https://kramerius.example"
API = "/search/api/client/v7.0"

# Pauzy jsou v testech nulové; že se o ně klient opravdu pokouší, ověřuje
# `test_politeness_delay_is_applied_before_every_request` přes falešný `sleep`.
NO_WAITING = Politeness(delay=0, retries=0, backoff=0)


def make_client(handler, **kwargs) -> KrameriusClient:
    kwargs.setdefault("politeness", NO_WAITING)
    return KrameriusClient(ROOT, transport=httpx.MockTransport(handler), **kwargs)


def json_handler(payload, *, calls=None):
    def handler(request: httpx.Request) -> httpx.Response:
        if calls is not None:
            calls.append(str(request.url))
        return httpx.Response(200, json=payload)

    return handler


# --- adresy a endpointy -------------------------------------------------


def test_metadata_endpoints_hit_the_client_api_paths():
    calls: list[str] = []
    client = make_client(json_handler({"model": "monograph"}, calls=calls))

    client.get_structure("uuid:abc")
    client.get_info("uuid:abc")
    client.get_mods("uuid:abc")

    assert calls == [
        f"{ROOT}{API}/items/uuid:abc/info/structure",
        f"{ROOT}{API}/items/uuid:abc/info",
        f"{ROOT}{API}/items/uuid:abc/metadata/mods",
    ]


def test_legacy_base_url_does_not_double_the_api_prefix():
    calls: list[str] = []
    client = KrameriusClient(
        f"{ROOT}{API}",
        transport=httpx.MockTransport(json_handler({}, calls=calls)),
        politeness=NO_WAITING,
    )
    client.get_structure("uuid:abc")

    assert calls == [f"{ROOT}{API}/items/uuid:abc/info/structure"]


def test_search_passes_optional_parameters_only_when_given():
    calls: list[str] = []
    client = make_client(json_handler({"response": {"docs": []}}, calls=calls))

    client.search("model:monograph")
    client.search("model:monograph", fl="pid,model", rows=5, start=10, sort="date.str asc")

    assert "fl=" not in calls[0] and "sort=" not in calls[0]
    assert "fl=pid%2Cmodel" in calls[1]
    assert "rows=5" in calls[1] and "start=10" in calls[1]
    assert "sort=date.str+asc" in calls[1]


def test_search_returns_the_whole_response_body():
    client = make_client(json_handler({"response": {"numFound": 3, "docs": [{"pid": "uuid:a"}]}}))

    assert client.search("model:page")["response"]["numFound"] == 3


# --- cache ---------------------------------------------------------------


def test_second_call_is_served_from_cache_without_touching_the_network(tmp_path):
    calls: list[str] = []
    client = make_client(
        json_handler({"model": "monograph"}, calls=calls), cache=DiskCache(tmp_path)
    )

    client.get_structure("uuid:abc")
    client.get_structure("uuid:abc")

    assert len(calls) == 1


def test_refresh_bypasses_the_cache(tmp_path):
    calls: list[str] = []
    client = make_client(
        json_handler({"model": "monograph"}, calls=calls), cache=DiskCache(tmp_path)
    )

    client.get_structure("uuid:abc")
    client.get_structure("uuid:abc", refresh=True)

    assert len(calls) == 2


def test_without_a_cache_every_call_goes_to_the_network():
    calls: list[str] = []
    client = make_client(json_handler({"model": "monograph"}, calls=calls))

    client.get_structure("uuid:abc")
    client.get_structure("uuid:abc")

    assert len(calls) == 2


def test_cache_separates_endpoints_and_queries(tmp_path):
    calls: list[str] = []
    client = make_client(json_handler({}, calls=calls), cache=DiskCache(tmp_path))

    client.get_structure("uuid:abc")
    client.get_info("uuid:abc")
    client.search("a")
    client.search("b")

    assert len(calls) == 4


# --- opakování -----------------------------------------------------------


@pytest.mark.parametrize("status", [429, 500, 502, 503, 504])
def test_retries_on_429_and_every_5xx(status):
    # asjournals-v2 opakovalo jen na 429 a 503; nadmnožina je záměrná, viz ADR 0001.
    attempts = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(status)
        if len(attempts) == 1:
            return httpx.Response(status)
        return httpx.Response(200, json={"ok": True})

    client = make_client(handler, politeness=Politeness(retries=3, backoff=0))

    assert client.get_structure("uuid:abc") == {"ok": True}
    assert len(attempts) == 2


def test_retries_on_transport_errors():
    attempts = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(1)
        if len(attempts) == 1:
            raise httpx.ConnectTimeout("spojení vypršelo")
        return httpx.Response(200, json={"ok": True})

    client = make_client(handler, politeness=Politeness(retries=3, backoff=0))

    assert client.get_structure("uuid:abc") == {"ok": True}
    assert len(attempts) == 2


def test_does_not_retry_on_404():
    attempts = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(1)
        return httpx.Response(404)

    client = make_client(handler, politeness=Politeness(retries=3, backoff=0))

    with pytest.raises(KrameriusError):
        client.get_structure("uuid:abc")
    assert len(attempts) == 1


def test_gives_up_after_the_configured_number_of_retries():
    attempts = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(1)
        return httpx.Response(503)

    client = make_client(handler, politeness=Politeness(retries=2, backoff=0))

    with pytest.raises(KrameriusError):
        client.get_structure("uuid:abc")
    assert len(attempts) == 3  # první pokus + dvě opakování


def test_retries_zero_means_a_single_attempt():
    # Požadavek obsluhující čtenáře na webu nemá na co čekat.
    attempts = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(1)
        return httpx.Response(503)

    client = make_client(handler, politeness=Politeness(retries=0))

    with pytest.raises(KrameriusError):
        client.get_structure("uuid:abc")
    assert len(attempts) == 1


def test_backoff_doubles_between_attempts(monkeypatch):
    slept: list[float] = []
    monkeypatch.setattr("as_kramerius.client.time.sleep", slept.append)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    client = make_client(handler, politeness=Politeness(retries=3, backoff=2.0))

    with pytest.raises(KrameriusError):
        client.get_structure("uuid:abc")
    assert slept == [2.0, 4.0, 8.0]


def test_retry_after_header_wins_when_it_asks_for_longer(monkeypatch):
    slept: list[float] = []
    monkeypatch.setattr("as_kramerius.client.time.sleep", slept.append)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"Retry-After": "90"})

    client = make_client(handler, politeness=Politeness(retries=1, backoff=2.0))

    with pytest.raises(KrameriusError):
        client.get_structure("uuid:abc")
    assert slept == [90.0]


def test_retry_after_is_ignored_when_shorter_than_the_backoff(monkeypatch):
    slept: list[float] = []
    monkeypatch.setattr("as_kramerius.client.time.sleep", slept.append)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"Retry-After": "1"})

    client = make_client(handler, politeness=Politeness(retries=1, backoff=30.0))

    with pytest.raises(KrameriusError):
        client.get_structure("uuid:abc")
    assert slept == [30.0]


def test_retry_after_can_be_switched_off(monkeypatch):
    slept: list[float] = []
    monkeypatch.setattr("as_kramerius.client.time.sleep", slept.append)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"Retry-After": "90"})

    client = make_client(
        handler, politeness=Politeness(retries=1, backoff=2.0, respect_retry_after=False)
    )

    with pytest.raises(KrameriusError):
        client.get_structure("uuid:abc")
    assert slept == [2.0]


def test_non_numeric_retry_after_falls_back_to_the_backoff(monkeypatch):
    # Retry-After smí být i HTTP datum; to zatím neumíme a nesmí to spadnout.
    slept: list[float] = []
    monkeypatch.setattr("as_kramerius.client.time.sleep", slept.append)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"})

    client = make_client(handler, politeness=Politeness(retries=1, backoff=5.0))

    with pytest.raises(KrameriusError):
        client.get_structure("uuid:abc")
    assert slept == [5.0]


def test_failure_is_always_reported_as_kramerius_error():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("spojení odmítnuto")

    client = make_client(handler, politeness=Politeness(retries=0))

    with pytest.raises(KrameriusError):
        client.get_structure("uuid:abc")


# --- pauza ---------------------------------------------------------------


def test_politeness_delay_is_applied_before_every_request(monkeypatch):
    slept: list[float] = []
    monkeypatch.setattr("as_kramerius.client.time.sleep", slept.append)

    client = make_client(json_handler({}), politeness=Politeness(delay=5.0))
    client.get_structure("uuid:abc")
    client.get_info("uuid:abc")

    assert slept == [5.0, 5.0]


def test_zero_delay_does_not_sleep_at_all(monkeypatch):
    slept: list[float] = []
    monkeypatch.setattr("as_kramerius.client.time.sleep", slept.append)

    client = make_client(json_handler({}), politeness=Politeness(delay=0))
    client.get_structure("uuid:abc")

    assert slept == []


def test_cached_calls_do_not_pause(tmp_path, monkeypatch):
    slept: list[float] = []
    monkeypatch.setattr("as_kramerius.client.time.sleep", slept.append)

    client = make_client(
        json_handler({}), politeness=Politeness(delay=5.0), cache=DiskCache(tmp_path)
    )
    client.get_structure("uuid:abc")
    client.get_structure("uuid:abc")

    assert slept == [5.0]


# --- PDF -----------------------------------------------------------------


def pdf_handler(content: bytes, *, calls=None):
    def handler(request: httpx.Request) -> httpx.Response:
        if calls is not None:
            calls.append(str(request.url))
        return httpx.Response(200, content=content)

    return handler


def test_read_pdf_returns_size_and_content():
    client = make_client(pdf_handler(b"%PDF-1.7 obsah"))

    size, content = client.read_pdf("uuid:abc")

    assert content == b"%PDF-1.7 obsah"
    assert size == len(b"%PDF-1.7 obsah")


def test_read_pdf_over_the_limit_returns_size_without_content():
    client = make_client(pdf_handler(b"x" * 5000))

    size, content = client.read_pdf("uuid:abc", max_bytes=100)

    assert content is None
    assert size > 100


def test_pdf_is_read_from_the_image_endpoint():
    calls: list[str] = []
    client = make_client(pdf_handler(b"pdf", calls=calls))

    client.read_pdf("uuid:abc")

    assert calls == [f"{ROOT}{API}/items/uuid:abc/image"]


def test_download_pdf_writes_the_file(tmp_path):
    client = make_client(pdf_handler(b"%PDF-1.7 kniha"))
    dest = tmp_path / "kniha.pdf"

    assert client.download_pdf("uuid:abc", dest) == dest
    assert dest.read_bytes() == b"%PDF-1.7 kniha"


def test_failed_download_leaves_no_partial_file(tmp_path):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    client = make_client(handler, politeness=Politeness(retries=0))
    dest = tmp_path / "kniha.pdf"

    with pytest.raises(KrameriusError):
        client.download_pdf("uuid:abc", dest)
    assert not dest.exists()
    assert list(tmp_path.iterdir()) == []


def test_pdf_is_never_cached(tmp_path):
    calls: list[str] = []
    client = make_client(pdf_handler(b"pdf", calls=calls), cache=DiskCache(tmp_path))

    client.read_pdf("uuid:abc")
    client.read_pdf("uuid:abc")

    assert len(calls) == 2


def test_download_retries_the_whole_attempt(tmp_path):
    attempts = []

    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(1)
        if len(attempts) == 1:
            return httpx.Response(503)
        return httpx.Response(200, content=b"%PDF")

    client = make_client(handler, politeness=Politeness(retries=2, backoff=0))
    dest = tmp_path / "kniha.pdf"

    client.download_pdf("uuid:abc", dest)

    assert len(attempts) == 2
    assert dest.read_bytes() == b"%PDF"


def test_rate_limit_sleeps_proportionally_to_the_downloaded_size(monkeypatch):
    slept: list[float] = []
    monkeypatch.setattr("as_kramerius.client.time.sleep", slept.append)
    # Čas stojí, takže každý blok je "napřed" a musí se o něj počkat.
    monkeypatch.setattr("as_kramerius.client.time.monotonic", lambda: 0.0)

    client = make_client(
        pdf_handler(b"x" * 2048), politeness=Politeness(max_bytes_per_second=1024)
    )
    client.read_pdf("uuid:abc")

    assert slept, "s limitem rychlosti se musí čekat"
    assert sum(slept) == pytest.approx(2.0, rel=0.2)  # 2048 B při 1024 B/s


def test_without_a_rate_limit_nothing_sleeps(monkeypatch):
    slept: list[float] = []
    monkeypatch.setattr("as_kramerius.client.time.sleep", slept.append)

    client = make_client(pdf_handler(b"x" * 4096), politeness=Politeness(max_bytes_per_second=0))
    client.read_pdf("uuid:abc")

    assert slept == []


# --- watchdog ------------------------------------------------------------


class FakeWatchdog:
    def __init__(self) -> None:
        self.waits: list[float] = []
        self.progress_calls: list[tuple[float, bool]] = []

    def expect_wait(self, seconds: float) -> None:
        self.waits.append(seconds)

    def progress(self, seconds: float = 0.0, *, force: bool = False) -> None:
        self.progress_calls.append((seconds, force))


def test_watchdog_is_told_about_the_wait_before_each_request():
    watchdog = FakeWatchdog()
    client = make_client(json_handler({}), watchdog=watchdog, timeout=30.0)

    client.get_structure("uuid:abc")

    assert watchdog.waits == [60.0]  # dvojnásobek timeoutu


def test_watchdog_is_told_about_the_backoff_wait(monkeypatch):
    monkeypatch.setattr("as_kramerius.client.time.sleep", lambda _: None)
    watchdog = FakeWatchdog()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    client = make_client(
        handler, watchdog=watchdog, politeness=Politeness(retries=1, backoff=30.0)
    )

    with pytest.raises(KrameriusError):
        client.get_structure("uuid:abc")
    assert 30.0 in watchdog.waits


def test_watchdog_gets_progress_while_streaming_a_pdf():
    watchdog = FakeWatchdog()
    client = make_client(pdf_handler(b"x" * 4096), watchdog=watchdog)

    client.read_pdf("uuid:abc")

    assert watchdog.progress_calls, "při streamování se musí hlásit průběh"
    assert any(force for _, force in watchdog.progress_calls)


def test_client_works_without_a_watchdog():
    client = make_client(pdf_handler(b"pdf"))

    assert client.read_pdf("uuid:abc")[1] == b"pdf"


# --- kontextový manažer --------------------------------------------------


def test_client_can_be_used_as_a_context_manager():
    with make_client(json_handler({"ok": True})) as client:
        assert client.get_structure("uuid:abc") == {"ok": True}


# --- co chyba nese ------------------------------------------------------


def test_error_from_exhausted_retries_carries_status_and_is_transient():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    client = make_client(handler, politeness=Politeness(retries=1, backoff=0))

    with pytest.raises(KrameriusError) as caught:
        client.get_structure("uuid:abc")

    assert caught.value.status == 503
    assert caught.value.response.status_code == 503
    assert caught.value.transient is True


def test_error_from_a_404_is_not_transient():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(404)

    client = make_client(handler, politeness=Politeness(retries=3, backoff=0))

    with pytest.raises(KrameriusError) as caught:
        client.get_structure("uuid:abc")

    assert caught.value.status == 404
    assert caught.value.transient is False


def test_transport_error_is_transient_but_has_no_response():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("odmítnuto")

    client = make_client(handler, politeness=Politeness(retries=0))

    with pytest.raises(KrameriusError) as caught:
        client.get_structure("uuid:abc")

    assert caught.value.transient is True
    assert caught.value.response is None
    assert caught.value.status is None


def test_original_exception_stays_available_as_cause():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500)

    client = make_client(handler, politeness=Politeness(retries=0))

    with pytest.raises(KrameriusError) as caught:
        client.get_structure("uuid:abc")

    assert isinstance(caught.value.__cause__, httpx.HTTPStatusError)


def test_pdf_errors_carry_the_status_too():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403)

    client = make_client(handler, politeness=Politeness(retries=0))

    with pytest.raises(KrameriusError) as caught:
        client.read_pdf("uuid:abc")

    assert caught.value.status == 403
    assert caught.value.transient is False
