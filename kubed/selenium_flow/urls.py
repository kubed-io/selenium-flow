"""What a URL is made of, and what must never leave with it.

The origin and host rules, the page identity, the comparison that treats two
spellings of a page as one, and the one place a URL's credentials are cut out of
a string. Nothing here knows about a browser, a workspace or a request; the Grid
URL's userinfo, a stored history row and a refusal message all go through the
same few functions, so a fix to one is a fix to all of them.
"""

from __future__ import annotations

import ipaddress
import re
from typing import NamedTuple
from urllib.parse import unquote_to_bytes, urlsplit, urlunsplit

import idna

# The userinfo of a URL. `GRID_URL` may carry credentials, and an exception's
# text is quoted into logs and into the error a caller reads, so it is stripped
# from every message. Every scrubber imports this, with no copies.
#
# Anchored to a scheme, and blind to brackets: unanchored, `//` then `@` is also
# an XPath attribute test, and `//input[@name='q']` would come out as
# `//name='q']`. A URL's userinfo can contain neither `[` nor `]`, and an XPath
# has no `scheme:` before its `//`.
#
# The `@` may come percent-encoded: FastMCP respells a templated read's URI
# before any middleware sees it, so `test://user:pw@host` is quoted as
# `test://user%3Apw%40host`. No host and no name of ours has an `@` in it.
USERINFO = re.compile(
    r"(?P<scheme>[A-Za-z][A-Za-z0-9+.\-]*:)//(?P<userinfo>[^/@\s\[\]]*)(?:@|%40)"
)


def without_userinfo(text: str) -> str:
    """``text`` with the credentials of every URL in it removed."""
    return USERINFO.sub(r"\g<scheme>//", text)


DEFAULT_PORTS = {"http": 80, "https": 443}


def origin_of(url: str) -> str:
    """``url``'s origin as ``location.origin`` spells it, or "" when it has none."""
    try:
        parts = urlsplit((url or "").strip())
        host = (parts.hostname or "").lower()
        port = parts.port
    except ValueError:
        return ""
    if not parts.scheme or not host:
        return ""
    scheme = parts.scheme.lower()
    # `hostname` drops an IPv6 literal's brackets; `location.origin` keeps them.
    if ":" in host:
        host = f"[{host}]"
    shown = f":{port}" if port is not None and port != DEFAULT_PORTS.get(scheme) else ""
    return f"{scheme}://{host}{shown}"


def scope_origin(url) -> str:
    """``url``'s origin as a secret's leash compares it, or "" when it has none.

    Scheme, host and port: the host lowercased and unbracketed, a port kept
    exactly when written, userinfo never. "" is an opaque page (`about:blank`,
    `data:`, `javascript:`, a file), which no `_allowed_urls` line can name, so
    no secret is in scope there. Never raises: a URL that will not parse has no
    origin either.

    `secrets.origin` is this function, so what a secret may be typed on and
    what the scrub keys its values on cannot drift apart. It lives here because
    `workspace/` cannot import `secrets`.
    """
    try:
        parts = urlsplit(url.strip())
    except (ValueError, TypeError, AttributeError):
        return ""
    if not parts.scheme or not parts.netloc:
        return ""
    return scope_origin_of(parts)


def scope_origin_of(parts) -> str:
    """Scheme, host and port from an already-split URL, or "" without a host.

    Built from `hostname` and `port`, never `netloc`, which includes userinfo
    and would put a password into the audit log and every refusal. `port`
    raises for anything out of range, so `https://host:99999` is no origin; and
    port 0 is an explicit port, so it is tested with `is not None`.
    """
    host = (parts.hostname or "").lower()
    if not host:
        return ""
    try:
        declared = parts.port
    except ValueError:
        return ""
    port = f":{declared}" if declared is not None else ""
    return f"{parts.scheme.lower()}://{host}{port}"


def route_of(url: str | None) -> str | None:
    """The hash route of ``url``, or None when its fragment is not one; never raises.

    A route is a fragment shaped like a path: it starts with ``/`` or ``!/``.
    The ``!`` is dropped, the route's own query cut off and a trailing ``/``
    stripped, so ``#!/a/?x=1`` is ``/a``. ``#top`` and ``#access_token=...`` are
    anchors or tokens, not routes.
    """
    try:
        fragment = urlsplit((url or "").strip()).fragment
    except (ValueError, TypeError, AttributeError):
        return None
    if not fragment.startswith(("/", "!/")):
        return None
    return fragment.removeprefix("!").split("?", 1)[0].rstrip("/")


