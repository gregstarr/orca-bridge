"""Compile an Onshape Part Studio directly to an Orca .3mf and open it in OrcaSlicer (no slicing).

Can be used either as a shared helper by app.py or standalone from the CLI without
running the FastAPI daemon:

  uv run send_to_orca.py "https://cad.onshape.com/documents/<did>/w/<wid>/e/<eid>"
  uv run send_to_orca.py "https://cad.onshape.com/..." --no-open --out ~/Downloads/part.3mf
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
from typing import Any
from urllib.parse import parse_qs, urlparse

from onshape_client import (
    ExportedPart,
    OnshapeClient,
    validate_onshape_id,
    validate_onshape_target,
)
from orca_runner import expand_path, open_in_orca_gui
from threemf_compiler import compile_orca_3mf, detect_active_orca_presets, load_stl_part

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
    did, wvm, wvmid, eid = validate_onshape_target(
        match.group(1),
        match.group(2),
        match.group(3),
        match.group(4),
    )
    qs = parse_qs(parsed.query)
    configuration = (qs.get("configuration") or [""])[0]
    return {
        "did": did,
        "wvm": wvm,
        "wvmid": wvmid,
        "eid": eid,
        "configuration": configuration,
    }


def _read_preset_name_from_json(raw_path: Any) -> str:
    """Read a preset's 'name' field from an OrcaSlicer JSON preset file, falling back to stem."""
    text_path = str(raw_path or "").strip()
    if not text_path:
        return ""
    path = expand_path(text_path)
    try:
        if path.is_file():
            data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
            if isinstance(data, dict):
                name = str(data.get("name") or "").strip()
                if name:
                    return name
    except Exception:
        pass
    return path.stem.strip()


