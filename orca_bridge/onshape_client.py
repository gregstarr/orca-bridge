"""Onshape REST API client with deterministic microversion locking.

Locks the active workspace or version to an immutable microversionId before calling
/parts, /featurescript (to read back per-body 'orca_config', Composite Parts, and
face 'orca_pause' attributes in one call), and bulk/parallel STL export so
transientId -> partId alignment is guaranteed 1-to-1.

100% pure-stdlib compatible (uses httpx when installed with automatic stdlib urllib
fallback) so orca_plugin/build_plugin.py can bundle it into OrcaSlicer's embedded Python.
"""

from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
import gzip
import json
import math
import os
from pathlib import Path
import re
import struct
import threading
import time
from typing import Any
from urllib.parse import quote, urljoin, urlparse


ONSHAPE_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
VALID_WVM_VALUES = frozenset({"w", "v", "m"})


def validate_onshape_id(value: str, label: str = "id") -> str:
    """Strictly validate an Onshape document/workspace/version/microversion/element ID."""
    cleaned = (value or "").strip()
    if (
        not cleaned
        or ".." in cleaned
        or "/" in cleaned
        or "\\" in cleaned
        or not ONSHAPE_ID_RE.match(cleaned)
    ):
        raise ValueError(
            f"Invalid Onshape {label} '{value}': expected alphanumeric/._- token without path separators."
        )
    return cleaned


def validate_onshape_target(
    did: str,
    wvm: str,
    wvmid: str,
    eid: str | None = None,
) -> tuple[str, str, str, str]:
    """Validate did, wvm ('w'|'v'|'m'), wvmid, and optional eid."""
    v_did = validate_onshape_id(did, "did")
    v_wvm = (wvm or "").strip()
    if v_wvm not in VALID_WVM_VALUES:
        raise ValueError(f"Invalid Onshape wvm '{wvm}': expected 'w', 'v', or 'm'.")
    v_wvmid = validate_onshape_id(wvmid, "wvmid")
    v_eid = validate_onshape_id(eid, "eid") if eid is not None else ""
    return v_did, v_wvm, v_wvmid, v_eid


EVAL_ORCA_CONFIG_FS = """function(context is Context, queries)
{
    var configs = {};
    var allComposites = qBodyType(qEverything(EntityType.BODY), BodyType.COMPOSITE);
    var allCandidateBodies = qUnion([
        qAllModifiableSolidBodies(),
        qContainedInCompositeParts(allComposites)
    ]);
    var taggedBodies = evaluateQuery(context, qHasAttribute(allCandidateBodies, "orca_config"));
    var tids = transientQueriesToStrings(taggedBodies);
    for (var i = 0; i < size(taggedBodies); i += 1)
    {
        var attrs = getAttributes(context, {
            "entities" : taggedBodies[i],
            "name" : "orca_config"
        });
        if (size(attrs) > 0)
        {
            var merged = {};
            for (var a in attrs)
            {
                if (a is map)
                {
                    for (var entry in a)
                    {
                        merged[entry.key] = entry.value;
                    }
                }
            }
            configs[tids[i]] = merged;
        }
    }

    var composites = [];
    var compBodies = evaluateQuery(context, allComposites);
    var compTids = transientQueriesToStrings(compBodies);
    for (var c = 0; c < size(compBodies); c += 1)
    {
        var compBody = compBodies[c];
        var compName = "";
        try silent
        {
            var rawName = getProperty(context, {
                "entity" : compBody,
                "propertyType" : PropertyType.NAME
            });
            if (rawName is string)
            {
                compName = rawName;
            }
        }
        var constituents = evaluateQuery(context, qContainedInCompositeParts(compBody));
        var constituentTids = transientQueriesToStrings(constituents);
        var compAttrs = getAttributes(context, {
            "entities" : compBody,
            "name" : "orca_config"
        });
        var compCfg = {};
        for (var ca in compAttrs)
        {
            if (ca is map)
            {
                for (var centry in ca)
                {
                    compCfg[centry.key] = centry.value;
                }
            }
        }
        composites = append(composites, {
            "composite_id" : compTids[c],
            "name" : compName,
            "constituent_ids" : constituentTids,
            "orca_config" : compCfg
        });
    }

    var pauses = [];
    var pauseFaces = evaluateQuery(context, qHasAttribute(qEverything(EntityType.FACE), "orca_pause"));
    for (var f = 0; f < size(pauseFaces); f += 1)
    {
        var face = pauseFaces[f];
        var pAttrs = getAttributes(context, {
            "entities" : face,
            "name" : "orca_pause"
        });
        if (size(pAttrs) == 0)
        {
            continue;
        }
        var pCfg = {};
        for (var pa in pAttrs)
        {
            if (pa is map)
            {
                for (var pentry in pa)
                {
                    pCfg[pentry.key] = pentry.value;
                }
            }
        }
        var ownerBodies = evaluateQuery(context, qOwnerBody(face));
        var ownerTids = transientQueriesToStrings(ownerBodies);
        var ownerId = size(ownerTids) > 0 ? ownerTids[0] : "";

        var bbox = undefined;
        try silent
        {
            bbox = evBox3d(context, {
                "topology" : face,
                "tight" : true
            });
        }
        if (bbox == undefined)
        {
            try silent
            {
                bbox = evBox3d(context, {
                    "topology" : face,
                    "tight" : false
                });
            }
        }
        if (bbox == undefined)
        {
            continue;
        }
        var zMinMm = (bbox.minCorner[2] / meter) * 1000.0;
        var zMaxMm = (bbox.maxCorner[2] / meter) * 1000.0;
        var mode = (pCfg["mode"] is string) ? pCfg["mode"] : "at_face";
        var zMm = (zMinMm + zMaxMm) * 0.5;
        if (mode == "above_face")
        {
            zMm = zMaxMm;
        }
        else if (mode == "below_face")
        {
            zMm = zMinMm;
        }
        var note = (pCfg["note"] is string) ? pCfg["note"] : "Print pause";
        var offsetMm = 0.0;
        if (pCfg["offset_mm"] is number)
        {
            offsetMm = pCfg["offset_mm"];
        }
        var customGcode = (pCfg["custom_gcode"] is string) ? pCfg["custom_gcode"] : "";

        pauses = append(pauses, {
            "owner_id" : ownerId,
            "z_mm" : zMm,
            "z_min_mm" : zMinMm,
            "z_max_mm" : zMaxMm,
            "note" : note,
            "mode" : mode,
            "offset_mm" : offsetMm,
            "custom_gcode" : customGcode
        });
    }

    var bboxes = {};
    var allBodiesArr = evaluateQuery(context, allCandidateBodies);
    var allBodyTids = transientQueriesToStrings(allBodiesArr);
    for (var b = 0; b < size(allBodiesArr); b += 1)
    {
        var bb = undefined;
        try silent
        {
            bb = evBox3d(context, {
                "topology" : allBodiesArr[b],
                "tight" : true
            });
        }
        if (bb == undefined)
        {
            try silent
            {
                bb = evBox3d(context, {
                    "topology" : allBodiesArr[b],
                    "tight" : false
                });
            }
        }
        if (bb != undefined)
        {
            bboxes[allBodyTids[b]] = [
                (bb.minCorner[0] / meter) * 1000.0,
                (bb.minCorner[1] / meter) * 1000.0,
                (bb.minCorner[2] / meter) * 1000.0,
                (bb.maxCorner[0] / meter) * 1000.0,
                (bb.maxCorner[1] / meter) * 1000.0,
                (bb.maxCorner[2] / meter) * 1000.0
            ];
        }
    }

    return {
        "configs" : configs,
        "composites" : composites,
        "pauses" : pauses,
        "bboxes" : bboxes
    };
}"""


@dataclass
class ExportedPart:
    part_id: str
    name: str
    stl_path: Path
    orca_config: dict[str, Any] = field(default_factory=dict)