def page_key(url: str | None) -> tuple[str, int, str, str | None] | None:
    """``(host, port, path, route)`` of an http(s) page, or None; never raises.

    The host and port are `site_of`'s, the path without a trailing ``/``, the
    route as `route_of` has it. It runs inside a store's compare-and-set, so a
    URL that will not parse is None, not an error.
    """
    try:
        parts = urlsplit((url or "").strip())
        site = site_of(url) if parts.scheme.lower() in WEB_SCHEMES else None
        if site is None:
            return None
        return (site.host, site.port, parts.path.rstrip("/"), route_of(url))
    except (ValueError, TypeError, AttributeError):
        return None


def host_of(url: str) -> str:
    try:
        return (urlsplit((url or "").strip()).hostname or "").lower()
    except ValueError:
        return ""


def page_of(url: str) -> str:
    """``url`` without its query, credentials or non-route fragment: its origin,
    path and, when it has one, hash route as written (never the route's query).
    A route containing ``=`` is dropped as an anchor is: AngularJS puts an OAuth
    reply there (``#/access_token=T``). The check is on the part kept, so
    ``#/workspace?team-id=T`` keeps ``#/workspace``."""
    page = origin_of(url) + urlsplit(url).path
    if route_of(url) is not None:
        kept = urlsplit(url).fragment.split("?", 1)[0]
        if "=" not in kept:
            page += "#" + kept
    return page


def normalize_url(url: str) -> str:
    """Drop the fragment and any trailing slash so equivalent URLs compare equal."""
    parts = urlsplit(url)
    return urlunsplit(
        (parts.scheme, parts.netloc, parts.path.rstrip("/"), parts.query, "")
    )


def _userinfo(url: str) -> str:
    return urlsplit(url).netloc.rpartition("@")[0]


def route_query(url: str) -> str:
    """The query of ``url``'s hash route (``#/a?x=1`` is ``x=1``), or ``""`` when
    it has none or its fragment is not a route."""
    return urlsplit(url).fragment.partition("?")[2] if route_of(url) is not None else ""


def same_page(a: str, b: str) -> bool:
    """Whether ``a`` and ``b`` are one page: the same host, port, path, hash
    route, query, route query and userinfo. The root route (``#/``) counts as no
    route, so ``/#/`` and ``/`` are one page (hash-mode apps rewrite one to the
    other on load), unless the root route carries a query. A URL with no page
    key (``about:blank``) compares as `normalize_url` has it. Never raises."""
    try:
        ka, kb = page_key(a), page_key(b)
        if ka is None or kb is None:
            return normalize_url(a) == normalize_url(b)
        return (
            ka[:3] == kb[:3]
            and (ka[3] or None) == (kb[3] or None)
            and urlsplit(a).query == urlsplit(b).query
            and route_query(a) == route_query(b)
            and _userinfo(a) == _userinfo(b)
        )
    except (ValueError, TypeError, AttributeError):
        return a == b


def public_url(url: str) -> str:
    """``url`` with any credentials removed, for anything that leaves this process.

    ``GRID_URL`` may carry userinfo (``http://user:pass@grid:4444``), and the
    probes, which answer anyone, and the admin page both name the Grid.
    """
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        if ":" in host:  # IPv6: `hostname` drops the brackets the authority wants
            host = f"[{host}]"
        if parts.port:  # parses, and raises when it is not a port
            host = f"{host}:{parts.port}"
        return urlunsplit((parts.scheme, host, parts.path.rstrip("/"), "", ""))
    except ValueError:
        # A malformed GRID_URL (a bad port, an unclosed IPv6 literal) reaches
        # the probes too, which answer rather than raise, so the credentials go
        # by pattern.
        return without_userinfo(url.split("?", 1)[0])


def scrub(text: str, url: str) -> str:
    """``text`` with ``url``'s credentials cut out, wherever it quoted them.

    ``faults.message`` trims the one Grid failure known to print its URL, but a
    proxy or parse error can quote it too, and ``/ready`` answers to anyone.
    """
    try:
        parts = urlsplit(url)
        secrets = (parts.netloc.rpartition("@")[0], parts.password)
    except ValueError:  # same malformed URL, same credentials to remove
        found = USERINFO.search(url)
        secrets = (found.group("userinfo") if found else "",)
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return text


