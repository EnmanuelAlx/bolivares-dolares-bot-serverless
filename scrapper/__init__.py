import logging
import ssl
import time
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation
from pathlib import Path
from typing import Optional

import certifi
import requests
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter

from scrapper.constants import BCV_URL
from scrapper.exceptions import CurrencyNotFoundException

log = logging.getLogger(__name__)

CACHE_TTL_SECONDS = 300
REQUEST_TIMEOUT_SECONDS = 5
MAX_RESPONSE_BYTES = 2 * 1024 * 1024
BCV_INTERMEDIATE_CERT = (
    Path(__file__).resolve().parent / "certs" / "sectigo-ov-r36.pem"
)

_bcv_price_cache: Optional[tuple[Decimal, float]] = None
_http_session: Optional[requests.Session] = None


def clear_bcv_cache() -> None:
    global _bcv_price_cache
    _bcv_price_cache = None


def _build_bcv_ssl_context() -> ssl.SSLContext:
    ctx = ssl.create_default_context(cafile=certifi.where())
    ctx.load_verify_locations(cafile=str(BCV_INTERMEDIATE_CERT))
    ctx.check_hostname = True
    ctx.verify_mode = ssl.CERT_REQUIRED
    return ctx


class _BCVSSLAdapter(HTTPAdapter):
    def __init__(self, ssl_context: ssl.SSLContext, *args, **kwargs):
        self._ssl_context = ssl_context
        super().__init__(*args, **kwargs)

    def init_poolmanager(self, *args, **kwargs):
        kwargs["ssl_context"] = self._ssl_context
        return super().init_poolmanager(*args, **kwargs)

    def cert_verify(self, conn, url, verify, cert):
        if verify is not True:
            raise ValueError("TLS verification cannot be disabled")
        conn.cert_reqs = "CERT_REQUIRED"
        conn.ca_certs = None
        conn.ca_cert_dir = None


def _get_http_session() -> requests.Session:
    global _http_session
    if _http_session is None:
        session = requests.Session()
        session.trust_env = False
        adapter = _BCVSSLAdapter(_build_bcv_ssl_context())
        session.mount("https://", adapter)
        _http_session = session
    return _http_session


@dataclass
class Scrapper:
    url: str

    def __post_init__(self):
        self.update_soup()

    def _fetch_html(self) -> bytes:
        session = _get_http_session()
        with session.get(
            self.url,
            verify=True,
            timeout=REQUEST_TIMEOUT_SECONDS,
            allow_redirects=False,
            stream=True,
        ) as response:
            if response.status_code != 200:
                raise RuntimeError(
                    f"HTTP request failed with status code {response.status_code}"
                )
            chunks = bytearray()
            for chunk in response.iter_content(chunk_size=8192):
                if not chunk:
                    continue
                chunks.extend(chunk)
                if len(chunks) > MAX_RESPONSE_BYTES:
                    raise ValueError(
                        "Response body exceeds maximum allowed size"
                    )
            return bytes(chunks)

    def update_soup(self):
        html = self._fetch_html()
        self.soup = BeautifulSoup(html, "html.parser")


@dataclass
class BCVScrapper(Scrapper):
    def __init__(self, *args, **kwargs):
        self.url = BCV_URL
        self.soup = None

    def __process_currency(self, currency: str) -> Decimal:
        text_currency = currency.strip()
        text = text_currency.replace(",", ".")
        try:
            decimal_number = Decimal(text)
        except InvalidOperation as exc:
            raise CurrencyNotFoundException("dolar") from exc
        if not decimal_number.is_finite() or decimal_number <= 0:
            raise CurrencyNotFoundException("dolar")
        return decimal_number.quantize(
            Decimal("0.001"), rounding=ROUND_HALF_EVEN
        )

    def __get_currency_by_id(self, currency_id: str) -> Decimal:
        if self.soup is None:
            self.update_soup()
        currency_element = self.soup.find(id=currency_id)
        if not currency_element or not currency_element.strong:
            raise CurrencyNotFoundException(currency_id)
        raw_currency = currency_element.strong.get_text()
        return self.__process_currency(raw_currency)

    def get_dollar_price(self, use_cache: bool = True) -> Decimal:
        global _bcv_price_cache
        now = time.monotonic()
        if use_cache and _bcv_price_cache is not None:
            cached_price, cached_at = _bcv_price_cache
            if (now - cached_at) < CACHE_TTL_SECONDS:
                return cached_price

        self.update_soup()
        price = self.__get_currency_by_id("dolar")
        _bcv_price_cache = (price, now)
        return price