@dataclass
class StudioFSData:
    configs: dict[str, dict[str, str]] = field(default_factory=dict)
    composites: list[dict[str, Any]] = field(default_factory=list)
    pauses: list[Any] = field(default_factory=list)
    bboxes: dict[str, tuple[float, float, float, float, float, float]] = field(default_factory=dict)


@dataclass
class StudioExportBundle:
    microversion_id: str
    parts: list[ExportedPart]
    pauses: list[Any] = field(default_factory=list)
    excluded_names: list[str] = field(default_factory=list)
    api_calls: int = 0
    used_bulk_stl: bool = False

    def __iter__(self):
        return iter(
            (
                self.microversion_id,
                self.parts,
                self.pauses,
                self.excluded_names,
                self.api_calls,
            )
        )


def _resolve_threemf_symbol(name: str) -> Any:
    sym = globals().get(name)
    if sym is not None:
        return sym
    import threemf_compiler

    return getattr(threemf_compiler, name)


def _is_excluded_value(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    return str(val or "").strip().lower() in ("1", "true", "yes")


class _StdlibResponse:
    """Minimal httpx.Response-compatible wrapper backed by Python stdlib urllib."""

    def __init__(self, status_code: int, headers: dict[str, str], url: str, content: bytes) -> None:
        self.status_code = status_code
        self.headers = {k.lower(): v for k, v in headers.items()}
        self.url = url
        self.content = content

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", errors="replace")

    def json(self) -> Any:
        return json.loads(self.text)


def _maybe_decompress_gzip(content: bytes, headers: dict[str, str]) -> bytes:
    enc = ""
    for k, v in headers.items():
        if k.lower() == "content-encoding":
            enc = str(v).lower()
            break
    if "gzip" in enc and content[:2] == b"\x1f\x8b":
        return gzip.decompress(content)
    return content


def _stdlib_http_request(
    method: str,
    url: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: Any = None,
    headers: dict[str, str] | None = None,
    timeout_sec: float = 60.0,
) -> _StdlibResponse:
    import urllib.error
    from urllib.parse import urlencode
    import urllib.request

    class _NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, hdrs, newurl):  # type: ignore[override]
            return None

    full_url = url
    if params:
        sep = "&" if "?" in full_url else "?"
        full_url = f"{full_url}{sep}{urlencode(params)}"

    req_headers = dict(headers or {})
    data: bytes | None = None
    if json_body is not None:
        data = json.dumps(json_body).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json")

    req = urllib.request.Request(full_url, data=data, headers=req_headers, method=method)
    opener = urllib.request.build_opener(_NoRedirect())
    try:
        with opener.open(req, timeout=timeout_sec) as resp:
            raw_headers = dict(resp.headers.items())
            raw_body = _maybe_decompress_gzip(resp.read(), raw_headers)
            return _StdlibResponse(
                status_code=getattr(resp, "status", resp.getcode()),
                headers=raw_headers,
                url=full_url,
                content=raw_body,
            )
    except urllib.error.HTTPError as err:
        try:
            raw_headers = dict(err.headers.items()) if err.headers else {}
            body = _maybe_decompress_gzip(err.read(), raw_headers)
        except Exception:
            raw_headers = dict(err.headers.items()) if err.headers else {}
            body = b""
        return _StdlibResponse(
            status_code=err.code,
            headers=raw_headers,
            url=full_url,
            content=body,
        )


def _parse_retry_after(header_val: str | None, max_wait: float = 15.0) -> float | None:
    if not header_val:
        return None
    val = header_val.strip()
    if not val:
        return None
    try:
        secs = float(val)
        return max(0.0, min(max_wait, secs))
    except ValueError:
        pass
    try:
        dt = parsedate_to_datetime(val)
        delay = dt.timestamp() - time.time()
        return max(0.0, min(max_wait, delay))
    except Exception:
        return None


_RETRYABLE_STATUS_CODES = frozenset({429, 502, 503, 504})


