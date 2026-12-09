"""Headless Orca Slicer CLI execution, stats & DRC extraction, and desktop GUI handoff."""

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


def resolve_orca_datadir(
    preset_paths: list[str],
    configured_datadir: str | None = None,
) -> Path | None:
    """Locate OrcaSlicer's data directory (the folder containing 'system/' & 'user/')."""
    import os

    if configured_datadir:
        candidate = expand_path(configured_datadir)
        if candidate.exists():
            return candidate

    # Walk ancestors of the configured preset JSONs (e.g. .../OrcaSlicer/user/default/machine/*.json)
    for raw in preset_paths:
        if not raw:
            continue
        p = expand_path(raw)
        for parent in p.parents:
            if (parent / "system").is_dir():
                return parent

    # Fallback to standard OS OrcaSlicer data directories
    os_candidates: list[Path] = []
    appdata = os.environ.get("APPDATA")
    if appdata:
        os_candidates.append(Path(appdata) / "OrcaSlicer")
    os_candidates.append(Path.home() / "Library" / "Application Support" / "OrcaSlicer")
    os_candidates.append(Path.home() / ".config" / "OrcaSlicer")

    for cand in os_candidates:
        if (cand / "system").is_dir():
            return cand.resolve()

    return None


def run_headless_slice(
    orca_binary: str,
    printer_json: str,
    process_json: str,
    filament_json: str,
    compiled_3mf: Path,
    output_dir: Path,
    arrange: int = 0,
    timeout_sec: int = 180,
    datadir: str | None = None,
) -> SliceResult:
    """Invoke orca-slicer CLI headlessly and unpack plate_1.gcode + slice_info.config."""
    output_dir.mkdir(parents=True, exist_ok=True)
    sliced_3mf = output_dir / "sliced.gcode.3mf"

    resolved_datadir = resolve_orca_datadir(
        [printer_json, process_json, filament_json],
        configured_datadir=datadir,
    )

    settings_arg = f"{expand_path(printer_json)};{expand_path(process_json)}"
    cmd = [str(expand_path(orca_binary))]
    if resolved_datadir is not None:
        cmd.extend(["--datadir", str(resolved_datadir)])
    cmd.extend(
        [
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
    )

    proc = subprocess.run(
        cmd,
        cwd=str(resolved_datadir) if resolved_datadir is not None else None,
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
            (n for n in names if re.match(r"^Metadata/plate_\d+\.gcode$", n)),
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
        pred = re.search(r'key="prediction"\s+value="([0-9.]+)"', slice_info_xml)
        weight = re.search(r'key="weight"\s+value="([0-9.]+)"', slice_info_xml)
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
        m_time = re.search(r";\s*estimated printing time[^=]*=\s*(.+)", gcode_text)
        if m_time:
            stats["estimated_time_label"] = m_time.group(1).strip()

    if stats["filament_weight_g"] == 0.0:
        m_g = re.search(r";\s*filament used \[g\]\s*=\s*([0-9.]+)", gcode_text)
        if m_g:
            stats["filament_weight_g"] = round(float(m_g.group(1)), 2)

    if stats["filament_length_m"] == 0.0:
        m_mm = re.search(r";\s*filament used \[mm\]\s*=\s*([0-9.]+)", gcode_text)
        if m_mm:
            stats["filament_length_m"] = round(float(m_mm.group(1)) / 1000.0, 2)

    m_layers = re.search(r";\s*total layer number\s*=\s*(\d+)", gcode_text)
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
