"""Safe, polite HTTP fetching (standard library only).

SafeFetcher is the only code in this package that touches the network.

Safety properties
-----------------
* Only ``http`` and ``https`` URLs; URLs containing credentials are refused.
* The hostname is resolved with ``socket.getaddrinfo`` and the request is
  refused if ANY resolved address is private, loopback, link-local, reserved,
  multicast, unspecified or otherwise not globally routable (IPv4-mapped and
  6to4 IPv6 addresses are unwrapped first), unless ``allow_private=True``.
* Redirects are followed manually (at most ``max_redirects``) and every hop is
  re-checked: scheme, address and robots.txt.
* DNS rebinding: the address that passed the check is the address we connect
  to (the connection is pinned to the validated IP; TLS still verifies the
  certificate against the original hostname). This closes the usual
  check-then-connect gap. Residual limitations: system proxy settings are
  ignored on purpose, and a name that resolves differently for a *different*
  resolver path (e.g. a proxy you place in front of this tool) is out of scope.
* Response bodies are read incrementally and capped at ``max_bytes``
  (``truncated=True`` when the cap is hit). ``Content-Encoding: gzip`` is
  decoded with a decompressed-size cap as well (protects against zip bombs).

Note: ``socket.getaddrinfo`` has no timeout parameter, so it runs in a daemon
worker thread and is abandoned after ``timeout`` seconds ("DNS lookup timed
out"); the URL is then skipped. The abandoned thread ends when the OS resolver
gives up.

Politeness
----------
* robots.txt is fetched once per origin through the same safe path and cached.
  4xx -> treated as "no robots file" (allow all). 5xx or unreachable -> treated
  as "disallow all" for that origin (conservative; matches Google's behaviour
  for server errors). Unreadable robots.txt raises RobotsUnreadableError (distinct
  from RobotsBlockedError) with the underlying reason. ``Crawl-delay`` is honoured when larger than ``delay``
  (capped at 10 seconds).
* A minimum delay between requests to the same host (thread-safe).
"""
from __future__ import annotations

import http.client
import ipaddress
import re
import socket
import ssl
import threading
import time
import urllib.parse
import zlib
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

DEFAULT_UA = "llms-txt-kit/0.1 (+https://github.com/kunal-martech/llms-txt-kit)"
ROBOTS_TOKEN = "llms-txt-kit"
MAX_CRAWL_DELAY = 10.0
_REDIRECT_CODES = (301, 302, 303, 307, 308)


class FetchError(Exception):
    """Any expected network problem (blocked, unreachable, timeout, bad URL)."""


class BlockedAddressError(FetchError):
    """The host resolves to a non-public address."""


class RobotsBlockedError(FetchError):
    """robots.txt disallows the URL."""


class RobotsUnreadableError(FetchError):
    """robots.txt could not be read (network/TLS error or 5xx), so we refuse to fetch."""


CERT_HINT = ("Your Python cannot verify HTTPS certificates. On macOS with python.org Python, "
             "run 'Install Certificates.command' from the Python folder.")


def _unreadable_message(origin: str, reason: str) -> str:
    msg = ("robots.txt at %s could not be read (%s), so this tool will not fetch from that site."
           % (origin, reason))
    if "CERTIFICATE_VERIFY_FAILED" in reason or "certificate verify" in reason.lower():
        msg += " " + CERT_HINT
    return msg


@dataclass
class FetchResult:
    url: str
    final_url: str
    status: int
    headers: Dict[str, str]  # lower-case keys
    body: bytes
    truncated: bool
    content_type: str


_BLOCKED_NETS = [ipaddress.ip_network(n) for n in (
    "0.0.0.0/8", "100.64.0.0/10", "192.0.0.0/24", "192.88.99.0/24", "198.18.0.0/15",
    "240.0.0.0/4", "fec0::/10", "64:ff9b::/96")]