class OnshapeClient:
    def __init__(
        self,
        access_key: str | None = None,
        secret_key: str | None = None,
        base_url: str = "https://cad.onshape.com",
        timeout_sec: float = 60.0,
        max_retries: int = 3,
        retry_base_delay: float = 0.5,
    ) -> None:
        self.access_key = (
            access_key if access_key is not None else os.getenv("ONSHAPE_ACCESS_KEY", "")
        ).strip()
        self.secret_key = (
            secret_key if secret_key is not None else os.getenv("ONSHAPE_SECRET_KEY", "")
        ).strip()
        self.base_url = base_url.rstrip("/")
        self.timeout_sec = timeout_sec
        self.max_retries = max(0, int(max_retries))
        self._retry_base_delay = max(0.0, float(retry_base_delay))

        if (
            not self.access_key
            or not self.secret_key
            or self.access_key.startswith("YOUR_")
            or self.secret_key.startswith("YOUR_")
        ):
            raise ValueError(
                "Missing or placeholder ONSHAPE_ACCESS_KEY / ONSHAPE_SECRET_KEY. "
                "Generate keys at https://dev-portal.onshape.com/keys and enter them in settings or orca_bridge/.env."
            )

        token = base64.b64encode(
            f"{self.access_key}:{self.secret_key}".encode("utf-8")
        ).decode("ascii")
        self._auth_header = f"Basic {token}"
        self._headers = {
            "Authorization": self._auth_header,
            "Accept": "application/json",
        }
        self._http_client: Any = None
        self._http_client_checked = False
        self._client_lock = threading.Lock()
        self._counter_lock = threading.Lock()
        self.api_call_count: int = 0

    def __enter__(self) -> "OnshapeClient":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close()

    def close(self) -> None:
        """Close the persistent HTTP connection pool if active."""
        with self._client_lock:
            if self._http_client is not None:
                try:
                    self._http_client.close()
                except Exception:
                    pass
                self._http_client = None
            self._http_client_checked = False

    def _get_pooled_client(self) -> Any:
        if self._http_client_checked:
            return self._http_client
        with self._client_lock:
            if self._http_client_checked:
                return self._http_client
            self._http_client_checked = True
            try:
                import httpx
            except ImportError:
                self._http_client = None
                return None

            self._http_client = httpx.Client(
                base_url=self.base_url,
                timeout=self.timeout_sec,
                follow_redirects=False,
                http2=False,
                limits=httpx.Limits(max_connections=12, max_keepalive_connections=8),
            )
            return self._http_client

    def _increment_api_calls(self, delta: int = 1) -> int:
        with self._counter_lock:
            self.api_call_count += delta
            return self.api_call_count

    def _is_transient_error(self, exc: Exception) -> bool:
        import urllib.error

        if isinstance(exc, (TimeoutError, ConnectionError, urllib.error.URLError, OSError)):
            return True
        try:
            import httpx

            if isinstance(exc, (httpx.TransportError, httpx.TimeoutException)):
                return True
        except ImportError:
            pass
        return False

    def _send_once(
        self,
        client: Any,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None,
        json_body: Any,
        headers: dict[str, str],
    ) -> Any:
        if client is not None:
            return client.request(
                method,
                url,
                params=params,
                json=json_body,
                headers=headers,
            )
        return _stdlib_http_request(
            method,
            url,
            params=params,
            json_body=json_body,
            headers=headers,
            timeout_sec=self.timeout_sec,
        )

    def _send_with_retries(
        self,
        client: Any,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None,
        json_body: Any,
        headers: dict[str, str],
    ) -> Any:
        last_exc: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                resp = self._send_once(
                    client,
                    method,
                    url,
                    params=params,
                    json_body=json_body,
                    headers=headers,
                )
            except Exception as exc:
                if attempt < self.max_retries and self._is_transient_error(exc):
                    last_exc = exc
                    delay = self._retry_base_delay * (2**attempt)
                    if delay > 0:
                        time.sleep(delay)
                    continue
                raise

            if resp.status_code in _RETRYABLE_STATUS_CODES and attempt < self.max_retries:
                retry_hdr = resp.headers.get("retry-after") or resp.headers.get("Retry-After")
                delay = _parse_retry_after(retry_hdr)
                if delay is None:
                    delay = self._retry_base_delay * (2**attempt)
                if delay > 0:
                    time.sleep(delay)
                continue

            return resp

        if last_exc is not None:
            raise last_exc
        raise RuntimeError(f"Request failed after retries for {url}")

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        """Send an Onshape API request with pooling, retries, and safe *.onshape.com redirects."""
        self._increment_api_calls(1)

        req_headers = dict(self._headers)
        if headers:
            req_headers.update(headers)

        url = path if path.startswith("http") else f"{self.base_url}{path}"
        req_params = params
        req_json = json
        base_host = (urlparse(self.base_url).hostname or "").lower()

        client = self._get_pooled_client()
        for _ in range(6):
            resp = self._send_with_retries(
                client,
                method,
                url,
                params=req_params,
                json_body=req_json,
                headers=req_headers,
            )
            location = resp.headers.get("location") or resp.headers.get("Location")
            if resp.status_code in (301, 302, 303, 307, 308) and location:
                next_url = urljoin(str(resp.url), location)
                host = (urlparse(next_url).hostname or "").lower()
                is_onshape_host = (
                    host == "onshape.com"
                    or host.endswith(".onshape.com")
                    or (bool(base_host) and host == base_host)
                )
                if not is_onshape_host:
                    req_headers.pop("Authorization", None)
                url = next_url
                req_params = None
                if resp.status_code == 303:
                    method = "GET"
                    req_json = None
                continue

            if resp.status_code == 401:
                preview = self.access_key[:4] + "..." if len(self.access_key) >= 4 else "(short)"
                raise RuntimeError(
                    f"Onshape returned 401 Unauthorized for {resp.url} "
                    f"(access key starts with '{preview}', len={len(self.access_key)}). "
                    "Check: (1) ONSHAPE_ACCESS_KEY & ONSHAPE_SECRET_KEY are not swapped or mistyped, "
                    "(2) the key has 'Application can read your documents' permission in https://dev-portal.onshape.com/keys, "
                    "and (3) base_url matches your Onshape domain."
                )

            if resp.status_code >= 400:
                body_snippet = resp.text.strip()[:800]
                raise RuntimeError(
                    f"Onshape API error {resp.status_code} for {resp.url}: {body_snippet}"
                )
            return resp

        raise RuntimeError(f"Too many redirects calling Onshape endpoint {path}")

    def lock_microversion(self, did: str, wvm: str, wvmid: str) -> str:
        """Resolve a workspace or version into an immutable microversionId."""
        did, wvm, wvmid, _ = validate_onshape_target(did, wvm, wvmid)
        if wvm == "m":
            return wvmid
        if wvm == "w":
            resp = self._request("GET", f"/api/v6/documents/d/{did}/w/{wvmid}/currentmicroversion")
        else:
            resp = self._request("GET", f"/api/v6/documents/d/{did}/versions/{wvmid}")
        data = resp.json()
        mid = data.get("microversion") or data.get("microversionId")
        if not mid:
            raise RuntimeError(
                f"Could not resolve microversionId from Onshape response: {data}"
            )
        return validate_onshape_id(str(mid), "microversionId")

    def fetch_studio_parts(
        self,
        did: str,
        mid: str,
        eid: str,
        configuration: str = "",
    ) -> list[dict[str, Any]]:
        """Fetch raw Part Studio parts metadata (solids, composites, etc.)."""
        did, _, mid, eid = validate_onshape_target(did, "m", mid, eid)
        params: dict[str, str] = {"includePropertyDefaults": "false"}
        if configuration:
            params["configuration"] = configuration
        resp = self._request(
            "GET",
            f"/api/v6/parts/d/{did}/m/{mid}/e/{eid}",
            params=params,
        )
        parts = resp.json()
        return parts if isinstance(parts, list) else []

    def fetch_solid_parts(
        self,
        did: str,
        mid: str,
        eid: str,
        configuration: str = "",
    ) -> list[dict[str, Any]]:
        parts = self.fetch_studio_parts(did, mid, eid, configuration=configuration)
        return [
            p
            for p in parts
            if p.get("bodyType") == "solid" and not p.get("isHidden")
        ]

    def evaluate_studio_data(
        self,
        did: str,
        mid: str,
        eid: str,
        configuration: str = "",
        debug_dump_path: Path | None = None,
        parse_extra: bool = False,
    ) -> StudioFSData:
        """Run inline FeatureScript readback returning configs, composites, and face pauses."""
        did, _, mid, eid = validate_onshape_target(did, "m", mid, eid)
        params: dict[str, str] = {}
        if configuration:
            params["configuration"] = configuration
        payload = {"script": EVAL_ORCA_CONFIG_FS}
        resp = self._request(
            "POST",
            f"/api/v6/partstudios/d/{did}/m/{mid}/e/{eid}/featurescript",
            params=params,
            json=payload,
        )
        body = resp.json()
        if debug_dump_path is not None:
            debug_dump_path.parent.mkdir(parents=True, exist_ok=True)
            debug_dump_path.write_text(json.dumps(body, indent=2), encoding="utf-8")
        notices = body.get("notices") or []
        errors = [
            n.get("message", str(n))
            for n in notices
            if isinstance(n, dict) and str(n.get("level", "")).upper() == "ERROR"
        ]
        if errors:
            raise RuntimeError(f"FeatureScript evaluation error: {'; '.join(errors)}")
        return decode_fs_studio_data(body.get("result"), parse_extra=parse_extra)

    def evaluate_orca_attributes(
        self,
        did: str,
        mid: str,
        eid: str,
        configuration: str = "",
        debug_dump_path: Path | None = None,
    ) -> dict[str, dict[str, str]]:
        """Backward-compatible wrapper returning {transientId: orca_config}."""
        data = self.evaluate_studio_data(
            did,
            mid,
            eid,
            configuration=configuration,
            debug_dump_path=debug_dump_path,
            parse_extra=True,
        )
        return data.configs

    def export_part_stl(
        self,
        did: str,
        mid: str,
        eid: str,
        part_id: str,
        dest_path: Path,
        configuration: str = "",
        angle_tolerance: float = 0.08,
        chord_tolerance: float = 0.02,
    ) -> Path:
        """Export one part as binary millimeter STL preserving Part Studio coordinates."""
        did, _, mid, eid = validate_onshape_target(did, "m", mid, eid)
        encoded_pid = quote(str(part_id), safe="")
        params: dict[str, Any] = {
            "mode": "binary",
            "units": "millimeter",
            "grouping": "true",
            "angleTolerance": angle_tolerance,
            "chordTolerance": chord_tolerance,
        }
        if configuration:
            params["configuration"] = configuration

        resp = self._request(
            "GET",
            f"/api/v6/parts/d/{did}/m/{mid}/e/{eid}/partid/{encoded_pid}/stl",
            params=params,
            headers={
                "Accept": "application/octet-stream",
                "Accept-Encoding": "gzip",
            },
        )
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        dest_path.write_bytes(resp.content)
        return dest_path

    def export_studio_gltf(
        self,
        did: str,
        mid: str,
        eid: str,
        *,
        configuration: str = "",
        angle_tolerance: float = 0.08,
        chord_tolerance: float = 0.02,
    ) -> dict[str, Any]:
        """Export all visible Part Studio meshes in a single glTF 2.0 API call with exact partIds."""
        did, _, mid, eid = validate_onshape_target(did, "m", mid, eid)
        params: dict[str, Any] = {
            "angleTolerance": angle_tolerance,
            "chordTolerance": chord_tolerance,
        }
        if configuration:
            params["configuration"] = configuration

        resp = self._request(
            "GET",
            f"/api/v6/partstudios/d/{did}/m/{mid}/e/{eid}/gltf",
            params=params,
            headers={
                "Accept": "application/json, model/gltf+json, */*",
                "Accept-Encoding": "gzip",
            },
        )
        data = resp.json()
        if not isinstance(data, dict):
            raise RuntimeError("Unexpected non-object glTF response from Onshape.")
        return data

    def _try_bulk_gltf_export(
        self,
        did: str,
        mid: str,
        eid: str,
        active_specs: list[dict[str, Any]],
        stl_dir: Path,
        *,
        configuration: str,
        angle_tolerance: float,
        chord_tolerance: float,
    ) -> list[ExportedPart] | None:
        """Export all Part Studio parts in 1 API call via glTF 2.0 (exact PTC_onshape_metadata.id).

        Onshape's `/partstudios/.../stl?grouping=true` merges all parts into a single `solid Mesh`,
        whereas `/partstudios/.../gltf` returns one binary-buffered mesh per part tagged with its
        exact Onshape `partId` (handling duplicate names like 28x `SUP_Drum_1` with zero ambiguity).
        Falls back cleanly to per-part binary STL only for any part_id absent from the glTF.
        """
        try:
            gltf_doc = self.export_studio_gltf(
                did,
                mid,
                eid,
                configuration=configuration,
                angle_tolerance=angle_tolerance,
                chord_tolerance=chord_tolerance,
            )
        except Exception:
            return None

        gltf_meshes = parse_onshape_gltf_meshes(gltf_doc)
        if not gltf_meshes:
            return None

        matched_specs: list[tuple[int, dict[str, Any], list[tuple[float, float, float]], list[tuple[int, int, int]]]] = []
        missing_specs: list[tuple[int, dict[str, Any]]] = []
        for idx, spec in enumerate(active_specs, start=1):
            pid = spec["part_id"]
            mesh = gltf_meshes.get(pid)
            if mesh is None and spec.get("fallback_part_id"):
                mesh = gltf_meshes.get(str(spec["fallback_part_id"]))
            if mesh is not None and mesh[0] and mesh[1]:
                matched_specs.append((idx, spec, mesh[0], mesh[1]))
            else:
                missing_specs.append((idx, spec))

        if not matched_specs:
            return None

        write_bin = _resolve_threemf_symbol("write_binary_stl")
        stl_dir.mkdir(parents=True, exist_ok=True)
        exported_by_idx: dict[int, ExportedPart] = {}

        for idx, spec, verts, faces in matched_specs:
            safe_name = "".join(c if c.isalnum() or c in "-_" else "_" for c in spec["name"])
            stl_path = stl_dir / f"{idx:02d}_{safe_name}.stl"
            write_bin(stl_path, verts, faces)
            exported_by_idx[idx] = ExportedPart(
                part_id=spec["part_id"],
                name=spec["name"],
                stl_path=stl_path,
                orca_config=spec["orca_config"],
            )

        if missing_specs:
            def _download_missing(idx: int, spec: dict[str, Any]) -> tuple[int, ExportedPart]:
                safe_name = "".join(c if c.isalnum() or c in "-_" else "_" for c in spec["name"])
                stl_path = stl_dir / f"{idx:02d}_{safe_name}.stl"
                try:
                    self.export_part_stl(
                        did,
                        mid,
                        eid,
                        spec["part_id"],
                        stl_path,
                        configuration=configuration,
                        angle_tolerance=angle_tolerance,
                        chord_tolerance=chord_tolerance,
                    )
                except Exception:
                    fb_pid = spec.get("fallback_part_id")
                    if not fb_pid:
                        raise
                    self.export_part_stl(
                        did,
                        mid,
                        eid,
                        fb_pid,
                        stl_path,
                        configuration=configuration,
                        angle_tolerance=angle_tolerance,
                        chord_tolerance=chord_tolerance,
                    )
                return (
                    idx,
                    ExportedPart(
                        part_id=spec["part_id"],
                        name=spec["name"],
                        stl_path=stl_path,
                        orca_config=spec["orca_config"],
                    ),
                )

            max_workers = min(6, len(missing_specs))
            if max_workers <= 1:
                idx_m, part_m = _download_missing(*missing_specs[0])
                exported_by_idx[idx_m] = part_m
            else:
                with ThreadPoolExecutor(max_workers=max_workers) as pool:
                    futures = [pool.submit(_download_missing, idx_m, spec_m) for idx_m, spec_m in missing_specs]
                    for fut in futures:
                        idx_m, part_m = fut.result()
                        exported_by_idx[idx_m] = part_m

        return [exported_by_idx[i] for i in range(1, len(active_specs) + 1)]

    def export_studio_bulk_stl(
        self,
        did: str,
        mid: str,
        eid: str,
        part_ids: list[str],
        *,
        configuration: str = "",
        angle_tolerance: float = 0.08,
        chord_tolerance: float = 0.02,
    ) -> bytes:
        """Export multiple Part Studio parts in a single grouped ASCII STL API call."""
        did, _, mid, eid = validate_onshape_target(did, "m", mid, eid)
        params: dict[str, Any] = {
            "partIds": ",".join(part_ids),
            "mode": "text",
            "grouping": "true",
            "units": "millimeter",
            "angleTolerance": angle_tolerance,
            "chordTolerance": chord_tolerance,
        }
        if configuration:
            params["configuration"] = configuration

        resp = self._request(
            "GET",
            f"/api/v6/partstudios/d/{did}/m/{mid}/e/{eid}/stl",
            params=params,
            headers={
                "Accept": "application/octet-stream, text/plain, */*",
                "Accept-Encoding": "gzip",
            },
        )
        return resp.content

    def _try_bulk_stl_export(
        self,
        did: str,
        mid: str,
        eid: str,
        active_specs: list[dict[str, Any]],
        stl_dir: Path,
        *,
        configuration: str,
        angle_tolerance: float,
        chord_tolerance: float,
        bboxes: dict[str, tuple[float, float, float, float, float, float]] | None = None,
    ) -> list[ExportedPart] | None:
        """Attempt bulk grouped ASCII STL export (chunked <=150 parts) and split into per-part binary STLs.

        Handles spaces/sanitized solid names AND duplicate part names (e.g. multiple SUP_Drum_1
        bodies) by disambiguating colliding blocks via 3D AABB matching against Onshape evBox3d
        bounds from EVAL_ORCA_CONFIG_FS. Falls back transparently to concurrent binary STLs on
        any mismatch or ambiguity.
        """
        if any(spec.get("fallback_part_id") for spec in active_specs):
            # Closed composite constituent fallback needs per-part resilience
            return None

        def _norm_name(raw: str) -> str:
            return re.sub(r"[^a-z0-9]+", "_", (raw or "").strip().lower()).strip("_")

        def _verts_aabb(verts: list[Any]) -> tuple[float, float, float, float, float, float]:
            min_x = min_y = min_z = float("inf")
            max_x = max_y = max_z = float("-inf")
            for vx, vy, vz in verts:
                if vx < min_x:
                    min_x = vx
                if vx > max_x:
                    max_x = vx
                if vy < min_y:
                    min_y = vy
                if vy > max_y:
                    max_y = vy
                if vz < min_z:
                    min_z = vz
                if vz > max_z:
                    max_z = vz
            return (min_x, min_y, min_z, max_x, max_y, max_z)

        def _aabb_linf(
            a: tuple[float, float, float, float, float, float],
            b: tuple[float, float, float, float, float, float],
        ) -> float:
            return max(abs(a[k] - b[k]) for k in range(6))

        def _match_chunk(
            chunk_specs: list[dict[str, Any]],
            solids: list[tuple[str, list[Any], list[Any]]],
        ) -> list[tuple[dict[str, Any], list[Any], list[Any]]] | None:
            if len(solids) != len(chunk_specs):
                return None
            if any(not verts or not faces for _, verts, faces in solids):
                return None

            spec_norms = [_norm_name(spec["name"]) for spec in chunk_specs]
            solid_norms = [_norm_name(s_name) for s_name, _, _ in solids]

            # 1. Fast path: all normalized names are non-empty, unique, and match 1-to-1
            if (
                all(spec_norms)
                and len(set(spec_norms)) == len(chunk_specs)
                and set(solid_norms) == set(spec_norms)
            ):
                by_norm = {
                    _norm_name(s_name): (verts, faces) for s_name, verts, faces in solids
                }
                return [
                    (spec, *by_norm[_norm_name(spec["name"])]) for spec in chunk_specs
                ]

            # 2. Unnamed solid headers with no bboxes -> positional fallback
            if all(not sn for sn in solid_norms) and not bboxes:
                return [
                    (spec, verts, faces) for spec, (_, verts, faces) in zip(chunk_specs, solids)
                ]

            # 3. 3D AABB disambiguation (handles duplicate names like 28x SUP_Drum_1,
            #    spaces/sanitized names, and arbitrary solid ordering)
            if not bboxes:
                return None

            spec_buckets: dict[str, list[int]] = {}
            solid_buckets: dict[str, list[int]] = {}
            for s_idx, sn in enumerate(spec_norms):
                spec_buckets.setdefault(sn, []).append(s_idx)
            for m_idx, mn in enumerate(solid_norms):
                solid_buckets.setdefault(mn, []).append(m_idx)

            use_name_buckets = (
                all(spec_norms)
                and spec_buckets.keys() == solid_buckets.keys()
                and all(len(spec_buckets[k]) == len(solid_buckets[k]) for k in spec_buckets)
            )
            bucket_pairs: list[tuple[list[int], list[int]]] = (
                [(spec_buckets[k], solid_buckets[k]) for k in spec_buckets]
                if use_name_buckets
                else [(list(range(len(chunk_specs))), list(range(len(solids))))]
            )

            assigned: dict[int, tuple[list[Any], list[Any]]] = {}
            for s_indices, m_indices in bucket_pairs:
                if len(s_indices) == 1:
                    _, verts, faces = solids[m_indices[0]]
                    assigned[s_indices[0]] = (verts, faces)
                    continue

                if any(chunk_specs[si]["part_id"] not in bboxes for si in s_indices):
                    return None

                solid_aabbs = {mi: _verts_aabb(solids[mi][1]) for mi in m_indices}
                pairs_scored: list[tuple[float, int, int]] = []
                for si in s_indices:
                    sb = bboxes[chunk_specs[si]["part_id"]]
                    for mi in m_indices:
                        pairs_scored.append((_aabb_linf(sb, solid_aabbs[mi]), si, mi))
                pairs_scored.sort(key=lambda item: item[0])

                used_s: set[int] = set()
                used_m: set[int] = set()
                for dist, si, mi in pairs_scored:
                    if si in used_s or mi in used_m:
                        continue
                    if dist > 2.0:
                        return None
                    # Reject ambiguous tie between distinct configs on identical AABBs
                    for other_si in s_indices:
                        if other_si == si or other_si in used_s:
                            continue
                        other_dist = _aabb_linf(bboxes[chunk_specs[other_si]["part_id"]], solid_aabbs[mi])
                        if abs(other_dist - dist) < 0.05:
                            if chunk_specs[other_si]["orca_config"] != chunk_specs[si]["orca_config"]:
                                return None
                    used_s.add(si)
                    used_m.add(mi)
                    _, verts, faces = solids[mi]
                    assigned[si] = (verts, faces)

                if len(used_s) != len(s_indices):
                    return None

            return [(chunk_specs[i], *assigned[i]) for i in range(len(chunk_specs))]

        parse_multi = _resolve_threemf_symbol("parse_multi_solid_ascii_stl")
        write_bin = _resolve_threemf_symbol("write_binary_stl")

        matched_all: list[tuple[dict[str, Any], list[Any], list[Any]]] = []
        chunk_size = 150
        for start in range(0, len(active_specs), chunk_size):
            chunk = active_specs[start : start + chunk_size]
            try:
                raw_bytes = self.export_studio_bulk_stl(
                    did,
                    mid,
                    eid,
                    [spec["part_id"] for spec in chunk],
                    configuration=configuration,
                    angle_tolerance=angle_tolerance,
                    chord_tolerance=chord_tolerance,
                )
            except Exception:
                return None

            if not raw_bytes or not raw_bytes.lstrip()[:5].lower().startswith(b"solid"):
                return None

            try:
                text = raw_bytes.decode("utf-8", errors="strict")
                solids = parse_multi(text)
            except Exception:
                return None

            matched_chunk = _match_chunk(chunk, solids)
            if matched_chunk is None:
                return None
            matched_all.extend(matched_chunk)

        stl_dir.mkdir(parents=True, exist_ok=True)
        exported: list[ExportedPart] = []
        for idx, (spec, verts, faces) in enumerate(matched_all, start=1):
            safe_name = "".join(c if c.isalnum() or c in "-_" else "_" for c in spec["name"])
            stl_path = stl_dir / f"{idx:02d}_{safe_name}.stl"
            write_bin(stl_path, verts, faces)
            exported.append(
                ExportedPart(
                    part_id=spec["part_id"],
                    name=spec["name"],
                    stl_path=stl_path,
                    orca_config=spec["orca_config"],
                )
            )
        return exported

    def export_studio_data(
        self,
        did: str,
        wvm: str,
        wvmid: str,
        eid: str,
        out_dir: Path,
        configuration: str = "",
        angle_tolerance: float = 0.08,
        chord_tolerance: float = 0.02,
    ) -> StudioExportBundle:
        """Lock microversion, fetch parts + FS studio data concurrently, resolve composites, and export STLs."""
        did, wvm, wvmid, eid = validate_onshape_target(did, wvm, wvmid, eid)
        calls_start = self.api_call_count

        mid = self.lock_microversion(did, wvm, wvmid)

        # Fetch /parts and /featurescript concurrently (1 round-trip!)
        with ThreadPoolExecutor(max_workers=2) as pool:
            fut_parts = pool.submit(self.fetch_studio_parts, did, mid, eid, configuration)
            fut_fs = pool.submit(
                self.evaluate_studio_data,
                did,
                mid,
                eid,
                configuration,
                out_dir / "featurescript_eval_raw.json",
                False,
            )
            all_parts = fut_parts.result()
            studio_fs = fut_fs.result()

        parts_by_id = {str(p["partId"]): p for p in all_parts if p.get("partId")}
        visible_solids = [
            p for p in all_parts if p.get("bodyType") == "solid" and not p.get("isHidden")
        ]
        visible_composites = [
            p for p in all_parts if p.get("bodyType") == "composite" and not p.get("isHidden")
        ]
        visible_solid_ids = {str(p["partId"]) for p in visible_solids}

        # Map composites -> constituents
        comp_by_id: dict[str, dict[str, Any]] = {}
        comp_for_constituent: dict[str, dict[str, Any]] = {}
        for comp in studio_fs.composites:
            cid = str(comp.get("composite_id") or "")
            if not cid:
                continue
            resolved_name = (
                str(comp.get("name") or "").strip()
                or str(parts_by_id.get(cid, {}).get("name") or "").strip()
                or f"Composite_{cid[:6]}"
            )
            comp_entry = {
                "composite_id": cid,
                "name": resolved_name,
                "constituent_ids": [str(t) for t in (comp.get("constituent_ids") or []) if str(t)],
                "orca_config": dict(comp.get("orca_config") or {}),
            }
            comp_by_id[cid] = comp_entry
            for tid in comp_entry["constituent_ids"]:
                comp_for_constituent[tid] = comp_entry

        def _build_merged_raw_cfg(pid: str, comp_entry: dict[str, Any] | None) -> dict[str, str]:
            body_cfg = dict(studio_fs.configs.get(pid) or {})
            if comp_entry is not None:
                merged: dict[str, str] = dict(comp_entry["orca_config"])
                merged.update(body_cfg)
                if not merged.get("orca_assembly") and not merged.get("assembly"):
                    merged["orca_assembly"] = comp_entry["name"]
            else:
                merged = body_cfg
            if "subtype" not in merged:
                merged["subtype"] = "normal_part"
            return merged

        # Assemble candidate part specs (visible solids + closed composites)
        candidate_specs: list[dict[str, Any]] = []
        for idx, meta in enumerate(visible_solids, start=1):
            pid = str(meta["partId"])
            name = str(meta.get("name") or f"Part_{idx}")
            comp_entry = comp_for_constituent.get(pid)
            candidate_specs.append(
                {
                    "part_id": pid,
                    "name": name,
                    "raw_config": _build_merged_raw_cfg(pid, comp_entry),
                }
            )

        for comp_meta in visible_composites:
            cid = str(comp_meta["partId"])
            comp_name = str(comp_meta.get("name") or f"Composite_{cid[:6]}")
            comp_entry = comp_by_id.get(
                cid,
                {
                    "composite_id": cid,
                    "name": comp_name,
                    "constituent_ids": [],
                    "orca_config": dict(studio_fs.configs.get(cid) or {}),
                },
            )
            if not comp_entry["name"]:
                comp_entry["name"] = comp_name

            missing_constituents = [
                tid for tid in comp_entry["constituent_ids"] if tid not in visible_solid_ids
            ]
            # Check if constituents exist and carry distinct/per-body configs
            has_distinct_constituent_cfgs = False
            if missing_constituents:
                const_cfgs = [studio_fs.configs.get(tid) or {} for tid in missing_constituents]
                if any(bool(c) for c in const_cfgs):
                    # Distinct if more than one unique config or any individual body has its own tag
                    serialized = {json.dumps(c, sort_keys=True) for c in const_cfgs}
                    has_distinct_constituent_cfgs = len(serialized) > 1 or len(missing_constituents) == 1 or any(
                        bool(c) for c in const_cfgs
                    )

            if missing_constituents and has_distinct_constituent_cfgs:
                for c_idx, tid in enumerate(missing_constituents, start=1):
                    c_name = str(
                        parts_by_id.get(tid, {}).get("name") or f"{comp_entry['name']}_{c_idx}"
                    )
                    candidate_specs.append(
                        {
                            "part_id": tid,
                            "name": c_name,
                            "raw_config": _build_merged_raw_cfg(tid, comp_entry),
                            "fallback_part_id": cid,
                        }
                    )
            elif not any(tid in visible_solid_ids for tid in comp_entry["constituent_ids"]):
                # Closed composite without distinct per-constituent configs: export composite directly
                comp_raw_cfg = dict(comp_entry["orca_config"])
                if not comp_raw_cfg.get("orca_assembly") and not comp_raw_cfg.get("assembly"):
                    comp_raw_cfg["orca_assembly"] = comp_entry["name"]
                if "subtype" not in comp_raw_cfg:
                    comp_raw_cfg["subtype"] = "normal_part"
                candidate_specs.append(
                    {
                        "part_id": cid,
                        "name": comp_entry["name"],
                        "raw_config": comp_raw_cfg,
                    }
                )

        # Filter excluded parts & parse extra_overrides ONLY for visible non-excluded parts!
        parse_extra = _resolve_threemf_symbol("parse_extra_overrides")
        active_specs: list[dict[str, Any]] = []
        excluded_names: list[str] = []

        for spec in candidate_specs:
            raw_cfg = dict(spec["raw_config"])
            if _is_excluded_value(raw_cfg.get("exclude")):
                excluded_names.append(spec["name"])
                continue
            extra_raw = raw_cfg.pop("extra_overrides", "")
            if isinstance(extra_raw, str) and extra_raw.strip():
                raw_cfg.update(parse_extra(extra_raw))
            if _is_excluded_value(raw_cfg.get("exclude")):
                excluded_names.append(spec["name"])
                continue
            spec["orca_config"] = raw_cfg
            active_specs.append(spec)

        stl_dir = out_dir / "stls"
        exported: list[ExportedPart] = []
        used_bulk_stl = False

        if len(active_specs) >= 2:
            bulk_res = self._try_bulk_gltf_export(
                did,
                mid,
                eid,
                active_specs,
                stl_dir,
                configuration=configuration,
                angle_tolerance=angle_tolerance,
                chord_tolerance=chord_tolerance,
            )
            if bulk_res is None:
                bulk_res = self._try_bulk_stl_export(
                    did,
                    mid,
                    eid,
                    active_specs,
                    stl_dir,
                    configuration=configuration,
                    angle_tolerance=angle_tolerance,
                    chord_tolerance=chord_tolerance,
                    bboxes=studio_fs.bboxes,
                )
            if bulk_res is not None:
                exported = bulk_res
                used_bulk_stl = True

        if not used_bulk_stl and active_specs:
            # Concurrent per-part binary STL downloads
            def _download_one(idx: int, spec: dict[str, Any]) -> ExportedPart:
                safe_name = "".join(c if c.isalnum() or c in "-_" else "_" for c in spec["name"])
                stl_path = stl_dir / f"{idx:02d}_{safe_name}.stl"
                try:
                    self.export_part_stl(
                        did,
                        mid,
                        eid,
                        spec["part_id"],
                        stl_path,
                        configuration=configuration,
                        angle_tolerance=angle_tolerance,
                        chord_tolerance=chord_tolerance,
                    )
                except Exception:
                    fb_pid = spec.get("fallback_part_id")
                    if not fb_pid:
                        raise
                    self.export_part_stl(
                        did,
                        mid,
                        eid,
                        fb_pid,
                        stl_path,
                        configuration=configuration,
                        angle_tolerance=angle_tolerance,
                        chord_tolerance=chord_tolerance,
                    )
                return ExportedPart(
                    part_id=spec["part_id"],
                    name=spec["name"],
                    stl_path=stl_path,
                    orca_config=spec["orca_config"],
                )

            max_workers = min(6, len(active_specs))
            if max_workers <= 1:
                exported = [_download_one(1, active_specs[0])]
            else:
                with ThreadPoolExecutor(max_workers=max_workers) as pool:
                    futures = [
                        pool.submit(_download_one, idx, spec)
                        for idx, spec in enumerate(active_specs, start=1)
                    ]
                    exported = [fut.result() for fut in futures]

        # Filter pauses to active (non-hidden, non-excluded) owner_ids (or unowned global pauses)
        active_part_ids = {p.part_id for p in exported}
        # Also map closed composite fallback -> if composite itself was exported, map constituent pauses to it
        constituent_to_exported_comp: dict[str, str] = {}
        for comp_entry in comp_by_id.values():
            cid = comp_entry["composite_id"]
            if cid in active_part_ids:
                for tid in comp_entry["constituent_ids"]:
                    constituent_to_exported_comp[tid] = cid

        pause_cls = _resolve_threemf_symbol("PrintPauseInput")
        active_pauses: list[Any] = []
        for pause in studio_fs.pauses:
            owner_id = str(getattr(pause, "owner_id", "") or "")
            if owner_id in active_part_ids or not owner_id:
                active_pauses.append(pause)
            elif owner_id in constituent_to_exported_comp:
                active_pauses.append(
                    pause_cls(
                        owner_id=constituent_to_exported_comp[owner_id],
                        z_mm=float(pause.z_mm),
                        note=str(pause.note),
                        mode=str(pause.mode),
                        offset_mm=float(pause.offset_mm),
                        custom_gcode=str(pause.custom_gcode),
                    )
                )

        api_calls_used = self.api_call_count - calls_start
        return StudioExportBundle(
            microversion_id=mid,
            parts=exported,
            pauses=active_pauses,
            excluded_names=excluded_names,
            api_calls=api_calls_used,
            used_bulk_stl=used_bulk_stl,
        )

    def export_studio_bundle(
        self,
        did: str,
        wvm: str,
        wvmid: str,
        eid: str,
        out_dir: Path,
        configuration: str = "",
        angle_tolerance: float = 0.08,
        chord_tolerance: float = 0.02,
    ) -> tuple[str, list[ExportedPart]]:
        """Backward-compatible wrapper returning (microversion_id, exported_parts)."""
        bundle = self.export_studio_data(
            did=did,
            wvm=wvm,
            wvmid=wvmid,
            eid=eid,
            out_dir=out_dir,
            configuration=configuration,
            angle_tolerance=angle_tolerance,
            chord_tolerance=chord_tolerance,
        )
        return bundle.microversion_id, bundle.parts


