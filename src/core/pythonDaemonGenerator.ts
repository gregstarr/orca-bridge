import JSZip from 'jszip';
import { PrintPrepPart } from './orcaSchema';
import { compileOrcaThreeMf } from './threemfCompiler';
import {
  generateBookmarkletCode,
  generateOrcaPartConfigFeatureScript,
  INLINE_EVAL_FEATURESCRIPT,
} from './featurescriptGenerator';

export type HostOS = 'macos' | 'windows' | 'linux';

export interface DaemonSetupConfig {
  os: HostOS;
  port: number;
  orcaBinaryPath: string;
  printerJsonPath: string;
  processJsonPath: string;
  filamentJsonPath: string;
  cacheDir: string;
  bedWidthMm: number;
  bedDepthMm: number;
}

export interface GeneratedRepoFile {
  path: string;
  language: 'python' | 'yaml' | 'toml' | 'html' | 'markdown' | 'text' | 'env';
  summary: string;
  content: string;
}

export const OS_DEFAULTS: Record<HostOS, Omit<DaemonSetupConfig, 'os' | 'port' | 'bedWidthMm' | 'bedDepthMm'>> = {
  macos: {
    orcaBinaryPath: '/Applications/OrcaSlicer.app/Contents/MacOS/OrcaSlicer',
    printerJsonPath: '~/Library/Application Support/OrcaSlicer/user/default/machine/My_Printer.json',
    processJsonPath: '~/Library/Application Support/OrcaSlicer/user/default/process/0.20mm_Standard.json',
    filamentJsonPath: '~/Library/Application Support/OrcaSlicer/user/default/filament/Generic_PETG.json',
    cacheDir: '~/3dp_bridge',
  },
  windows: {
    orcaBinaryPath: 'C:/Program Files/OrcaSlicer/orca-slicer.exe',
    printerJsonPath: 'C:/Users/you/AppData/Roaming/OrcaSlicer/user/default/machine/My_Printer.json',
    processJsonPath: 'C:/Users/you/AppData/Roaming/OrcaSlicer/user/default/process/0.20mm_Standard.json',
    filamentJsonPath: 'C:/Users/you/AppData/Roaming/OrcaSlicer/user/default/filament/Generic_PETG.json',
    cacheDir: '~/3dp_bridge',
  },
  linux: {
    orcaBinaryPath: '/usr/bin/orca-slicer',
    printerJsonPath: '~/.config/OrcaSlicer/user/default/machine/My_Printer.json',
    processJsonPath: '~/.config/OrcaSlicer/user/default/process/0.20mm_Standard.json',
    filamentJsonPath: '~/.config/OrcaSlicer/user/default/filament/Generic_PETG.json',
    cacheDir: '~/3dp_bridge',
  },
};

export function createDefaultDaemonConfig(os: HostOS = 'macos'): DaemonSetupConfig {
  return {
    os,
    port: 8765,
    bedWidthMm: 250,
    bedDepthMm: 250,
    ...OS_DEFAULTS[os],
  };
}

