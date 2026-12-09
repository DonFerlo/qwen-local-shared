"""Read public pages and search results for a user-selected Web message."""
import http.client
import ipaddress
import json
import re
import socket
import ssl
import time
from urllib.parse import quote, urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup
import truststore

from project import tool


MAX_BYTES = 2_500_000
PAGE_CHARS = 30_000
# Menus, sidebars, controls and language switchers (links with hreflang). On Wikipedia the
# language menu alone used to fill the first 10,000 characters.
CLUTTER = ("script, style, noscript, template, svg, nav, footer, aside, button, select, dialog, "
           "[hidden], [aria-hidden=true], [role=navigation], a[hreflang]")
URL_PATTERN = re.compile(r"""(?i)\b(?:https?://|www\.)[^\s<>"\x60]+""")


def supplied_links(text):
    urls = []
    for candidate in URL_PATTERN.findall(text):
        url = candidate.rstrip(".,;:!?'\u2019\u201d")
        for left, right in [("(", ")"), ("[", "]")]:
            while url.endswith(right) and url.count(right) > url.count(left):
                url = url[:-1]
        if url.lower().startswith("www."):
            url = "https://" + url
        if url not in urls:
            urls.append(url)
    return urls


def public_socket(address, timeout, source_address=None):
    # Connect to the checked address, including after each redirect. The HTTPS
    # connection retains the original hostname for SNI and certificate checks.
    host, port = address
    endpoints = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if not endpoints:
        raise ValueError("The website has no public address.")
    for *_, endpoint in endpoints:
        ip = ipaddress.ip_address(endpoint[0])
        if not ip.is_global or ip.is_multicast or getattr(ip, "sixtofour", None) or getattr(ip, "teredo", None):
            raise ValueError("Web can only read public websites.")
    error = None
    for family, kind, proto, _, endpoint in endpoints:
        sock = socket.socket(family, kind, proto)
        try:
            sock.settimeout(timeout)
            sock.connect(endpoint)
            return sock
        except OSError as exc:
            sock.close()
            error = exc
    raise OSError("Could not connect to the website.") from error


def fetch(url, cancelled, *, search_request=None):
    deadline = time.monotonic() + 20
    for _ in range(6):
        if cancelled.is_set():
            raise InterruptedError("Stopped")
        parts = urlsplit(url)
        if (parts.scheme not in {"http", "https"} or not parts.hostname or parts.username is not None
                or parts.password is not None or parts.port not in {None, 80, 443} or "\\" in url):
            raise ValueError("Use a public HTTP or HTTPS link.")
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("The website took too long to respond.")
        host = parts.hostname.encode("idna").decode("ascii")
        connection = (http.client.HTTPSConnection(host, parts.port, timeout=min(8, remaining),
                      context=truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)) if parts.scheme == "https"
                      else http.client.HTTPConnection(host, parts.port, timeout=min(8, remaining)))
        connection._create_connection = public_socket
        try:
            target = urlunsplit(("", "", quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~"),
                                 quote(parts.query, safe="=&%/:?@!$'()*+,;-._~"), ""))
            headers = {"User-Agent":"QwenLocal/1.0", "Accept-Encoding":"identity"}
            if search_request is None:
                connection.request("GET", target, headers=headers)
            else:
                headers.update({"Content-Type":"application/json", "Accept":"application/json, text/event-stream"})
                connection.request("POST", target, json.dumps(search_request).encode(), headers)
            response = connection.getresponse()
            if response.status in {301, 302, 303, 307, 308} and response.getheader("Location"):
                if search_request is not None:
                    raise ValueError("The search provider redirected the request.")
                url = urljoin(url, response.getheader("Location"))
                continue
            if response.status != 200:
                raise ValueError(f"The website returned HTTP {response.status}.")
            data = bytearray()
            while len(data) <= MAX_BYTES:
                if cancelled.is_set() or time.monotonic() >= deadline:
                    raise TimeoutError("Page retrieval stopped or timed out.")
                chunk = response.read1(min(65536, MAX_BYTES + 1 - len(data)))
                if not chunk:
                    return url, response.headers, bytes(data)
                data.extend(chunk)
            raise ValueError("Page exceeds the 2.5 MB reading limit.")
        finally:
            connection.close()
    raise ValueError("The website redirected too many times.")