def decode_fs_value(node: Any) -> Any:
    """Recursively unwrap Onshape BTFSValue* JSON nodes (API v6 btType, FQN btType, & legacy typeName)."""
    if not isinstance(node, dict):
        return node

    raw_type = str(node.get("btType") or node.get("typeName") or "")
    short_type = raw_type.rsplit(".", 1)[-1]
    # Onshape API v6 puts 'value'/'key' at top-level; older versions nest under 'message'
    container = node.get("message") if isinstance(node.get("message"), dict) else node

    if short_type.startswith("BTFSValueMap") and not short_type.startswith("BTFSValueMapEntry"):
        out: dict[str, Any] = {}
        entries = container.get("value") if "value" in container else container.get("values")
        for entry in entries or []:
            if not isinstance(entry, dict):
                continue
            entry_box = entry.get("message") if isinstance(entry.get("message"), dict) else entry
            key = decode_fs_value(entry_box.get("key"))
            val = decode_fs_value(entry_box.get("value"))
            if key is not None:
                out[str(key)] = val
        return out

    if short_type.startswith("BTFSValueArray"):
        items = container.get("value") if "value" in container else container.get("values")
        return [decode_fs_value(v) for v in (items or [])]

    if "value" in container and short_type.startswith("BTFSValue"):
        return container["value"]

    if "message" in node and isinstance(node["message"], dict) and "value" in node["message"]:
        return node["message"]["value"]

    return node


