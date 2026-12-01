"""Download policy material over HTTPS from public addresses."""

import http.client
from ipaddress import ip_address
import re
import socket
import ssl
from time import monotonic
from urllib.parse import quote, urljoin, urlsplit, urlunsplit


MAX_DOCUMENT_BYTES = 10 * 1024 * 1024
REDIRECT_CODES = {301, 302, 303, 307, 308}
DNS_NAME = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


def is_government_url(value: str) -> bool:
    host = (urlsplit(value).hostname or "").rstrip(".")
    return host == "gov.cn" or host.endswith(".gov.cn")


def normalize_policy_url(value: str, *, reference_only: bool = False) -> str:
    """Normalize a download URL or a source reference that is never fetched."""
    try:
        url = urlsplit(value.strip())
        host = url.hostname
        port = url.port
        schemes = ("http", "https") if reference_only else ("https",)
        if (
            url.scheme not in schemes or not host or url.username is not None
            or url.password is not None
            or (not reference_only and port not in (None, 443))
            or port == 0
            or "\\" in url.netloc or "%" in host
        ):
            raise ValueError
        if ":" in host:
            authority = f"[{ip_address(host)}]"
        else:
            authority = host.encode("idna").decode("ascii").lower().removesuffix(".")
            if len(authority) > 253 or not DNS_NAME.fullmatch(authority):
                raise ValueError
    except ValueError as error:
        if reference_only:
            raise ValueError("请为粘贴的正文填写有效的 HTTP 或 HTTPS 来源链接。") from error
        raise ValueError("请输入公开可访问的 HTTPS 链接。链接须使用标准 HTTPS 端口。") from error
    if port is not None and port != (443 if url.scheme == "https" else 80):
        authority = f"{authority}:{port}"
    path = quote(url.path or "/", safe="/:@!$&'()*+,;=%")
    query = quote(url.query, safe="/?:@!$&'()*+,;=%")
    return urlunsplit((url.scheme, authority, path, query, url.fragment if reference_only else ""))


def _public_address(host: str) -> str:
    addresses = {
        ip_address(result[4][0])
        for result in socket.getaddrinfo(host, 443, type=socket.SOCK_STREAM)
    }
    if not addresses or any(not addr.is_global or addr.is_multicast for addr in addresses):
        raise ValueError("政策网址无法解析为公开的服务器地址。")
    return str(min(addresses, key=lambda addr: (addr.version, int(addr))))


class _PublicHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host: str, address: str):
        self.address = address
        self.tls_context = ssl.create_default_context()
        super().__init__(host, timeout=8, context=self.tls_context)

    def connect(self) -> None:
        connection = socket.create_connection((self.address, 443), self.timeout)
        try:
            self.sock = self.tls_context.wrap_socket(connection, server_hostname=self.host)
        except OSError:
            connection.close()
            raise


def download_policy(value: str) -> tuple[str, str, bytes]:
    """Return the final public HTTPS URL, declared media type and original bytes."""
    url = normalize_policy_url(value)
    try:
        for _ in range(4):
            parts = urlsplit(url)
            host = parts.hostname
            address = _public_address(host)
            target = urlunsplit(("", "", parts.path, parts.query, ""))
            connection = _PublicHTTPSConnection(host, address)
            try:
                connection.request("GET", target, headers={
                    "User-Agent": "PolicyPulse/0.2 (official policy research)",
                    "Accept": "text/html, application/pdf",
                })
                with connection.getresponse() as response:
                    if response.status in REDIRECT_CODES:
                        location = response.getheader("Location")
                        if not location:
                            raise ValueError("政策网站返回了无目标的跳转。")
                        url = normalize_policy_url(urljoin(url, location))
                        continue
                    if response.status != 200:
                        raise ValueError(f"政策网站返回 HTTP {response.status}。可下载原文件后上传。")

                    body = bytearray()
                    deadline = monotonic() + 20
                    while chunk := response.read1(64 * 1024):
                        body.extend(chunk)
                        if len(body) > MAX_DOCUMENT_BYTES:
                            raise ValueError("单份政策材料大小上限为 10 MiB。")
                        if monotonic() > deadline:
                            raise ValueError("政策正文下载超时。可下载原文件后上传。")
                    return url, response.getheader("Content-Type", ""), bytes(body)
            finally:
                connection.close()
    except (OSError, http.client.HTTPException, UnicodeError) as error:
        raise ValueError("无法从政策网站读取正文。请检查网址或下载原文件后上传。") from error
    raise ValueError("政策网址跳转次数过多。可下载原文件后上传。")
