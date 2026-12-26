"""Validate links returned by Codex before offering to open them."""
from dataclasses import dataclass
from html import unescape
import ipaddress
import re
from urllib.parse import urlsplit


@dataclass(frozen=True)
class Source:
    title: str
    url: str


def public_url(url):
    if not isinstance(url, str) or not 8 < len(url) <= 2048 or re.search(r'[\s\\<>"\x00-\x1f]', url):
        return False
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").strip(".").encode("idna").decode()
        if (parts.scheme not in ("http", "https") or parts.username is not None or
                parts.port not in (None, 80, 443) or "." not in host or
                host.endswith((".localhost", ".local", ".internal", ".lan")) or
                not re.fullmatch(r"[a-zA-Z0-9.-]+\.[a-zA-Z]{2,63}", host)):
            return False
        try:
            return ipaddress.ip_address(host).is_global
        except ValueError:
            return True
    except (ValueError, UnicodeError):
        return False


def plain(value):
    return " ".join(re.sub(r"<[^>]{1,500}>", " ", unescape(value or "")).split())


def source(title, url):
    title = plain(title)[:145]
    if title and public_url(url):
        return Source(title, url)
    return None