_FS_TEXT_KEYS = frozenset(
    {"name", "assembly", "orca_assembly", "orca_parent_id", "orca_support_role", "subtype"}
)


def _flatten_fs_config(cfg: dict[str, Any], *, parse_extra: bool) -> dict[str, str]:
    flat: dict[str, str] = {}
    for k, v in cfg.items():
        ks = str(k)
        if isinstance(v, bool):
            flat[ks] = "1" if v else "0"
        elif isinstance(v, float) and v.is_integer():
            flat[ks] = str(int(v))
        else:
            s = str(v)
            if ks not in _FS_TEXT_KEYS:
                low = s.strip().lower()
                if low == "true":
                    s = "1"
                elif low == "false":
                    s = "0"
            flat[ks] = s
    if parse_extra:
        extra_raw = flat.pop("extra_overrides", "")
        if extra_raw.strip():
            parse_extra_fn = _resolve_threemf_symbol("parse_extra_overrides")
            flat.update(parse_extra_fn(extra_raw))
    return flat


def decode_fs_studio_data(node: Any, *, parse_extra: bool = False) -> StudioFSData:
    """Decode upgraded EVAL_ORCA_CONFIG_FS result (or legacy {tid: cfg} map) into StudioFSData."""
    raw = decode_fs_value(node)
    if not isinstance(raw, dict):
        return StudioFSData()

    is_structured = (
        isinstance(raw.get("configs"), dict)
        and ("composites" in raw or "pauses" in raw)
    )
    if not is_structured:
        # Legacy {tid: cfg} map
        configs: dict[str, dict[str, str]] = {}
        for tid, cfg in raw.items():
            if isinstance(cfg, dict):
                configs[str(tid)] = _flatten_fs_config(cfg, parse_extra=parse_extra)
        return StudioFSData(configs=configs)

    configs_out: dict[str, dict[str, str]] = {}
    for tid, cfg in (raw.get("configs") or {}).items():
        if isinstance(cfg, dict):
            configs_out[str(tid)] = _flatten_fs_config(cfg, parse_extra=parse_extra)

    composites_out: list[dict[str, Any]] = []
    for comp in raw.get("composites") or []:
        if not isinstance(comp, dict):
            continue
        cid = str(comp.get("composite_id") or "")
        if not cid:
            continue
        comp_cfg_raw = comp.get("orca_config")
        comp_cfg = (
            _flatten_fs_config(comp_cfg_raw, parse_extra=parse_extra)
            if isinstance(comp_cfg_raw, dict)
            else {}
        )
        constituent_ids = [str(x) for x in (comp.get("constituent_ids") or []) if str(x)]
        composites_out.append(
            {
                "composite_id": cid,
                "name": str(comp.get("name") or ""),
                "constituent_ids": constituent_ids,
                "orca_config": comp_cfg,
            }
        )

    pause_cls = _resolve_threemf_symbol("PrintPauseInput")
    pauses_out: list[Any] = []
    for p in raw.get("pauses") or []:
        if not isinstance(p, dict):
            continue
        try:
            z_mm = float(p.get("z_mm", 0.0))
        except (TypeError, ValueError):
            continue
        try:
            offset_mm = float(p.get("offset_mm", 0.0))
        except (TypeError, ValueError):
            offset_mm = 0.0
        pauses_out.append(
            pause_cls(
                owner_id=str(p.get("owner_id") or ""),
                z_mm=z_mm,
                note=str(p.get("note") or "Print pause"),
                mode=str(p.get("mode") or "at_face"),
                offset_mm=offset_mm,
                custom_gcode=str(p.get("custom_gcode") or ""),
            )
        )

    bboxes_out: dict[str, tuple[float, float, float, float, float, float]] = {}
    for tid, coords in (raw.get("bboxes") or {}).items():
        if isinstance(coords, (list, tuple)) and len(coords) == 6:
            try:
                bboxes_out[str(tid)] = (
                    float(coords[0]),
                    float(coords[1]),
                    float(coords[2]),
                    float(coords[3]),
                    float(coords[4]),
                    float(coords[5]),
                )
            except (TypeError, ValueError):
                continue

    return StudioFSData(
        configs=configs_out,
        composites=composites_out,
        pauses=pauses_out,
        bboxes=bboxes_out,
    )


