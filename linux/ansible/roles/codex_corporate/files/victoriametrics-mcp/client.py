"""Read-only VictoriaMetrics API with fixed routes, scope and request budgets."""

from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path
import re
import time
import tomllib
from urllib.parse import urlsplit

import httpx2
from mcp.server.mcpserver.exceptions import ToolError

MAX_WINDOW = timedelta(days=31)
MAX_POINTS_PER_SERIES = 2_000
MAX_POINTS = 100_000
MAX_SERIES = 500
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
IDENTIFIER = re.compile(r"[a-zA-Z_][a-zA-Z0-9_]*")
SCOPE_KEYS = {
    "cloud_namespace", "cloud_service", "cloud_product", "cloud_instance",
    "mesh_cluster", "consul_destination_service", "consul_source_service",
    "consul_destination_target",
}
EXTRA_SCOPE_KEYS = {"cloud_dc", "consul_source_datacenter", "consul_destination_service_subset"}


class MetricsError(ToolError):
    pass


def profile_url(name):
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
    return f"{parsed.scheme}://{parsed.netloc}/select/{tenant}/prometheus/api/v1"


def scope_selector(scope):
    keys = scope.keys()
    if not keys & SCOPE_KEYS or keys - SCOPE_KEYS - EXTRA_SCOPE_KEYS:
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
    if (last - first) // timedelta(seconds=step) + 1 > MAX_POINTS_PER_SERIES:
        raise MetricsError("Increase step_seconds or narrow the window to at most 2000 points per series.")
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


class Client:
    def __init__(self):
        self.http = httpx2.Client(
            headers={"Accept": "application/json"},
            timeout=httpx2.Timeout(12, connect=4, pool=3),
            limits=httpx2.Limits(max_connections=4, max_keepalive_connections=4),
            trust_env=False,
            follow_redirects=False,
        )

    def close(self):
        self.http.close()

    def get(self, route, *, profile, scope, params):
        selector = scope_selector(scope)
        url = f"{profile_url(profile)}/{route}"
        deadline = time.monotonic() + 20
        try:
            with self.http.stream("GET", url, params=[*params, ("extra_filters[]", selector)]) as response:
                if response.status_code != 200:
                    raise MetricsError(f"VictoriaMetrics returned HTTP {response.status_code}. "
                                       "Check the query, time window and local profile.")
                body = bytearray()
                for chunk in response.iter_bytes(chunk_size=65536):
                    if time.monotonic() > deadline:
                        raise MetricsError("VictoriaMetrics read timed out. Narrow the request.")
                    if len(body) + len(chunk) > MAX_RESPONSE_BYTES:
                        raise MetricsError("VictoriaMetrics response exceeds 8 MiB. Narrow the request.")
                    body.extend(chunk)
        except httpx2.TimeoutException as exc:
            raise MetricsError("VictoriaMetrics timed out. Narrow the request or check VPN.") from exc
        except (httpx2.HTTPError, httpx2.InvalidURL) as exc:
            raise MetricsError("Could not read VictoriaMetrics. Check the local profile and VPN.") from exc

        try:
            result = json.loads(body)
        except (ValueError, RecursionError) as exc:
            raise MetricsError("VictoriaMetrics returned invalid JSON. Check the local profile and VPN.") from exc
        if not isinstance(result, dict) or result.get("status") != "success" or "data" not in result:
            raise MetricsError("VictoriaMetrics did not return a successful query result.")
        return result