# What a caller may send the browser to. `about:blank` reaches nothing
# and is how an agent clears the page; everything else that is not the web names
# the Grid node's disk (`file:`), the browser's own pages (`chrome:`,
# `view-source:`) or runs in whatever page is open (`javascript:`, `data:`).
WEB_SCHEMES = ("http", "https")
BLANK = "about:blank"
SCHEME = re.compile(r"([A-Za-z][A-Za-z0-9+.\-]*):")

# What a browser drops before it reads a scheme: control characters and spaces
# around the URL, and a tab or newline anywhere in it.
_AROUND = "".join(chr(c) for c in range(0x21))
_WITHIN = re.compile(r"[\t\n\r]")


def allowed_navigation(url) -> str:
    """``url``, when a caller may open it; otherwise a ValueError naming its scheme.

    Read as the browser reads a URL, so ``java\\nscript:`` is ``javascript:``
    here too. The refusal names the scheme and never the URL, which may carry
    credentials.
    """
    text = _WITHIN.sub("", str(url)).strip(_AROUND)
    if text.lower() == BLANK:
        return url
    found = SCHEME.match(text)
    scheme = found.group(1).lower() if found else ""
    if scheme in WEB_SCHEMES:
        return url
    refused = f"{scheme}:" if scheme else "a URL with no scheme"
    raise ValueError(f"only http(s) URLs can be opened here; {refused} cannot")


# ---- the site a URL is on (WS-101) --------------------------------------------
#
# Read as the WHATWG URL standard reads a special scheme's authority and host,
# because that is what the browser opens; `urllib` reads `\`, `@` and an IDN
# differently. Nothing is resolved.

# What the standard refuses in a domain once it is ASCII: its forbidden domain
# code points (C0 controls, space, `%`, DEL and the URL's own delimiters).
_FORBIDDEN = frozenset("".join(chr(c) for c in range(0x21)) + "#%/:<>?@[\\]^|\x7f")
_ENDS = re.compile(r"[/\\?#]")
_PORT = re.compile(r"[0-9]+")
_HEX = frozenset("0123456789abcdefABCDEF:.")
_DIGITS = {
    8: frozenset("01234567"),
    10: frozenset("0123456789"),
    16: frozenset("0123456789abcdefABCDEF"),
}


class UrlSite(NamedTuple):
    """The site a URL is on: its host, its port (explicit or the scheme's
    default) and how a refusal names it (WS-102's ``<site>``)."""

    host: str
    port: int
    shown: str


def site_of(url: str) -> UrlSite | None:
    """``url``'s site, or None when it has no host to judge (WS-101).

    An http(s) URL's own, or a ``blob:`` URL's inner one. A ValueError when an
    http(s) URL's host or port does not read, or its host has an empty label;
    its text never quotes the URL.
    """
    scheme, rest = _scheme_of(_WITHIN.sub("", str(url)).strip(_AROUND))
    if scheme == "blob":
        scheme, rest = _scheme_of(rest)
    if scheme not in WEB_SCHEMES:
        return None
    # Any run of `/` and `\` after the scheme, then the authority up to the
    # first `/`, `\`, `?` or `#`; the userinfo runs to its last `@`.
    authority = _ENDS.split(rest.lstrip("/\\"), maxsplit=1)[0]
    host_text, port_text = _split_port(authority.rpartition("@")[2])
    host = read_host(host_text) if host_text else None
    # An empty label is refused here and not by `read_host`: a flow's entry
    # reads through that and refuses its own (FLOW-24).
    empty = host is not None and ":" not in host and "" in host.split(".")
    if host is None or empty or (port_text and not _PORT.fullmatch(port_text)):
        raise ValueError("this URL's host or port cannot be read")
    port = int(port_text) if port_text else DEFAULT_PORTS[scheme]
    if port > 65535:
        raise ValueError("this URL's host or port cannot be read")
    shown = f"[{host}]" if ":" in host else host
    if port != DEFAULT_PORTS[scheme]:
        shown = f"{shown}:{port}"
    return UrlSite(host, port, shown)


def _scheme_of(text: str) -> tuple[str, str]:
    found = SCHEME.match(text)
    return (found.group(1).lower(), text[found.end() :]) if found else ("", text)


def _split_port(hostport: str) -> tuple[str, str]:
    """The host and the port text, split at the first `:` outside brackets."""
    inside = False
    for at, char in enumerate(hostport):
        if char == "[":
            inside = True
        elif char == "]":
            inside = False
        elif char == ":" and not inside:
            return hostport[:at], hostport[at + 1 :]
    return hostport, ""