export function generatePythonDaemonFiles(cfg: DaemonSetupConfig): GeneratedRepoFile[] {
  const configYaml = `# OrcaBridge Local Daemon Configuration
server:
  host: "127.0.0.1"
  port: ${cfg.port}

orca:
  binary: "${cfg.orcaBinaryPath}"
  printer_json: "${cfg.printerJsonPath}"
  process_json: "${cfg.processJsonPath}"
  filament_json: "${cfg.filamentJsonPath}"
  arrange: 0

build_plate:
  width_mm: ${cfg.bedWidthMm}
  depth_mm: ${cfg.bedDepthMm}

cache:
  root_dir: "${cfg.cacheDir}"

onshape:
  base_url: "https://cad.onshape.com"
  stl_angle_tolerance: 0.08
  stl_chord_tolerance: 0.02
`;

  const envExample = `# Onshape Personal API Keys (generate at https://dev-portal.onshape.com/keys)
# Copy this file to .env and fill in your credentials. Never commit .env.
ONSHAPE_ACCESS_KEY="YOUR_ONSHAPE_ACCESS_KEY"
ONSHAPE_SECRET_KEY="YOUR_ONSHAPE_SECRET_KEY"
`;

  const pyprojectToml = `[project]
name = "orca-bridge"
version = "0.1.0"
description = "Local FastAPI bridge from Onshape Print_Prep Part Studios to headless Orca Slicer CLI and 3D G-code preview."
readme = "README.md"
requires-python = ">=3.11"
dependencies = [
    "fastapi>=0.115.0",
    "httpx>=0.27.0",
    "python-dotenv>=1.0.1",
    "pyyaml>=6.0.2",
    "uvicorn[standard]>=0.30.0",
]

[dependency-groups]
dev = [
    "pytest>=8.3.0",
]

[tool.uv]
package = false

[tool.pytest.ini_options]
python_files = ["test_*.py"]
`;

  const pythonVersion = `3.11
`;

  const bookmarkletJs = `// Paste this entire single line as the URL of a browser bookmark named "Slice in OrcaBridge":
${generateBookmarkletCode(`http://127.0.0.1:${cfg.port}`)}
`;

  const probeOrcaPy = `"""Milestone 1 Ground-Truth Orca .3mf & CLI Probe.

Usage:
  python3 probe_orca.py inspect path/to/reference.3mf --dump-xml
  python3 probe_orca.py cli-check --orca "${cfg.orcaBinaryPath}"
  python3 probe_orca.py make-sample samples/compiled_reference.3mf
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import subprocess
import sys
import xml.etree.ElementTree as ET
import zipfile


def inspect_3mf(path: Path) -> dict:
    if not path.exists():
        raise FileNotFoundError(f"File not found: {path}")

    with zipfile.ZipFile(path, "r") as zf:
        entries = sorted(zf.namelist())
        model_settings = (
            zf.read("Metadata/model_settings.config").decode("utf-8", errors="replace")
            if "Metadata/model_settings.config" in entries
            else None
        )
        root_model = (
            zf.read("3D/3dmodel.model").decode("utf-8", errors="replace")
            if "3D/3dmodel.model" in entries
            else None
        )
        slice_info = (
            zf.read("Metadata/slice_info.config").decode("utf-8", errors="replace")
            if "Metadata/slice_info.config" in entries
            else None
        )

    parts: list[dict] = []
    if model_settings:
        root = ET.fromstring(model_settings)
        for obj in root.findall("object"):
            obj_id = obj.attrib.get("id", "")
            for part in obj.findall("part"):
                meta = {
                    m.attrib["key"]: m.attrib.get("value", "")
                    for m in part.findall("metadata")
                    if "key" in m.attrib
                }
                parts.append(
                    {
                        "object_id": obj_id,
                        "part_id": part.attrib.get("id", ""),
                        "subtype": part.attrib.get("subtype", ""),
                        "metadata": meta,
                    }
                )

    root_metadata: dict[str, str] = {}
    if root_model:
        try:
            rm_root = ET.fromstring(root_model)
            for child in rm_root:
                if child.tag.endswith("metadata") and "name" in child.attrib:
                    root_metadata[child.attrib["name"]] = (child.text or "").strip()
        except ET.ParseError:
            pass

    return {
        "file": str(path),
        "entry_count": len(entries),
        "entries": entries,
        "root_metadata": root_metadata,
        "parts": parts,
        "has_root_model": root_model is not None,
        "has_model_settings": model_settings is not None,
        "has_slice_info": slice_info is not None,
        "model_settings_xml": model_settings,
        "root_model_xml": root_model,
    }


def check_orca_cli(binary: str) -> dict:
    bin_path = Path(binary).expanduser()
    if not bin_path.exists():
        return {"exists": False, "binary": str(bin_path), "flags": {}}

    proc = subprocess.run(
        [str(bin_path), "--help"],
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )
    help_text = (proc.stdout or "") + "\\n" + (proc.stderr or "")
    expected_flags = [
        "--load-settings",
        "--load-filaments",
        "--arrange",
        "--slice",
        "--export-3mf",
    ]
    return {
        "exists": True,
        "binary": str(bin_path),
        "returncode": proc.returncode,
        "flags": {flag: (flag in help_text) for flag in expected_flags},
    }


def build_reference_sample_3mf(output_path: Path) -> dict:
    """Generate a realistic 3-part Print_Prep sample .3mf (normal + modifier + support_blocker)."""
    import math
    from threemf_compiler import MeshPartInput, compile_orca_3mf

    def box(x0: float, y0: float, z0: float, x1: float, y1: float, z1: float):
        v = [
            (x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
            (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1),
        ]
        f = [
            (0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7),
            (0, 1, 5), (0, 5, 4), (2, 3, 7), (2, 7, 6),
            (0, 4, 7), (0, 7, 3), (1, 2, 6), (1, 6, 5),
        ]
        return v, f

    def cylinder(cx: float, cy: float, z0: float, z1: float, r: float, segs: int = 28):
        v = [(cx, cy, z0), (cx, cy, z1)]
        f = []
        for i in range(segs):
            a = 2.0 * math.pi * i / segs
            v.append((cx + r * math.cos(a), cy + r * math.sin(a), z0))
            v.append((cx + r * math.cos(a), cy + r * math.sin(a), z1))
        for i in range(segs):
            nxt = (i + 1) % segs
            b0, t0 = 2 + 2 * i, 3 + 2 * i
            b1, t1 = 2 + 2 * nxt, 3 + 2 * nxt
            f.extend([(0, b1, b0), (1, t0, t1), (b0, b1, t1), (b0, t1, t0)])
        return v, f

    b_v, b_f = box(-32.0, -20.0, 0.0, 32.0, 20.0, 14.0)
    m_v, m_f = cylinder(16.0, 0.0, 0.0, 14.0, 9.0)
    s_v, s_f = box(-18.0, -10.0, 4.0, -2.0, 10.0, 11.0)

    parts = [
        MeshPartInput(
            name="Main_Sensor_Bracket",
            vertices=b_v,
            faces=b_f,
            orca_config={
                "subtype": "normal_part",
                "wall_loops": "3",
                "sparse_infill_density": "20%",
                "sparse_infill_pattern": "gyroid",
                "top_shell_layers": "4",
                "bottom_shell_layers": "4",
                "enable_support": "1",
            },
        ),
        MeshPartInput(
            name="Bore_Reinforcement",
            vertices=m_v,
            faces=m_f,
            orca_config={
                "subtype": "modifier_part",
                "wall_loops": "6",
                "sparse_infill_density": "100%",
                "sparse_infill_pattern": "rectilinear",
            },
        ),
        MeshPartInput(
            name="Bridge_Cavity_Blocker",
            vertices=s_v,
            faces=s_f,
            orca_config={
                "subtype": "support_blocker",
                "enable_support": "0",
            },
        ),
    ]
    return compile_orca_3mf(parts, output_path=output_path, assembly_name="Print_Prep")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="OrcaBridge Milestone 1 .3mf & CLI Probe")
    sub = parser.add_subparsers(dest="command", required=True)

    p_inspect = sub.add_parser("inspect", help="Inspect a .3mf archive structure & XML")
    p_inspect.add_argument("path", type=Path, help="Path to .3mf or .gcode.3mf file")
    p_inspect.add_argument("--dump-xml", action="store_true", help="Print full model_settings.config")

    p_cli = sub.add_parser("cli-check", help="Check installed orca-slicer CLI flags")
    p_cli.add_argument("--orca", required=True, help="Path to OrcaSlicer binary")

    p_sample = sub.add_parser(
        "make-sample",
        help="Generate a 3-part reference .3mf to test directly in Orca Slicer",
    )
    p_sample.add_argument(
        "output",
        nargs="?",
        type=Path,
        default=Path("samples/compiled_reference.3mf"),
        help="Destination .3mf path",
    )

    args = parser.parse_args(argv)

    if args.command == "inspect":
        report = inspect_3mf(args.path)
        summary = {k: v for k, v in report.items() if not k.endswith("_xml")}
        print(json.dumps(summary, indent=2))
        if args.dump_xml:
            if report["root_model_xml"]:
                print("\\n--- 3D/3dmodel.model ---")
                print(report["root_model_xml"])
            if report["model_settings_xml"]:
                print("\\n--- Metadata/model_settings.config ---")
                print(report["model_settings_xml"])
        return 0

    if args.command == "cli-check":
        res = check_orca_cli(args.orca)
        print(json.dumps(res, indent=2))
        return 0 if res["exists"] and all(res["flags"].values()) else 1

    if args.command == "make-sample":
        meta = build_reference_sample_3mf(args.output)
        print(json.dumps(meta, indent=2))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
`;

  const onshapeClientPy = `"""Onshape REST API client with deterministic microversion locking.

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


EVAL_ORCA_CONFIG_FS = """${INLINE_EVAL_FEATURESCRIPT}"""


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
`;

  const threemfCompilerPy = `"""Pure-Python binary STL reader & multi-part Orca Slicer .3mf OPC compiler.

Zero native/C-extension dependencies: parses binary (and ASCII fallback) millimeter STLs
directly using Python's standard library, deduplicates shared vertices, shifts the entire
assembly uniformly onto Z = 0 centered on the configured build plate, and writes a valid
Orca-native multi-part .3mf archive with Metadata/model_settings.config.
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path
import struct
from typing import Any
from xml.sax.saxutils import escape
import zipfile


ORDERED_ORCA_KEYS = (
    "wall_loops",
    "sparse_infill_density",
    "sparse_infill_pattern",
    "top_shell_layers",
    "bottom_shell_layers",
    "fuzzy_skin",
    "extruder",
    "enable_support",
)

Vertex = tuple[float, float, float]
Triangle = tuple[int, int, int]


@dataclass
class MeshPartInput:
    name: str
    vertices: list[Vertex]
    faces: list[Triangle]
    orca_config: dict[str, Any]


def read_stl_mesh(stl_path: Path) -> tuple[list[Vertex], list[Triangle]]:
    """Load a binary or ASCII STL file into indexed (vertices, faces) lists."""
    data = stl_path.read_bytes()
    if len(data) < 84:
        raise ValueError(f"STL file too small ({len(data)} bytes): {stl_path}")

    tri_count = struct.unpack_from("<I", data, 80)[0]
    expected_binary_len = 84 + tri_count * 50

    if expected_binary_len == len(data):
        return _parse_binary_stl(data, tri_count)

    if data[:5].lower() == b"solid":
        return _parse_ascii_stl(data.decode("utf-8", errors="replace"))

    raise ValueError(
        f"Unrecognized STL layout for {stl_path.name}: size={len(data)}, expected={expected_binary_len}"
    )


def _parse_binary_stl(data: bytes, tri_count: int) -> tuple[list[Vertex], list[Triangle]]:
    vert_index: dict[tuple[int, int, int], int] = {}
    vertices: list[Vertex] = []
    faces: list[Triangle] = []

    offset = 84
    unpack = struct.Struct("<12fH").unpack_from

    for _ in range(tri_count):
        vals = unpack(data, offset)
        offset += 50
        tri: list[int] = []
        for base in (3, 6, 9):
            x, y, z = vals[base], vals[base + 1], vals[base + 2]
            key = (round(x * 10000), round(y * 10000), round(z * 10000))
            idx = vert_index.get(key)
            if idx is None:
                idx = len(vertices)
                vert_index[key] = idx
                vertices.append((float(x), float(y), float(z)))
            tri.append(idx)
        if tri[0] != tri[1] and tri[1] != tri[2] and tri[2] != tri[0]:
            faces.append((tri[0], tri[1], tri[2]))

    return vertices, faces


def _parse_ascii_stl(text: str) -> tuple[list[Vertex], list[Triangle]]:
    vert_index: dict[tuple[int, int, int], int] = {}
    vertices: list[Vertex] = []
    faces: list[Triangle] = []
    cur: list[int] = []

    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("vertex "):
            parts = stripped.split()
            if len(parts) >= 4:
                x, y, z = float(parts[1]), float(parts[2]), float(parts[3])
                key = (round(x * 10000), round(y * 10000), round(z * 10000))
                idx = vert_index.get(key)
                if idx is None:
                    idx = len(vertices)
                    vert_index[key] = idx
                    vertices.append((x, y, z))
                cur.append(idx)
                if len(cur) == 3:
                    if cur[0] != cur[1] and cur[1] != cur[2] and cur[2] != cur[0]:
                        faces.append((cur[0], cur[1], cur[2]))
                    cur = []
    return vertices, faces


def write_binary_stl(dest_path: Path, vertices: list[Vertex], faces: list[Triangle]) -> Path:
    """Write an indexed mesh out as a standard binary STL."""
    header = b"OrcaBridge Binary STL".ljust(80, b" ")
    chunks = [header, struct.pack("<I", len(faces))]
    pack = struct.Struct("<12fH").pack

    for v1_i, v2_i, v3_i in faces:
        a = vertices[v1_i]
        b = vertices[v2_i]
        c = vertices[v3_i]
        ux, uy, uz = b[0] - a[0], b[1] - a[1], b[2] - a[2]
        vx, vy, vz = c[0] - a[0], c[1] - a[1], c[2] - a[2]
        nx = uy * vz - uz * vy
        ny = uz * vx - ux * vz
        nz = ux * vy - uy * vx
        mag = math.sqrt(nx * nx + ny * ny + nz * nz) or 1.0
        chunks.append(
            pack(
                nx / mag,
                ny / mag,
                nz / mag,
                a[0],
                a[1],
                a[2],
                b[0],
                b[1],
                b[2],
                c[0],
                c[1],
                c[2],
                0,
            )
        )

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    dest_path.write_bytes(b"".join(chunks))
    return dest_path


def load_stl_part(name: str, stl_path: Path, orca_config: dict[str, Any]) -> MeshPartInput:
    vertices, faces = read_stl_mesh(stl_path)
    return MeshPartInput(
        name=name,
        vertices=vertices,
        faces=faces,
        orca_config=dict(orca_config or {}),
    )


def _xml_attr(value: str) -> str:
    return escape(value, {'"': "&quot;", "'": "&apos;"})


def _deterministic_uuid(index: int) -> str:
    return f"{index:08x}-61cb-4c03-9d28-80fed5dfa1dc"


def build_model_settings_xml(
    parts: list[MeshPartInput],
    assembly_name: str = "Print_Prep",
    plate_center: tuple[float, float] = (125.0, 125.0),
) -> str:
    assembly_obj_id = len(parts) + 1
    part_blocks: list[str] = []
    for idx, part in enumerate(parts, start=1):
        subtype = str(part.orca_config.get("subtype") or "normal_part")
        meta_lines = [
            f'      <metadata key="name" value="{_xml_attr(part.name)}"/>',
            '      <metadata key="matrix" value="1 0 0 0 0 1 0 0 0 0 1 0 0 0 0 1"/>',
            f'      <metadata key="source_file" value="{_xml_attr(part.name)}.stl"/>',
            f'      <metadata key="source_object_id" value="{idx - 1}"/>',
            '      <metadata key="source_volume_id" value="0"/>',
            '      <metadata key="source_offset_x" value="0"/>',
            '      <metadata key="source_offset_y" value="0"/>',
            '      <metadata key="source_offset_z" value="0"/>',
        ]
        for key in ORDERED_ORCA_KEYS:
            if key in part.orca_config and part.orca_config[key] is not None:
                val = str(part.orca_config[key])
                meta_lines.append(f'      <metadata key="{key}" value="{_xml_attr(val)}"/>')
        meta_lines.append(f'      <mesh_stat face_count="{len(part.faces)}" edges_fixed="0" degenerate_facets="0" facets_removed="0" facets_reversed="0" backwards_edges="0"/>')

        part_blocks.append(
            f'    <part id="{idx}" subtype="{_xml_attr(subtype)}">\\n'
            + "\\n".join(meta_lines)
            + "\\n    </part>"
        )

    cx, cy = plate_center
    total_faces = sum(len(p.faces) for p in parts)
    return "\\n".join(
        [
            '<?xml version="1.0" encoding="UTF-8"?>',
            "<config>",
            f'  <object id="{assembly_obj_id}">',
            f'    <metadata key="name" value="{_xml_attr(assembly_name)}"/>',
            '    <metadata key="extruder" value="1"/>',
            f'    <metadata face_count="{total_faces}"/>',
            *part_blocks,
            "  </object>",
            "  <plate>",
            '    <metadata key="plater_id" value="1"/>',
            f'    <metadata key="plater_name" value="{_xml_attr(assembly_name)}"/>',
            '    <metadata key="locked" value="false"/>',
            "    <model_instance>",
            f'      <metadata key="object_id" value="{assembly_obj_id}"/>',
            '      <metadata key="instance_id" value="0"/>',
            '      <metadata key="identify_id" value="101"/>',
            "    </model_instance>",
            "  </plate>",
            "  <assemble>",
            f'    <assemble_item object_id="{assembly_obj_id}" instance_id="0" transform="1 0 0 0 1 0 0 0 1 {cx:.2f} {cy:.2f} 0" offset="0 0 0"/>',
            "  </assemble>",
            "</config>",
        ]
    )


def compile_orca_3mf(
    parts: list[MeshPartInput],
    output_path: Path,
    assembly_name: str = "Print_Prep",
    bed_size: tuple[float, float] = (250.0, 250.0),
) -> dict[str, Any]:
    """Compile all Print_Prep parts into a single multi-part Orca-compatible .3mf ZIP."""
    if not parts:
        raise ValueError("Cannot compile .3mf with zero solid parts.")

    min_x = min_y = min_z = float("inf")
    max_x = max_y = float("-inf")

    for part in parts:
        if not part.vertices or not part.faces:
            raise ValueError(f"Part '{part.name}' contains empty mesh geometry.")
        for vx, vy, vz in part.vertices:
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

    shift_x = -(min_x + max_x) / 2.0
    shift_y = -(min_y + max_y) / 2.0
    shift_z = -min_z

    plate_center = (bed_size[0] / 2.0, bed_size[1] / 2.0)
    assembly_obj_id = len(parts) + 1

    object_chunks: list[str] = []
    total_triangles = 0

    for idx, part in enumerate(parts, start=1):
        total_triangles += len(part.faces)
        verts_xml = "\\n".join(
            f'          <vertex x="{vx + shift_x:.4f}" y="{vy + shift_y:.4f}" z="{vz + shift_z:.4f}"/>'
            for vx, vy, vz in part.vertices
        )
        tris_xml = "\\n".join(
            f'          <triangle v1="{f0}" v2="{f1}" v3="{f2}"/>'
            for f0, f1, f2 in part.faces
        )
        object_chunks.append(
            "\\n".join(
                [
                    f'    <object id="{idx}" p:UUID="{_deterministic_uuid(idx)}" type="model">',
                    "      <mesh>",
                    "        <vertices>",
                    verts_xml,
                    "        </vertices>",
                    "        <triangles>",
                    tris_xml,
                    "        </triangles>",
                    "      </mesh>",
                    "    </object>",
                ]
            )
        )

    object_model_xml = "\\n".join(
        [
            '<?xml version="1.0" encoding="UTF-8"?>',
            '<model unit="millimeter" xml:lang="en-US" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" xmlns:BambuStudio="http://schemas.bambulab.com/package/2021" xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06" requiredextensions="p">',
            '  <metadata name="BambuStudio:3mfVersion">1</metadata>',
            "  <resources>",
            *object_chunks,
            "  </resources>",
            "  <build/>",
            "</model>",
        ]
    )

    component_refs = "\\n".join(
        f'        <component p:path="/3D/Objects/object_1.model" objectid="{idx}" p:UUID="{_deterministic_uuid(100 + idx)}" transform="1 0 0 0 1 0 0 0 1 0 0 0"/>'
        for idx in range(1, len(parts) + 1)
    )

    root_model_xml = "\\n".join(
        [
            '<?xml version="1.0" encoding="UTF-8"?>',
            '<model unit="millimeter" xml:lang="en-US" xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" xmlns:BambuStudio="http://schemas.bambulab.com/package/2021" xmlns:p="http://schemas.microsoft.com/3dmanufacturing/production/2015/06" requiredextensions="p">',
            '  <metadata name="Application">OrcaSlicer-2.5.3</metadata>',
            '  <metadata name="BambuStudio:3mfVersion">1</metadata>',
            f'  <metadata name="Title">{_xml_attr(assembly_name)}</metadata>',
            "  <resources>",
            f'    <object id="{assembly_obj_id}" p:UUID="{_deterministic_uuid(assembly_obj_id)}" type="model">',
            "      <components>",
            component_refs,
            "      </components>",
            "    </object>",
            "  </resources>",
            f'  <build p:UUID="{_deterministic_uuid(900)}">',
            f'    <item objectid="{assembly_obj_id}" p:UUID="{_deterministic_uuid(901)}" transform="1 0 0 0 1 0 0 0 1 {plate_center[0]:.2f} {plate_center[1]:.2f} 0" printable="1"/>',
            "  </build>",
            "</model>",
        ]
    )

    content_types_xml = """<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
  <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
  <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>
  <Default Extension="config" ContentType="text/xml"/>
</Types>
"""

    root_rels_xml = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Target="/3D/3dmodel.model" Id="rel-1" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>
</Relationships>
"""

    model_rels_xml = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
  <Relationship Target="/3D/Objects/object_1.model" Id="rel-1" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>
</Relationships>
"""

    model_settings_xml = build_model_settings_xml(
        parts, assembly_name=assembly_name, plate_center=plate_center
    )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(output_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types_xml)
        zf.writestr("_rels/.rels", root_rels_xml)
        zf.writestr("3D/3dmodel.model", root_model_xml)
        zf.writestr("3D/_rels/3dmodel.model.rels", model_rels_xml)
        zf.writestr("3D/Objects/object_1.model", object_model_xml)
        zf.writestr("Metadata/model_settings.config", model_settings_xml)

    return {
        "output_path": str(output_path),
        "part_count": len(parts),
        "total_triangles": total_triangles,
        "ground_shift_mm": [
            round(shift_x, 4) + 0.0,
            round(shift_y, 4) + 0.0,
            round(shift_z, 4) + 0.0,
        ],
    }
`;

  const orcaRunnerPy = `"""Headless Orca Slicer CLI execution, stats & DRC extraction, and desktop GUI handoff."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
import subprocess
import sys
from typing import Any
import zipfile


@dataclass
class SliceResult:
    sliced_3mf_path: Path
    gcode_path: Path
    stats: dict[str, Any]
    drc: dict[str, Any]
    stdout: str
    stderr: str


def expand_path(raw: str) -> Path:
    return Path(raw).expanduser().resolve()


def run_headless_slice(
    orca_binary: str,
    printer_json: str,
    process_json: str,
    filament_json: str,
    compiled_3mf: Path,
    output_dir: Path,
    arrange: int = 0,
    timeout_sec: int = 180,
) -> SliceResult:
    """Invoke orca-slicer CLI headlessly and unpack plate_1.gcode + slice_info.config."""
    output_dir.mkdir(parents=True, exist_ok=True)
    sliced_3mf = output_dir / "sliced.gcode.3mf"

    settings_arg = f"{expand_path(printer_json)};{expand_path(process_json)}"
    cmd = [
        str(expand_path(orca_binary)),
        "--load-settings",
        settings_arg,
        "--load-filaments",
        str(expand_path(filament_json)),
        "--arrange",
        str(arrange),
        "--slice",
        "1",
        "--export-3mf",
        str(sliced_3mf),
        str(compiled_3mf),
    ]

    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout_sec,
        check=False,
    )
    if proc.returncode != 0 or not sliced_3mf.exists():
        raise RuntimeError(
            f"Orca CLI failed (code {proc.returncode}): {proc.stderr.strip() or proc.stdout.strip()}"
        )

    gcode_path = output_dir / "plate_1.gcode"
    slice_info_xml = ""

    with zipfile.ZipFile(sliced_3mf, "r") as zf:
        names = zf.namelist()
        gcode_entry = next(
            (n for n in names if re.match(r"^Metadata/plate_\\d+\\.gcode$", n)),
            None,
        )
        if not gcode_entry:
            raise RuntimeError(
                f"No Metadata/plate_*.gcode found inside {sliced_3mf.name}; entries={names}"
            )
        gcode_path.write_bytes(zf.read(gcode_entry))

        if "Metadata/slice_info.config" in names:
            slice_info_xml = zf.read("Metadata/slice_info.config").decode(
                "utf-8", errors="replace"
            )

    gcode_text = gcode_path.read_text(encoding="utf-8", errors="replace")
    stats = parse_slice_stats(slice_info_xml, gcode_text)
    drc = analyze_gcode_drc(gcode_text)

    return SliceResult(
        sliced_3mf_path=sliced_3mf,
        gcode_path=gcode_path,
        stats=stats,
        drc=drc,
        stdout=proc.stdout,
        stderr=proc.stderr,
    )


