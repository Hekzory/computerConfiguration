"""Read-only VictoriaMetrics API with fixed routes, scope and request budgets."""

from collections import OrderedDict
from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path
import re
from threading import Lock
from time import monotonic
import tomllib
from urllib.parse import urlsplit

import httpx2
from mcp.server.mcpserver.exceptions import ToolError

MAX_WINDOW = timedelta(days=31)
MAX_POINTS_PER_SERIES = 2_000
MAX_POINTS = 100_000
MAX_SERIES = 500
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
CACHE_TTL_SECONDS = 10
CACHE_MAX_BYTES = 4 * 1024 * 1024
CACHE_MAX_ENTRIES = 32
IDENTIFIER = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]*")
SCOPE_KEYS = {
    "cloud_namespace", "cloud_service", "cloud_product", "cloud_instance",
    "mesh_cluster", "consul_destination_service", "consul_source_service",
    "consul_destination_target",
}
EXTRA_SCOPE_KEYS = {"cloud_dc", "consul_source_datacenter", "consul_destination_service_subset"}


class MetricsError(ToolError):
    pass


def read_profile(name):
    config = Path(os.environ.get("VICTORIAMETRICS_CONFIG", Path.home() / ".config/victoriametrics/config.toml"))
    try:
        with config.open("rb") as source:
            settings = tomllib.load(source)
    except FileNotFoundError as exc:
        raise MetricsError("Set up local VictoriaMetrics profiles in ~/.config/victoriametrics/config.toml.") from exc
    except (OSError, ValueError) as exc:
        raise MetricsError("Could not read local VictoriaMetrics profiles. Check config.toml.") from exc

    profiles = settings.get("profiles")
    if not isinstance(profiles, dict) or not profiles:
        raise MetricsError("Configure at least one local VictoriaMetrics profile.")
    if name is None:
        name = settings.get("default_profile")
        if name is None and len(profiles) == 1:
            name = next(iter(profiles))
    if not isinstance(name, str) or name not in profiles:
        names = ", ".join(sorted(profiles))
        raise MetricsError(f"Select a configured VictoriaMetrics profile: {names}.")
    profile = profiles[name]
    if not isinstance(profile, dict):
        raise MetricsError("Invalid VictoriaMetrics profile.")
    origin = profile.get("url")
    tenant = profile.get("tenant", "0")
    http2 = profile.get("http2", False)
    if not isinstance(http2, bool):
        raise MetricsError("Set profile http2 to true or false.")
    try:
        parsed = urlsplit(origin) if isinstance(origin, str) else urlsplit("")
        valid_origin = (parsed.scheme in {"http", "https"} and bool(parsed.hostname) and
                        parsed.username is None and parsed.password is None and parsed.path in {"", "/"} and
                        not parsed.query and not parsed.fragment and isinstance(origin, str) and
                        all(ch.isprintable() and not ch.isspace() for ch in origin) and
                        not any(ch in origin for ch in "\\?#") and parsed.port != 0)
    except ValueError:
        valid_origin = False
    if not valid_origin or not isinstance(tenant, str) or not re.fullmatch(r"[0-9]+(?::[0-9]+)?", tenant):
        raise MetricsError("Set the profile URL to an HTTP(S) origin and tenant to a numeric string.")
    return f"{parsed.scheme}://{parsed.netloc}/select/{tenant}/prometheus/api/v1", http2


def scope_selector(scope):
    keys = scope.keys()
    unknown_keys = keys - SCOPE_KEYS - EXTRA_SCOPE_KEYS
    if unknown_keys:
        names = ", ".join(repr(key) for key in sorted(unknown_keys))
        raise MetricsError(f"Unsupported scope keys {names}. Put these labels in the query or match selectors.")
    if not keys & SCOPE_KEYS:
        raise MetricsError("Scope needs an exact namespace, service, product, instance or mesh identifier. See the skill.")
    if any(not 0 < len(value) <= 256 or not value.isprintable() for value in scope.values()):
        raise MetricsError("Scope values must be non-empty printable strings.")
    return "{" + ",".join(f"{key}={json.dumps(value, ensure_ascii=False)}" for key, value in sorted(scope.items())) + "}"


def timestamp(value):
    try:
        if isinstance(value, int) or re.fullmatch(r"[0-9]+", value):
            return datetime.fromtimestamp(int(value), UTC)
        date = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if date.tzinfo is not None:
            return date.astimezone(UTC)
    except (ValueError, OverflowError, OSError):
        pass
    raise MetricsError("Use Unix seconds or an RFC 3339 timestamp with a timezone.")


def window(start, end):
    first, last = timestamp(start), timestamp(end)
    if not timedelta(0) <= last - first <= MAX_WINDOW:
        raise MetricsError("Choose an ordered time window of up to 31 days.")
    return first, last


def range_params(start, end, step):
    first, last = window(start, end)
    # The range includes the first point, so the step must exceed the span divided by the point limit.
    minimum_step = (last - first) // timedelta(seconds=MAX_POINTS_PER_SERIES) + 1
    if step < minimum_step:
        raise MetricsError(
            f"Use step_seconds >= {minimum_step} for this window or shorten it "
            f"to keep at most {MAX_POINTS_PER_SERIES} points per series."
        )
    return [("start", first.isoformat()), ("end", last.isoformat()), ("step", f"{step}s")]


