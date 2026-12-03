"""Jira DC REST transport shared by typed tools."""
import math
import ssl
import threading
import time
import weakref
from collections import OrderedDict
from concurrent.futures import Future
from contextlib import ExitStack
from urllib.parse import quote, urlsplit

import httpx2
from mcp.server.mcpserver.exceptions import ToolError

from connection import setup_url, validate

API = "/rest/api/2"
AGILE = "/rest/agile/1.0"


def segment(value):
    value = str(value)
    if not value or value in (".", "..") or any(c in value for c in "/\\?#%") or not value.isprintable():
        raise JiraError("Expected one Jira identifier.")
    return quote(value, safe="")


class JiraError(ToolError, ValueError):
    pass


class JiraHTTPError(JiraError):
    def __init__(self, status, message, *, route_missing=False):
        super().__init__(message)
        self.status = status
        self.route_missing = route_missing


class Client:
    def __init__(self, cfg):
        if not cfg.get("JIRA_URL") or not cfg.get("JIRA_TOKEN"):
            raise JiraError("Open this private setup page on the MCP host, then retry: " + setup_url())
        validate(cfg)
        self.base = cfg["JIRA_URL"].rstrip("/")
        verify = cfg.get("JIRA_VERIFY", "1")
        tls = (True if verify.lower() in ("1", "yes", "true", "") else
               False if verify.lower() in ("0", "no", "false") else ssl.create_default_context(cafile=verify))
        headers = {"Authorization": "Bearer " + cfg["JIRA_TOKEN"], "Accept": "application/json"}
        self.retries = int(cfg.get("JIRA_RETRY_429") or 3)
        self.expanded_history_until = 0.0
        self.metadata_lock = threading.Lock()
        self.metadata_pages = OrderedDict()
        self.http_slots = threading.BoundedSemaphore(4)
        self.retry_lock = threading.Lock()
        self.retry_not_before = 0.0
        self.stack = ExitStack()
        # Call contexts retain their client. Release its transports when the
        # last caller lets go of a retired credential generation.
        self._close = weakref.finalize(self, self.stack.close)
        self.sessions = [
            self.stack.enter_context(httpx2.Client(transport=httpx2.HTTPTransport(local_address=address, verify=tls),
                                                  headers=headers, timeout=30))
            for address in ("0.0.0.0", "::")
        ]

    def close(self):
        self._close()

    def metadata(self, path, **params):
        """Reuse one complete metadata page for concurrent and subsequent reads."""
        key = (path, tuple(sorted(params.items())))
        with self.metadata_lock:
            entry = self.metadata_pages.get(key)
            if entry and entry[0] > time.monotonic():
                self.metadata_pages.move_to_end(key)
                future = entry[1]
                fetch = False
            else:
                future = Future()
                self.metadata_pages[key] = (float("inf"), future)
                self.metadata_pages.move_to_end(key)
                if len(self.metadata_pages) > 8:
                    self.metadata_pages.popitem(last=False)
                fetch = True
        if not fetch:
            return future.result()
        try:
            page = self.request("GET", path, params=params)
        except Exception as exc:
            with self.metadata_lock:
                if self.metadata_pages.get(key, (None, None))[1] is future:
                    del self.metadata_pages[key]
            future.set_exception(exc)
            raise
        with self.metadata_lock:
            # A concurrent write may have invalidated this in-flight read.
            if self.metadata_pages.get(key, (None, None))[1] is future:
                self.metadata_pages[key] = (time.monotonic() + 60, future)
        future.set_result(page)
        return page

    def wait_after_limit(self, headers, attempt):
        wait = rate_wait(headers)
        with self.retry_lock:
            self.retry_not_before = max(self.retry_not_before, time.monotonic() + wait)
        if attempt == self.retries or wait > 60:
            raise JiraError(f"Jira rate limit (HTTP 429). Retry after {wait:g}s.")

    def wait_for_quota(self):
        while True:
            with self.retry_lock:
                delay = self.retry_not_before - time.monotonic()
            if delay <= 0:
                return
            if delay > 60:
                raise JiraError(f"Jira rate limit (HTTP 429). Retry after {math.ceil(delay)}s.")
            time.sleep(delay)

    def request(self, method, path, *, params=None, body=None, read=False, upload=None):
        safe = method == "GET" or read
        with self.http_slots:
            try:
                return self._request(method, path, params, body, safe, upload)
            finally:
                if not safe:
                    # An HTTP error can also mean the write reached Jira.
                    with self.metadata_lock:
                        self.metadata_pages.clear()

    def _request(self, method, path, params, body, safe, upload):
        url = self.base + path
        for attempt in range(self.retries + 1):
            self.wait_for_quota()
            for index, session in enumerate(self.sessions):
                try:
                    if upload is None:
                        response = session.request(method, url, params=params, json=body)
                    else:
                        name, file, mime = upload
                        file.seek(0)
                        response = session.post(url, headers={"X-Atlassian-Token": "no-check"},
                                                files={"file": (name, file, mime)}, timeout=90)
                    break
                except httpx2.TransportError as exc:
                    before_send = isinstance(exc, (httpx2.ConnectError, httpx2.ConnectTimeout))
                    if index == 0 and (safe or before_send):
                        continue
                    detail = type(exc).__name__
                    if not safe and not before_send:
                        raise JiraError(f"{detail}: write outcome unknown. Read Jira state before retrying.") from None
                    raise JiraError(f"{detail} connecting to Jira. Check the network, URL and CA.") from None
            if response.status_code != 429:
                break
            self.wait_after_limit(response.headers, attempt)
        if not 200 <= response.status_code < 300:
            route_missing = response.status_code == 405
            try:
                data = response.json()
                if response.status_code == 404:
                    message = data.get("message")
                    route_missing = isinstance(message, str) and message.partition("?")[0] == f"null for uri: {url}"
                details = str(data.get("errorMessages") or data.get("errors") or "")[:1500]
            except (ValueError, AttributeError):
                details = ""
            if not safe and response.status_code >= 500:
                details += " Write outcome unknown. Read Jira state before retrying."
            raise JiraHTTPError(response.status_code, f"Jira HTTP {response.status_code} on {method} {path}. {details}".strip(),
                                route_missing=route_missing)
        if not response.content:
            return None
        try:
            return response.json()
        except ValueError:
            hint = "" if safe else " Write may have succeeded. Read Jira state before retrying."
            raise JiraError("Unexpected non-JSON response from Jira." + hint) from None

    def attachment_bytes(self, url):
        """Stream the attachment from this Jira origin only, without forwarding redirects."""
        with self.http_slots:
            yield from self._attachment_bytes(url)

    def _attachment_bytes(self, url):
        target, origin = urlsplit(url), urlsplit(self.base)
        if (target.scheme, target.netloc) != (origin.scheme, origin.netloc):
            raise JiraError("Attachment URL is outside the configured Jira origin.")
        for attempt in range(self.retries + 1):
            self.wait_for_quota()
            for index, session in enumerate(self.sessions):
                try:
                    with session.stream("GET", url, timeout=90) as response:
                        if response.status_code == 429:
                            break
                        if response.status_code != 200:
                            raise JiraError(f"Jira attachment HTTP {response.status_code}")
                        yield from response.iter_bytes()
                        return
                except (httpx2.ConnectError, httpx2.ConnectTimeout) as exc:
                    if index:
                        raise JiraError(f"Cannot connect to Jira: {type(exc).__name__}") from None
                except httpx2.TransportError as exc:
                    raise JiraError(f"Attachment read incomplete: {type(exc).__name__}") from None
            self.wait_after_limit(response.headers, attempt)


def rate_wait(headers):
    for numerator, denominator in (("Retry-After", None), ("X-RateLimit-Interval-Seconds", "X-RateLimit-FillRate")):
        try:
            value = float(headers[numerator]) / (float(headers[denominator]) if denominator else 1)
            if math.isfinite(value) and value > 0:
                return value
        except (ValueError, KeyError, ZeroDivisionError):
            continue
    return 1.0