def parse_slice_stats(slice_info_xml: str, gcode_text: str) -> dict[str, Any]:
    """Extract estimated print time, filament weight/length, and layer count."""
    stats: dict[str, Any] = {
        "estimated_seconds": 0,
        "estimated_time_label": "Unknown",
        "filament_weight_g": 0.0,
        "filament_length_m": 0.0,
        "layer_count": 0,
    }

    if slice_info_xml:
        pred = re.search(r'key="prediction"\\s+value="([0-9.]+)"', slice_info_xml)
        weight = re.search(r'key="weight"\\s+value="([0-9.]+)"', slice_info_xml)
        used_m = re.search(r'used_m="([0-9.]+)"', slice_info_xml)
        if pred:
            secs = int(float(pred.group(1)))
            stats["estimated_seconds"] = secs
            stats["estimated_time_label"] = format_seconds(secs)
        if weight:
            stats["filament_weight_g"] = round(float(weight.group(1)), 2)
        if used_m:
            stats["filament_length_m"] = round(float(used_m.group(1)), 2)

    if stats["estimated_time_label"] == "Unknown":
        m_time = re.search(r";\\s*estimated printing time[^=]*=\\s*(.+)", gcode_text)
        if m_time:
            stats["estimated_time_label"] = m_time.group(1).strip()

    if stats["filament_weight_g"] == 0.0:
        m_g = re.search(r";\\s*filament used \\[g\\]\\s*=\\s*([0-9.]+)", gcode_text)
        if m_g:
            stats["filament_weight_g"] = round(float(m_g.group(1)), 2)

    if stats["filament_length_m"] == 0.0:
        m_mm = re.search(r";\\s*filament used \\[mm\\]\\s*=\\s*([0-9.]+)", gcode_text)
        if m_mm:
            stats["filament_length_m"] = round(float(m_mm.group(1)) / 1000.0, 2)

    m_layers = re.search(r";\\s*total layer number\\s*=\\s*(\\d+)", gcode_text)
    if m_layers:
        stats["layer_count"] = int(m_layers.group(1))
    else:
        stats["layer_count"] = gcode_text.count(";LAYER_CHANGE")

    return stats