def ip_is_blocked(ip: str) -> bool:
    """True if the IP literal is not a public, globally routable unicast address."""
    try:
        addr = ipaddress.ip_address(ip.split("%", 1)[0])
    except ValueError:
        return True
    if addr.version == 6:
        if addr.ipv4_mapped is not None:
            addr = addr.ipv4_mapped
        elif addr.sixtofour is not None:
            addr = addr.sixtofour
    if any(addr.version == n.version and addr in n for n in _BLOCKED_NETS):
        return True
    return (
        addr.is_private or addr.is_loopback or addr.is_link_local
        or addr.is_reserved or addr.is_multicast or addr.is_unspecified
        or not addr.is_global
    )


def gunzip_capped(data: bytes, max_bytes: int) -> Tuple[bytes, bool]:
    """Decompress a gzip blob; returns (bytes, truncated). Raises FetchError."""
    d = zlib.decompressobj(16 + zlib.MAX_WBITS)
    try:
        out = d.decompress(data, max_bytes + 1) if data else b""
    except zlib.error as exc:
        raise FetchError("invalid gzip data: %s" % exc)
    if len(out) > max_bytes:
        return out[:max_bytes], True
    return out, False


class _PinnedHTTPConnection(http.client.HTTPConnection):
    """Connects to a pre-validated IP while keeping the original Host header."""

    def __init__(self, host, port, ip, timeout):
        super().__init__(host, port, timeout=timeout)
        self._ip = ip

    def connect(self):
        self.sock = socket.create_connection((self._ip, self.port), self.timeout)
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, host, port, ip, timeout):
        super().__init__(host, port, timeout=timeout, context=ssl.create_default_context())
        self._ip = ip

    def connect(self):
        sock = socket.create_connection((self._ip, self.port), self.timeout)
        self.sock = self._context.wrap_socket(sock, server_hostname=self.host)


def _norm_path(s: str) -> str:
    """Normalise percent-encoding for robots comparison (RFC 9309 section 2.2.2)."""
    s = urllib.parse.quote(s, safe="%/?&=:@!$'()*+,;~-._[]#")

    def fix(m):
        ch = chr(int(m.group(1), 16))
        return ch if (ch.isalnum() and ch.isascii()) or ch in "-._~" else "%" + m.group(1).upper()
    return re.sub(r"%([0-9a-fA-F]{2})", fix, s)


class RobotsRules:
    """Minimal RFC 9309 robots.txt matcher: `*` and `$` wildcards, longest match wins,
    Allow wins ties, empty Disallow allows everything, agent groups merged."""

    def __init__(self, rules: List[Tuple[bool, str]], crawl_delay: Optional[float] = None):
        self.crawl_delay = crawl_delay
        self._rules = []
        for allow, pat in rules:
            pat = _norm_path(pat.strip())
            if not pat:
                continue  # empty Disallow/Allow carries no restriction
            anchored = pat.endswith("$")
            if anchored:
                pat = pat[:-1]
            rx = ".*".join(re.escape(part) for part in pat.split("*"))
            self._rules.append((len(pat) + (1 if anchored else 0), allow,
                                re.compile(rx + ("$" if anchored else ""), re.S)))

    @classmethod
    def deny_all(cls) -> "RobotsRules":
        return cls([(False, "/")])

    @classmethod
    def parse(cls, text: str, token: str = ROBOTS_TOKEN) -> "RobotsRules":
        token = token.lower()
        groups: List[Tuple[List[str], List[Tuple[bool, str]], List[float]]] = []
        cur = None
        last_was_agent = False
        for raw in text.lstrip("\ufeff").splitlines():
            line = raw.split("#", 1)[0].strip()
            if ":" not in line:
                continue
            key, val = line.split(":", 1)
            key, val = key.strip().lower(), val.strip()
            if key == "user-agent":
                if cur is None or not last_was_agent:
                    cur = ([], [], [])
                    groups.append(cur)
                cur[0].append(val.lower())
                last_was_agent = True
                continue
            last_was_agent = False
            if cur is None:
                continue
            if key in ("allow", "disallow"):
                cur[1].append((key == "allow", val))
            elif key == "crawl-delay":
                try:
                    cur[2].append(float(val))
                except ValueError:
                    pass
        chosen = [g for g in groups if token in g[0]] or [g for g in groups if "*" in g[0]]
        rules = [r for g in chosen for r in g[1]]
        delays = [d for g in chosen for d in g[2]]
        return cls(rules, delays[0] if delays else None)

    def can_fetch(self, url: str) -> bool:
        p = urllib.parse.urlsplit(url)
        target = _norm_path((p.path or "/") + ("?" + p.query if p.query else ""))
        best = None  # (length, allow)
        for length, allow, rx in self._rules:
            if rx.match(target):
                if best is None or length > best[0] or (length == best[0] and allow):
                    best = (length, allow)
        return True if best is None else best[1]