def decode_fs_map(node: Any) -> dict[str, dict[str, str]]:
    """Decode evaluateFeatureScript result (legacy or structured) into {transientId: {orca_key: value}}."""
    return decode_fs_studio_data(node, parse_extra=True).configs


_GLTF_COMP_FMT: dict[int, tuple[str, int]] = {
    5120: ("b", 1),
    5121: ("B", 1),
    5122: ("h", 2),
    5123: ("H", 2),
    5125: ("I", 4),
    5126: ("f", 4),
}
_GLTF_TYPE_NCOMP: dict[str, int] = {
    "SCALAR": 1,
    "VEC2": 2,
    "VEC3": 3,
    "VEC4": 4,
}


def _gltf_apply_node_matrix(
    verts: list[tuple[float, float, float]],
    mat: list[float],
) -> list[tuple[float, float, float]]:
    """Apply a glTF 4x4 column-major affine matrix to (x, y, z) vertices."""
    m0, m1, m2, _, m4, m5, m6, _, m8, m9, m10, _, m12, m13, m14, _ = mat
    return [
        (
            m0 * x + m4 * y + m8 * z + m12,
            m1 * x + m5 * y + m9 * z + m13,
            m2 * x + m6 * y + m10 * z + m14,
        )
        for x, y, z in verts
    ]


