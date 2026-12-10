import pytest

from as_kramerius import (
    api_url,
    collection_url,
    extract_pid,
    normalize_base_url,
    pdf_url,
    preview_url,
    thumb_url,
    view_url,
)

ROOT = "https://kramerius.example"


# `KRAMERIUS_URL` je kořen instance. `asjournals-v2` mělo v téže proměnné i cestu ke
# API a obě aplikace míří na tentýž Kramerius, takže záměna nesmí nic rozbít.
@pytest.mark.parametrize(
    "configured",
    [
        "https://kramerius.example",
        "https://kramerius.example/",
        "https://kramerius.example/search/api/client/v7.0",
        "https://kramerius.example/search/api/client/v7.0/",
    ],
)
def test_configured_root_and_legacy_value_give_the_same_urls(configured):
    assert normalize_base_url(configured) == ROOT
    assert api_url(configured, "/items/uuid:abc/image") == (
        f"{ROOT}/search/api/client/v7.0/items/uuid:abc/image"
    )
    assert view_url(configured, "uuid:abc") == f"{ROOT}/view/uuid:abc"
    assert collection_url(configured, "uuid:abc") == f"{ROOT}/collection/uuid:abc"


def test_normalize_base_url_tolerates_empty_value():
    assert normalize_base_url("") == ""
    assert normalize_base_url(None) == ""


def test_view_url_with_page_points_at_the_page_within_the_object():
    assert view_url(ROOT, "uuid:abc", page=42) == f"{ROOT}/view/uuid:abc?page=uuid:abc_42"


def test_view_url_without_page_has_no_query():
    assert view_url(ROOT, "uuid:abc", page=None) == f"{ROOT}/view/uuid:abc"


def test_image_urls():
    prefix = f"{ROOT}/search/api/client/v7.0/items/uuid:abc/image"
    assert pdf_url(ROOT, "uuid:abc") == prefix
    assert thumb_url(ROOT, "uuid:abc") == f"{prefix}/thumb"
    assert preview_url(ROOT, "uuid:abc") == f"{prefix}/preview"


def test_extract_pid_from_a_reader_url_lowercases_it():
    url = (
        "http://kramerius.lib.cas.cz/view/uuid:8B60795E-ba46-4ac4-ac0d-c02a35750a7c"
        "?page=uuid:8b60795e-ba46-4ac4-ac0d-c02a35750a7c_42"
    )
    assert extract_pid(url) == "uuid:8b60795e-ba46-4ac4-ac0d-c02a35750a7c"


@pytest.mark.parametrize("value", ["nic", "", None, "uuid:neplatne"])
def test_extract_pid_returns_none_when_there_is_no_pid(value):
    assert extract_pid(value) is None