class _RobotsEntry:
    def __init__(self, parser: Optional[RobotsRules],
                 allow_all: bool, crawl_delay: Optional[float],
                 unreadable: Optional[str] = None):
        self.unreadable = unreadable  # message when robots.txt could not be read
        self.parser = parser
        self.allow_all = allow_all
        self.crawl_delay = crawl_delay


class SafeFetcher:
    def __init__(self, user_agent: str = DEFAULT_UA, timeout: float = 10.0,
                 max_bytes: int = 2_000_000, max_redirects: int = 5,
                 allow_private: bool = False, respect_robots: bool = True,
                 delay: float = 0.5):
        self.user_agent = user_agent
        self.timeout = timeout
        self.max_bytes = max_bytes
        self.max_redirects = max_redirects
        self.allow_private = allow_private
        self.respect_robots = respect_robots
        self.delay = delay
        self._lock = threading.Lock()
        self._next_slot: Dict[str, float] = {}
        self._robots: Dict[str, _RobotsEntry] = {}
        self._robots_lock = threading.Lock()  # guards the dicts only, never held during I/O
        self._origin_locks: Dict[str, threading.Lock] = {}

    # ---------------------------------------------------------------- URL
    @staticmethod
    def _split(url: str) -> urllib.parse.SplitResult:
        try:
            parts = urllib.parse.urlsplit(url.strip())
            port = parts.port  # validates the port
        except ValueError as exc:
            raise FetchError("invalid URL: %s" % exc)
        if parts.scheme.lower() not in ("http", "https"):
            raise FetchError("only http and https URLs are allowed: %s" % url)
        if not parts.hostname:
            raise FetchError("URL has no host: %s" % url)
        if parts.username is not None or parts.password is not None or "@" in parts.netloc:
            raise FetchError("URLs containing credentials are not allowed")
        del port
        return parts

    def _resolve(self, host: str, port: int) -> List[str]:
        box: Dict[str, object] = {}

        def work() -> None:
            try:
                box["infos"] = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
            except BaseException as exc:  # handed back to the calling thread
                box["exc"] = exc

        th = threading.Thread(target=work, daemon=True)
        th.start()
        th.join(self.timeout)
        if th.is_alive():
            raise FetchError("DNS lookup timed out after %ss for %s" % (self.timeout, host))
        exc = box.get("exc")
        if isinstance(exc, (socket.gaierror, UnicodeError)):
            raise FetchError("cannot resolve host %s: %s" % (host, exc))
        if exc is not None:
            raise exc  # type: ignore[misc]
        infos = box["infos"]
        ips = []
        for info in infos:
            ip = info[4][0]
            if ip not in ips:
                ips.append(ip)
        if not ips:
            raise FetchError("cannot resolve host %s" % host)
        if not self.allow_private:
            for ip in ips:
                if ip_is_blocked(ip):
                    raise BlockedAddressError(
                        "refusing to connect to %s: it resolves to a non-public address (%s)"
                        % (host, ip))
        return ips

    # ----------------------------------------------------------- politeness
    def _wait_turn(self, host: str, extra_delay: float = 0.0) -> None:
        d = max(self.delay, extra_delay)
        with self._lock:
            now = time.monotonic()
            slot = max(now, self._next_slot.get(host, 0.0))
            self._next_slot[host] = slot + d
        wait = slot - now
        if wait > 0:
            time.sleep(wait)

    # ------------------------------------------------------------- one hop
    def _request(self, url: str, method: str, max_bytes: int) -> Tuple[
            int, Dict[str, str], bytes, bool, urllib.parse.SplitResult]:
        parts = self._split(url)
        host = parts.hostname or ""
        port = parts.port or (443 if parts.scheme.lower() == "https" else 80)
        ips = self._resolve(host, port)
        crawl = 0.0
        entry = self._robots.get(self._origin(parts))
        if entry and entry.crawl_delay:
            crawl = entry.crawl_delay
        self._wait_turn(host.lower(), crawl)

        path = urllib.parse.quote(parts.path or "/", safe="/%:@!$&'()*+,;=~-._")
        if parts.query:
            path += "?" + urllib.parse.quote(parts.query, safe="/%:@!$&'()*+,;=~-._?")
        conn = None
        last_exc: Optional[Exception] = None
        for ip in ips:
            cls = _PinnedHTTPSConnection if parts.scheme.lower() == "https" else _PinnedHTTPConnection
            conn = cls(host, port, ip, self.timeout)
            try:
                conn.request(method, path, headers={
                    "User-Agent": self.user_agent,
                    "Accept": "*/*",
                    "Accept-Encoding": "gzip",
                    "Connection": "close",
                })
                resp = conn.getresponse()
                break
            except (OSError, http.client.HTTPException, ssl.SSLError) as exc:
                last_exc = exc
                conn.close()
                conn = None
        if conn is None:
            if isinstance(last_exc, (socket.timeout, TimeoutError)):
                raise FetchError("timed out after %ss: %s" % (self.timeout, url))
            raise FetchError("could not connect to %s: %s" % (url, last_exc))
        try:
            headers: Dict[str, str] = {}
            for k, v in resp.getheaders():
                k = k.lower()
                headers[k] = headers[k] + ", " + v if k in headers else v
            body, truncated = b"", False
            if method != "HEAD" and resp.status not in _REDIRECT_CODES:
                body, truncated = self._read_body(resp, headers, max_bytes)
            return resp.status, headers, body, truncated, parts
        except (socket.timeout, TimeoutError):
            raise FetchError("timed out after %ss: %s" % (self.timeout, url))
        except (OSError, http.client.HTTPException) as exc:
            raise FetchError("error reading %s: %s" % (url, exc))
        finally:
            conn.close()

    def _read_body(self, resp, headers: Dict[str, str], max_bytes: int) -> Tuple[bytes, bool]:
        deadline = time.monotonic() + max(self.timeout * 3, 1.0)
        gz = "gzip" in headers.get("content-encoding", "").lower()
        decomp = zlib.decompressobj(16 + zlib.MAX_WBITS) if gz else None
        raw_total = 0
        out_total = 0
        chunks: List[bytes] = []
        truncated = False
        while True:
            if time.monotonic() > deadline:
                raise FetchError("download took too long")
            chunk = resp.read(min(65536, max_bytes + 1))
            if not chunk:
                break
            raw_total += len(chunk)
            if decomp is None:
                chunks.append(chunk)
                out_total += len(chunk)
                if out_total > max_bytes:
                    truncated = True
                    break
                continue
            data = chunk
            try:
                while data:
                    piece = decomp.decompress(data, max_bytes - out_total + 1)
                    chunks.append(piece)
                    out_total += len(piece)
                    if out_total > max_bytes:
                        truncated = True
                        break
                    data = decomp.unconsumed_tail
            except zlib.error as exc:
                raise FetchError("invalid gzip response: %s" % exc)
            if truncated or raw_total > max_bytes:
                truncated = True
                break
        body = b"".join(chunks)
        if len(body) > max_bytes:
            body = body[:max_bytes]
            truncated = True
        return body, truncated

    # --------------------------------------------------------------- public
    @staticmethod
    def _origin(parts: urllib.parse.SplitResult) -> str:
        return "%s://%s" % (parts.scheme.lower(), parts.netloc.lower())

    def fetch(self, url: str, method: str = "GET",
              max_bytes: Optional[int] = None) -> FetchResult:
        """Fetch a URL safely. Raises FetchError (or a subclass) on any problem.

        4xx/5xx responses are returned, not raised. ``max_bytes`` overrides the
        instance default for this call.
        """
        method = method.upper()
        if method not in ("GET", "HEAD"):
            raise FetchError("unsupported method: %s" % method)
        cap = self.max_bytes if max_bytes is None else max_bytes
        current = url.strip()
        for _hop in range(self.max_redirects + 1):
            parts = self._split(current)
            if self.respect_robots and parts.path != "/robots.txt":
                if not self._allowed(current, parts, raise_unreadable=True):
                    raise RobotsBlockedError("robots.txt disallows fetching %s" % current)
            status, headers, body, truncated, _ = self._request(current, method, cap)
            if status in _REDIRECT_CODES and headers.get("location"):
                nxt = urllib.parse.urljoin(current, headers["location"].strip())
                nxt = urllib.parse.urldefrag(nxt)[0]
                current = nxt
                continue
            ctype = headers.get("content-type", "").split(";", 1)[0].strip().lower()
            return FetchResult(url=url, final_url=current, status=status, headers=headers,
                               body=body, truncated=truncated, content_type=ctype)
        raise FetchError("too many redirects (more than %d) for %s" % (self.max_redirects, url))

    # --------------------------------------------------------------- robots
    def _robots_for(self, parts: urllib.parse.SplitResult) -> _RobotsEntry:
        origin = self._origin(parts)
        with self._robots_lock:
            entry = self._robots.get(origin)
            if entry is not None:
                return entry
            olock = self._origin_locks.setdefault(origin, threading.Lock())
        with olock:  # one robots fetch per origin; other origins are not blocked
            entry = self._robots.get(origin)
            if entry is not None:
                return entry
            try:
                res = self._fetch_plain(origin + "/robots.txt")
                if res.status >= 500:
                    entry = self._deny_entry(_unreadable_message(
                        origin, "server returned HTTP %d" % res.status))
                elif res.status >= 400:
                    entry = _RobotsEntry(None, True, None)
                else:
                    rules = RobotsRules.parse(res.body.decode("utf-8", "replace"))
                    delay = min(rules.crawl_delay, MAX_CRAWL_DELAY) if rules.crawl_delay else None
                    entry = _RobotsEntry(rules, False, delay)
            except BlockedAddressError:
                raise  # not a robots problem: report the real reason
            except FetchError as exc:
                entry = self._deny_entry(_unreadable_message(origin, str(exc)))
            with self._robots_lock:
                self._robots[origin] = entry
            return entry

    def _deny_entry(self, unreadable: Optional[str] = None) -> _RobotsEntry:
        return _RobotsEntry(RobotsRules.deny_all(), False, None, unreadable)

    def _fetch_plain(self, url: str) -> FetchResult:
        current = url
        for _hop in range(self.max_redirects + 1):
            status, headers, body, truncated, _ = self._request(current, "GET", 500_000)
            if status in _REDIRECT_CODES and headers.get("location"):
                current = urllib.parse.urldefrag(
                    urllib.parse.urljoin(current, headers["location"].strip()))[0]
                continue
            ctype = headers.get("content-type", "").split(";", 1)[0].strip().lower()
            return FetchResult(url=url, final_url=current, status=status, headers=headers,
                               body=body, truncated=truncated, content_type=ctype)
        raise FetchError("too many redirects fetching %s" % url)

    def _allowed(self, url: str, parts: urllib.parse.SplitResult,
                 raise_unreadable: bool = False) -> bool:
        entry = self._robots_for(parts)
        if entry.unreadable and raise_unreadable:
            raise RobotsUnreadableError(entry.unreadable)
        if entry.allow_all or entry.parser is None:
            return True
        return entry.parser.can_fetch(url)

    def allowed_by_robots(self, url: str) -> bool:
        """True if robots.txt permits fetching ``url`` (always True when
        respect_robots is False). Unreachable/5xx robots.txt means False."""
        if not self.respect_robots:
            return True
        parts = self._split(url)
        if parts.path == "/robots.txt":
            return True
        return self._allowed(url, parts)

    def robots_unreadable_reason(self, url: str) -> Optional[str]:
        """Message if robots.txt for this URL's origin could not be read, else None."""
        if not self.respect_robots:
            return None
        parts = self._split(url)
        if parts.path == "/robots.txt":
            return None
        return self._robots_for(parts).unreadable