def analyze_gcode_drc(gcode_text: str) -> dict[str, Any]:
    """Lightweight Layer-2 G-code check for vanished outer walls, overhangs, and bridges."""
    outer_wall_moves = 0
    overhang_layers: set[int] = set()
    bridge_layers: set[int] = set()
    cur_layer = 0
    cur_type = ""

    for raw in gcode_text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith(";LAYER_CHANGE"):
            cur_layer += 1
        elif line.startswith(";TYPE:"):
            cur_type = line[6:].strip().lower()
        elif line.startswith("G1 ") and " E" in line:
            if "outer wall" in cur_type or "external perimeter" in cur_type:
                outer_wall_moves += 1
            elif "overhang" in cur_type:
                overhang_layers.add(cur_layer)
            elif "bridge" in cur_type:
                bridge_layers.add(cur_layer)

    warnings: list[str] = []
    if outer_wall_moves == 0 and cur_layer > 0:
        warnings.append("No Outer Wall extrusion moves detected (possible vanished thin walls).")
    if len(overhang_layers) > 8:
        warnings.append(
            f"Overhang walls span {len(overhang_layers)} layers; inspect cooling or add modeled supports."
        )

    return {
        "outer_wall_moves": outer_wall_moves,
        "overhang_layer_count": len(overhang_layers),
        "bridge_layer_count": len(bridge_layers),
        "warnings": warnings,
    }