def _gltf_trs_to_matrix(node: dict[str, Any]) -> list[float] | None:
    """Return a 4x4 column-major matrix if a glTF node defines matrix or TRS, else None."""
    raw_mat = node.get("matrix")
    if isinstance(raw_mat, list) and len(raw_mat) == 16:
        return [float(v) for v in raw_mat]

    t = node.get("translation")
    r = node.get("rotation")
    s = node.get("scale")
    if not t and not r and not s:
        return None

    tx, ty, tz = (float(t[0]), float(t[1]), float(t[2])) if isinstance(t, list) and len(t) == 3 else (0.0, 0.0, 0.0)
    sx, sy, sz = (float(s[0]), float(s[1]), float(s[2])) if isinstance(s, list) and len(s) == 3 else (1.0, 1.0, 1.0)
    if isinstance(r, list) and len(r) == 4:
        qx, qy, qz, qw = float(r[0]), float(r[1]), float(r[2]), float(r[3])
    else:
        qx, qy, qz, qw = 0.0, 0.0, 0.0, 1.0

    xx, yy, zz = qx * qx, qy * qy, qz * qz
    xy, xz, yz = qx * qy, qx * qz, qy * qz
    wx, wy, wz = qw * qx, qw * qy, qw * qz

    return [
        (1.0 - 2.0 * (yy + zz)) * sx,
        (2.0 * (xy + wz)) * sx,
        (2.0 * (xz - wy)) * sx,
        0.0,
        (2.0 * (xy - wz)) * sy,
        (1.0 - 2.0 * (xx + zz)) * sy,
        (2.0 * (yz + wx)) * sy,
        0.0,
        (2.0 * (xz + wy)) * sz,
        (2.0 * (yz - wx)) * sz,
        (1.0 - 2.0 * (xx + yy)) * sz,
        0.0,
        tx,
        ty,
        tz,
        1.0,
    ]