def read_host(text: str) -> str | None:
    """A URL's host as the browser reads it, or None when it refuses it.

    Lowercase ASCII: an IDN host mapped by UTS 46, non-transitional, and written
    in its ``xn--`` form; one trailing ``.`` dropped; an IPv4 address in any
    form the browser reads, dotted; an IPv6 address canonical and unbracketed,
    or the IPv4 address it maps.
    An empty label stays: it is for `site_of` and an entry (FLOW-24) to refuse.
    """
    if text.startswith("["):
        return _read_ipv6(text[1:-1]) if text.endswith("]") else None
    domain = unquote_to_bytes(text).decode("utf-8", errors="replace")
    ascii_domain = _to_ascii(domain)
    if not ascii_domain or not _FORBIDDEN.isdisjoint(ascii_domain):
        return None
    if _ends_in_a_number(ascii_domain):
        return _read_ipv4(ascii_domain)
    host = ascii_domain.removesuffix(".")
    return host or None


def _to_ascii(domain: str) -> str | None:
    """The standard's domain to ASCII, not strict.

    `idna.encode` is not used: it applies IDNA 2008's code point table, which
    refuses `☃`, a host browsers open as `xn--n3h`.
    """
    if domain.isascii() and not any(
        label.lower().startswith("xn--") for label in domain.split(".")
    ):
        return domain.lower()
    try:
        mapped = idna.uts46_remap(domain, std3_rules=False, transitional=False)
        labels = []
        for label in mapped.split("."):
            if label.startswith("xn--"):
                # Decoded only to refuse bad punycode, as the standard does;
                # the label stays as written.
                label.encode("ascii")[4:].decode("punycode")
            elif not label.isascii():
                label = "xn--" + label.encode("punycode").decode("ascii")
            labels.append(label)
    except (idna.IDNAError, UnicodeError):
        return None
    return ".".join(labels)


def _ends_in_a_number(domain: str) -> bool:
    parts = domain.split(".")
    if parts[-1] == "" and len(parts) > 1:
        parts.pop()
    last = parts[-1]
    return bool(last) and (last.isdigit() or _ipv4_number(last) is not None)


def _ipv4_number(part: str) -> int | None:
    if not part:
        return None
    radix = 10
    if part[:2].lower() == "0x":
        part, radix = part[2:], 16
    elif len(part) > 1 and part[0] == "0":
        part, radix = part[1:], 8
    if not part:
        return 0
    # Checked by hand: `int` would also take a second prefix (`0x0x1`).
    return int(part, radix) if _DIGITS[radix].issuperset(part) else None


def _read_ipv4(domain: str) -> str | None:
    parts = domain.split(".")
    if parts[-1] == "" and len(parts) > 1:
        parts.pop()
    numbers = [_ipv4_number(part) for part in parts]
    if len(numbers) > 4 or None in numbers or any(n > 255 for n in numbers[:-1]):
        return None
    address = numbers[-1]
    if address >= 256 ** (5 - len(numbers)):
        return None
    for index, number in enumerate(numbers[:-1]):
        address += number * 256 ** (3 - index)
    return str(ipaddress.IPv4Address(address))


def _read_ipv6(text: str) -> str | None:
    """The standard's serializer: the first longest run of two or more zero
    pieces compressed, and never an embedded IPv4 (`compressed` keeps one).

    An IPv4-mapped address is the exception: it reaches the IPv4 address, so it
    reads as that, or a block on the address would miss it."""
    if not text or not _HEX.issuperset(text):
        return None
    try:
        address = ipaddress.IPv6Address(text)
    except ValueError:
        return None
    if address.ipv4_mapped is not None:
        return str(address.ipv4_mapped)
    packed = address.packed
    pieces = [int.from_bytes(packed[i : i + 2], "big") for i in range(0, 16, 2)]
    start, length = -1, 1
    run = 0
    for index, piece in enumerate([*pieces, 1]):
        if piece == 0:
            run += 1
        else:
            if run > length:
                start, length = index - run, run
            run = 0
    if start < 0:
        return ":".join(f"{p:x}" for p in pieces)
    head = ":".join(f"{p:x}" for p in pieces[:start])
    tail = ":".join(f"{p:x}" for p in pieces[start + length :])
    return f"{head}::{tail}"