def open_in_orca_gui(orca_binary: str, target_3mf: Path) -> None:
    """Spawn desktop Orca Slicer GUI without blocking the FastAPI event loop."""
    if sys.platform == "darwin" and orca_binary.endswith("OrcaSlicer"):
        app_bundle = Path(orca_binary).parents[2]
        subprocess.Popen(["open", "-a", str(app_bundle), str(target_3mf)])
    else:
        subprocess.Popen([str(expand_path(orca_binary)), str(target_3mf)])


def format_seconds(total_seconds: int) -> str:
    hrs, rem = divmod(max(0, total_seconds), 3600)
    mins, secs = divmod(rem, 60)
    if hrs > 0:
        return f"{hrs}h {mins}m"
    if mins > 0:
        return f"{mins}m {secs}s"
    return f"{secs}s"
`;

  const appPy = `"""OrcaBridge Local FastAPI Daemon (Layer 2 MVP).

Receives Onshape Part Studio triggers from the browser bookmarklet, locks the
active microversion, reads per-body 'orca_config' FeatureScript attributes, exports
millimeter binary STLs, compiles a multi-part Orca .3mf, runs Orca Slicer CLI
headlessly, and serves the local 3D G-code viewer.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
import uuid

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse
from pydantic import BaseModel
import yaml

from onshape_client import OnshapeClient
from orca_runner import expand_path, open_in_orca_gui, run_headless_slice
from threemf_compiler import compile_orca_3mf, load_stl_part

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.yaml"
STATIC_DIR = BASE_DIR / "static"


def load_config() -> dict[str, Any]:
    with CONFIG_PATH.open("r", encoding="utf-8") as fh:
        return yaml.safe_load(fh)


def _allowed_origins() -> set[str]:
    cfg = load_config()
    port = int(cfg["server"].get("port", ${cfg.port}))
    return {
        "https://cad.onshape.com",
        f"http://127.0.0.1:{port}",
        f"http://localhost:{port}",
    }


app = FastAPI(title="OrcaBridge Local Daemon", version="0.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=list(_allowed_origins()),
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.middleware("http")
async def private_network_access_middleware(request: Request, call_next: Any) -> Response:
    """Satisfy Chrome Private Network Access preflight from HTTPS cad.onshape.com -> 127.0.0.1."""
    if request.method == "OPTIONS":
        response = Response(status_code=204)
    else:
        response = await call_next(request)
    response.headers["Access-Control-Allow-Private-Network"] = "true"
    origin = request.headers.get("origin")
    if origin in _allowed_origins():
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
        response.headers["Access-Control-Allow-Headers"] = "Content-Type"
    return response


JOBS: dict[str, dict[str, Any]] = {}


def _job_index_path(cache_root: Path) -> Path:
    return cache_root / "_jobs_index.json"


def _persist_job(cache_root: Path, job: dict[str, Any]) -> None:
    JOBS[job["job_id"]] = job
    idx_path = _job_index_path(cache_root)
    idx_path.parent.mkdir(parents=True, exist_ok=True)
    index: dict[str, str] = {}
    if idx_path.exists():
        try:
            index = json.loads(idx_path.read_text(encoding="utf-8"))
        except Exception:
            index = {}
    index[job["job_id"]] = str(Path(job["job_dir"]) / "job_manifest.json")
    idx_path.write_text(json.dumps(index, indent=2), encoding="utf-8")


def _get_job_or_404(job_id: str) -> dict[str, Any]:
    if job_id in JOBS:
        return JOBS[job_id]
    cfg = load_config()
    idx_path = _job_index_path(expand_path(cfg["cache"]["root_dir"]))
    if idx_path.exists():
        index = json.loads(idx_path.read_text(encoding="utf-8"))
        manifest_path = index.get(job_id)
        if manifest_path and Path(manifest_path).exists():
            job = json.loads(Path(manifest_path).read_text(encoding="utf-8"))
            JOBS[job_id] = job
            return job
    raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")


class SliceRequest(BaseModel):
    did: str
    wvm: str = "w"
    wvmid: str
    eid: str
    configuration: str = ""


@app.get("/api/health")
def health() -> dict[str, Any]:
    cfg = load_config()
    orca_bin = expand_path(cfg["orca"]["binary"])
    return {
        "status": "ok",
        "orca_binary_exists": orca_bin.exists(),
        "orca_binary": str(orca_bin),
        "cache_root": str(expand_path(cfg["cache"]["root_dir"])),
    }


@app.post("/api/slice")
def trigger_slice(req: SliceRequest) -> dict[str, Any]:
    cfg = load_config()
    cache_root = expand_path(cfg["cache"]["root_dir"])
    job_id = uuid.uuid4().hex[:10]

    try:
        client = OnshapeClient(base_url=cfg["onshape"]["base_url"])
        mid = client.lock_microversion(req.did, req.wvm, req.wvmid)
        job_dir = cache_root / req.did / req.eid / mid
        job_dir.mkdir(parents=True, exist_ok=True)

        _, exported_parts = client.export_studio_bundle(
            did=req.did,
            wvm="m",
            wvmid=mid,
            eid=req.eid,
            out_dir=job_dir,
            configuration=req.configuration,
            angle_tolerance=float(cfg["onshape"].get("stl_angle_tolerance", 0.08)),
            chord_tolerance=float(cfg["onshape"].get("stl_chord_tolerance", 0.02)),
        )

        mesh_parts = [
            load_stl_part(p.name, p.stl_path, p.orca_config) for p in exported_parts
        ]
        compiled_3mf = job_dir / "compiled.3mf"
        compile_meta = compile_orca_3mf(
            mesh_parts,
            output_path=compiled_3mf,
            assembly_name="Print_Prep",
            bed_size=(
                float(cfg["build_plate"]["width_mm"]),
                float(cfg["build_plate"]["depth_mm"]),
            ),
        )

        slice_res = run_headless_slice(
            orca_binary=cfg["orca"]["binary"],
            printer_json=cfg["orca"]["printer_json"],
            process_json=cfg["orca"]["process_json"],
            filament_json=cfg["orca"]["filament_json"],
            compiled_3mf=compiled_3mf,
            output_dir=job_dir,
            arrange=int(cfg["orca"].get("arrange", 0)),
        )
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    job_record: dict[str, Any] = {
        "job_id": job_id,
        "source": req.model_dump(),
        "microversion_id": mid,
        "job_dir": str(job_dir),
        "compiled_3mf": str(compiled_3mf),
        "sliced_3mf": str(slice_res.sliced_3mf_path),
        "gcode_path": str(slice_res.gcode_path),
        "compile_meta": compile_meta,
        "stats": slice_res.stats,
        "drc": slice_res.drc,
        "parts": [
            {
                "part_id": p.part_id,
                "name": p.name,
                "orca_config": p.orca_config,
            }
            for p in exported_parts
        ],
    }
    (job_dir / "job_manifest.json").write_text(
        json.dumps(job_record, indent=2), encoding="utf-8"
    )
    _persist_job(cache_root, job_record)
    return {
        "job_id": job_id,
        "microversion_id": mid,
        "stats": slice_res.stats,
        "drc": slice_res.drc,
    }


@app.get("/api/job/{job_id}")
def get_job(job_id: str) -> dict[str, Any]:
    return _get_job_or_404(job_id)


@app.get("/api/job/{job_id}/gcode")
def get_job_gcode(job_id: str) -> PlainTextResponse:
    job = _get_job_or_404(job_id)
    gcode_path = Path(job["gcode_path"])
    if not gcode_path.exists():
        raise HTTPException(status_code=404, detail="G-code artifact missing")
    return PlainTextResponse(gcode_path.read_text(encoding="utf-8", errors="replace"))


@app.post("/api/open-orca/{job_id}")
def open_orca(job_id: str) -> dict[str, str]:
    job = _get_job_or_404(job_id)
    cfg = load_config()
    open_in_orca_gui(cfg["orca"]["binary"], Path(job["compiled_3mf"]))
    return {"status": "launched", "file": job["compiled_3mf"]}


@app.post("/api/reslice/{job_id}")
def reslice_latest(job_id: str) -> dict[str, Any]:
    job = _get_job_or_404(job_id)
    return trigger_slice(SliceRequest(**job["source"]))


@app.get("/viewer/{job_id}", response_class=HTMLResponse)
def viewer_page(job_id: str) -> FileResponse:
    viewer_file = STATIC_DIR / "viewer.html"
    if not viewer_file.exists():
        raise HTTPException(status_code=500, detail="static/viewer.html missing")
    return FileResponse(viewer_file)


if __name__ == "__main__":
    import uvicorn

    cfg = load_config()
    uvicorn.run(
        "app:app",
        host=cfg["server"]["host"],
        port=int(cfg["server"]["port"]),
        reload=False,
    )
`;

  const viewerHtml = `<!doctype html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>OrcaBridge Local G-Code Viewer</title>
  <style>
    * { box-sizing: border-box; margin: 0; padding: 0; }
    body {
      font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
      background: #0f172a;
      color: #f8fafc;
      height: 100vh;
      display: grid;
      grid-template-columns: 1fr 350px;
      overflow: hidden;
    }
    #viewport { position: relative; width: 100%; height: 100%; background: #11161d; }
    canvas { width: 100%; height: 100%; display: block; }
    #hud {
      position: absolute;
      top: 14px;
      left: 14px;
      background: rgba(15, 23, 42, 0.92);
      border: 1px solid #334155;
      border-radius: 8px;
      padding: 8px 12px;
      font-size: 12px;
      font-family: ui-monospace, SFMono-Regular, monospace;
      color: #e2e8f0;
    }
    aside {
      background: #0b1120;
      border-left: 1px solid #1e293b;
      padding: 20px;
      overflow-y: auto;
      display: flex;
      flex-direction: column;
      gap: 18px;
    }
    h1 { font-size: 16px; font-weight: 600; letter-spacing: -0.01em; }
    h2 { font-size: 11px; text-transform: uppercase; letter-spacing: 0.06em; color: #94a3b8; margin-bottom: 8px; }
    .meta { font-size: 12px; color: #94a3b8; font-family: ui-monospace, SFMono-Regular, monospace; }
    .stats-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 10px; }
    .stat { background: #111827; border: 1px solid #1e293b; border-radius: 8px; padding: 10px; }
    .stat-label { font-size: 11px; color: #94a3b8; }
    .stat-val { font-size: 16px; font-weight: 600; font-family: ui-monospace, monospace; margin-top: 2px; }
    .control { display: flex; flex-direction: column; gap: 6px; font-size: 13px; }
    input[type="range"] { width: 100%; accent-color: #f97316; }
    .row { display: flex; justify-content: space-between; align-items: center; gap: 8px; }
    .actions { display: flex; flex-direction: column; gap: 8px; }
    button {
      padding: 10px 14px;
      border-radius: 8px;
      border: 1px solid #334155;
      background: #1e293b;
      color: #f8fafc;
      font-size: 13px;
      font-weight: 500;
      cursor: pointer;
    }
    button.primary { background: #ea580c; border-color: #ea580c; }
    button:hover { opacity: 0.92; }
    table { width: 100%; border-collapse: collapse; font-size: 12px; }
    th, td { text-align: left; padding: 6px 4px; border-bottom: 1px solid #1e293b; vertical-align: top; }
    th { color: #94a3b8; font-weight: 500; }
    code { font-family: ui-monospace, monospace; font-size: 11px; color: #cbd5e1; }
    .warn {
      background: rgba(217, 119, 6, 0.14);
      border: 1px solid rgba(217, 119, 6, 0.45);
      border-radius: 8px;
      padding: 8px 10px;
      font-size: 12px;
      color: #fde68a;
    }
  </style>
</head>
<body>
  <div id="viewport">
    <canvas id="gcode-canvas"></canvas>
    <div id="hud">Loading slice...</div>
  </div>
  <aside>
    <div>
      <h1>OrcaBridge Preview</h1>
      <div id="job-meta" class="meta">Loading job...</div>
    </div>

    <div class="stats-grid">
      <div class="stat"><div class="stat-label">Print Time</div><div id="stat-time" class="stat-val">--</div></div>
      <div class="stat"><div class="stat-label">Filament</div><div id="stat-weight" class="stat-val">--</div></div>
      <div class="stat"><div class="stat-label">Layers</div><div id="stat-layers" class="stat-val">--</div></div>
      <div class="stat"><div class="stat-label">Length</div><div id="stat-len" class="stat-val">--</div></div>
    </div>

    <div id="drc-box"></div>

    <div class="control">
      <div class="row"><label for="max-layer">Max Layer</label><span id="max-layer-val" class="meta">1</span></div>
      <input id="max-layer" type="range" min="1" max="1" value="1" />
      <div class="row"><label for="min-layer">Min Layer</label><span id="min-layer-val" class="meta">1</span></div>
      <input id="min-layer" type="range" min="1" max="1" value="1" />
      <label class="row" style="margin-top:6px;">
        <span>Show Travel Moves</span>
        <input id="toggle-travel" type="checkbox" />
      </label>
      <label class="row">
        <span>Render Extrusion Volume</span>
        <input id="toggle-extrusion" type="checkbox" checked />
      </label>
    </div>

    <div class="actions">
      <button id="btn-open-orca" class="primary">Open in Orca Slicer</button>
      <button id="btn-reslice">Re-Slice Latest Microversion</button>
    </div>

    <div>
      <h2>Applied Onshape Overrides</h2>
      <table>
        <thead><tr><th>Part</th><th>Subtype / Overrides</th></tr></thead>
        <tbody id="parts-body"></tbody>
      </table>
    </div>
  </aside>

  <script type="module">
    import * as GCodePreview from 'https://esm.sh/gcode-preview@2.18.0';

    const jobId = location.pathname.split('/').filter(Boolean).pop();
    const canvas = document.getElementById('gcode-canvas');
    const preview = GCodePreview.init({
      canvas,
      buildVolume: { x: ${cfg.bedWidthMm}, y: ${cfg.bedDepthMm}, z: 250 },
      renderTravel: false,
      renderExtrusion: true,
      lineWidth: 0.45,
      lineHeight: 0.2,
    });

    async function loadJob() {
      const [jobRes, gcodeRes] = await Promise.all([
        fetch('/api/job/' + jobId),
        fetch('/api/job/' + jobId + '/gcode'),
      ]);
      const job = await jobRes.json();
      const gcode = await gcodeRes.text();

      document.getElementById('job-meta').textContent =
        'Job ' + job.job_id + ' · mid ' + job.microversion_id.slice(0, 10);
      document.getElementById('stat-time').textContent = job.stats.estimated_time_label;
      document.getElementById('stat-weight').textContent = job.stats.filament_weight_g + ' g';
      document.getElementById('stat-layers').textContent = String(job.stats.layer_count);
      document.getElementById('stat-len').textContent = job.stats.filament_length_m + ' m';

      const drcBox = document.getElementById('drc-box');
      drcBox.replaceChildren();
      if (job.drc && Array.isArray(job.drc.warnings) && job.drc.warnings.length > 0) {
        for (const w of job.drc.warnings) {
          const div = document.createElement('div');
          div.className = 'warn';
          div.textContent = String(w);
          drcBox.appendChild(div);
        }
      }

      const tbody = document.getElementById('parts-body');
      tbody.replaceChildren();
      for (const p of job.parts || []) {
        const tr = document.createElement('tr');
        const tdName = document.createElement('td');
        tdName.textContent = String(p.name ?? '');
        const tdCfg = document.createElement('td');
        const code = document.createElement('code');
        code.textContent = Object.entries(p.orca_config || {})
          .map(([k, v]) => k + '=' + v)
          .join(', ');
        tdCfg.appendChild(code);
        tr.append(tdName, tdCfg);
        tbody.appendChild(tr);
      }

      preview.processGCode(gcode);
      const total = Math.max(1, preview.layers.length);
      const maxSlider = document.getElementById('max-layer');
      const minSlider = document.getElementById('min-layer');
      maxSlider.max = String(total);
      maxSlider.value = String(total);
      minSlider.max = String(total);
      minSlider.value = '1';

      const rerender = () => {
        const start = Math.min(Number(minSlider.value), Number(maxSlider.value));
        const end = Math.max(Number(minSlider.value), Number(maxSlider.value));
        document.getElementById('min-layer-val').textContent = String(start);
        document.getElementById('max-layer-val').textContent = String(end);
        document.getElementById('hud').textContent = 'Layers ' + start + '–' + end + ' / ' + total;
        preview.startLayer = start;
        preview.endLayer = end;
        preview.renderTravel = document.getElementById('toggle-travel').checked;
        preview.renderExtrusion = document.getElementById('toggle-extrusion').checked;
        preview.render();
      };

      maxSlider.addEventListener('input', rerender);
      minSlider.addEventListener('input', rerender);
      document.getElementById('toggle-travel').addEventListener('change', rerender);
      document.getElementById('toggle-extrusion').addEventListener('change', rerender);
      rerender();
    }

    document.getElementById('btn-open-orca').addEventListener('click', async () => {
      await fetch('/api/open-orca/' + jobId, { method: 'POST' });
    });

    document.getElementById('btn-reslice').addEventListener('click', async () => {
      const btn = document.getElementById('btn-reslice');
      btn.textContent = 'Re-slicing...';
      btn.disabled = true;
      try {
        const res = await fetch('/api/reslice/' + jobId, { method: 'POST' });
        const next = await res.json();
        if (next.job_id) location.href = '/viewer/' + next.job_id;
      } finally {
        btn.textContent = 'Re-Slice Latest Microversion';
        btn.disabled = false;
      }
    });

    loadJob();
  </script>
</body>
</html>
`;

  const testBridgePy = `"""Offline stdlib unit tests for OrcaBridge MVP (unittest & pytest compatible).

