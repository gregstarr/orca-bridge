"""Onshape REST API client with deterministic microversion locking.

Locks the active workspace or version to an immutable microversionId before calling
/parts, /featurescript (to read back per-body 'orca_config' attributes), and per-part
binary STL export so transientId -> partId alignment is guaranteed 1-to-1.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
import os
from pathlib import Path
from typing import Any
from urllib.parse import quote


EVAL_ORCA_CONFIG_FS = """function(context is Context, queries)
{
    var result = {};
    var query = qHasAttribute(
        qAllModifiableSolidBodies(),
        "orca_config"
    );
    var taggedBodies = evaluateQuery(context, query);
    var tids = transientQueriesToStrings(taggedBodies);
    for (var i = 0; i < size(taggedBodies); i += 1)
    {
        var attrs = getAttributes(context, {
            "entities" : taggedBodies[i],
            "name" : "orca_config"
        });
        if (size(attrs) > 0)
        {
            // Last applied OrcaPartConfig wins
            result[tids[i]] = attrs[size(attrs) - 1];
        }
    }
    return result;
}"""


@dataclass
class ExportedPart:
    part_id: str
    name: str
    stl_path: Path
    orca_config: dict[str, Any] = field(default_factory=dict)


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
        import json as _json

        return _json.loads(self.text)


def _stdlib_http_request(
    method: str,
    url: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: Any = None,
    headers: dict[str, str] | None = None,
    timeout_sec: float = 60.0,
) -> _StdlibResponse:
    import json as _json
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
        data = _json.dumps(json_body).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json")

    req = urllib.request.Request(full_url, data=data, headers=req_headers, method=method)
    opener = urllib.request.build_opener(_NoRedirect())
    try:
        with opener.open(req, timeout=timeout_sec) as resp:
            return _StdlibResponse(
                status_code=getattr(resp, "status", resp.getcode()),
                headers=dict(resp.headers.items()),
                url=full_url,
                content=resp.read(),
            )
    except urllib.error.HTTPError as err:
        try:
            body = err.read()
        except Exception:
            body = b""
        return _StdlibResponse(
            status_code=err.code,
            headers=dict(err.headers.items()) if err.headers else {},
            url=full_url,
            content=body,
        )


class OnshapeClient:
    def __init__(
        self,
        access_key: str | None = None,
        secret_key: str | None = None,
        base_url: str = "https://cad.onshape.com",
        timeout_sec: float = 60.0,
    ) -> None:
        self.access_key = (access_key if access_key is not None else os.getenv("ONSHAPE_ACCESS_KEY", "")).strip()
        self.secret_key = (secret_key if secret_key is not None else os.getenv("ONSHAPE_SECRET_KEY", "")).strip()
        self.base_url = base_url.rstrip("/")
        self.timeout_sec = timeout_sec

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

    def _client(self) -> Any:
        try:
            import httpx
        except ImportError:
            return None

        return httpx.Client(
            base_url=self.base_url,
            timeout=self.timeout_sec,
            follow_redirects=False,
        )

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

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        """Send an Onshape API request, preserving Basic Auth across *.onshape.com 307 redirects."""
        from contextlib import nullcontext
        from urllib.parse import urljoin, urlparse

        req_headers = dict(self._headers)
        if headers:
            req_headers.update(headers)

        url = path if path.startswith("http") else f"{self.base_url}{path}"
        req_params = params
        req_json = json

        http_client = self._client()
        ctx = http_client if http_client is not None else nullcontext(None)
        with ctx as client:
            for _ in range(6):
                resp = self._send_once(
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
                    if not (host == "onshape.com" or host.endswith(".onshape.com")):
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
        return str(mid)

    def fetch_solid_parts(
        self,
        did: str,
        mid: str,
        eid: str,
        configuration: str = "",
    ) -> list[dict[str, Any]]:
        params: dict[str, str] = {"includePropertyDefaults": "false"}
        if configuration:
            params["configuration"] = configuration
        resp = self._request(
            "GET",
            f"/api/v6/parts/d/{did}/m/{mid}/e/{eid}",
            params=params,
        )
        parts = resp.json()
        return [
            p
            for p in parts
            if p.get("bodyType") == "solid" and not p.get("isHidden")
        ]

    def evaluate_orca_attributes(
        self,
        did: str,
        mid: str,
        eid: str,
        configuration: str = "",
        debug_dump_path: Path | None = None,
    ) -> dict[str, dict[str, str]]:
        """Run inline FeatureScript readback returning {transientId: orca_config}."""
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
            import json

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
        return decode_fs_map(body.get("result"))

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
        encoded_pid = quote(part_id, safe="")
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
            headers={"Accept": "application/octet-stream"},
        )
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        dest_path.write_bytes(resp.content)
        return dest_path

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
        mid = self.lock_microversion(did, wvm, wvmid)
        parts_meta = self.fetch_solid_parts(did, mid, eid, configuration=configuration)
        attrs_by_tid = self.evaluate_orca_attributes(
            did,
            mid,
            eid,
            configuration=configuration,
            debug_dump_path=out_dir / "featurescript_eval_raw.json",
        )

        stl_dir = out_dir / "stls"
        exported: list[ExportedPart] = []
        for idx, meta in enumerate(parts_meta, start=1):
            pid = str(meta["partId"])
            name = str(meta.get("name") or f"Part_{idx}")
            safe_name = "".join(c if c.isalnum() or c in "-_" else "_" for c in name)
            stl_path = stl_dir / f"{idx:02d}_{safe_name}.stl"
            self.export_part_stl(
                did,
                mid,
                eid,
                pid,
                stl_path,
                configuration=configuration,
                angle_tolerance=angle_tolerance,
                chord_tolerance=chord_tolerance,
            )
            exported.append(
                ExportedPart(
                    part_id=pid,
                    name=name,
                    stl_path=stl_path,
                    orca_config=attrs_by_tid.get(pid, {"subtype": "normal_part"}),
                )
            )
        return mid, exported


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


def decode_fs_map(node: Any) -> dict[str, dict[str, str]]:
    """Decode evaluateFeatureScript result into {transientId: {orca_key: value}}."""
    _parse_extra = globals().get("parse_extra_overrides")
    if _parse_extra is None:
        from threemf_compiler import parse_extra_overrides as _parse_extra

    raw = decode_fs_value(node)
    if not isinstance(raw, dict):
        return {}
    cleaned: dict[str, dict[str, str]] = {}
    for tid, cfg in raw.items():
        if isinstance(cfg, dict):
            flat: dict[str, str] = {}
            for k, v in cfg.items():
                if isinstance(v, bool):
                    flat[str(k)] = "1" if v else "0"
                elif isinstance(v, float) and v.is_integer():
                    flat[str(k)] = str(int(v))
                else:
                    flat[str(k)] = str(v)
            extra_raw = flat.pop("extra_overrides", "")
            if extra_raw.strip():
                flat.update(_parse_extra(extra_raw))
            cleaned[str(tid)] = flat
    return cleaned
