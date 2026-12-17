"""Headless Orca Slicer CLI execution, stats & DRC extraction, and desktop GUI handoff."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import re
import subprocess
import sys
from typing import Any
import xml.etree.ElementTree as ET
import zipfile


@dataclass
class SliceResult:
    sliced_3mf_path: Path
    gcode_path: Path
    stats: dict[str, Any]
    drc: dict[str, Any]
    stdout: str
    stderr: str
    plates_gcode: dict[int, Path] = field(default_factory=dict)
    plates_stats: dict[int, dict[str, Any]] = field(default_factory=dict)
    plates_drc: dict[int, dict[str, Any]] = field(default_factory=dict)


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
        try:
            if candidate.exists():
                return candidate
        except OSError:
            pass

    # Walk ancestors of the configured preset JSONs (e.g. .../OrcaSlicer/user/default/machine/*.json)
    for raw in preset_paths:
        if not raw:
            continue
        p = expand_path(raw)
        for parent in p.parents:
            try:
                if (parent / "system").is_dir():
                    return parent
            except OSError:
                continue

    # Fallback to standard OS OrcaSlicer data directories
    os_candidates: list[Path] = []
    appdata = os.environ.get("APPDATA")
    if appdata:
        os_candidates.append(Path(appdata) / "OrcaSlicer")
    os_candidates.append(Path.home() / "Library" / "Application Support" / "OrcaSlicer")
    os_candidates.append(Path.home() / ".config" / "OrcaSlicer")

    for cand in os_candidates:
        try:
            if (cand / "system").is_dir():
                return cand.resolve()
        except OSError:
            continue

    return None


def _normalize_filament_list(filament_json: str | list[str]) -> list[str]:
    if isinstance(filament_json, (list, tuple)):
        items = [str(x).strip() for x in filament_json if str(x).strip()]
    else:
        raw = str(filament_json or "").strip()
        items = [part.strip() for part in raw.split(";") if part.strip()] if raw else []
    if not items:
        raise ValueError("At least one filament preset JSON path is required.")
    return items


def run_headless_slice(
    orca_binary: str,
    printer_json: str,
    process_json: str,
    filament_json: str | list[str],
    compiled_3mf: Path,
    output_dir: Path,
    arrange: int = 0,
    timeout_sec: int = 180,
    datadir: str | None = None,
    plate_count: int = 1,
) -> SliceResult:
    """Invoke orca-slicer CLI headlessly and unpack plate_*.gcode + slice_info.config."""
    output_dir.mkdir(parents=True, exist_ok=True)
    sliced_3mf = output_dir / "sliced.gcode.3mf"

    filament_list = _normalize_filament_list(filament_json)
    resolved_datadir = resolve_orca_datadir(
        [printer_json, process_json, *filament_list],
        configured_datadir=datadir,
    )

    settings_arg = f"{expand_path(printer_json)};{expand_path(process_json)}"
    filaments_arg = ";".join(str(expand_path(f)) for f in filament_list)
    slice_arg = "0" if plate_count > 1 else "1"

    cmd = [str(expand_path(orca_binary))]
    if resolved_datadir is not None:
        cmd.extend(["--datadir", str(resolved_datadir)])
    cmd.extend(
        [
            "--load-settings",
            settings_arg,
            "--load-filaments",
            filaments_arg,
            "--arrange",
            str(arrange),
            "--slice",
            slice_arg,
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
        detail_parts = [p for p in (proc.stderr.strip(), proc.stdout.strip()) if p]
        detail = " | ".join(dict.fromkeys(detail_parts)) or "no output"
        signed_code = proc.returncode - (1 << 32) if proc.returncode > 0x7FFFFFFF else proc.returncode
        code_label = f"{proc.returncode} ({signed_code})" if signed_code != proc.returncode else str(proc.returncode)
        raise RuntimeError(f"Orca CLI failed (code {code_label}): {detail}")

    plates_gcode: dict[int, Path] = {}
    slice_info_xml = ""

    with zipfile.ZipFile(sliced_3mf, "r") as zf:
        names = zf.namelist()
        plate_entries: list[tuple[int, str]] = []
        for n in names:
            m = re.match(r"^Metadata/plate_(\d+)\.gcode$", n)
            if m:
                plate_entries.append((int(m.group(1)), n))
        plate_entries.sort(key=lambda item: item[0])

        if not plate_entries:
            raise RuntimeError(
                f"No Metadata/plate_*.gcode found inside {sliced_3mf.name}; entries={names}"
            )

        for p_num, entry_name in plate_entries:
            dest_gcode = output_dir / f"plate_{p_num}.gcode"
            dest_gcode.write_bytes(zf.read(entry_name))
            plates_gcode[p_num] = dest_gcode

        if "Metadata/slice_info.config" in names:
            slice_info_xml = zf.read("Metadata/slice_info.config").decode(
                "utf-8", errors="replace"
            )

    sorted_plate_ids = sorted(plates_gcode.keys())
    primary_gcode = plates_gcode[sorted_plate_ids[0]]

    plates_stats: dict[int, dict[str, Any]] = {}
    plates_drc: dict[int, dict[str, Any]] = {}

    for p_num in sorted_plate_ids:
        gcode_text = plates_gcode[p_num].read_text(encoding="utf-8", errors="replace")
        plates_stats[p_num] = parse_slice_stats(
            slice_info_xml,
            gcode_text,
            plate_index=p_num if len(sorted_plate_ids) > 1 else None,
        )
        plates_drc[p_num] = analyze_gcode_drc(gcode_text)

    if len(sorted_plate_ids) == 1:
        p0 = sorted_plate_ids[0]
        agg_stats = dict(plates_stats[p0])
        agg_drc = dict(plates_drc[p0])
    else:
        total_secs = sum(int(s.get("estimated_seconds", 0)) for s in plates_stats.values())
        total_g = round(sum(float(s.get("filament_weight_g", 0.0)) for s in plates_stats.values()), 2)
        total_m = round(sum(float(s.get("filament_length_m", 0.0)) for s in plates_stats.values()), 2)
        total_layers = sum(int(s.get("layer_count", 0)) for s in plates_stats.values())
        agg_stats = {
            "estimated_seconds": total_secs,
            "estimated_time_label": format_seconds(total_secs) if total_secs > 0 else "Unknown",
            "filament_weight_g": total_g,
            "filament_length_m": total_m,
            "layer_count": total_layers,
            "plate_count": len(sorted_plate_ids),
        }

        all_warnings: list[str] = []
        all_pauses: list[dict[str, Any]] = []
        for p_num in sorted_plate_ids:
            pd = plates_drc[p_num]
            for w in pd.get("warnings") or []:
                all_warnings.append(f"Plate {p_num}: {w}")
            for pause in pd.get("pause_layers") or []:
                all_pauses.append({**pause, "plate_id": p_num})
        agg_drc = {
            "outer_wall_moves": sum(int(d.get("outer_wall_moves", 0)) for d in plates_drc.values()),
            "overhang_layer_count": sum(int(d.get("overhang_layer_count", 0)) for d in plates_drc.values()),
            "bridge_layer_count": sum(int(d.get("bridge_layer_count", 0)) for d in plates_drc.values()),
            "pause_layers": all_pauses,
            "warnings": all_warnings,
        }

    return SliceResult(
        sliced_3mf_path=sliced_3mf,
        gcode_path=primary_gcode,
        stats=agg_stats,
        drc=agg_drc,
        stdout=proc.stdout,
        stderr=proc.stderr,
        plates_gcode=plates_gcode,
        plates_stats=plates_stats,
        plates_drc=plates_drc,
    )


def parse_duration_seconds(label: str) -> int:
    """Parse an Orca/Prusa G-code duration string like '1d 2h 18m 12s' into total seconds."""
    if not label:
        return 0
    total = 0
    matched = False
    for num_s, unit in re.findall(r"(\d+)\s*([dhms])", label.lower()):
        matched = True
        val = int(num_s)
        if unit == "d":
            total += val * 86400
        elif unit == "h":
            total += val * 3600
        elif unit == "m":
            total += val * 60
        elif unit == "s":
            total += val
    return total if matched else 0


def _sum_csv_floats(raw: str) -> float:
    total = 0.0
    for token in raw.split(","):
        s = token.strip()
        if not s:
            continue
        try:
            total += float(s)
        except ValueError:
            pass
    return total


def parse_slice_stats(
    slice_info_xml: str,
    gcode_text: str,
    plate_index: int | None = None,
) -> dict[str, Any]:
    """Extract estimated print time, multi-extruder filament weight/length, and layer count."""
    stats: dict[str, Any] = {
        "estimated_seconds": 0,
        "estimated_time_label": "Unknown",
        "filament_weight_g": 0.0,
        "filament_length_m": 0.0,
        "layer_count": 0,
    }

    if slice_info_xml and slice_info_xml.strip():
        try:
            root = ET.fromstring(slice_info_xml)
            plate_elems = root.findall(".//plate")
            if plate_index is not None and plate_elems:
                matched_plates = []
                for pl in plate_elems:
                    idx_val = None
                    for m in pl.findall("metadata"):
                        if m.attrib.get("key") == "index":
                            idx_val = m.attrib.get("value")
                            break
                    if idx_val is not None and str(idx_val).strip() == str(plate_index):
                        matched_plates.append(pl)
                if matched_plates:
                    plate_elems = matched_plates

            target_nodes = plate_elems if plate_elems else [root]
            total_pred = 0.0
            total_meta_weight = 0.0
            total_fil_g = 0.0
            total_fil_m = 0.0
            per_filament: list[dict[str, Any]] = []

            for node in target_nodes:
                for m in node.findall("metadata"):
                    key = m.attrib.get("key", "")
                    val = m.attrib.get("value", "")
                    if key == "prediction":
                        try:
                            total_pred += float(val)
                        except ValueError:
                            pass
                    elif key == "weight":
                        try:
                            total_meta_weight += float(val)
                        except ValueError:
                            pass

                for fil in node.findall("filament"):
                    used_g = 0.0
                    used_m = 0.0
                    if "used_g" in fil.attrib:
                        try:
                            used_g = float(fil.attrib["used_g"])
                        except ValueError:
                            pass
                    if "used_m" in fil.attrib:
                        try:
                            used_m = float(fil.attrib["used_m"])
                        except ValueError:
                            pass
                    total_fil_g += used_g
                    total_fil_m += used_m
                    per_filament.append(
                        {
                            "id": fil.attrib.get("id", ""),
                            "type": fil.attrib.get("type", ""),
                            "used_g": round(used_g, 2),
                            "used_m": round(used_m, 2),
                        }
                    )

            if total_pred > 0:
                secs = int(total_pred)
                stats["estimated_seconds"] = secs
                stats["estimated_time_label"] = format_seconds(secs)
            if total_fil_g > 0:
                stats["filament_weight_g"] = round(total_fil_g, 2)
            elif total_meta_weight > 0:
                stats["filament_weight_g"] = round(total_meta_weight, 2)
            if total_fil_m > 0:
                stats["filament_length_m"] = round(total_fil_m, 2)
            if len(per_filament) > 1:
                stats["filaments"] = per_filament
        except ET.ParseError:
            # Regex fallback for malformed XML
            pred = re.search(r'key="prediction"\s+value="([0-9.]+)"', slice_info_xml)
            weight = re.search(r'key="weight"\s+value="([0-9.]+)"', slice_info_xml)
            used_ms = re.findall(r'used_m="([0-9.]+)"', slice_info_xml)
            if pred:
                secs = int(float(pred.group(1)))
                stats["estimated_seconds"] = secs
                stats["estimated_time_label"] = format_seconds(secs)
            if weight:
                stats["filament_weight_g"] = round(float(weight.group(1)), 2)
            if used_ms:
                stats["filament_length_m"] = round(sum(float(x) for x in used_ms), 2)

    if stats["estimated_time_label"] == "Unknown":
        m_time = re.search(r";\s*estimated printing time[^=]*=\s*(.+)", gcode_text)
        if m_time:
            label = m_time.group(1).strip()
            stats["estimated_time_label"] = label
            secs = parse_duration_seconds(label)
            if secs > 0:
                stats["estimated_seconds"] = secs

    if stats["filament_weight_g"] == 0.0:
        m_g = re.search(r";\s*filament used \[g\]\s*=\s*([0-9.,\s]+)", gcode_text)
        if m_g:
            stats["filament_weight_g"] = round(_sum_csv_floats(m_g.group(1)), 2)

    if stats["filament_length_m"] == 0.0:
        m_mm = re.search(r";\s*filament used \[mm\]\s*=\s*([0-9.,\s]+)", gcode_text)
        if m_mm:
            stats["filament_length_m"] = round(_sum_csv_floats(m_mm.group(1)) / 1000.0, 2)

    m_layers = re.search(r";\s*total layer number\s*[:=]\s*(\d+)", gcode_text)
    if m_layers:
        stats["layer_count"] = int(m_layers.group(1))
    else:
        stats["layer_count"] = gcode_text.count(";LAYER_CHANGE")

    return stats


_E_PARAM_RE = re.compile(r"(?:^|\s)E(-?[0-9]*\.?[0-9]+)")
_Z_PARAM_RE = re.compile(r"(?:^|\s)Z(-?[0-9]*\.?[0-9]+)")
_PAUSE_CMD_RE = re.compile(r"^(M600|M601|M25|PAUSE)(?:\s|$)|^(M400\s+U1)(?:\s|$)", re.IGNORECASE)


def analyze_gcode_drc(gcode_text: str) -> dict[str, Any]:
    """Layer-2 G-code DRC check: arcs (G1/G2/G3), positive-E filtering, overhangs, bridges & pauses."""
    outer_wall_moves = 0
    overhang_layers: set[int] = set()
    bridge_layers: set[int] = set()
    pause_layers: list[dict[str, Any]] = []
    seen_pause_by_layer: dict[int, int] = {}

    cur_layer = 0
    cur_z = 0.0
    cur_type = ""
    relative_e = False
    cur_e = 0.0

    for raw in gcode_text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith(";"):
            if line.startswith(";LAYER_CHANGE"):
                cur_layer += 1
            elif line.startswith(";Z:"):
                try:
                    cur_z = float(line[3:].strip())
                except ValueError:
                    pass
            elif line.startswith(";TYPE:"):
                cur_type = line[6:].strip().lower()
            elif line.upper().startswith("; PAUSE_PRINT") or line.upper().startswith(";PAUSE_PRINT"):
                if cur_layer not in seen_pause_by_layer:
                    seen_pause_by_layer[cur_layer] = len(pause_layers)
                    pause_layers.append(
                        {
                            "layer": cur_layer,
                            "z_mm": round(cur_z, 2) + 0.0,
                            "command": "PAUSE_PRINT",
                        }
                    )
            continue

        code = line.split(";", 1)[0].strip()
        if not code:
            continue

        upper_code = code.upper()
        if upper_code.startswith("M82"):
            relative_e = False
            continue
        if upper_code.startswith("M83"):
            relative_e = True
            continue
        if upper_code.startswith("G92"):
            m_e = _E_PARAM_RE.search(upper_code)
            if m_e:
                try:
                    cur_e = float(m_e.group(1))
                except ValueError:
                    pass
            continue

        m_pause = _PAUSE_CMD_RE.match(code)
        if m_pause:
            cmd_label = (m_pause.group(1) or m_pause.group(2) or "PAUSE").upper()
            if cur_layer in seen_pause_by_layer:
                # Upgrade generic comment marker to actual G-code pause command
                idx = seen_pause_by_layer[cur_layer]
                if pause_layers[idx]["command"] == "PAUSE_PRINT":
                    pause_layers[idx]["command"] = cmd_label
            else:
                seen_pause_by_layer[cur_layer] = len(pause_layers)
                pause_layers.append(
                    {
                        "layer": cur_layer,
                        "z_mm": round(cur_z, 2) + 0.0,
                        "command": cmd_label,
                    }
                )
            continue

        cmd_token = upper_code.split(None, 1)[0]
        if cmd_token in ("G0", "G1", "G2", "G3"):
            m_z = _Z_PARAM_RE.search(upper_code)
            if m_z:
                try:
                    cur_z = float(m_z.group(1))
                except ValueError:
                    pass

            if cmd_token in ("G1", "G2", "G3"):
                m_e = _E_PARAM_RE.search(upper_code)
                if m_e:
                    try:
                        e_val = float(m_e.group(1))
                    except ValueError:
                        continue
                    de = e_val if relative_e else (e_val - cur_e)
                    cur_e = (cur_e + e_val) if relative_e else e_val
                    if de > 1e-6:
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
        "pause_layers": pause_layers,
        "warnings": warnings,
    }


def open_in_orca_gui(orca_binary: str, target_3mf: Path) -> None:
    """Spawn desktop Orca Slicer GUI without blocking the FastAPI event loop."""
    bin_path = expand_path(orca_binary)
    target = Path(target_3mf).expanduser().resolve()

    if sys.platform == "darwin":
        app_bundle = next(
            (p for p in (bin_path, *bin_path.parents) if p.suffix.lower() == ".app"),
            None,
        )
        if app_bundle is not None:
            subprocess.Popen(
                ["open", "-a", str(app_bundle), str(target)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return

    if sys.platform.startswith("win"):
        creationflags = (
            getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        )
        subprocess.Popen(
            [str(bin_path), str(target)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
        )
    else:
        subprocess.Popen(
            [str(bin_path), str(target)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )


def format_seconds(total_seconds: int) -> str:
    hrs, rem = divmod(max(0, total_seconds), 3600)
    mins, secs = divmod(rem, 60)
    if hrs > 0:
        return f"{hrs}h {mins}m"
    if mins > 0:
        return f"{mins}m {secs}s"
    return f"{secs}s"
