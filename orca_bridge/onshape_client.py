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


EVAL_ORCA_CONFIG_FS = """function(context is Context, queries is map)
{
    var result = {};
    var query = qHasAttribute(
        qAllModifiableSolidBodies(),
        "orca_config"
    );
    var taggedBodies = evaluateQuery(context, query);
    for (var body in taggedBodies)
    {
        var attrs = getAttributes(context, {
            "entities" : body,
            "name" : "orca_config"
        });
        if (size(attrs) > 0)
        {
            // Last applied OrcaPartConfig wins
            result[body.transientId] = attrs[size(attrs) - 1];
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


class OnshapeClient:
    def __init__(
        self,
        access_key: str | None = None,
        secret_key: str | None = None,
        base_url: str = "https://cad.onshape.com",
        timeout_sec: float = 60.0,
    ) -> None:
        self.access_key = access_key or os.getenv("ONSHAPE_ACCESS_KEY", "")
        self.secret_key = secret_key or os.getenv("ONSHAPE_SECRET_KEY", "")
        self.base_url = base_url.rstrip("/")
        self.timeout_sec = timeout_sec

        if not self.access_key or not self.secret_key:
            raise ValueError(
                "Missing ONSHAPE_ACCESS_KEY or ONSHAPE_SECRET_KEY in environment/.env"
            )

        token = base64.b64encode(
            f"{self.access_key}:{self.secret_key}".encode("utf-8")
        ).decode("ascii")
        self._headers = {
            "Authorization": f"Basic {token}",
            "Accept": "application/json",
        }

    def _client(self) -> Any:
        import httpx

        return httpx.Client(
            base_url=self.base_url,
            headers=self._headers,
            timeout=self.timeout_sec,
            follow_redirects=True,
        )

    def lock_microversion(self, did: str, wvm: str, wvmid: str) -> str:
        """Resolve a workspace or version into an immutable microversionId."""
        if wvm == "m":
            return wvmid
        with self._client() as client:
            if wvm == "w":
                resp = client.get(
                    f"/api/v6/documents/d/{did}/w/{wvmid}/currentmicroversion"
                )
            else:
                resp = client.get(f"/api/v6/documents/d/{did}/versions/{wvmid}")
            resp.raise_for_status()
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
        with self._client() as client:
            resp = client.get(
                f"/api/v6/parts/d/{did}/m/{mid}/e/{eid}",
                params=params,
            )
            resp.raise_for_status()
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
    ) -> dict[str, dict[str, str]]:
        """Run inline FeatureScript readback returning {transientId: orca_config}."""
        params: dict[str, str] = {}
        if configuration:
            params["configuration"] = configuration
        payload = {"script": EVAL_ORCA_CONFIG_FS, "queries": []}
        with self._client() as client:
            resp = client.post(
                f"/api/v6/partstudios/d/{did}/m/{mid}/e/{eid}/featurescript",
                params=params,
                json=payload,
            )
            resp.raise_for_status()
            body = resp.json()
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

        with self._client() as client:
            resp = client.get(
                f"/api/v6/parts/d/{did}/m/{mid}/e/{eid}/partid/{encoded_pid}/stl",
                params=params,
                headers={"Accept": "application/octet-stream"},
            )
            resp.raise_for_status()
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
            did, mid, eid, configuration=configuration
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
    """Recursively unwrap Onshape BTFSValue* JSON nodes into plain Python dicts/values."""
    if not isinstance(node, dict):
        return node
    type_name = node.get("typeName")
    if type_name == "BTFSValueMap":
        out: dict[str, Any] = {}
        for entry in node.get("message", {}).get("value", []):
            key = decode_fs_value(entry.get("message", {}).get("key"))
            val = decode_fs_value(entry.get("message", {}).get("value"))
            if key is not None:
                out[str(key)] = val
        return out
    if type_name == "BTFSValueArray":
        return [decode_fs_value(v) for v in node.get("message", {}).get("value", [])]
    if "message" in node and isinstance(node["message"], dict) and "value" in node["message"]:
        return node["message"]["value"]
    return node


def decode_fs_map(node: Any) -> dict[str, dict[str, str]]:
    """Decode evaluateFeatureScript result into {transientId: {orca_key: value}}."""
    raw = decode_fs_value(node)
    if not isinstance(raw, dict):
        return {}
    cleaned: dict[str, dict[str, str]] = {}
    for tid, cfg in raw.items():
        if isinstance(cfg, dict):
            cleaned[str(tid)] = {str(k): str(v) for k, v in cfg.items()}
    return cleaned