def _gltf_mat_mul(a: list[float], b: list[float]) -> list[float]:
    """Multiply two 4x4 column-major matrices (a @ b)."""
    out = [0.0] * 16
    for col in range(4):
        for row in range(4):
            out[col * 4 + row] = (
                a[0 * 4 + row] * b[col * 4 + 0]
                + a[1 * 4 + row] * b[col * 4 + 1]
                + a[2 * 4 + row] * b[col * 4 + 2]
                + a[3 * 4 + row] * b[col * 4 + 3]
            )
    return out


def parse_onshape_gltf_meshes(
    gltf_doc: dict[str, Any],
) -> dict[str, tuple[list[tuple[float, float, float]], list[tuple[int, int, int]]]]:
    """Parse an Onshape Part Studio glTF 2.0 JSON into {partId: (vertices_mm, faces)}.

    Onshape Part Studio glTF stores Z-up coordinates in meters with embedded base64
    binary buffers and tags each node with `extensions.PTC_onshape_metadata.id = [partId]`.
    Pure-stdlib implementation (no numpy/trimesh) for OrcaSlicer plugin bundling.
    """
    if not isinstance(gltf_doc, dict):
        return {}

    nodes = gltf_doc.get("nodes") or []
    meshes = gltf_doc.get("meshes") or []
    buffers_meta = gltf_doc.get("buffers") or []
    buffer_views = gltf_doc.get("bufferViews") or []
    accessors = gltf_doc.get("accessors") or []
    if not nodes or not meshes or not buffers_meta or not buffer_views or not accessors:
        return {}

    decoded_buffers: list[bytes] = []
    for buf in buffers_meta:
        uri = str(buf.get("uri") or "")
        if not uri.startswith("data:") or "," not in uri:
            return {}
        try:
            decoded_buffers.append(base64.b64decode(uri.split(",", 1)[1]))
        except Exception:
            return {}

    def _read_accessor(acc_idx: int) -> list[Any]:
        acc = accessors[acc_idx]
        bv = buffer_views[acc["bufferView"]]
        raw = decoded_buffers[bv["buffer"]]
        base_off = int(bv.get("byteOffset", 0)) + int(acc.get("byteOffset", 0))
        stride = bv.get("byteStride")
        fch, comp_sz = _GLTF_COMP_FMT[int(acc["componentType"])]
        ncomp = _GLTF_TYPE_NCOMP[str(acc["type"])]
        count = int(acc["count"])
        elem_sz = comp_sz * ncomp
        step = int(stride) if stride else elem_sz
        if base_off < 0 or (count > 0 and base_off + (count - 1) * step + elem_sz > len(raw)):
            raise ValueError("glTF accessor out of buffer bounds")
        if step == elem_sz:
            vals = struct.unpack_from(f"<{count * ncomp}{fch}", raw, base_off)
            if ncomp == 1:
                return list(vals)
            return [vals[i : i + ncomp] for i in range(0, len(vals), ncomp)]
        out: list[Any] = []
        for i in range(count):
            vals = struct.unpack_from(f"<{ncomp}{fch}", raw, base_off + i * step)
            out.append(vals[0] if ncomp == 1 else vals)
        return out

    result: dict[str, tuple[list[tuple[float, float, float]], list[tuple[int, int, int]]]] = {}

    def _visit(node_idx: int, parent_mat: list[float] | None, inherited_pid: str) -> None:
        if node_idx < 0 or node_idx >= len(nodes):
            return
        node = nodes[node_idx]
        local_mat = _gltf_trs_to_matrix(node)
        if parent_mat is not None and local_mat is not None:
            world_mat: list[float] | None = _gltf_mat_mul(parent_mat, local_mat)
        elif local_mat is not None:
            world_mat = local_mat
        else:
            world_mat = parent_mat

        pid = inherited_pid
        meta_ext = (node.get("extensions") or {}).get("PTC_onshape_metadata") or {}
        raw_ids = meta_ext.get("id")
        if isinstance(raw_ids, list) and raw_ids:
            pid = str(raw_ids[0] or "").strip() or pid
        elif isinstance(raw_ids, str) and raw_ids.strip():
            pid = raw_ids.strip()

        mesh_idx = node.get("mesh")
        if mesh_idx is not None and pid:
            mesh = meshes[int(mesh_idx)]
            verts_acc, faces_acc = result.setdefault(pid, ([], []))
            for prim in mesh.get("primitives") or []:
                mode = prim.get("mode", 4)
                if mode != 4:
                    continue
                attrs = prim.get("attributes") or {}
                if "POSITION" not in attrs:
                    continue
                pos = _read_accessor(int(attrs["POSITION"]))
                if not pos:
                    continue
                if world_mat is not None:
                    pos = _gltf_apply_node_matrix(pos, world_mat)
                base_v = len(verts_acc)
                for vx, vy, vz in pos:
                    if not (math.isfinite(vx) and math.isfinite(vy) and math.isfinite(vz)):
                        raise ValueError("Non-finite vertex in glTF mesh")
                    verts_acc.append((vx * 1000.0, vy * 1000.0, vz * 1000.0))

                n_local = len(pos)
                if "indices" in prim:
                    idxs = _read_accessor(int(prim["indices"]))
                    for k in range(0, len(idxs) - 2, 3):
                        i0, i1, i2 = int(idxs[k]), int(idxs[k + 1]), int(idxs[k + 2])
                        if i0 < 0 or i1 < 0 or i2 < 0 or i0 >= n_local or i1 >= n_local or i2 >= n_local:
                            raise ValueError("glTF triangle index out of range")
                        faces_acc.append((base_v + i0, base_v + i1, base_v + i2))
                else:
                    for k in range(0, n_local - 2, 3):
                        faces_acc.append((base_v + k, base_v + k + 1, base_v + k + 2))

        for child_idx in node.get("children") or []:
            _visit(int(child_idx), world_mat, pid)

    try:
        # Walk scene roots if present, otherwise all non-child nodes
        scenes = gltf_doc.get("scenes") or []
        scene_idx = int(gltf_doc.get("scene", 0)) if scenes else -1
        if 0 <= scene_idx < len(scenes) and scenes[scene_idx].get("nodes"):
            root_indices = [int(i) for i in scenes[scene_idx]["nodes"]]
        else:
            child_set = {int(c) for n in nodes for c in (n.get("children") or [])}
            root_indices = [i for i in range(len(nodes)) if i not in child_set]

        for r_idx in root_indices:
            _visit(r_idx, None, "")
    except Exception:
        return {}

    return result
