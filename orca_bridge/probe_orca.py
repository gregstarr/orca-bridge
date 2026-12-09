"""Milestone 1 Ground-Truth Orca .3mf & CLI Probe.

Usage:
  python3 probe_orca.py inspect path/to/reference.3mf
  python3 probe_orca.py cli-check --orca "/Applications/OrcaSlicer.app/Contents/MacOS/OrcaSlicer"
  python3 probe_orca.py slice-test --config config.yaml --input samples/compiled_reference.3mf

Inspects a .3mf saved from your installed Orca Slicer version and prints the exact
archive tree, 3D/3dmodel.model structure, and Metadata/model_settings.config XML so
any version-specific XML or CLI flag differences can be confirmed immediately.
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

    objects: list[dict] = []
    parts: list[dict] = []
    if model_settings:
        root = ET.fromstring(model_settings)
        for obj in root.findall("object"):
            obj_id = obj.attrib.get("id", "")
            obj_meta = {
                m.attrib["key"]: m.attrib.get("value", "")
                for m in obj.findall("metadata")
                if "key" in m.attrib
            }
            objects.append({"object_id": obj_id, "metadata": obj_meta})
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
        "objects": objects,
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
    help_text = (proc.stdout or "") + "\n" + (proc.stderr or "")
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
    p_inspect.add_argument("--dump-xml", action="store_true", help="Print 3dmodel.model and model_settings.config")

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
                print("\n--- 3D/3dmodel.model ---")
                print(report["root_model_xml"])
            if report["model_settings_xml"]:
                print("\n--- Metadata/model_settings.config ---")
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