def discovery_params(start, end, match, limit):
    last = datetime.now(UTC) if end is None else timestamp(end)
    first = last - timedelta(hours=1) if start is None else timestamp(start)
    window(first.isoformat(), last.isoformat())
    return [("start", first.isoformat()), ("end", last.isoformat()), ("limit", str(limit + 1)),
            *(("match[]", selector) for selector in match)]


def label_route(name):
    if not IDENTIFIER.fullmatch(name):
        raise MetricsError("Use a valid label name.")
    return f"label/{name}/values"


class ResponseCache:
    def __init__(self):
        self.entries = OrderedDict()
        self.size = 0
        self.lock = Lock()

    def get(self, key):
        with self.lock:
            entry = self.entries.get(key)
            if entry is None:
                return None
            expires, body = entry
            if monotonic() >= expires:
                del self.entries[key]
                self.size -= len(body)
                return None
            self.entries.move_to_end(key)
            return body

    def put(self, key, body):
        if len(body) > CACHE_MAX_BYTES:
            return
        with self.lock:
            previous = self.entries.pop(key, None)
            if previous is not None:
                self.size -= len(previous[1])
            while self.size + len(body) > CACHE_MAX_BYTES or len(self.entries) >= CACHE_MAX_ENTRIES:
                _, (_, evicted) = self.entries.popitem(last=False)
                self.size -= len(evicted)
            self.entries[key] = (monotonic() + CACHE_TTL_SECONDS, bytes(body))
            self.size += len(body)


def upstream_error(response):
    status = response.status_code
    advice = "Check the query, time window and local profile."
    if status == 422:
        try:
            details = next(response.iter_bytes(chunk_size=4096), b"").lower()
        except httpx2.HTTPError:
            details = b""
        if b"cannot select more than -search.maxsamplesperquery" in details:
            advice = ("The query exceeded the sample scan limit (-search.maxSamplesPerQuery). "
                      "Shorten the MetricsQL lookback or narrow the scope by caller or datacenter.")
    return MetricsError(f"VictoriaMetrics returned HTTP {status}. {advice}")


class Client:
    def __init__(self):
        self.cache = ResponseCache()
        self.pools = {}
        self.pool_lock = Lock()

    def pool(self, http2):
        with self.pool_lock:
            if http2 not in self.pools:
                self.pools[http2] = httpx2.Client(
                    headers={"Accept": "application/json"},
                    timeout=httpx2.Timeout(12, connect=4, pool=3),
                    limits=httpx2.Limits(max_connections=4, max_keepalive_connections=4),
                    http1=not http2,
                    http2=http2,
                    trust_env=False,
                    follow_redirects=False,
                )
            return self.pools[http2]

    def close(self):
        for pool in self.pools.values():
            pool.close()

    def get(self, route, *, profile, scope, params, cacheable=False, nocache=False,
            deny_partial_response=False):
        selector = scope_selector(scope)
        base_url, http2 = read_profile(profile)
        url = f"{base_url}/{route}"
        params = [*params, ("extra_filters[]", selector)]
        if nocache:
            params.append(("nocache", "1"))
        if deny_partial_response:
            params.append(("deny_partial_response", "1"))

        key = (url, http2, tuple(params))
        use_cache = cacheable and not nocache
        hit = self.cache.get(key) if use_cache else None
        body = self.fetch(url, params, http2) if hit is None else hit
        try:
            result = json.loads(body)
        except (ValueError, RecursionError) as exc:
            raise MetricsError("VictoriaMetrics returned invalid JSON. Check the local profile and VPN.") from exc
        if not isinstance(result, dict) or result.get("status") != "success" or "data" not in result:
            raise MetricsError("VictoriaMetrics did not return a successful query result.")
        partial = result.get("isPartial")
        if partial and deny_partial_response:
            raise MetricsError("VictoriaMetrics returned a partial result.")
        if hit is None and use_cache and not partial:
            self.cache.put(key, body)
        return result

    def fetch(self, url, params, http2):
        deadline = monotonic() + 20
        try:
            with self.pool(http2).stream("GET", url, params=params) as response:
                if response.status_code != 200:
                    raise upstream_error(response)
                body = bytearray()
                for chunk in response.iter_bytes(chunk_size=65536):
                    if monotonic() > deadline:
                        raise MetricsError("VictoriaMetrics read timed out. Narrow the request.")
                    if len(body) + len(chunk) > MAX_RESPONSE_BYTES:
                        raise MetricsError("VictoriaMetrics response exceeds 8 MiB. Narrow the request.")
                    body.extend(chunk)
        except httpx2.TimeoutException as exc:
            raise MetricsError("VictoriaMetrics timed out. Narrow the request or check VPN.") from exc
        except (httpx2.HTTPError, httpx2.InvalidURL) as exc:
            raise MetricsError("Could not read VictoriaMetrics. Check the local profile and VPN.") from exc
        return body