Run with:
  python3 -m unittest test_bridge.py -v
"""

from __future__ import annotations

import math
from pathlib import Path
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile

from onshape_client import decode_fs_map
from orca_runner import analyze_gcode_drc, format_seconds, parse_slice_stats
from probe_orca import inspect_3mf
from threemf_compiler import (
    MeshPartInput,
    build_model_settings_xml,
    compile_orca_3mf,
    load_stl_part,
    read_stl_mesh,
    write_binary_stl,
)


def make_box_mesh(
    x0: float, y0: float, z0: float, x1: float, y1: float, z1: float
) -> tuple[list[tuple[float, float, float]], list[tuple[int, int, int]]]:
    verts = [
        (x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
        (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1),
    ]
    faces = [
        (0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7),
        (0, 1, 5), (0, 5, 4), (2, 3, 7), (2, 7, 6),
        (0, 4, 7), (0, 7, 3), (1, 2, 6), (1, 6, 5),
    ]
    return verts, faces


def make_cylinder_mesh(
    cx: float, cy: float, z0: float, z1: float, radius: float, segments: int = 24
) -> tuple[list[tuple[float, float, float]], list[tuple[int, int, int]]]:
    verts: list[tuple[float, float, float]] = [(cx, cy, z0), (cx, cy, z1)]
    faces: list[tuple[int, int, int]] = []
    for i in range(segments):
        theta = (2.0 * math.pi * i) / segments
        x = cx + radius * math.cos(theta)
        y = cy + radius * math.sin(theta)
        verts.append((x, y, z0))
        verts.append((x, y, z1))
    for i in range(segments):
        nxt = (i + 1) % segments
        b0, t0 = 2 + 2 * i, 3 + 2 * i
        b1, t1 = 2 + 2 * nxt, 3 + 2 * nxt
        faces.extend([(0, b1, b0), (1, t0, t1), (b0, b1, t1), (b0, t1, t0)])
    return verts, faces


class TestOrcaBridgeMVP(unittest.TestCase):
    def test_binary_stl_roundtrip_and_vertex_deduplication(self) -> None:
        verts, faces = make_box_mesh(-10.0, -5.0, 12.0, 30.0, 25.0, 22.0)
        with tempfile.TemporaryDirectory() as tmp:
            stl_path = Path(tmp) / "bracket.stl"
            write_binary_stl(stl_path, verts, faces)
            self.assertEqual(stl_path.stat().st_size, 84 + 12 * 50)
            loaded_verts, loaded_faces = read_stl_mesh(stl_path)
            self.assertEqual(len(loaded_verts), 8)
            self.assertEqual(len(loaded_faces), 12)

    def test_compile_orca_3mf_grounds_uniformly_and_validates_xml(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            bracket_stl = tmp_dir / "01_Main_Sensor_Bracket.stl"
            write_binary_stl(bracket_stl, *make_box_mesh(20.0, 10.0, 12.0, 80.0, 50.0, 26.0))
            modifier_stl = tmp_dir / "02_Bore_Reinforcement.stl"
            write_binary_stl(modifier_stl, *make_cylinder_mesh(65.0, 30.0, 12.0, 26.0, 8.0, 20))
            blocker_stl = tmp_dir / "03_Bridge_Cavity_Blocker.stl"
            write_binary_stl(blocker_stl, *make_box_mesh(32.0, 20.0, 16.0, 48.0, 40.0, 22.0))

            parts = [
                load_stl_part(
                    "Main_Sensor_Bracket",
                    bracket_stl,
                    {"subtype": "normal_part", "wall_loops": "3", "sparse_infill_density": "20%"},
                ),
                load_stl_part(
                    "Bore_Reinforcement",
                    modifier_stl,
                    {"subtype": "modifier_part", "wall_loops": "6", "sparse_infill_density": "100%"},
                ),
                load_stl_part(
                    "Bridge_Cavity_Blocker",
                    blocker_stl,
                    {"subtype": "support_blocker", "enable_support": "0"},
                ),
            ]
            out_3mf = tmp_dir / "compiled.3mf"
            meta = compile_orca_3mf(parts, output_path=out_3mf, bed_size=(250.0, 250.0))
            self.assertEqual(meta["part_count"], 3)
            self.assertEqual(meta["ground_shift_mm"], [-50.0, -30.0, -12.0])

            with zipfile.ZipFile(out_3mf, "r") as zf:
                for entry in zf.namelist():
                    ET.fromstring(zf.read(entry))

            report = inspect_3mf(out_3mf)
            self.assertEqual(report["entry_count"], 6)
            self.assertEqual(report["parts"][1]["subtype"], "modifier_part")
            self.assertEqual(report["parts"][1]["metadata"]["sparse_infill_density"], "100%")

    def test_decode_fs_map_unwraps_onshape_btfs_payload(self) -> None:
        sample = {
            "typeName": "BTFSValueMap",
            "message": {
                "value": [
                    {
                        "typeName": "BTFSValueMapEntry",
                        "message": {
                            "key": {"typeName": "BTFSValueString", "message": {"value": "JHD"}},
                            "value": {
                                "typeName": "BTFSValueMap",
                                "message": {
                                    "value": [
                                        {
                                            "typeName": "BTFSValueMapEntry",
                                            "message": {
                                                "key": {"typeName": "BTFSValueString", "message": {"value": "subtype"}},
                                                "value": {"typeName": "BTFSValueString", "message": {"value": "modifier_part"}},
                                            },
                                        }
                                    ]
                                },
                            },
                        },
                    }
                ]
            },
        }
        self.assertEqual(decode_fs_map(sample), {"JHD": {"subtype": "modifier_part"}})

    def test_parse_slice_stats_and_drc_checks(self) -> None:
        xml = '<config><plate><metadata key="prediction" value="2538"/><metadata key="weight" value="20.93"/><filament used_m="6.84"/></plate></config>'
        gcode = "; total layer number = 3\\n;LAYER_CHANGE\\n;TYPE:Outer wall\\nG1 X10 Y10 E0.5\\n"
        stats = parse_slice_stats(xml, gcode)
        self.assertEqual(stats["estimated_time_label"], "42m 18s")
        self.assertEqual(format_seconds(3725), "1h 2m")
        self.assertEqual(analyze_gcode_drc(gcode)["outer_wall_moves"], 1)

    def test_build_model_settings_escapes_xml_special_chars(self) -> None:
        xml_str = build_model_settings_xml(
            [
                MeshPartInput(
                    name='Bracket <M3> & "Pin"',
                    vertices=[(0.0, 0.0, 0.0)],
                    faces=[(0, 0, 0)],
                    orca_config={"subtype": "normal_part", "wall_loops": "4"},
                )
            ]
        )
        root = ET.fromstring(xml_str)
        part = root.find("object/part")
        self.assertIsNotNone(part)


if __name__ == "__main__":
    unittest.main()
`;

  const readmeMd = `# OrcaBridge MVP (Layers 1 & 2)

Zero-friction bridge from an Onshape \`Print_Prep\` Part Studio to headless Orca Slicer CLI and a local 3D G-code viewer.

## Quick Start (Managed with \`uv\`)

1. **Sync dependencies and run the offline test suite:**
   \`\`\`bash
   cd orca_bridge
   uv sync
   uv run pytest -v
   # (Or with zero installs: python3 -m unittest test_bridge.py -v)
   \`\`\`

2. **Verify Milestone 1 (Ground-Truth \`.3mf\` & CLI Probe):**
   - Open \`samples/compiled_reference.3mf\` in Orca Slicer GUI and verify all 3 bodies (\`normal_part\`, \`modifier_part\`, \`support_blocker\`) load locked together with overrides intact.
   - Inspect any Orca-exported \`.3mf\` or check your local CLI flags:
     \`\`\`bash
     uv run probe_orca.py inspect samples/compiled_reference.3mf --dump-xml
     uv run probe_orca.py cli-check --orca "${cfg.orcaBinaryPath}"
     \`\`\`

3. **Install Milestone 2 (Onshape FeatureScript):**
   In Onshape, create a Feature Studio named \`OrcaPartConfig\`, paste \`../featurescript/OrcaPartConfig.fs\`, commit a named version, and add **Orca Part Config** to your toolbar.

4. **Configure credentials & Orca profile paths:**
   \`\`\`bash
   cp .env.example .env
   # Add ONSHAPE_ACCESS_KEY and ONSHAPE_SECRET_KEY in .env
   # Verify binary and profile JSON paths in config.yaml
   \`\`\`

5. **Launch the local daemon:**
   \`\`\`bash
   uv run app.py
   \`\`\`
   Verify health at \`http://127.0.0.1:${cfg.port}/api/health\`, install the bookmarklet from \`bookmarklet.js\`, and click it from your Onshape \`Print_Prep\` Part Studio tab.
`;

  return [
    { path: 'orca_bridge/pyproject.toml', language: 'toml', summary: 'uv project manifest with FastAPI/httpx dependencies & pytest dev group', content: pyprojectToml },
    { path: 'orca_bridge/.python-version', language: 'text', summary: 'Pinned Python version (3.11) for uv', content: pythonVersion },
    { path: 'orca_bridge/app.py', language: 'python', summary: 'FastAPI daemon with CORS, PNA headers, persistent job manifest & viewer routes', content: appPy },
    { path: 'orca_bridge/onshape_client.py', language: 'python', summary: 'Microversion locking, FeatureScript attribute readback & binary STL export', content: onshapeClientPy },
    { path: 'orca_bridge/threemf_compiler.py', language: 'python', summary: 'Pure-Python binary STL parser & multi-part Orca .3mf OPC compiler', content: threemfCompilerPy },
    { path: 'orca_bridge/orca_runner.py', language: 'python', summary: 'Headless orca-slicer CLI wrapper, stats/DRC analyzer & GUI launcher', content: orcaRunnerPy },
    { path: 'orca_bridge/probe_orca.py', language: 'python', summary: 'Milestone 1 .3mf XML inspector, CLI flag checker & reference .3mf generator', content: probeOrcaPy },
    { path: 'orca_bridge/config.yaml', language: 'yaml', summary: 'Local binary, profile JSONs, bed size & cache paths', content: configYaml },
    { path: 'orca_bridge/static/viewer.html', language: 'html', summary: 'Zero-build local 3D G-code viewer with DRC warnings served by FastAPI', content: viewerHtml },
    { path: 'orca_bridge/bookmarklet.js', language: 'text', summary: 'One-click browser bookmarklet for cad.onshape.com', content: bookmarkletJs },
    { path: 'orca_bridge/test_bridge.py', language: 'python', summary: 'Zero-dependency unittest/pytest suite for STL, .3mf, BTFS & DRC', content: testBridgePy },
    { path: 'orca_bridge/.env.example', language: 'env', summary: 'Onshape Personal API key template', content: envExample },
    { path: 'orca_bridge/README.md', language: 'markdown', summary: 'Milestone 1–5 setup and uv quick-start checklist', content: readmeMd },
  ];
}

export async function buildMvpZipBundle(
  cfg: DaemonSetupConfig,
  parts: PrintPrepPart[],
): Promise<Blob> {
  const zip = new JSZip();
  const repoFiles = generatePythonDaemonFiles(cfg);
  for (const f of repoFiles) {
    zip.file(f.path, f.content);
  }

  zip.file('featurescript/OrcaPartConfig.fs', generateOrcaPartConfigFeatureScript());

  const compiled3mf = await compileOrcaThreeMf(parts, {
    assemblyName: 'Print_Prep',
    bedSize: [cfg.bedWidthMm, cfg.bedDepthMm],
  });
  zip.file('orca_bridge/samples/compiled_reference.3mf', compiled3mf.bytes);

  return zip.generateAsync({ type: 'blob', compression: 'DEFLATE' });
}