def read_page(url, cancelled):
    url, headers, data = fetch(url, cancelled)
    kind = headers.get_content_type()
    if kind in {"text/html", "application/xhtml+xml"}:
        soup = BeautifulSoup(data, "html.parser", from_encoding=headers.get_content_charset())
        title = soup.title.get_text(" ", strip=True) if soup.title else urlsplit(url).hostname
        for node in soup.select(CLUTTER):
            node.decompose()
        main = soup.select_one("main, article, [role=main]") or soup.body or soup
        text = main.get_text(" ", strip=True)
    elif kind.startswith("text/"):
        title = urlsplit(url).hostname
        text = data.decode(headers.get_content_charset() or "utf-8", errors="replace")
    else:
        raise ValueError(f"Web reads HTML and text pages. This link returned {kind}.")
    if not text.strip():
        raise ValueError("This page has no readable text.")
    return {"title":title[:180], "url":url, "text":" ".join(text.split())[:PAGE_CHARS], "kind":"Page"}


def search(query, cancelled):
    request = {"jsonrpc":"2.0", "id":1, "method":"tools/call", "params":{
        "name":"web_search_exa", "arguments":{"query":query, "numResults":5}}}
    _, headers, data = fetch("https://mcp.exa.ai/mcp", cancelled, search_request=request)
    payload = data.decode("utf-8")
    if headers.get_content_type() == "text/event-stream":
        events = (json.loads(line[5:]) for line in payload.splitlines() if line.startswith("data:"))
        message = next((event for event in events if event.get("id") == 1), {})
    else:
        message = json.loads(payload)
    result = message.get("result", {})
    if "error" in message or result.get("isError"):
        raise ValueError("Exa could not complete the search. Try again later.")
    content = "\n".join(block.get("text", "") for block in result.get("content", []) if block["type"] == "text")
    results = []
    for match in re.finditer(r"(?ms)^Title: ([^\n]+)\nURL: (\S+)[^\n]*\n(.*?)(?=^Title: [^\n]+\nURL: |\Z)", content):
        title, link, excerpt = match.groups()
        excerpt = re.sub(r"(?m)^(Published|Author): N/A\n|^Highlights:\n", "", excerpt)
        if urlsplit(link).scheme not in {"http", "https"} or any(r["url"] == link for r in results):
            continue
        results.append({"title":title.strip()[:180], "url":link, "kind":"Search result", "text":excerpt.strip()[:1400]})
        if len(results) == 5:
            break
    if not results:
        raise ValueError("The search provider returned no results. Try a different query.")
    return results


def read_links(text, cancelled):
    """Read up to five links pasted in a message. An unreadable page becomes a note for the model."""
    results = []
    for url in supplied_links(text)[:5]:
        if cancelled.is_set():
            raise InterruptedError("Stopped")
        try:
            results.append(read_page(url, cancelled))
        except (ValueError, OSError, http.client.HTTPException) as exc:
            results.append({"kind":"Unread page", "url":url, "title":urlsplit(url).hostname or "Page", "text":str(exc)})
    return results


SCHEMA = [
    tool("web_search", "Search the web. Returns titles, URLs and short snippets of the top results.", ["query"],
         query="string"),
    tool("read_page", "Read the text of a public web page, such as a search result whose snippet is not enough.",
         ["url"], url="string"),
]
NAMES = {t["function"]["name"] for t in SCHEMA}


def run_web_tool(name, args, cancelled, limit):
    if name == "web_search":
        query = str(args.get("query", "")).strip()
        if not 1 <= len(query) <= 1000:
            raise ValueError("Give a search query of up to 1,000 characters.")
        results = search(query, cancelled)
        return "\n\n".join(f"{i}. {r['title']}\nURL: {r['url']}\n{r['text']}" for i, r in enumerate(results, 1))
    if name == "read_page":
        url = str(args.get("url", "")).strip()
        if "://" not in url:
            url = "https://" + url
        page = read_page(url, cancelled)
        return f"{page['title']}\nURL: {page['url']}\n\n{page['text'][:limit]}"
    raise ValueError(f"Unknown tool {name}")
