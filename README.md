# as-kramerius

Čtecí klient ke klientskému API [Krameria 7](https://github.com/ceskaexpedice/kramerius).

## Instalace

```bash
pip install https://github.com/kerschfilip/as-kramerius/archive/refs/tags/v0.2.0.tar.gz
```

Tarball místo `git+https://` proto, že ten potřebuje v prostředí `git` — a slim
image Pythonu ho neobsahuje.

Python 3.12 a výš.

## Použití

```python
from as_kramerius import DiskCache, KrameriusClient, Politeness

with KrameriusClient(
    "https://kramerius.lib.cas.cz",          # kořen instance, bez cesty ke API
    politeness=Politeness(delay=1.0, retries=5, backoff=30.0),
    cache=DiskCache("/var/cache/kramerius"),
) as client:
    structure = client.get_structure("uuid:…")
    mods = client.get_mods("uuid:…")
    size, pdf = client.read_pdf("uuid:…", max_bytes=100 * 1024 * 1024)
```

Cestu `/search/api/client/v7.0` dolepuje klient sám; pokud ji adresa přesto obsahuje,
odřízne se.

## Šetrnost

Klient nikdy neposílá paralelní požadavky — drží
jedno spojení a žádné asyncio. Zbytek řídí `Politeness`: pauza před požadavkem, počet
opakování, prodlužování čekání a strop rychlosti stahování. Výchozí `retries=0` je pro
požadavky obsluhující čtenáře, kteří nemají na co čekat; opakování patří procesům na
pozadí.

Opakuje se na 429, 5xx a chybách přenosu, `Retry-After` se respektuje.

Každé selhání přijde jako `KrameriusError` s atributy `status`, `response`
a `transient`. Podle `transient` volající pozná, jestli šlo o přechodnou potíž
Krameria (vyčerpané pokusy na 429/5xx), nebo o chybu, kterou nemá cenu zkoušet
znovu (404) — typicky se podle toho rozhoduje, jestli úlohu zařadit k dalšímu
pokusu. Původní `httpx` výjimka zůstává v `__cause__`.

Cache je volitelná a platí jen pro metadata — PDF se necachuje nikdy.

## Vývoj

```bash
python -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/python -m pytest
```

Testy běží proti `httpx.MockTransport`: žádná síť, žádné čekání.
