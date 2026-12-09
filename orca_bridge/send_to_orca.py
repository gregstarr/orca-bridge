"""Compile an Onshape Part Studio directly to an Orca .3mf and open it in OrcaSlicer (no slicing).

Can be used either as a shared helper by app.py or standalone from the CLI without
running the FastAPI daemon:

  uv run send_to_orca.py "https://cad.onshape.com/documents/<did>/w/<wid>/e/<eid>"
  uv run send_to_orca.py "https://cad.onshape.com/..." --no-open --out ~/Downloads/part.3mf
"""

from __future__ import annotations

import argparse
from pathlib import Path
import re
import sys
from typing import Any
from urllib.parse import parse_qs, urlparse

from onshape_client import OnshapeClient
from orca_runner import expand_path, open_in_orca_gui
from threemf_compiler import compile_orca_3mf, load_stl_part

BASE_DIR = Path(__file__).resolve().parent
ENV_PATH = BASE_DIR / ".env"
CONFIG_PATH = BASE_DIR / "config.yaml"

ONSHAPE_URL_RE = re.compile(
    r"/documents/([^/]+)/([wvm])/([^/]+)/e/([^/?#]+)"
)


def parse_onshape_url(url: str) -> dict[str, str]:
    """Extract did, wvm, wvmid, eid, and optional configuration from an Onshape Part Studio URL."""
    parsed = urlparse(url.strip())
    match = ONSHAPE_URL_RE.search(parsed.path)
    if not match:
        raise ValueError(
            "Invalid Onshape Part Studio URL. Expected "
            "https://cad.onshape.com/documents/<did>/w/<wid>/e/<eid>"
        )
    qs = parse_qs(parsed.query)
    configuration = (qs.get("configuration") or [""])[0]
    return {
        "did": match.group(1),
        "wvm": match.group(2),
        "wvmid": match.group(3),
        "eid": match.group(4),
        "configuration": configuration,
    }


def compile_onshape_studio_to_3mf(
    *,
    did: str,
    wvm: str,
    wvmid: str,
    eid: str,
    cfg: dict[str, Any],
    configuration: str = "",
    output_path: Path | None = None,
    client: OnshapeClient | None = None,
) -> dict[str, Any]:
    """Lock microversion, export STLs + Orca attributes, and compile compiled.3mf without slicing."""
    cache_root = expand_path(cfg["cache"]["root_dir"])
    onshape = client or OnshapeClient(base_url=cfg["onshape"]["base_url"])

    mid = wvmid if wvm == "m" else onshape.lock_microversion(did, wvm, wvmid)
    job_dir = cache_root / did / eid / mid
    job_dir.mkdir(parents=True, exist_ok=True)

    _, exported_parts = onshape.export_studio_bundle(
        did=did,
        wvm="m",
        wvmid=mid,
        eid=eid,
        out_dir=job_dir,
        configuration=configuration,
        angle_tolerance=float(cfg["onshape"].get("stl_angle_tolerance", 0.08)),
        chord_tolerance=float(cfg["onshape"].get("stl_chord_tolerance", 0.02)),
    )

    mesh_parts = [
        load_stl_part(p.name, p.stl_path, p.orca_config, part_id=p.part_id)
        for p in exported_parts
    ]
    compiled_3mf = output_path.expanduser().resolve() if output_path else (job_dir / "compiled.3mf")
    compile_meta = compile_orca_3mf(
        mesh_parts,
        output_path=compiled_3mf,
        assembly_name="Print_Prep",
        bed_size=(
            float(cfg["build_plate"]["width_mm"]),
            float(cfg["build_plate"]["depth_mm"]),
        ),
    )

    return {
        "microversion_id": mid,
        "job_dir": job_dir,
        "compiled_3mf": compiled_3mf,
        "compile_meta": compile_meta,
        "exported_parts": exported_parts,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Export an Onshape Part Studio to an Orca .3mf and open it in OrcaSlicer without slicing."
    )
    parser.add_argument("url", help="Onshape Part Studio URL")
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Optional custom output .3mf path (defaults to cache_root/<did>/<eid>/<mid>/compiled.3mf)",
    )
    parser.add_argument(
        "--no-open",
        action="store_true",
        help="Compile the .3mf only without launching OrcaSlicer GUI",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=CONFIG_PATH,
        help="Path to config.yaml",
    )
    args = parser.parse_args(argv)

    from dotenv import load_dotenv
    import yaml

    load_dotenv(ENV_PATH, override=True)
    with args.config.open("r", encoding="utf-8") as fh:
        cfg = yaml.safe_load(fh)

    target = parse_onshape_url(args.url)
    res = compile_onshape_studio_to_3mf(
        did=target["did"],
        wvm=target["wvm"],
        wvmid=target["wvmid"],
        eid=target["eid"],
        configuration=target["configuration"],
        cfg=cfg,
        output_path=args.out,
    )

    compiled_3mf: Path = res["compiled_3mf"]
    part_count = res["compile_meta"]["part_count"]
    asm_count = res["compile_meta"].get("assembly_count", 1)
    print(f"Compiled {part_count} part(s) into {asm_count} assembly(ies) -> {compiled_3mf}")

    if not args.no_open:
        open_in_orca_gui(cfg["orca"]["binary"], compiled_3mf)
        print("Opened in OrcaSlicer.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
