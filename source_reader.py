"""Download a public article and extract readable content."""
import ipaddress
import re
import socket
import time
from collections.abc import Callable
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup, Tag
from pydantic import ValidationError
from urllib3 import HTTPSConnectionPool, Timeout
from urllib3.exceptions import HTTPError, SSLError

from models import Source
from reliability import Failure, Temporary, run_stage

STEP = "Чтение страницы"
MAX_BYTES = 1_500_000
MAX_TEXT = 16000
REDIRECTS = {301, 302, 303, 307, 308}


def public_addresses(host: str) -> list[str]:
    return [str(item[4][0]) for item in socket.getaddrinfo(
        host, 443, type=socket.SOCK_STREAM
    )]


def check_url(
    url: str, resolve: Callable[[str], list[str]] = public_addresses
) -> tuple[str, str, str]:
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or "").rstrip(".").encode("idna").decode("ascii")
        valid = (
            parsed.scheme == "https"
            and parsed.username is None
            and parsed.password is None
            and parsed.port in (None, 443)
            and "." in host
            and len(host) <= 253
            and all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", label)
                    for label in host.split("."))
            and not any(c.isspace() or ord(c) < 32 or ord(c) == 92 for c in url)
        )
    except ValueError:
        valid = False
        host = ""
    if not valid:
        raise Failure(STEP, "Нужна HTTPS-ссылка на публичный сайт.")
    try:
        addresses = [ipaddress.ip_address(a) for a in resolve(host)]
    except (socket.gaierror, ValueError):
        raise Failure(STEP, "Не удалось найти адрес сайта.") from None
    if not addresses or not all(
        a.is_global and not a.is_multicast and not a.is_reserved for a in addresses
    ):
        raise Failure(STEP, "Сайт не разрешается в публичный адрес.")
    path = parsed.path or "/"
    if parsed.query:
        path += "?" + parsed.query
    return host, str(min(addresses, key=lambda a: a.version)), path


def extract(html: bytes, url: str, encoding: str | None = None) -> Source:
    soup = BeautifulSoup(html, "html.parser", from_encoding=encoding)
    for tag in soup.select("header,nav,footer,aside,script,style,noscript,form"):
        tag.decompose()
    focus = soup.find("main") or soup.find("article") or soup.body or soup
    first_heading = focus.find("h1") or soup.title
    title = (
        first_heading.get_text(" ", strip=True)
        if isinstance(first_heading, Tag) else "Веб-страница"
    )
    raw = focus.get_text("\n", strip=True)
    lines = [re.sub(r"\s+", " ", line).strip() for line in raw.splitlines()]
    body = "\n".join(line for line in lines if line)
    if len(body) > MAX_TEXT:
        cut = body.rfind("\n", 0, MAX_TEXT)
        body = body[:cut if cut > MAX_TEXT // 2 else MAX_TEXT]
    try:
        return Source(url=url, title=title[:240], text=body)
    except ValidationError:
        raise Failure(STEP, "На странице недостаточно текста для плана.") from None


def load_source(url: str, run_id: str) -> Source:
    def fetch() -> Source:
        current = url
        deadline = time.monotonic() + 16
        try:
            for _ in range(4):
                host, address, path = check_url(current)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise Temporary("Сайт слишком долго отдаёт ответ.")
                # Use the checked address, but verify TLS against the requested site.
                pool = HTTPSConnectionPool(
                    address, port=443, server_hostname=host, assert_hostname=host,
                    cert_reqs="CERT_REQUIRED",
                )
                try:
                    with pool.urlopen(
                        "GET", path, headers={"Host": host},
                        timeout=Timeout(total=remaining, connect=3, read=5),
                        redirect=False, retries=False, preload_content=False,
                    ) as response:
                        code = response.status
                        if code in REDIRECTS:
                            target = response.headers.get("Location")
                            if not target:
                                raise Failure(STEP, "Переадресация без адреса.")
                            current = urljoin(current, target)
                            continue
                        if code in {408, 429, 500, 502, 503, 504}:
                            raise Temporary(f"Сайт временно недоступен (HTTP {code}).")
                        if code != 200:
                            raise Failure(STEP, f"Сайт вернул HTTP {code}.")
                        content_type = response.headers.get("Content-Type", "")
                        if not any(t in content_type.lower() for t in (
                            "text/html", "application/xhtml+xml"
                        )):
                            raise Failure(STEP, "По ссылке нет HTML-страницы.")
                        data = bytearray()
                        for piece in response.stream(8192, decode_content=True):
                            if time.monotonic() > deadline:
                                raise Temporary("Сайт слишком долго отдаёт ответ.")
                            data.extend(piece)
                            if len(data) > MAX_BYTES:
                                raise Failure(STEP, "Страница слишком большая.")
                        charset = re.search(r"charset\s*=\s*[\"']?([\w.-]+)", content_type,
                                            re.IGNORECASE)
                        encoding = charset[1] if charset else None
                        return extract(bytes(data), current, encoding)
                finally:
                    pool.close()
            raise Failure(STEP, "Слишком много переадресаций.")
        except SSLError:
            raise Failure(STEP, "Не удалось проверить сертификат сайта.") from None
        except (HTTPError, OSError):
            raise Temporary("Сайт не ответил вовремя или соединение прервалось.") from None
    return run_stage(STEP, run_id, fetch)