def _resolve_project_presets(cfg: dict[str, Any]) -> dict[str, Any]:
    """Resolve active OrcaSlicer preset IDs from config.yaml preset paths or OrcaSlicer.conf."""
    detected = detect_active_orca_presets()
    orca_cfg = cfg.get("orca") if isinstance(cfg.get("orca"), dict) else {}
    printer_id = _read_preset_name_from_json(orca_cfg.get("printer_json")) or str(
        detected.get("printer_settings_id") or ""
    )
    process_id = _read_preset_name_from_json(orca_cfg.get("process_json")) or str(
        detected.get("print_settings_id") or ""
    )
    fil_from_cfg = _read_preset_name_from_json(orca_cfg.get("filament_json"))
    filaments: list[str] = []
    if fil_from_cfg:
        filaments = [fil_from_cfg]
    elif isinstance(detected.get("filament_settings_id"), list):
        filaments = [str(f) for f in detected["filament_settings_id"] if str(f or "").strip()]

    out: dict[str, Any] = {}
    if printer_id:
        out["printer_settings_id"] = printer_id
    if process_id:
        out["print_settings_id"] = process_id
    if filaments:
        out["filament_settings_id"] = filaments
    return out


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
    reuse_cache: bool = True,
    force: bool = False,
    previous_mid: str | None = None,
) -> dict[str, Any]:
    """Lock microversion, check content-addressed cache, export STLs + attributes, and compile .3mf."""
    did, wvm, wvmid, eid = validate_onshape_target(did, wvm, wvmid, eid)

    cache_root = expand_path(cfg["cache"]["root_dir"])
    angle_tol = float(cfg["onshape"].get("stl_angle_tolerance", 0.08))
    chord_tol = float(cfg["onshape"].get("stl_chord_tolerance", 0.02))
    bed_w = float(cfg["build_plate"]["width_mm"])
    bed_d = float(cfg["build_plate"]["depth_mm"])
    project_presets = _resolve_project_presets(cfg)
    presets_sig = json.dumps(project_presets, sort_keys=True) if project_presets else ""

    cache_sig = f"v5|{configuration}|{angle_tol}|{chord_tol}|{bed_w}x{bed_d}|{presets_sig}"
    cache_key = hashlib.sha256(cache_sig.encode("utf-8")).hexdigest()[:12]

    owned_client = client is None
    onshape = client or OnshapeClient(base_url=cfg["onshape"]["base_url"])

    try:
        calls_before = getattr(onshape, "api_call_count", None)
        mid = wvmid if wvm == "m" else onshape.lock_microversion(did, wvm, wvmid)
        mid = validate_onshape_id(mid, "microversionId")

        if calls_before is not None:
            lock_calls = max(0, getattr(onshape, "api_call_count", 0) - calls_before)
        else:
            lock_calls = 0 if wvm == "m" else 1

        job_dir = cache_root / did / eid / f"{mid}_{cache_key}"
        cached_3mf = job_dir / "compiled.3mf"
        cache_meta_path = job_dir / "compile_cache.json"
        compiled_3mf = output_path.expanduser().resolve() if output_path else cached_3mf

        if reuse_cache and not force and cached_3mf.exists() and cache_meta_path.exists():
            try:
                cache_data = json.loads(cache_meta_path.read_text(encoding="utf-8"))
                compile_meta = dict(cache_data["compile_meta"])
                cached_parts = [
                    ExportedPart(
                        part_id=str(p.get("part_id", "")),
                        name=str(p.get("name", "")),
                        stl_path=Path(str(p.get("stl_path", ""))),
                        orca_config=dict(p.get("orca_config") or {}),
                    )
                    for p in (cache_data.get("parts") or [])
                ]
                if compiled_3mf != cached_3mf:
                    compiled_3mf.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(cached_3mf, compiled_3mf)
                compile_meta["output_path"] = str(compiled_3mf)
                unchanged = (previous_mid == mid) or (previous_mid is None)
                return {
                    "microversion_id": mid,
                    "job_dir": job_dir,
                    "compiled_3mf": compiled_3mf,
                    "compile_meta": compile_meta,
                    "exported_parts": cached_parts,
                    "excluded_parts": list(cache_data.get("excluded_parts") or compile_meta.get("excluded_parts") or []),
                    "pauses": list(compile_meta.get("pauses") or []),
                    "cache_hit": True,
                    "unchanged": unchanged,
                    "api_calls": lock_calls,
                }
            except Exception:
                # Fall through to fresh export if cache metadata is malformed
                pass

        job_dir.mkdir(parents=True, exist_ok=True)

        pauses: list[Any] = []
        excluded_names: list[str] = []
        if hasattr(onshape, "export_studio_data"):
            export_bundle = onshape.export_studio_data(
                did=did,
                wvm="m",
                wvmid=mid,
                eid=eid,
                out_dir=job_dir,
                configuration=configuration,
                angle_tolerance=angle_tol,
                chord_tolerance=chord_tol,
            )
            _, exported_parts, pauses, excluded_names, export_calls = export_bundle
            total_api_calls = lock_calls + int(export_calls)
        else:
            _, exported_parts = onshape.export_studio_bundle(
                did=did,
                wvm="m",
                wvmid=mid,
                eid=eid,
                out_dir=job_dir,
                configuration=configuration,
                angle_tolerance=angle_tol,
                chord_tolerance=chord_tol,
            )
            total_api_calls = lock_calls + len(exported_parts) + 2

        mesh_parts = [
            load_stl_part(p.name, p.stl_path, p.orca_config, part_id=p.part_id)
            for p in exported_parts
        ]
        compile_meta = compile_orca_3mf(
            mesh_parts,
            output_path=compiled_3mf,
            assembly_name="Print_Prep",
            bed_size=(bed_w, bed_d),
            pauses=pauses,
            project_presets=project_presets,
        )

        # Merge pre-STL excluded part names into compile_meta["excluded_parts"]
        merged_excluded = list(excluded_names)
        for name in compile_meta.get("excluded_parts") or []:
            if name not in merged_excluded:
                merged_excluded.append(name)
        compile_meta["excluded_parts"] = merged_excluded

        # Populate immutable cache when compiling to the default cache location
        if compiled_3mf == cached_3mf:
            cache_payload = {
                "microversion_id": mid,
                "cache_key": cache_key,
                "compile_meta": compile_meta,
                "excluded_parts": merged_excluded,
                "parts": [
                    {
                        "part_id": p.part_id,
                        "name": p.name,
                        "stl_path": str(p.stl_path),
                        "orca_config": p.orca_config,
                    }
                    for p in exported_parts
                ],
            }
            tmp_cache = job_dir / f".compile_cache.{os.getpid()}.tmp"
            tmp_cache.write_text(json.dumps(cache_payload, indent=2), encoding="utf-8")
            os.replace(tmp_cache, cache_meta_path)

        return {
            "microversion_id": mid,
            "job_dir": job_dir,
            "compiled_3mf": compiled_3mf,
            "compile_meta": compile_meta,
            "exported_parts": exported_parts,
            "excluded_parts": merged_excluded,
            "pauses": list(compile_meta.get("pauses") or []),
            "cache_hit": False,
            "unchanged": False,
            "api_calls": total_api_calls,
        }
    finally:
        if owned_client and hasattr(onshape, "close"):
            onshape.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Export an Onshape Part Studio to an Orca .3mf and open it in OrcaSlicer without slicing."
    )
    parser.add_argument("url", help="Onshape Part Studio URL")
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="Optional custom output .3mf path (defaults to cache_root/<did>/<eid>/<mid>_<hash>/compiled.3mf)",
    )
    parser.add_argument(
        "--no-open",
        action="store_true",
        help="Compile the .3mf only without launching OrcaSlicer GUI",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Bypass the microversion cache and re-download STLs from Onshape",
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

    load_dotenv(ENV_PATH, override=False)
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
        force=args.force,
    )

    compiled_3mf: Path = res["compiled_3mf"]
    part_count = res["compile_meta"]["part_count"]
    asm_count = res["compile_meta"].get("assembly_count", 1)
    plate_count = res["compile_meta"].get("plate_count", 1)
    cache_tag = " [cache hit]" if res.get("cache_hit") else ""
    print(
        f"Compiled {part_count} part(s) into {asm_count} assembly(ies) across "
        f"{plate_count} plate(s){cache_tag} ({res.get('api_calls', 0)} API call(s)) -> {compiled_3mf}"
    )

    if not args.no_open:
        open_in_orca_gui(cfg["orca"]["binary"], compiled_3mf)
        print("Opened in OrcaSlicer.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
