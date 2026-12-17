# /// script
# requires-python = ">=3.11"
# dependencies = []
#
# [tool.orcaslicer.plugin]
# id = "onshape_bridge"
# name = "Onshape Bridge"
# version = "1.1.0"
# author = "OrcaBridge"
# description = "Pull Onshape Part Studios directly into OrcaSlicer via 1-call glTF bulk export with Multi-Plate layouts, Face Print Pauses, Composite Part assemblies, OrcaPartConfig overrides, active preset preservation, and microversion caching."
# ///

"""OrcaSlicer 2.5+ Python Plugin: Onshape Bridge.

Adds an "Onshape" tab directly inside OrcaSlicer (orca.pages) so you can pull
any Onshape Part Studio with Orca Part Config / Orca Smart Support / Composite
Part / Print Pause attributes, compile a multi-plate, multi-assembly Orca .3mf
with object-level overrides intact, and open it straight in OrcaSlicer without
running a separate local daemon or headless slice.

Install (single-file bundle):
  python3 orca_plugin/build_plugin.py --install
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import inspect
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
from typing import Any, Callable, TypeVar
from urllib.parse import urlparse
import xml.etree.ElementTree as ET
import zipfile

import orca

# When bundled by build_plugin.py, these helpers are already defined in globals().
# During local development/testing, load them from ../orca_bridge automatically.
if "OnshapeClient" not in globals() or "compile_orca_3mf" not in globals():
    _bridge_dir = Path(__file__).resolve().parent.parent / "orca_bridge"
    if _bridge_dir.is_dir() and str(_bridge_dir) not in sys.path:
        sys.path.insert(0, str(_bridge_dir))
    from onshape_client import OnshapeClient  # type: ignore[no-redef]
    from send_to_orca import parse_onshape_url  # type: ignore[no-redef]
    from threemf_compiler import (  # type: ignore[no-redef]
        compile_orca_3mf,
        detect_active_orca_presets,
        load_stl_part,
    )


PLUGIN_DISPLAY_NAME = "Onshape"
DEFAULT_BASE_URL = "https://cad.onshape.com"
DEFAULT_BED_WIDTH_MM = 180.0
DEFAULT_BED_DEPTH_MM = 180.0
DEFAULT_STL_ANGLE_TOL = 0.08
DEFAULT_STL_CHORD_TOL = 0.02
MAX_PINNED_STUDIOS = 25

_PLUGIN_ONSHAPE_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_STANDARD_REDIRECT_HOSTS = (
    "https://*.onshape.com",
    "https://*.amazonaws.com",
)

_T = TypeVar("_T")


def _validate_plugin_id(value: str, label: str) -> str:
    """Strictly validate an Onshape identifier before URL or path construction."""
    cleaned = str(value or "").strip()
    if (
        not cleaned
        or ".." in cleaned
        or "/" in cleaned
        or "\\" in cleaned
        or not _PLUGIN_ONSHAPE_ID_RE.match(cleaned)
    ):
        raise ValueError(f"Invalid Onshape {label}: {value!r}")
    return cleaned


def _validate_plugin_target(target: dict[str, Any]) -> dict[str, str]:
    """Validate did, wvm, wvmid, eid and normalize optional configuration."""
    did = _validate_plugin_id(str(target.get("did") or ""), "document ID")
    wvm = str(target.get("wvm") or "").strip()
    if wvm not in ("w", "v", "m"):
        raise ValueError(f"Invalid Onshape reference type: {wvm!r} (expected w, v, or m)")
    wvmid = _validate_plugin_id(str(target.get("wvmid") or ""), "workspace/version/microversion ID")
    eid = _validate_plugin_id(str(target.get("eid") or ""), "element ID")
    configuration = str(target.get("configuration") or "").strip()
    return {
        "did": did,
        "wvm": wvm,
        "wvmid": wvmid,
        "eid": eid,
        "configuration": configuration,
    }


def _validate_https_base_url(raw_url: str) -> str:
    """Require an explicit https:// URL with a valid host for Onshape API requests."""
    cleaned = str(raw_url or "").strip().rstrip("/")
    if not cleaned:
        return DEFAULT_BASE_URL
    parsed = urlparse(cleaned)
    if parsed.scheme != "https" or not parsed.netloc or any(c.isspace() for c in cleaned):
        raise ValueError("Onshape Base URL must start with https:// and include a valid hostname.")
    if parsed.username or parsed.password:
        raise ValueError("Onshape Base URL must not embed credentials.")
    return f"https://{parsed.netloc}"


def _compute_plugin_cache_key(
    configuration: str,
    bed_width_mm: float,
    bed_depth_mm: float,
    stl_angle_tolerance: float = DEFAULT_STL_ANGLE_TOL,
    stl_chord_tolerance: float = DEFAULT_STL_CHORD_TOL,
    project_presets: dict[str, Any] | None = None,
) -> str:
    """Short deterministic hash isolating cache dirs by config, bed size, tolerances, and active presets."""
    presets_sig = json.dumps(project_presets, sort_keys=True) if project_presets else ""
    raw = (
        f"v8|{configuration}|{bed_width_mm:.2f}x{bed_depth_mm:.2f}"
        f"|{stl_angle_tolerance:.4f}|{stl_chord_tolerance:.4f}|{presets_sig}"
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:12]


def _make_studio_id(target: dict[str, str]) -> str:
    """Unique studio key including wvm and wvmid so branches/versions never overwrite each other."""
    return f"{target['did']}:{target['wvm']}:{target['wvmid']}:{target['eid']}:{target['configuration']}"


def _resolve_storage_dir() -> Path:
    """Return OrcaSlicer's persistent private directory for this plugin."""
    try:
        storage_fn = getattr(getattr(orca, "host", None), "plugin", None)
        if storage_fn is not None and callable(getattr(storage_fn, "storage", None)):
            raw = storage_fn.storage()
            if raw:
                p = Path(str(raw)).expanduser().resolve()
                p.mkdir(parents=True, exist_ok=True)
                return p
    except Exception:
        pass
    fallback = (Path.home() / ".orca_onshape_bridge_plugin").resolve()
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback


def _run_on_ui_thread(fn: Callable[[], _T], *, wait: bool = False) -> _T | None:
    """Marshal a host/UI call through Orca's main-thread hook when available."""
    host = getattr(orca, "host", None)
    dispatcher = None
    for obj in (host, orca):
        if obj is None:
            continue
        for attr in (
            "call_on_main_thread",
            "run_on_main_thread",
            "invoke_later",
            "call_after",
            "schedule_main",
        ):
            cand = getattr(obj, attr, None)
            if callable(cand):
                dispatcher = cand
                break
        if dispatcher is not None:
            break

    if dispatcher is None or threading.current_thread() is threading.main_thread():
        return fn()

    if not wait:
        try:
            dispatcher(fn)
            return None
        except Exception:
            return fn()

    done = threading.Event()
    result_box: dict[str, Any] = {}

    def _wrapped() -> None:
        try:
            result_box["value"] = fn()
        except Exception as exc:
            result_box["error"] = exc
        finally:
            done.set()

    try:
        dispatcher(_wrapped)
    except Exception:
        return fn()

    if not done.wait(timeout=15.0):
        raise TimeoutError("Timed out waiting for OrcaSlicer UI thread callback.")
    if "error" in result_box:
        raise result_box["error"]
    return result_box.get("value")


def _extract_3mf_summary(compiled_3mf: Path) -> dict[str, Any]:
    """Read per-<object> overrides, <part> subtypes, <plate> blocks, and print pauses from compiled.3mf."""
    obj_meta: dict[str, str] = {}
    objects_meta: list[dict[str, Any]] = []
    parts_meta: list[dict[str, Any]] = []
    plates_meta: list[dict[str, Any]] = []
    pauses_meta: list[dict[str, Any]] = []
    obj_names_by_id: dict[str, str] = {}

    try:
        with zipfile.ZipFile(compiled_3mf, "r") as zf:
            names = set(zf.namelist())
            if "Metadata/model_settings.config" in names:
                root = ET.fromstring(zf.read("Metadata/model_settings.config"))
                for obj in root.findall("object"):
                    obj_id = str(obj.attrib.get("id", "?"))
                    this_obj_overrides: dict[str, str] = {}
                    obj_name = f"Object_{obj_id}"
                    obj_extruder = "1"
                    for m in obj.findall("metadata"):
                        key = m.attrib.get("key", "")
                        val = m.attrib.get("value", "")
                        if key == "name" and val:
                            obj_name = val
                        elif key == "extruder" and val:
                            obj_extruder = val
                            if val != "1":
                                this_obj_overrides["extruder"] = val
                                obj_meta["extruder"] = val
                        elif key:
                            this_obj_overrides[key] = val
                            obj_meta[key] = val

                    obj_names_by_id[obj_id] = obj_name
                    obj_parts: list[dict[str, Any]] = []
                    for p in obj.findall("part"):
                        meta = {
                            m.attrib["key"]: m.attrib.get("value", "")
                            for m in p.findall("metadata")
                            if "key" in m.attrib
                        }
                        name = meta.pop("name", f"Part_{p.attrib.get('id', '?')}")
                        meta.pop("matrix", None)
                        part_entry = {
                            "id": str(p.attrib.get("id", "")),
                            "name": name,
                            "assembly": obj_name,
                            "object_id": obj_id,
                            "subtype": p.attrib.get("subtype", "normal_part"),
                            "extruder": meta.get("extruder") or obj_extruder,
                            "overrides": meta,
                        }
                        parts_meta.append(part_entry)
                        obj_parts.append(part_entry)

                    objects_meta.append(
                        {
                            "id": obj_id,
                            "name": obj_name,
                            "extruder": obj_extruder,
                            "overrides": this_obj_overrides,
                            "part_count": len(obj_parts),
                            "parts": obj_parts,
                        }
                    )

                for plate in root.findall("plate"):
                    plate_kv = {
                        m.attrib["key"]: m.attrib.get("value", "")
                        for m in plate.findall("metadata")
                        if "key" in m.attrib
                    }
                    plater_id_raw = plate_kv.get("plater_id", str(len(plates_meta) + 1))
                    try:
                        plater_id = int(plater_id_raw)
                    except ValueError:
                        plater_id = len(plates_meta) + 1

                    instances: list[dict[str, Any]] = []
                    for inst in plate.findall("model_instance"):
                        inst_kv = {
                            m.attrib["key"]: m.attrib.get("value", "")
                            for m in inst.findall("metadata")
                            if "key" in m.attrib
                        }
                        oid = inst_kv.get("object_id", "")
                        instances.append(
                            {
                                "object_id": oid,
                                "object_name": obj_names_by_id.get(oid, f"Object_{oid}" if oid else "?"),
                                "instance_id": inst_kv.get("instance_id", "0"),
                                "identify_id": inst_kv.get("identify_id", ""),
                            }
                        )
                    plates_meta.append(
                        {
                            "plater_id": plater_id,
                            "plater_name": plate_kv.get("plater_name", f"Plate {plater_id}"),
                            "filament_maps": plate_kv.get("filament_maps", "1"),
                            "instance_count": len(instances),
                            "instances": instances,
                        }
                    )

            if "Metadata/custom_gcode_per_layer.xml" in names:
                pause_root = ET.fromstring(zf.read("Metadata/custom_gcode_per_layer.xml"))
                plate_nodes = pause_root.findall("plate")
                if plate_nodes:
                    for idx, pnode in enumerate(plate_nodes, start=1):
                        info = pnode.find("plate_info")
                        pid_str = (
                            (info.attrib.get("id") if info is not None else None)
                            or pnode.attrib.get("id")
                            or pnode.attrib.get("plater_id")
                            or str(idx)
                        )
                        try:
                            pid_num = int(pid_str)
                        except ValueError:
                            pid_num = idx
                        for layer in pnode.findall("layer"):
                            pauses_meta.append(_parse_pause_layer_elem(layer, pid_num))
                else:
                    for layer in pause_root.findall("layer"):
                        pauses_meta.append(_parse_pause_layer_elem(layer, 1))
    except (zipfile.BadZipFile, ET.ParseError, OSError):
        pass

    return {
        "object_overrides": obj_meta,
        "objects": objects_meta,
        "parts": parts_meta,
        "plates": plates_meta,
        "pauses": pauses_meta,
    }


def _parse_pause_layer_elem(layer: ET.Element, plate_id: int) -> dict[str, Any]:
    raw_z = layer.attrib.get("top_z", "0")
    try:
        top_z = round(float(raw_z), 3)
    except ValueError:
        top_z = 0.0
    layer_type = layer.attrib.get("type", "1")
    gcode = layer.attrib.get("gcode", "pause_print")
    is_custom = (layer_type != "1") and (gcode not in ("pause_print", "PAUSE"))
    note = layer.attrib.get("extra", "") or ("Custom G-code" if is_custom else "Print pause")
    return {
        "plate_id": plate_id,
        "top_z_mm": top_z,
        "type": layer_type,
        "extruder": layer.attrib.get("extruder", "0"),
        "note": note,
        "gcode": gcode,
        "is_custom_gcode": is_custom,
    }


def _detect_orca_executable() -> Path | None:
    """Locate the running OrcaSlicer executable so .3mf files open in Orca instead of OS default apps."""
    candidates: list[Path] = []

    if sys.platform.startswith("win"):
        # Inside OrcaSlicer's embedded CPython, GetModuleFileNameW(None) returns the exact
        # host process path (e.g. C:\Program Files\OrcaSlicer\orca-slicer.exe).
        try:
            import ctypes

            buf = ctypes.create_unicode_buffer(4096)
            length = ctypes.windll.kernel32.GetModuleFileNameW(None, buf, len(buf))
            if length > 0:
                host_exe = Path(buf.value)
                if "orca" in host_exe.name.lower() and host_exe.is_file():
                    return host_exe
        except Exception:
            pass

        if sys.executable:
            exe_p = Path(sys.executable)
            if "orca" in exe_p.name.lower() and exe_p.is_file():
                return exe_p

        for env_var, rel in (
            ("ProgramFiles", Path("OrcaSlicer") / "orca-slicer.exe"),
            ("ProgramFiles(x86)", Path("OrcaSlicer") / "orca-slicer.exe"),
            ("LOCALAPPDATA", Path("Programs") / "OrcaSlicer" / "orca-slicer.exe"),
        ):
            base = os.environ.get(env_var)
            if base:
                candidates.append(Path(base) / rel)

        which_orca = shutil.which("orca-slicer") or shutil.which("orca-slicer.exe")
        if which_orca:
            candidates.append(Path(which_orca))
    elif sys.platform == "darwin":
        candidates.append(Path("/Applications/OrcaSlicer.app/Contents/MacOS/OrcaSlicer"))
    else:
        # On Linux AppImage builds, $APPIMAGE points to the persistent AppImage wrapper
        # rather than the ephemeral /tmp/.mount_* path returned by /proc/self/exe.
        appimage = os.environ.get("APPIMAGE", "").strip()
        if appimage:
            appimage_path = Path(appimage)
            try:
                if appimage_path.is_file():
                    return appimage_path.resolve()
            except OSError:
                pass
        try:
            self_exe = Path("/proc/self/exe").resolve()
            if "orca" in self_exe.name.lower() and self_exe.is_file():
                return self_exe
        except Exception:
            pass
        which_orca = shutil.which("orca-slicer")
        if which_orca:
            candidates.append(Path(which_orca))

    for cand in candidates:
        try:
            if cand.is_file():
                return cand.resolve()
        except OSError:
            continue
    return None


def _try_plater_import(target_3mf: Path) -> tuple[bool, str] | None:
    """Attempt native OrcaSlicer plater import (marshalled to the UI thread when needed)."""

    def _invoke() -> tuple[bool, str] | None:
        plater_fn = getattr(getattr(orca, "host", None), "plater", None)
        plater = plater_fn() if callable(plater_fn) else None
        if plater is None:
            return None
        for method_name in (
            "load_files",
            "import_3mf",
            "load_project",
            "add_model",
            "import_model",
            "open_file",
        ):
            fn = getattr(plater, method_name, None)
            if callable(fn):
                try:
                    fn([str(target_3mf)] if method_name == "load_files" else str(target_3mf))
                    return True, f"Imported directly via plater.{method_name}()"
                except Exception:
                    pass
        return None

    try:
        return _run_on_ui_thread(_invoke, wait=True)
    except Exception:
        return None


def _open_3mf_in_orca(target_3mf: Path) -> tuple[bool, str]:
    """Hand compiled.3mf directly to OrcaSlicer (never Windows 3D Builder)."""
    plater_res = _try_plater_import(target_3mf)
    if plater_res is not None:
        return plater_res

    try:
        if sys.platform == "darwin":
            subprocess.Popen(["open", "-a", "OrcaSlicer", str(target_3mf)])
            return True, "Opened in OrcaSlicer"

        orca_exe = _detect_orca_executable()
        if orca_exe is not None:
            subprocess.Popen([str(orca_exe), str(target_3mf)])
            return (
                True,
                f"Sent to {orca_exe.name} (enable Preferences -> 'Allow only one OrcaSlicer instance' to load into this window)",
            )

        if sys.platform.startswith("win"):
            return (
                False,
                "Could not locate orca-slicer.exe automatically — click 'Reveal File' and drag the .3mf onto the Prepare tab.",
            )
        subprocess.Popen(["xdg-open", str(target_3mf)])
        return True, "Opened via xdg-open"
    except Exception as exc:
        return False, f"Compiled .3mf ready, but launching OrcaSlicer failed: {exc}"


def _reveal_in_file_manager(target_3mf: Path) -> tuple[bool, str]:
    try:
        if sys.platform == "darwin":
            subprocess.Popen(["open", "-R", str(target_3mf)])
            return True, "Revealed in Finder"
        if sys.platform.startswith("win"):
            # Pass /select,<path> as a single argv token so paths containing spaces or commas work.
            subprocess.Popen(["explorer", f"/select,{target_3mf}"])
            return True, "Revealed in Explorer"
        subprocess.Popen(["xdg-open", str(target_3mf.parent)])
        return True, "Opened containing folder"
    except Exception as exc:
        return False, f"Could not reveal file: {exc}"


def _format_friendly_error(exc: Exception) -> str:
    """Turn exceptions into concise, actionable user messages without raw Python tracebacks."""
    raw = str(exc).strip() or exc.__class__.__name__
    lower = raw.lower()
    if "401" in raw or "unauthorized" in lower or "missing onshape" in lower:
        return "Onshape authentication failed (401). Open API Settings and verify your Access Key and Secret Key."
    if "403" in raw or "forbidden" in lower:
        return "Access denied by Onshape (403). Verify your API key permissions and document sharing settings."
    if "404" in raw or "not found" in lower:
        return "Onshape document, workspace, or Part Studio was not found (404). Check that the URL is still valid."
    if "429" in raw or "rate limit" in lower:
        return "Onshape API rate limit reached (429). Wait a few seconds and try again."
    if "timed out" in lower or isinstance(exc, TimeoutError):
        return "Request to Onshape timed out. Check your internet connection and try again."
    if "certificate" in lower or "ssl" in lower:
        return f"TLS/SSL error connecting to Onshape: {raw}"
    return raw


class OnshapePluginStore:
    """Thread-safe JSON persistence with atomic read-modify-write and export pruning."""

    def __init__(self, storage_dir: Path) -> None:
        self.storage_dir = storage_dir
        self.state_path = storage_dir / "state.json"
        self.exports_dir = storage_dir / "exports"
        self.exports_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    def _default_state(self) -> dict[str, Any]:
        return {
            "settings": {
                "access_key": os.getenv("ONSHAPE_ACCESS_KEY", "").strip(),
                "secret_key": os.getenv("ONSHAPE_SECRET_KEY", "").strip(),
                "base_url": DEFAULT_BASE_URL,
                "bed_width_mm": DEFAULT_BED_WIDTH_MM,
                "bed_depth_mm": DEFAULT_BED_DEPTH_MM,
                "stl_angle_tolerance": DEFAULT_STL_ANGLE_TOL,
                "stl_chord_tolerance": DEFAULT_STL_CHORD_TOL,
            },
            "studios": [],
        }

    def _load_unlocked(self) -> dict[str, Any]:
        if not self.state_path.exists():
            return self._default_state()
        try:
            raw = json.loads(self.state_path.read_text(encoding="utf-8"))
        except Exception:
            return self._default_state()
        base = self._default_state()
        if isinstance(raw, dict):
            if isinstance(raw.get("settings"), dict):
                base["settings"].update(raw["settings"])
            if isinstance(raw.get("studios"), list):
                base["studios"] = raw["studios"]
        return base

    def _save_unlocked(self, state: dict[str, Any]) -> None:
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.storage_dir / f".state.{os.getpid()}.{threading.get_ident()}.tmp"
        tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, self.state_path)

    def load(self) -> dict[str, Any]:
        with self._lock:
            return self._load_unlocked()

    def save(self, state: dict[str, Any]) -> None:
        with self._lock:
            self._save_unlocked(state)

    def update(self, mutator: Callable[[dict[str, Any]], _T]) -> tuple[dict[str, Any], _T]:
        """Atomically execute a full read-modify-write cycle under the store lock."""
        with self._lock:
            state = self._load_unlocked()
            result = mutator(state)
            self._save_unlocked(state)
            return state, result

    def prune_export_dirs(self, removed_studios: list[dict[str, Any]], active_studios: list[dict[str, Any]]) -> int:
        """Delete orphaned cache directories belonging to removed or evicted studios."""
        exports_root = self.exports_dir.resolve()
        active_dirs: set[Path] = set()
        for studio in active_studios:
            raw = str(studio.get("last_3mf_path") or "").strip()
            if not raw:
                continue
            try:
                active_dirs.add(Path(raw).expanduser().resolve().parent)
            except OSError:
                continue

        removed_count = 0
        for studio in removed_studios:
            raw = str(studio.get("last_3mf_path") or "").strip()
            if not raw:
                continue
            try:
                folder = Path(raw).expanduser().resolve().parent
                folder.relative_to(exports_root)
            except Exception:
                continue
            if folder == exports_root or folder in active_dirs:
                continue
            if folder.is_dir():
                shutil.rmtree(folder, ignore_errors=True)
                removed_count += 1
                # Prune now-empty eid/did ancestor folders without touching exports_root itself.
                parent = folder.parent
                while parent != exports_root:
                    try:
                        parent.relative_to(exports_root)
                        if any(parent.iterdir()):
                            break
                        parent.rmdir()
                        parent = parent.parent
                    except OSError:
                        break
        return removed_count

    def public_snapshot(self, state: dict[str, Any] | None = None) -> dict[str, Any]:
        st = state if state is not None else self.load()
        cfg = st["settings"]
        ak = str(cfg.get("access_key") or "").strip()
        sk = str(cfg.get("secret_key") or "").strip()
        return {
            "settings": {
                "has_keys": bool(ak and sk),
                "access_key_preview": (ak[:4] + "..." + ak[-2:]) if len(ak) > 8 else ("set" if ak else ""),
                "base_url": cfg.get("base_url") or DEFAULT_BASE_URL,
                "bed_width_mm": float(cfg.get("bed_width_mm") or DEFAULT_BED_WIDTH_MM),
                "bed_depth_mm": float(cfg.get("bed_depth_mm") or DEFAULT_BED_DEPTH_MM),
                "stl_angle_tolerance": float(cfg.get("stl_angle_tolerance") or DEFAULT_STL_ANGLE_TOL),
                "stl_chord_tolerance": float(cfg.get("stl_chord_tolerance") or DEFAULT_STL_CHORD_TOL),
            },
            "studios": st.get("studios", []),
            "exports_dir": str(self.exports_dir),
        }

    def is_managed_export(self, candidate: Path) -> bool:
        try:
            resolved = candidate.expanduser().resolve()
            resolved.relative_to(self.exports_dir.resolve())
            return resolved.is_file() and resolved.suffix.lower() == ".3mf"
        except Exception:
            return False


def _call_export_studio(
    client: Any,
    *,
    did: str,
    mid: str,
    eid: str,
    out_dir: Path,
    configuration: str,
    angle_tolerance: float,
    chord_tolerance: float,
) -> tuple[str, list[Any], list[Any], list[str], int]:
    """Call core-dev's export_studio_data(...) with graceful fallback to legacy export_studio_bundle(...)."""
    if callable(getattr(client, "export_studio_data", None)):
        kwargs: dict[str, Any] = {
            "did": did,
            "wvm": "m",
            "wvmid": mid,
            "eid": eid,
            "out_dir": out_dir,
            "configuration": configuration,
            "angle_tolerance": angle_tolerance,
            "chord_tolerance": chord_tolerance,
        }
        try:
            sig = inspect.signature(client.export_studio_data)
            has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
            if not has_var_kw:
                kwargs = {k: v for k, v in kwargs.items() if k in sig.parameters}
        except (TypeError, ValueError):
            pass

        raw = client.export_studio_data(**kwargs)
        if isinstance(raw, tuple):
            # Contract: (mid, exported_parts, pauses, excluded_names, api_calls)
            res_mid = str(raw[0])
            res_parts = list(raw[1]) if len(raw) > 1 else []
            res_pauses = list(raw[2]) if len(raw) > 2 and raw[2] else []
            res_excluded = [str(x) for x in (raw[3] if len(raw) > 3 and raw[3] else [])]
            res_calls = int(raw[4]) if len(raw) > 4 and raw[4] is not None else 0
            return res_mid, res_parts, res_pauses, res_excluded, res_calls

        # Dataclass / namespace contract (StudioExportBundle)
        res_mid = str(getattr(raw, "microversion_id", getattr(raw, "mid", mid)))
        res_parts = list(getattr(raw, "exported_parts", getattr(raw, "parts", [])))
        res_pauses = list(getattr(raw, "pauses", []))
        res_excluded = [
            str(x)
            for x in getattr(raw, "excluded_names", getattr(raw, "excluded_parts", []))
        ]
        res_calls = int(getattr(raw, "api_calls", 0) or 0)
        return res_mid, res_parts, res_pauses, res_excluded, res_calls

    # Legacy fallback: export_studio_bundle(did, wvm, wvmid, eid, out_dir, configuration, ...)
    kwargs = {
        "did": did,
        "wvm": "m",
        "wvmid": mid,
        "eid": eid,
        "out_dir": out_dir,
        "configuration": configuration,
        "angle_tolerance": angle_tolerance,
        "chord_tolerance": chord_tolerance,
    }
    try:
        sig = inspect.signature(client.export_studio_bundle)
        has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
        if not has_var_kw:
            kwargs = {k: v for k, v in kwargs.items() if k in sig.parameters}
    except (TypeError, ValueError):
        pass

    res_mid, res_parts = client.export_studio_bundle(**kwargs)
    return str(res_mid), list(res_parts), [], [], 2 + len(res_parts)


def _unquote_orca_value(value: Any) -> str:
    """Strip matching outer double-quotes and unescape OrcaSlicer INI-serialized strings."""
    text = str(value or "").strip()
    if len(text) >= 2 and text[0] == '"' and text[-1] == '"':
        text = text[1:-1].replace('\\"', '"').replace("\\\\", "\\").strip()
    return text


def _parse_orca_serialized_list(raw: Any, *, split_commas: bool = False) -> list[str]:
    """Parse an OrcaSlicer full_config_value() vector (e.g. '"PETG MINI GREG";"PLA"') into a list."""
    if raw is None:
        return []
    if isinstance(raw, (list, tuple)):
        return [s for s in (_unquote_orca_value(item) for item in raw) if s]
    text = str(raw).strip()
    if not text:
        return []
    items: list[str] = []
    cur: list[str] = []
    in_quotes = False
    i = 0
    delims = {";", ","} if split_commas else {";"}
    while i < len(text):
        ch = text[i]
        if in_quotes:
            if ch == "\\" and i + 1 < len(text):
                cur.append(text[i + 1])
                i += 2
                continue
            if ch == '"':
                in_quotes = False
            else:
                cur.append(ch)
        else:
            if ch == '"':
                in_quotes = True
            elif ch in delims:
                token = "".join(cur).strip()
                if token:
                    items.append(token)
                cur = []
            else:
                cur.append(ch)
        i += 1
    token = "".join(cur).strip()
    if token:
        items.append(token)
    return items


def _clean_preset_id(value: Any) -> str:
    """Return a clean preset name, filtering out empty or project-embedded (.3mf) names."""
    text = _unquote_orca_value(value)
    if not text:
        return ""
    lower = text.lower()
    if lower.endswith(".3mf)") or (text.startswith("(") and text.endswith(")")):
        return ""
    return text


def _detect_host_orca_presets() -> dict[str, Any]:
    """Read active printer/process/filament preset IDs from OrcaSlicer's live host API.

    Must be called on OrcaSlicer's UI thread (e.g. inside on_message before spawning a
    background worker). Uses orca.host.preset_bundle() rather than reading OrcaSlicer.conf
    from disk (which OrcaSlicer's plugin audit hook blocks).
    """
    host = getattr(orca, "host", None)
    if host is None:
        return {}
    pb_fn = getattr(host, "preset_bundle", None)
    if not callable(pb_fn):
        return {}
    try:
        bundle = pb_fn()
    except Exception:
        return {}
    if bundle is None:
        return {}

    def _read_full(key: str) -> Any:
        fn = getattr(bundle, "full_config_value", None)
        if callable(fn):
            try:
                return fn(key)
            except Exception:
                return None
        return None

    def _read_collection_selected(attr_name: str) -> str:
        coll = getattr(bundle, attr_name, None)
        if coll is None:
            return ""
        for method_name in (
            "get_selected_preset_name",
            "selected_preset_name",
            "current_preset_name",
        ):
            cand = getattr(coll, method_name, None)
            try:
                val = cand() if callable(cand) else cand
            except Exception:
                val = None
            cleaned = _clean_preset_id(val)
            if cleaned:
                return cleaned
        for method_name in ("get_edited_preset", "get_selected_preset"):
            cand = getattr(coll, method_name, None)
            if callable(cand):
                try:
                    preset_obj = cand()
                    cleaned = _clean_preset_id(getattr(preset_obj, "name", ""))
                    if cleaned:
                        return cleaned
                except Exception:
                    pass
        return ""

    printer_id = _clean_preset_id(_read_full("printer_settings_id")) or _read_collection_selected(
        "printers"
    )
    print_id = _clean_preset_id(_read_full("print_settings_id")) or _read_collection_selected(
        "prints"
    )

    fil_ids: list[str] = [
        cleaned
        for item in _parse_orca_serialized_list(_read_full("filament_settings_id"))
        if (cleaned := _clean_preset_id(item))
    ]

    if not fil_ids:
        raw_fp = getattr(bundle, "filament_presets", None)
        try:
            fp_vals = raw_fp() if callable(raw_fp) else raw_fp
        except Exception:
            fp_vals = None
        if isinstance(fp_vals, (list, tuple)):
            for item in fp_vals:
                cleaned = _clean_preset_id(item)
                if cleaned:
                    fil_ids.append(cleaned)

    if not fil_ids:
        single_fil = _read_collection_selected("filaments")
        if single_fil:
            fil_ids.append(single_fil)

    result: dict[str, Any] = {}
    if printer_id:
        result["printer_settings_id"] = printer_id
        for scalar_key in ("printer_model", "printer_variant", "printer_technology"):
            sval = _unquote_orca_value(_read_full(scalar_key))
            if sval:
                result[scalar_key] = sval
        for list_key in ("nozzle_diameter", "nozzle_type"):
            lvals = _parse_orca_serialized_list(_read_full(list_key), split_commas=True)
            if lvals:
                result[list_key] = lvals
    if print_id:
        result["print_settings_id"] = print_id
    if fil_ids:
        result["filament_settings_id"] = fil_ids
        for fil_list_key in ("filament_colour", "filament_type"):
            fvals = _parse_orca_serialized_list(_read_full(fil_list_key))
            if fvals:
                result[fil_list_key] = fvals

    # Snapshot the full flattened active configuration so OrcaSlicer does not overwrite
    # line widths, G-code templates (e.g. before_layer_change_gcode), or printer/filament
    # settings with factory defaults when opening Metadata/project_settings.config.
    keys_fn = getattr(bundle, "full_config_keys", None)
    if printer_id and callable(keys_fn):
        try:
            all_keys = keys_fn()
        except Exception:
            all_keys = None
        if isinstance(all_keys, (list, tuple)):
            full_cfg: dict[str, Any] = {}
            for key in all_keys:
                if not isinstance(key, str) or not key:
                    continue
                val = _read_full(key)
                if val is not None:
                    full_cfg[key] = val

            # Overlay unflattened filament preset values (e.g. 6-variant extruder tables
            # like nozzle_temperature, pressure_advance, filament_extruder_variant) so
            # full_config_value()'s active-variant flattening doesn't clobber the other
            # filament variants in OrcaSlicer 2.5+.
            if len(fil_ids) <= 1:
                fil_preset = None
                for getter in (
                    lambda: getattr(host, "current_filament_preset", lambda: None)(),
                    lambda: getattr(getattr(bundle, "filaments", None), "get_edited_preset", lambda: None)(),
                    lambda: getattr(getattr(bundle, "filaments", None), "get_selected_preset", lambda: None)(),
                ):
                    try:
                        cand_preset = getter()
                        if cand_preset is not None and callable(getattr(cand_preset, "config_value", None)):
                            fil_preset = cand_preset
                            break
                    except Exception:
                        continue
                if fil_preset is not None:
                    fil_keys_fn = getattr(fil_preset, "config_keys", None)
                    try:
                        fil_keys = fil_keys_fn() if callable(fil_keys_fn) else all_keys
                    except Exception:
                        fil_keys = all_keys
                    if isinstance(fil_keys, (list, tuple)):
                        for fkey in fil_keys:
                            if not isinstance(fkey, str) or fkey not in full_cfg:
                                continue
                            if fkey in (
                                "from",
                                "name",
                                "version",
                                "inherits",
                                "filament_settings_id",
                                "different_settings_to_system",
                            ):
                                continue
                            try:
                                fval = fil_preset.config_value(fkey)
                            except Exception:
                                fval = None
                            if fval is not None:
                                full_cfg[fkey] = fval
                    # OrcaSlicer 2.5+ requires filament_self_index to have the same
                    # length as filament_extruder_variant (e.g. 6 entries for 6 variants).
                    fev_vals = _parse_orca_serialized_list(full_cfg.get("filament_extruder_variant"))
                    if len(fev_vals) > 1 and "filament_self_index" in full_cfg:
                        fsi_vals = _parse_orca_serialized_list(
                            full_cfg.get("filament_self_index"), split_commas=True
                        )
                        if len(fsi_vals) != len(fev_vals):
                            base_idx = fsi_vals[0] if fsi_vals else "1"
                            full_cfg["filament_self_index"] = [base_idx] * len(fev_vals)

            if full_cfg:
                result["full_config"] = full_cfg
    return result


def _call_compile_orca_3mf(
    mesh_parts: list[Any],
    *,
    output_path: Path,
    assembly_name: str,
    bed_size: tuple[float, float],
    pauses: list[Any],
    project_presets: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Invoke compile_orca_3mf, forwarding pauses and project_presets when supported."""
    kwargs: dict[str, Any] = {
        "output_path": output_path,
        "assembly_name": assembly_name,
        "bed_size": bed_size,
    }
    try:
        sig = inspect.signature(compile_orca_3mf)
        has_var_kw = any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        )
        if "pauses" in sig.parameters or has_var_kw:
            kwargs["pauses"] = pauses
        if project_presets and ("project_presets" in sig.parameters or has_var_kw):
            kwargs["project_presets"] = project_presets
    except (TypeError, ValueError):
        pass
    return compile_orca_3mf(mesh_parts, **kwargs)


def _build_network_permissions(storage_dir: Path | None = None) -> list[str]:
    """Compute network_http allowlist from saved base_url, default Onshape host, and redirect patterns."""
    hosts: list[str] = [DEFAULT_BASE_URL]
    try:
        store = OnshapePluginStore(storage_dir or _resolve_storage_dir())
        saved_base = str(store.load().get("settings", {}).get("base_url") or "").strip()
        if saved_base:
            validated = _validate_https_base_url(saved_base)
            if validated not in hosts:
                hosts.append(validated)
    except Exception:
        pass
    for pattern in _STANDARD_REDIRECT_HOSTS:
        if pattern not in hosts:
            hosts.append(pattern)
    return hosts


CONFIG_UI_HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Onshape Bridge Configuration</title>
<style>
  :root {
    --bg: #181a1f;
    --panel: #20242c;
    --panel-2: #14171c;
    --border: #2e3440;
    --text: #eceff4;
    --muted: #9aa5b5;
    --accent: #00ae42;
    --accent-hover: #00c44b;
    --danger: #ef4444;
    --mono: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    background: var(--bg);
    color: var(--text);
    padding: 14px 16px 20px;
    line-height: 1.45;
  }
  .stack { display: flex; flex-direction: column; gap: 12px; max-width: 720px; }
  .section {
    background: var(--panel); border: 1px solid var(--border);
    border-radius: 9px; padding: 14px; display: flex; flex-direction: column; gap: 10px;
  }
  .title { font-size: 12px; font-weight: 600; text-transform: uppercase; letter-spacing: 0.04em; color: var(--muted); }
  .row { display: flex; gap: 10px; align-items: flex-end; flex-wrap: wrap; }
  .row-between { display: flex; gap: 10px; align-items: center; justify-content: space-between; flex-wrap: wrap; }
  label { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: var(--muted); flex: 1; min-width: 150px; }
  input[type="text"], input[type="password"], input[type="number"] {
    background: var(--panel-2); border: 1px solid var(--border); border-radius: 6px;
    color: var(--text); padding: 8px 10px; font-size: 13px; width: 100%;
  }
  input:focus { outline: none; border-color: var(--accent); }
  button {
    background: var(--accent); color: #09130c; border: none; border-radius: 6px;
    padding: 7px 12px; font-size: 12.5px; font-weight: 600; cursor: pointer;
  }
  button:hover { background: var(--accent-hover); }
  button.secondary { background: #2b313c; color: var(--text); border: 1px solid var(--border); font-weight: 500; }
  button.secondary:hover { background: #343b48; }
  button.small { padding: 4px 9px; font-size: 11.5px; }
  button.danger { background: rgba(239,68,68,0.16); color: #fca5a5; border: 1px solid rgba(239,68,68,0.4); }
  button.danger:hover { background: rgba(239,68,68,0.28); }
  .mono { font-family: var(--mono); font-size: 11px; color: var(--muted); }
  .msg {
    display: none; padding: 8px 10px; border-radius: 7px; font-size: 12.5px;
    border: 1px solid var(--border); background: var(--panel-2);
  }
  .msg.visible { display: block; }
  .msg.ok { border-color: rgba(0,174,66,0.5); color: #86efac; }
  .msg.err { border-color: rgba(239,68,68,0.55); color: #fecaca; }
</style>
</head>
<body>
<div class="stack">
  <div class="section">
    <div class="title">Onshape API Credentials</div>
    <div class="row">
      <label>Access Key
        <input id="cfg-ak" type="text" placeholder="Onshape Access Key" autocomplete="off" />
      </label>
      <label>Secret Key
        <input id="cfg-sk" type="password" placeholder="Onshape Secret Key" autocomplete="off" />
      </label>
      <button id="cfg-toggle-sk" class="secondary small" type="button" style="margin-bottom:2px;">Show</button>
    </div>
    <div class="row">
      <label>Onshape Base URL (https:// required)
        <input id="cfg-base-url" type="text" value="https://cad.onshape.com" />
      </label>
    </div>
    <div class="mono">Generate keys at https://dev-portal.onshape.com/keys (enable "Application can read your documents").</div>
  </div>

  <div class="section">
    <div class="title">Build Plate &amp; STL Export</div>
    <div class="row">
      <label style="max-width:150px">Bed Width (mm)
        <input id="cfg-bed-w" type="number" step="1" min="50" value="180" />
      </label>
      <label style="max-width:150px">Bed Depth (mm)
        <input id="cfg-bed-d" type="number" step="1" min="50" value="180" />
      </label>
      <label style="max-width:150px">STL Angle Tol (rad)
        <input id="cfg-angle-tol" type="number" step="0.01" min="0.005" value="0.08" />
      </label>
      <label style="max-width:150px">STL Chord Tol (mm)
        <input id="cfg-chord-tol" type="number" step="0.005" min="0.001" value="0.02" />
      </label>
    </div>
    <div class="row">
      <span class="mono">Bed Presets:</span>
      <button class="secondary small js-preset" data-w="180" data-d="180" type="button">180×180 MINI</button>
      <button class="secondary small js-preset" data-w="250" data-d="250" type="button">250×250</button>
      <button class="secondary small js-preset" data-w="256" data-d="256" type="button">256×256</button>
    </div>
  </div>

  <div class="row-between">
    <div class="row">
      <button id="cfg-save" type="button">Save Configuration</button>
      <button id="cfg-clear-keys" class="danger" type="button">Clear Keys</button>
    </div>
    <span class="mono">Use "Test Connection" in the Onshape tab to verify.</span>
  </div>
  <div id="cfg-msg" class="msg"></div>
</div>

<script>
  const $ = (id) => document.getElementById(id);
  function showMsg(text, kind) {
    const el = $('cfg-msg');
    el.textContent = text;
    el.className = 'msg visible' + (kind ? ' ' + kind : '');
  }
  function applyCfg(raw) {
    let cfg = raw || {};
    if (typeof cfg === 'string') {
      try { cfg = JSON.parse(cfg); } catch (_) { cfg = {}; }
    }
    $('cfg-ak').value = cfg.access_key || '';
    $('cfg-sk').value = cfg.secret_key || '';
    $('cfg-base-url').value = cfg.base_url || 'https://cad.onshape.com';
    $('cfg-bed-w').value = cfg.bed_width_mm ?? 180;
    $('cfg-bed-d').value = cfg.bed_depth_mm ?? 180;
    $('cfg-angle-tol').value = cfg.stl_angle_tolerance ?? 0.08;
    $('cfg-chord-tol').value = cfg.stl_chord_tolerance ?? 0.02;
  }
  async function loadInitial() {
    try {
      if (window.orca && typeof window.orca.getConfig === 'function') {
        const res = await window.orca.getConfig();
        applyCfg(res);
      }
    } catch (e) {
      showMsg('Could not load saved config: ' + e, 'err');
    }
  }
  async function persist(cfg) {
    if (!window.orca || typeof window.orca.saveConfig !== 'function') {
      showMsg('OrcaSlicer config bridge unavailable in this view.', 'err');
      return false;
    }
    try {
      await window.orca.saveConfig(cfg);
      return true;
    } catch (_) {
      try {
        await window.orca.saveConfig(JSON.stringify(cfg));
        return true;
      } catch (e2) {
        showMsg('Failed to save configuration: ' + e2, 'err');
        return false;
      }
    }
  }
  $('cfg-toggle-sk').addEventListener('click', () => {
    const inp = $('cfg-sk');
    const hidden = inp.type === 'password';
    inp.type = hidden ? 'text' : 'password';
    $('cfg-toggle-sk').textContent = hidden ? 'Hide' : 'Show';
  });
  document.querySelectorAll('.js-preset').forEach((btn) => {
    btn.addEventListener('click', () => {
      $('cfg-bed-w').value = btn.dataset.w;
      $('cfg-bed-d').value = btn.dataset.d;
    });
  });
  $('cfg-save').addEventListener('click', async () => {
    const baseUrl = ($('cfg-base-url').value || '').trim() || 'https://cad.onshape.com';
    if (!baseUrl.startsWith('https://')) {
      showMsg('Onshape Base URL must start with https://', 'err');
      return;
    }
    const payload = {
      access_key: ($('cfg-ak').value || '').trim(),
      secret_key: ($('cfg-sk').value || '').trim(),
      base_url: baseUrl.replace(/\/+$/, ''),
      bed_width_mm: Math.max(50, Number($('cfg-bed-w').value) || 180),
      bed_depth_mm: Math.max(50, Number($('cfg-bed-d').value) || 180),
      stl_angle_tolerance: Math.max(0.005, Number($('cfg-angle-tol').value) || 0.08),
      stl_chord_tolerance: Math.max(0.001, Number($('cfg-chord-tol').value) || 0.02),
    };
    if (await persist(payload)) {
      showMsg('Configuration saved.', 'ok');
    }
  });
  $('cfg-clear-keys').addEventListener('click', async () => {
    $('cfg-ak').value = '';
    $('cfg-sk').value = '';
    const baseUrl = (($('cfg-base-url').value || '').trim() || 'https://cad.onshape.com').replace(/\/+$/, '');
    const payload = {
      access_key: '',
      secret_key: '',
      base_url: baseUrl,
      bed_width_mm: Math.max(50, Number($('cfg-bed-w').value) || 180),
      bed_depth_mm: Math.max(50, Number($('cfg-bed-d').value) || 180),
      stl_angle_tolerance: Math.max(0.005, Number($('cfg-angle-tol').value) || 0.08),
      stl_chord_tolerance: Math.max(0.001, Number($('cfg-chord-tol').value) || 0.02),
    };
    if (await persist(payload)) {
      showMsg('Saved API keys cleared.', 'ok');
    }
  });
  loadInitial();
</script>
</body>
</html>
"""


PAGE_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<title>Onshape Bridge</title>
<style>
  :root {
    --bg: #181a1f;
    --panel: #20242c;
    --panel-2: #14171c;
    --border: #2e3440;
    --text: #eceff4;
    --muted: #9aa5b5;
    --accent: #00ae42;
    --accent-hover: #00c44b;
    --warn: #f59e0b;
    --danger: #ef4444;
    --info: #38bdf8;
    --mono: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
  }
  * { box-sizing: border-box; margin: 0; padding: 0; }
  body {
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    background: var(--bg);
    color: var(--text);
    padding: 20px 24px 36px;
    line-height: 1.45;
  }
  .shell { max-width: 1020px; margin: 0 auto; display: flex; flex-direction: column; gap: 16px; }
  header {
    display: flex; align-items: center; justify-content: space-between; gap: 12px;
    border-bottom: 1px solid var(--border); padding-bottom: 12px; flex-wrap: wrap;
  }
  h1 { font-size: 18px; font-weight: 650; letter-spacing: -0.01em; }
  .subtitle { font-size: 12px; color: var(--muted); margin-top: 2px; }
  .row { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }
  .row-between { display: flex; gap: 10px; align-items: center; justify-content: space-between; flex-wrap: wrap; }
  .card {
    background: var(--panel); border: 1px solid var(--border);
    border-radius: 10px; padding: 16px; display: flex; flex-direction: column; gap: 12px;
  }
  .card-title { font-size: 13px; font-weight: 600; text-transform: uppercase; letter-spacing: 0.04em; color: var(--muted); }
  label { display: flex; flex-direction: column; gap: 5px; font-size: 12px; color: var(--muted); flex: 1; min-width: 170px; }
  label.inline-check {
    flex-direction: row; align-items: center; gap: 6px; flex: 0 0 auto; min-width: 0;
    cursor: pointer; user-select: none; color: var(--text); font-size: 12px;
  }
  input[type="text"], input[type="password"], input[type="number"] {
    background: var(--panel-2); border: 1px solid var(--border); border-radius: 7px;
    color: var(--text); padding: 9px 11px; font-size: 13px; width: 100%;
  }
  input:focus { outline: none; border-color: var(--accent); }
  button {
    background: var(--accent); color: #09130c; border: none; border-radius: 7px;
    padding: 8px 13px; font-size: 12.5px; font-weight: 600; cursor: pointer;
    transition: background 0.12s ease, opacity 0.12s ease;
  }
  button:hover { background: var(--accent-hover); }
  button:disabled { opacity: 0.5; cursor: not-allowed; }
  button.secondary {
    background: #2b313c; color: var(--text); border: 1px solid var(--border); font-weight: 500;
  }
  button.secondary:hover { background: #343b48; }
  button.small { padding: 5px 10px; font-size: 12px; }
  button.danger { background: rgba(239,68,68,0.16); color: #fca5a5; border: 1px solid rgba(239,68,68,0.4); }
  button.danger:hover { background: rgba(239,68,68,0.28); }
  button.danger-confirm { background: #dc2626; color: #fff; border: 1px solid #ef4444; }
  .status-banner {
    display: none; padding: 10px 12px; border-radius: 8px; font-size: 13px;
    border: 1px solid var(--border); background: var(--panel-2);
  }
  .status-banner.visible { display: block; }
  .status-banner.ok { border-color: rgba(0,174,66,0.5); color: #86efac; }
  .status-banner.warn { border-color: rgba(245,158,11,0.55); color: #fde68a; }
  .status-banner.err { border-color: rgba(239,68,68,0.55); color: #fecaca; white-space: pre-wrap; }
  .config-hint {
    display: none; padding: 10px 12px; border-radius: 8px; font-size: 12.5px;
    border: 1px solid rgba(245,158,11,0.45); background: rgba(245,158,11,0.1); color: #fde68a;
  }
  .config-hint.visible { display: block; }
  .studio-list { display: flex; flex-direction: column; gap: 10px; }
  .studio-item {
    background: var(--panel-2); border: 1px solid var(--border); border-radius: 8px;
    padding: 12px; display: flex; flex-direction: column; gap: 8px;
  }
  .studio-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; flex-wrap: wrap; }
  .studio-name { font-size: 14px; font-weight: 600; display: flex; align-items: center; gap: 7px; flex-wrap: wrap; }
  .mono { font-family: var(--mono); font-size: 11px; color: var(--muted); word-break: break-all; }
  .badge {
    display: inline-flex; align-items: center; gap: 4px; font-family: var(--mono);
    font-size: 11px; padding: 2px 7px; border-radius: 999px;
    background: #262c36; color: #cbd5e1; border: 1px solid var(--border);
  }
  .badge-ok { background: rgba(0,174,66,0.16); color: #86efac; border-color: rgba(0,174,66,0.45); }
  .badge-warn { background: rgba(245,158,11,0.18); color: #fde68a; border-color: rgba(245,158,11,0.45); }
  .badge-info { background: rgba(56,189,248,0.16); color: #7dd3fc; border-color: rgba(56,189,248,0.4); }
  .badge-err { background: rgba(239,68,68,0.18); color: #fca5a5; border-color: rgba(239,68,68,0.45); }
  .section-box {
    background: var(--panel-2); border: 1px solid var(--border); border-radius: 8px;
    padding: 10px 12px; display: flex; flex-direction: column; gap: 8px;
  }
  .section-label { font-size: 11px; font-weight: 600; text-transform: uppercase; letter-spacing: 0.04em; color: var(--muted); }
  .asm-block {
    background: var(--panel-2); border: 1px solid var(--border); border-radius: 8px; overflow: hidden;
  }
  .asm-header {
    display: flex; justify-content: space-between; align-items: center; gap: 8px; flex-wrap: wrap;
    padding: 8px 12px; background: rgba(255,255,255,0.03); border-bottom: 1px solid var(--border);
  }
  .asm-title { font-size: 13px; font-weight: 600; }
  .parts-table { width: 100%; border-collapse: collapse; font-size: 12px; }
  .parts-table th, .parts-table td { text-align: left; padding: 6px 10px; border-top: 1px solid var(--border); }
  .parts-table th { color: var(--muted); font-weight: 500; border-top: none; font-size: 11px; }
  .role-tag { font-family: var(--mono); font-size: 11px; padding: 2px 6px; border-radius: 4px; background: #262c36; color: #cbd5e1; }
  .role-support_enforcer { background: rgba(22,163,74,0.22); color: #86efac; }
  .role-support_blocker { background: rgba(220,38,38,0.22); color: #fca5a5; }
  .role-modifier_part { background: rgba(245,158,11,0.22); color: #fde68a; }
  .role-negative_part { background: rgba(148,163,184,0.22); color: #cbd5e1; }
  .empty { font-size: 13px; color: var(--muted); padding: 8px 0; }
</style>
</head>
<body>
<div class="shell">
  <header>
    <div>
      <h1>Onshape Bridge</h1>
      <div class="subtitle">Pull Part Studios with Composite Assemblies, Print Pauses, Multi-Plate &amp; Orca overrides straight into OrcaSlicer (.3mf).</div>
    </div>
    <div class="row">
      <span id="key-state" class="mono">Config: checking...</span>
      <button id="btn-test-conn" class="secondary small" type="button">Test Connection</button>
    </div>
  </header>

  <div id="config-hint" class="config-hint">
    Onshape API keys are not configured yet. Open <strong>File → Plugins → Onshape Bridge → Config</strong> to enter your Access Key, Secret Key, and build plate size.
  </div>

  <section class="card">
    <div class="card-title">Pull Onshape Part Studio</div>
    <div class="row">
      <label style="flex:3; min-width:300px">Part Studio URL
        <input id="inp-url" type="text" placeholder="https://cad.onshape.com/documents/.../w/.../e/..." />
      </label>
      <label style="flex:1; min-width:160px">Label (optional)
        <input id="inp-label" type="text" placeholder="e.g. Sensor Bracket" />
      </label>
    </div>
    <div class="row-between">
      <div class="row">
        <button id="btn-pull-open" type="button">Pull &amp; Open in Orca</button>
        <button id="btn-pull-only" class="secondary" type="button">Compile Only</button>
        <label class="inline-check">
          <input id="chk-force-pull" type="checkbox" />
          Force Pull (bypass cache)
        </label>
      </div>
    </div>
    <div id="status-banner" class="status-banner"></div>
  </section>

  <section id="last-result-card" class="card" style="display:none">
    <div class="row-between">
      <div class="card-title">Latest Compiled .3mf</div>
      <div class="row">
        <button id="btn-last-open" type="button">Open in Orca</button>
        <button id="btn-last-reveal" class="secondary" type="button">Reveal File</button>
      </div>
    </div>
    <div id="last-badges" class="row"></div>
    <div id="last-path" class="mono"></div>
    <div id="last-warnings" class="section-box" style="display:none"></div>
    <div id="last-plates" class="section-box" style="display:none"></div>
    <div id="last-pauses" class="section-box" style="display:none"></div>
    <div id="last-excluded" class="section-box" style="display:none"></div>
    <div id="last-assemblies" style="display:flex; flex-direction:column; gap:10px;"></div>
  </section>

  <section class="card">
    <div class="row-between">
      <div class="card-title">Pinned Part Studios</div>
      <button id="btn-check-updates" class="secondary small" type="button">Check Updates</button>
    </div>
    <div id="studio-list" class="studio-list">
      <div class="empty">No Part Studios pulled yet. Paste an Onshape URL above to get started.</div>
    </div>
  </section>
</div>

<script>
  const state = { busy: false, lastPath: '', studios: [], pendingRemoveId: '', pendingRemoveTimer: null };
  const $ = (id) => document.getElementById(id);

  function setStatus(msg, kind = '') {
    const el = $('status-banner');
    el.textContent = msg;
    el.className = 'status-banner visible' + (kind ? ' ' + kind : '');
  }

  function setBusy(isBusy) {
    state.busy = isBusy;
    $('btn-pull-open').disabled = isBusy;
    $('btn-pull-only').disabled = isBusy;
    $('btn-check-updates').disabled = isBusy;
    $('btn-test-conn').disabled = isBusy;
    document.querySelectorAll('.js-busy-btn').forEach((b) => { b.disabled = isBusy; });
  }

  function makeBadge(text, cls = '') {
    const el = document.createElement('span');
    el.className = 'badge' + (cls ? ' ' + cls : '');
    el.textContent = text;
    return el;
  }

  function renderLastResult(info, meta) {
    if (!info || !info.compiled_3mf) return;
    state.lastPath = info.compiled_3mf;
    $('last-result-card').style.display = 'flex';
    $('last-path').textContent = info.compiled_3mf;

    const badges = $('last-badges');
    badges.innerHTML = '';
    if (info.microversion_id) badges.appendChild(makeBadge('mv ' + String(info.microversion_id).slice(0, 10)));
    const objects = info.objects || [];
    const plates = info.plates || [];
    const pauses = info.pauses || [];
    const excluded = info.excluded_parts || [];
    const warnings = info.warnings || [];
    badges.appendChild(makeBadge((objects.length || 1) + ' assembly' + ((objects.length || 1) === 1 ? '' : 'ies')));
    badges.appendChild(makeBadge((info.part_count ?? (info.parts || []).length) + ' parts'));
    if (plates.length > 0) badges.appendChild(makeBadge(plates.length + ' plate' + (plates.length === 1 ? '' : 's'), plates.length > 1 ? 'badge-info' : ''));
    if (pauses.length > 0) badges.appendChild(makeBadge(pauses.length + ' pause' + (pauses.length === 1 ? '' : 's'), 'badge-warn'));
    if (typeof info.api_calls === 'number') badges.appendChild(makeBadge('API calls: ' + info.api_calls, info.api_calls <= 3 ? 'badge-ok' : 'badge-info'));
    if (meta && meta.unchanged) badges.appendChild(makeBadge('Up to date (cache hit)', 'badge-ok'));
    else if (meta && meta.cached) badges.appendChild(makeBadge('Cache hit', 'badge-ok'));

    const warnBox = $('last-warnings');
    warnBox.innerHTML = '';
    if (warnings.length) {
      warnBox.style.display = 'flex';
      const lbl = document.createElement('div');
      lbl.className = 'section-label';
      lbl.textContent = 'Compiler Warnings';
      warnBox.appendChild(lbl);
      for (const w of warnings) {
        const line = document.createElement('div');
        line.className = 'mono';
        line.style.color = '#fde68a';
        line.textContent = '• ' + w;
        warnBox.appendChild(line);
      }
    } else {
      warnBox.style.display = 'none';
    }

    const plateBox = $('last-plates');
    plateBox.innerHTML = '';
    if (plates.length > 1) {
      plateBox.style.display = 'flex';
      const lbl = document.createElement('div');
      lbl.className = 'section-label';
      lbl.textContent = 'Build Plates (' + plates.length + ')';
      plateBox.appendChild(lbl);
      const row = document.createElement('div');
      row.className = 'row';
      for (const pl of plates) {
        const names = (pl.instances || []).map((i) => i.object_name).join(', ') || 'empty';
        row.appendChild(makeBadge('Plate ' + pl.plater_id + ': ' + names + ' (filaments: ' + (pl.filament_maps || '1') + ')', 'badge-info'));
      }
      plateBox.appendChild(row);
    } else {
      plateBox.style.display = 'none';
    }

    const pauseBox = $('last-pauses');
    pauseBox.innerHTML = '';
    if (pauses.length) {
      pauseBox.style.display = 'flex';
      const lbl = document.createElement('div');
      lbl.className = 'section-label';
      lbl.textContent = 'Print Pauses (' + pauses.length + ')';
      pauseBox.appendChild(lbl);
      const row = document.createElement('div');
      row.className = 'row';
      for (const pz of pauses) {
        const gcodeTag = pz.is_custom_gcode ? ' [custom G-code]' : '';
        row.appendChild(makeBadge('Plate ' + pz.plate_id + ' @ Z=' + Number(pz.top_z_mm).toFixed(2) + 'mm — ' + (pz.note || 'Pause') + gcodeTag, 'badge-warn'));
      }
      pauseBox.appendChild(row);
    } else {
      pauseBox.style.display = 'none';
    }

    const exclBox = $('last-excluded');
    exclBox.innerHTML = '';
    if (excluded.length) {
      exclBox.style.display = 'flex';
      const lbl = document.createElement('div');
      lbl.className = 'section-label';
      lbl.textContent = 'Excluded Parts (skipped before STL export)';
      exclBox.appendChild(lbl);
      const row = document.createElement('div');
      row.className = 'row';
      for (const name of excluded) row.appendChild(makeBadge(name));
      exclBox.appendChild(row);
    } else {
      exclBox.style.display = 'none';
    }

    const asmContainer = $('last-assemblies');
    asmContainer.innerHTML = '';
    const groups = objects.length
      ? objects
      : [{ id: '1', name: 'Assembly', extruder: '1', overrides: info.object_overrides || {}, parts: info.parts || [] }];

    for (const grp of groups) {
      const box = document.createElement('div');
      box.className = 'asm-block';

      const hdr = document.createElement('div');
      hdr.className = 'asm-header';

      const left = document.createElement('div');
      left.className = 'row';
      const title = document.createElement('span');
      title.className = 'asm-title';
      title.textContent = grp.name || 'Assembly';
      left.appendChild(title);
      left.appendChild(makeBadge('Extruder ' + (grp.extruder || '1')));

      const ovText = document.createElement('div');
      ovText.className = 'mono';
      const ovEntries = Object.entries(grp.overrides || {});
      ovText.textContent = ovEntries.length
        ? 'Object overrides: ' + ovEntries.map(([k, v]) => k + '=' + v).join(', ')
        : 'Object overrides: none';

      hdr.append(left, ovText);
      box.appendChild(hdr);

      const tbl = document.createElement('table');
      tbl.className = 'parts-table';
      tbl.innerHTML = '<thead><tr><th>Part</th><th>Subtype</th><th>Extruder</th><th>Part Overrides</th></tr></thead>';
      const tbody = document.createElement('tbody');
      for (const part of (grp.parts || [])) {
        const tr = document.createElement('tr');
        const tdName = document.createElement('td');
        tdName.textContent = part.name || '?';
        const tdSub = document.createElement('td');
        const tag = document.createElement('span');
        tag.className = 'role-tag role-' + (part.subtype || 'normal_part');
        tag.textContent = part.subtype || 'normal_part';
        tdSub.appendChild(tag);
        const tdExt = document.createElement('td');
        tdExt.className = 'mono';
        tdExt.textContent = 'E' + (part.extruder || grp.extruder || '1');
        const tdOv = document.createElement('td');
        tdOv.className = 'mono';
        const ovs = Object.entries(part.overrides || {}).map(([k, v]) => k + '=' + v);
        tdOv.textContent = ovs.length ? ovs.join(', ') : '—';
        tr.append(tdName, tdSub, tdExt, tdOv);
        tbody.appendChild(tr);
      }
      tbl.appendChild(tbody);
      box.appendChild(tbl);
      asmContainer.appendChild(box);
    }
  }

  function renderStudios(studios) {
    state.studios = studios || [];
    const list = $('studio-list');
    list.innerHTML = '';
    if (!state.studios.length) {
      const empty = document.createElement('div');
      empty.className = 'empty';
      empty.textContent = 'No Part Studios pulled yet. Paste an Onshape URL above to get started.';
      list.appendChild(empty);
      return;
    }

    for (const s of state.studios) {
      const item = document.createElement('div');
      item.className = 'studio-item';

      const head = document.createElement('div');
      head.className = 'studio-head';

      const meta = document.createElement('div');
      const title = document.createElement('div');
      title.className = 'studio-name';
      const nameText = document.createElement('span');
      nameText.textContent = s.label || ('Part Studio ' + (s.eid || '').slice(0, 8));
      title.appendChild(nameText);

      if (s.wvm) {
        const refLabel = s.wvm === 'w' ? 'Branch' : (s.wvm === 'v' ? 'Version' : 'Microversion');
        title.appendChild(makeBadge(refLabel + ' ' + String(s.wvmid || '').slice(0, 6)));
      }
      if (s.configuration) {
        title.appendChild(makeBadge('cfg: ' + s.configuration, 'badge-info'));
      }
      if (s.update_status === 'up_to_date') {
        title.appendChild(makeBadge('Up to date', 'badge-ok'));
      } else if (s.update_status === 'update_available') {
        title.appendChild(makeBadge('Update available', 'badge-warn'));
      } else if (s.update_status === 'error') {
        title.appendChild(makeBadge('Check failed', 'badge-err'));
      }

      const urlLine = document.createElement('div');
      urlLine.className = 'mono';
      urlLine.textContent = s.url || '';

      const infoParts = [
        'Parts: ' + (s.last_part_count ?? '?'),
        'mv: ' + ((s.last_microversion || '').slice(0, 10) || '—'),
      ];
      if ((s.plate_count || 1) > 1) infoParts.push('Plates: ' + s.plate_count);
      if ((s.pause_count || 0) > 0) infoParts.push('Pauses: ' + s.pause_count);
      if (s.last_pulled_at) infoParts.push(s.last_pulled_at);
      const infoLine = document.createElement('div');
      infoLine.className = 'mono';
      infoLine.textContent = infoParts.join(' · ');

      meta.append(title, urlLine, infoLine);

      const btns = document.createElement('div');
      btns.className = 'row';

      const btnReload = document.createElement('button');
      btnReload.type = 'button';
      btnReload.className = 'small js-busy-btn';
      btnReload.textContent = 'Reload Latest';
      btnReload.disabled = state.busy;
      btnReload.addEventListener('click', () => {
        setBusy(true);
        setStatus('Checking Onshape microversion...');
        orca.postMessage({ type: 'reload_studio', id: s.id, open_after: true, force: false });
      });

      const btnForce = document.createElement('button');
      btnForce.type = 'button';
      btnForce.className = 'secondary small js-busy-btn';
      btnForce.textContent = 'Force Pull';
      btnForce.disabled = state.busy;
      btnForce.addEventListener('click', () => {
        setBusy(true);
        setStatus('Force-pulling fresh STLs from Onshape...');
        orca.postMessage({ type: 'reload_studio', id: s.id, open_after: true, force: true });
      });

      const btnOpen = document.createElement('button');
      btnOpen.type = 'button';
      btnOpen.className = 'secondary small';
      btnOpen.textContent = 'Open .3mf';
      btnOpen.disabled = !s.last_3mf_path;
      btnOpen.addEventListener('click', () => {
        orca.postMessage({ type: 'open_3mf', path: s.last_3mf_path });
      });

      const btnReveal = document.createElement('button');
      btnReveal.type = 'button';
      btnReveal.className = 'secondary small';
      btnReveal.textContent = 'Reveal File';
      btnReveal.disabled = !s.last_3mf_path;
      btnReveal.addEventListener('click', () => {
        orca.postMessage({ type: 'reveal_3mf', path: s.last_3mf_path });
      });

      const btnDel = document.createElement('button');
      btnDel.type = 'button';
      const isConfirming = state.pendingRemoveId === s.id;
      btnDel.className = (isConfirming ? 'danger-confirm' : 'danger') + ' small';
      btnDel.textContent = isConfirming ? 'Confirm Remove?' : 'Remove';
      btnDel.addEventListener('click', () => {
        if (state.pendingRemoveId === s.id) {
          state.pendingRemoveId = '';
          if (state.pendingRemoveTimer) clearTimeout(state.pendingRemoveTimer);
          orca.postMessage({ type: 'remove_studio', id: s.id });
        } else {
          state.pendingRemoveId = s.id;
          if (state.pendingRemoveTimer) clearTimeout(state.pendingRemoveTimer);
          renderStudios(state.studios);
          state.pendingRemoveTimer = setTimeout(() => {
            if (state.pendingRemoveId === s.id) {
              state.pendingRemoveId = '';
              renderStudios(state.studios);
            }
          }, 4000);
        }
      });

      btns.append(btnReload, btnForce, btnOpen, btnReveal, btnDel);
      head.append(meta, btns);
      item.appendChild(head);
      list.appendChild(item);
    }
  }

  function applySnapshot(snap) {
    const cfg = snap.settings || {};
    const bedLabel = (cfg.bed_width_mm || 180) + '×' + (cfg.bed_depth_mm || 180) + ' mm';
    $('key-state').textContent = cfg.has_keys
      ? 'Keys: configured (' + (cfg.access_key_preview || 'ok') + ') · ' + bedLabel
      : 'Keys: not set · ' + bedLabel;
    $('config-hint').classList.toggle('visible', !cfg.has_keys);
    renderStudios(snap.studios || []);
  }

  $('btn-test-conn').addEventListener('click', () => {
    setBusy(true);
    setStatus('Testing Onshape API connection...');
    orca.postMessage({ type: 'test_connection' });
  });

  window.addEventListener('focus', () => {
    if (!state.busy) orca.postMessage({ type: 'ready' });
  });
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && !state.busy) orca.postMessage({ type: 'ready' });
  });

  $('btn-check-updates').addEventListener('click', () => {
    setBusy(true);
    setStatus('Checking pinned studios for new Onshape commits...');
    orca.postMessage({ type: 'check_updates' });
  });

  function triggerPull(openAfter) {
    const url = $('inp-url').value.trim();
    if (!url) {
      setStatus('Paste an Onshape Part Studio URL first.', 'err');
      return;
    }
    setBusy(true);
    setStatus('Pulling Part Studio from Onshape...');
    orca.postMessage({
      type: 'pull_url',
      url,
      label: $('inp-label').value.trim(),
      open_after: openAfter,
      force: $('chk-force-pull').checked,
    });
  }

  $('btn-pull-open').addEventListener('click', () => triggerPull(true));
  $('btn-pull-only').addEventListener('click', () => triggerPull(false));
  for (const inputId of ['inp-url', 'inp-label']) {
    $(inputId).addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter' && !state.busy) {
        ev.preventDefault();
        triggerPull(true);
      }
    });
  }
  $('btn-last-open').addEventListener('click', () => {
    if (state.lastPath) orca.postMessage({ type: 'open_3mf', path: state.lastPath });
  });
  $('btn-last-reveal').addEventListener('click', () => {
    if (state.lastPath) orca.postMessage({ type: 'reveal_3mf', path: state.lastPath });
  });

  orca.onMessage((msg) => {
    if (!msg || typeof msg !== 'object') return;
    if (msg.type === 'state') {
      applySnapshot(msg.snapshot || {});
    } else if (msg.type === 'progress') {
      setStatus(msg.message || 'Working...');
    } else if (msg.type === 'settings_saved') {
      applySnapshot(msg.snapshot || {});
      setStatus(msg.message || 'Settings saved.', 'ok');
    } else if (msg.type === 'updates_checked') {
      setBusy(false);
      applySnapshot(msg.snapshot || {});
      const nUp = msg.updates_available || 0;
      const checked = msg.checked || 0;
      const calls = msg.api_calls ?? checked;
      setStatus(
        nUp > 0
          ? nUp + ' of ' + checked + ' pinned studio(s) have updates available (' + calls + ' API call' + (calls === 1 ? '' : 's') + ').'
          : 'All ' + checked + ' pinned studio(s) are up to date (' + calls + ' API call' + (calls === 1 ? '' : 's') + ').',
        nUp > 0 ? 'warn' : 'ok'
      );
    } else if (msg.type === 'pull_complete') {
      setBusy(false);
      applySnapshot(msg.snapshot || {});
      renderLastResult(msg.result || {}, msg);
      const suffix = msg.open_note ? ' — ' + msg.open_note : '';
      const prefix = msg.unchanged
        ? 'Up to date (unchanged microversion, reused cache)'
        : (msg.cached ? 'Ready (reused cached .3mf)' : 'Compiled & ready');
      const kind = msg.open_ok === false ? 'warn' : 'ok';
      setStatus(prefix + suffix, kind);
    } else if (msg.type === 'info') {
      setBusy(false);
      setStatus(msg.message || '', 'ok');
    } else if (msg.type === 'error') {
      setBusy(false);
      setStatus(msg.message || 'Unknown error', 'err');
    }
  });

  orca.postMessage({ type: 'ready' });
</script>
</body>
</html>
"""


class OnshapeBridgePage(orca.pages.PagesPluginCapabilityBase):
    """Custom OrcaSlicer tab for pulling Onshape Part Studios directly as Orca .3mf files."""

    def __init__(self, store: OnshapePluginStore | None = None, *, run_async: bool = True) -> None:
        super().__init__()
        self.store = store or OnshapePluginStore(_resolve_storage_dir())
        self._run_async = run_async
        self._emit_lock = threading.Lock()
        self._op_lock = threading.Lock()

    def get_name(self) -> str:
        return PLUGIN_DISPLAY_NAME

    def get_ui(self) -> str:
        return PAGE_HTML

    def get_default_config(self) -> dict[str, Any]:
        """Expose all plugin settings to OrcaSlicer's File -> Plugins -> Config tab."""
        return {
            "access_key": "",
            "secret_key": "",
            "base_url": DEFAULT_BASE_URL,
            "bed_width_mm": DEFAULT_BED_WIDTH_MM,
            "bed_depth_mm": DEFAULT_BED_DEPTH_MM,
            "stl_angle_tolerance": DEFAULT_STL_ANGLE_TOL,
            "stl_chord_tolerance": DEFAULT_STL_CHORD_TOL,
        }

    def has_config_ui(self) -> bool:
        return True

    def get_config_ui(self) -> str:
        return CONFIG_UI_HTML

    def _read_host_config(self) -> dict[str, Any]:
        get_cfg = getattr(self, "get_config", None)
        if not callable(get_cfg):
            return {}
        try:
            raw = get_cfg()
            if isinstance(raw, dict):
                return dict(raw)
            if isinstance(raw, str) and raw.strip():
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    return parsed
        except Exception:
            pass
        return {}

    def _write_host_config(self, settings: dict[str, Any]) -> None:
        save_cfg = getattr(self, "save_config", None)
        if not callable(save_cfg):
            return
        payload = {
            "access_key": str(settings.get("access_key") or ""),
            "secret_key": str(settings.get("secret_key") or ""),
            "base_url": str(settings.get("base_url") or DEFAULT_BASE_URL),
            "bed_width_mm": float(settings.get("bed_width_mm") or DEFAULT_BED_WIDTH_MM),
            "bed_depth_mm": float(settings.get("bed_depth_mm") or DEFAULT_BED_DEPTH_MM),
            "stl_angle_tolerance": float(settings.get("stl_angle_tolerance") or DEFAULT_STL_ANGLE_TOL),
            "stl_chord_tolerance": float(settings.get("stl_chord_tolerance") or DEFAULT_STL_CHORD_TOL),
        }
        try:
            save_cfg(json.dumps(payload, indent=2))
        except Exception:
            pass

    def _effective_state(self) -> dict[str, Any]:
        """Load persistent state merged with all settings configured in File -> Plugins -> Config."""
        state = self.store.load()
        host_cfg = self._read_host_config()
        if not host_cfg:
            return state
        settings = dict(state["settings"])
        if isinstance(host_cfg.get("access_key"), str) and host_cfg["access_key"].strip():
            settings["access_key"] = host_cfg["access_key"].strip()
        if isinstance(host_cfg.get("secret_key"), str) and host_cfg["secret_key"].strip():
            settings["secret_key"] = host_cfg["secret_key"].strip()
        if host_cfg.get("base_url"):
            try:
                settings["base_url"] = _validate_https_base_url(str(host_cfg["base_url"]))
            except ValueError:
                pass
        for key, lo in (
            ("bed_width_mm", 50.0),
            ("bed_depth_mm", 50.0),
            ("stl_angle_tolerance", 0.005),
            ("stl_chord_tolerance", 0.001),
        ):
            if key in host_cfg and host_cfg[key] is not None:
                try:
                    settings[key] = max(lo, float(host_cfg[key]))
                except (TypeError, ValueError):
                    pass
        merged = dict(state)
        merged["settings"] = settings
        return merged

    def _emit(self, payload: dict[str, Any]) -> None:
        def _send() -> None:
            with self._emit_lock:
                self.post_message(payload)

        _run_on_ui_thread(_send, wait=False)

    def _dispatch_worker(self, fn: Callable[..., None], *args: Any) -> bool:
        """Single-flight worker dispatch preventing overlapping pulls/checks."""
        if not self._op_lock.acquire(blocking=False):
            self._emit(
                {
                    "type": "error",
                    "message": "Another Onshape operation is already running — please wait for it to finish.",
                }
            )
            return False

        def _runner() -> None:
            try:
                fn(*args)
            finally:
                self._op_lock.release()

        if self._run_async:
            t = threading.Thread(target=_runner, daemon=True)
            t.start()
        else:
            _runner()
        return True

    def on_message(self, data: dict[str, Any]) -> None:
        if not isinstance(data, dict):
            return
        msg_type = str(data.get("type") or "")

        if msg_type == "ready":
            self._emit({"type": "state", "snapshot": self.store.public_snapshot(self._effective_state())})
            return

        if msg_type == "save_settings":
            try:
                base_url = _validate_https_base_url(str(data.get("base_url") or DEFAULT_BASE_URL))
            except ValueError as exc:
                self._emit({"type": "error", "message": str(exc)})
                return

            ak = str(data.get("access_key") or "").strip()
            sk = str(data.get("secret_key") or "").strip()

            def _apply_settings(state: dict[str, Any]) -> None:
                cfg = state["settings"]
                if ak:
                    cfg["access_key"] = ak
                if sk:
                    cfg["secret_key"] = sk
                cfg["base_url"] = base_url
                try:
                    cfg["bed_width_mm"] = max(50.0, float(data.get("bed_width_mm") or DEFAULT_BED_WIDTH_MM))
                    cfg["bed_depth_mm"] = max(50.0, float(data.get("bed_depth_mm") or DEFAULT_BED_DEPTH_MM))
                except (TypeError, ValueError):
                    pass

            state, _ = self.store.update(_apply_settings)
            self._write_host_config(state["settings"])
            self._emit({"type": "settings_saved", "snapshot": self.store.public_snapshot(state)})
            return

        if msg_type == "clear_keys":
            def _clear(state: dict[str, Any]) -> None:
                state["settings"]["access_key"] = ""
                state["settings"]["secret_key"] = ""

            state, _ = self.store.update(_clear)
            self._write_host_config(state["settings"])
            self._emit(
                {
                    "type": "settings_saved",
                    "message": "Saved Onshape API keys cleared.",
                    "close_drawer": False,
                    "snapshot": self.store.public_snapshot(state),
                }
            )
            return

        if msg_type == "test_connection":
            ak = str(data.get("access_key") or "").strip()
            sk = str(data.get("secret_key") or "").strip()
            raw_base = str(data.get("base_url") or "").strip()
            self._dispatch_worker(self._run_test_connection, ak, sk, raw_base)
            return

        if msg_type == "pull_url":
            url = str(data.get("url") or "").strip()
            label = str(data.get("label") or "").strip()
            open_after = bool(data.get("open_after", True))
            force = bool(data.get("force", False))
            host_presets = _detect_host_orca_presets()
            self._dispatch_worker(
                self._run_pull, url, label, open_after, not force, force, host_presets
            )
            return

        if msg_type == "reload_studio":
            studio_id = str(data.get("id") or "")
            open_after = bool(data.get("open_after", True))
            force = bool(data.get("force", False))
            state = self.store.load()
            match = next((s for s in state["studios"] if s.get("id") == studio_id), None)
            if not match:
                self._emit({"type": "error", "message": "Saved Part Studio not found."})
                return
            host_presets = _detect_host_orca_presets()
            self._dispatch_worker(
                self._run_pull,
                str(match.get("url") or ""),
                str(match.get("label") or ""),
                open_after,
                not force,
                force,
                host_presets,
            )
            return

        if msg_type == "check_updates":
            self._dispatch_worker(self._run_check_updates)
            return

        if msg_type == "remove_studio":
            studio_id = str(data.get("id") or "")

            def _remove(state: dict[str, Any]) -> list[dict[str, Any]]:
                removed = [s for s in state["studios"] if s.get("id") == studio_id]
                state["studios"] = [s for s in state["studios"] if s.get("id") != studio_id]
                return removed

            state, removed_list = self.store.update(_remove)
            if removed_list:
                self.store.prune_export_dirs(removed_list, state["studios"])
            self._emit({"type": "state", "snapshot": self.store.public_snapshot(state)})
            return

        if msg_type == "open_3mf":
            raw_path = str(data.get("path") or "")
            p = Path(raw_path)
            if not self.store.is_managed_export(p):
                self._emit({"type": "error", "message": "Compiled .3mf file not found in plugin storage."})
                return
            ok, note = _open_3mf_in_orca(p)
            self._emit({"type": "info" if ok else "error", "message": note})
            return

        if msg_type == "reveal_3mf":
            raw_path = str(data.get("path") or "")
            p = Path(raw_path)
            if not self.store.is_managed_export(p):
                self._emit({"type": "error", "message": "Compiled .3mf file not found in plugin storage."})
                return
            ok, note = _reveal_in_file_manager(p)
            self._emit({"type": "info" if ok else "error", "message": note})
            return

    def _build_client(self, settings: dict[str, Any]) -> Any:
        return OnshapeClient(
            access_key=str(settings.get("access_key") or ""),
            secret_key=str(settings.get("secret_key") or ""),
            base_url=str(settings.get("base_url") or DEFAULT_BASE_URL),
        )

    def _run_test_connection(self, override_ak: str, override_sk: str, override_base_url: str) -> None:
        client: Any = None
        try:
            state = self._effective_state()
            settings = dict(state["settings"])
            if override_ak:
                settings["access_key"] = override_ak
            if override_sk:
                settings["secret_key"] = override_sk
            if override_base_url:
                settings["base_url"] = _validate_https_base_url(override_base_url)
            if not settings.get("access_key") or not settings.get("secret_key"):
                raise ValueError(
                    "Onshape Access Key and Secret Key are not configured. "
                    "Open File → Plugins → Onshape Bridge → Config to enter them."
                )

            client = self._build_client(settings)
            resp = client._request("GET", "/api/v6/users/sessioninfo")
            payload = resp.json() if hasattr(resp, "json") else {}
            user_name = payload.get("name") or payload.get("email") or "Onshape user"
            self._emit({"type": "info", "message": f"Connected to {settings['base_url']} as {user_name}."})
        except Exception as exc:
            self._emit({"type": "error", "message": _format_friendly_error(exc)})
        finally:
            if client is not None and callable(getattr(client, "close", None)):
                client.close()

    def _run_check_updates(self) -> None:
        client: Any = None
        try:
            state = self._effective_state()
            studios = list(state.get("studios") or [])
            if not studios:
                self._emit(
                    {
                        "type": "updates_checked",
                        "checked": 0,
                        "updates_available": 0,
                        "api_calls": 0,
                        "snapshot": self.store.public_snapshot(state),
                    }
                )
                return

            client = self._build_client(state["settings"])
            updates: dict[str, dict[str, Any]] = {}
            updates_available = 0
            api_calls = 0

            for studio in studios:
                sid = str(studio.get("id") or "")
                wvm = str(studio.get("wvm") or "")
                did = str(studio.get("did") or "")
                wvmid = str(studio.get("wvmid") or "")
                last_mid = str(studio.get("last_microversion") or studio.get("last_mid") or "")

                if wvm in ("v", "m"):
                    updates[sid] = {"update_status": "up_to_date", "latest_microversion": last_mid}
                    continue

                try:
                    _validate_plugin_id(did, "document ID")
                    _validate_plugin_id(wvmid, "workspace ID")
                    latest_mid = client.lock_microversion(did, wvm, wvmid)
                    api_calls += 1
                    if latest_mid == last_mid:
                        updates[sid] = {"update_status": "up_to_date", "latest_microversion": latest_mid}
                    else:
                        updates_available += 1
                        updates[sid] = {
                            "update_status": "update_available",
                            "latest_microversion": latest_mid,
                        }
                except Exception:
                    updates[sid] = {"update_status": "error"}

            def _apply_updates(st: dict[str, Any]) -> None:
                for studio in st.get("studios", []):
                    sid = str(studio.get("id") or "")
                    if sid in updates:
                        studio.update(updates[sid])

            new_state, _ = self.store.update(_apply_updates)
            self._emit(
                {
                    "type": "updates_checked",
                    "checked": len(studios),
                    "updates_available": updates_available,
                    "api_calls": api_calls,
                    "snapshot": self.store.public_snapshot(new_state),
                }
            )
        except Exception as exc:
            self._emit({"type": "error", "message": _format_friendly_error(exc)})
        finally:
            if client is not None and callable(getattr(client, "close", None)):
                client.close()

    def _run_pull(
        self,
        url: str,
        label: str,
        open_after: bool,
        reuse_cache: bool,
        force: bool = False,
        host_presets: dict[str, Any] | None = None,
    ) -> None:
        client: Any = None
        try:
            target = _validate_plugin_target(parse_onshape_url(url))
            state = self._effective_state()
            settings = state["settings"]
            client = self._build_client(settings)

            bed_w = float(settings.get("bed_width_mm") or DEFAULT_BED_WIDTH_MM)
            bed_d = float(settings.get("bed_depth_mm") or DEFAULT_BED_DEPTH_MM)
            angle_tol = float(settings.get("stl_angle_tolerance") or DEFAULT_STL_ANGLE_TOL)
            chord_tol = float(settings.get("stl_chord_tolerance") or DEFAULT_STL_CHORD_TOL)

            self._emit({"type": "progress", "message": "Locking Onshape microversion..."})
            if target["wvm"] == "m":
                mid = target["wvmid"]
                lock_api_calls = 0
            else:
                mid = _validate_plugin_id(
                    client.lock_microversion(target["did"], target["wvm"], target["wvmid"]),
                    "microversion ID",
                )
                lock_api_calls = 1

            project_presets: dict[str, Any] = dict(host_presets or {})
            saved_presets = settings.get("last_presets")
            if isinstance(saved_presets, dict):
                if not project_presets.get("full_config") and isinstance(
                    saved_presets.get("full_config"), dict
                ):
                    project_presets["full_config"] = saved_presets["full_config"]
                for key in (
                    "printer_settings_id",
                    "print_settings_id",
                    "filament_settings_id",
                    "printer_model",
                    "printer_variant",
                    "printer_technology",
                    "nozzle_diameter",
                    "nozzle_type",
                    "filament_colour",
                    "filament_type",
                ):
                    if not project_presets.get(key) and saved_presets.get(key):
                        project_presets[key] = saved_presets[key]
            cache_key = _compute_plugin_cache_key(
                target["configuration"],
                bed_w,
                bed_d,
                angle_tol,
                chord_tol,
                project_presets=project_presets,
            )
            job_dir = self.store.exports_dir / target["did"] / target["eid"] / f"{mid}_{cache_key}"
            compiled_3mf = job_dir / "compiled.3mf"
            cache_meta_path = job_dir / "plugin_cache_meta.json"

            studio_id = _make_studio_id(target)
            existing = next((s for s in state["studios"] if s.get("id") == studio_id), None)
            prev_mid = (
                str(existing.get("last_microversion") or existing.get("last_mid") or "")
                if existing
                else ""
            )

            cached = False
            unchanged = False
            excluded_names: list[str] = []
            warnings: list[str] = []
            total_api_calls = lock_api_calls

            if reuse_cache and not force and compiled_3mf.exists():
                cached = True
                unchanged = bool(prev_mid and prev_mid == mid)
                summary = _extract_3mf_summary(compiled_3mf)
                part_count = len(summary["parts"])
                if cache_meta_path.is_file():
                    try:
                        cm = json.loads(cache_meta_path.read_text(encoding="utf-8"))
                        excluded_names = [str(x) for x in cm.get("excluded_parts", [])]
                        warnings = [str(x) for x in cm.get("warnings", [])]
                    except Exception:
                        pass
            else:
                self._emit(
                    {
                        "type": "progress",
                        "message": f"Locked mv {mid[:10]}. Reading Orca attributes & exporting STLs...",
                    }
                )
                job_dir.mkdir(parents=True, exist_ok=True)
                _, exported_parts, pauses, excluded_names, export_calls = _call_export_studio(
                    client,
                    did=target["did"],
                    mid=mid,
                    eid=target["eid"],
                    out_dir=job_dir,
                    configuration=target["configuration"],
                    angle_tolerance=angle_tol,
                    chord_tolerance=chord_tol,
                )
                total_api_calls = lock_api_calls + export_calls
                self._emit(
                    {
                        "type": "progress",
                        "message": f"Compiling {len(exported_parts)} part(s) into Orca .3mf...",
                    }
                )
                mesh_parts = [
                    load_stl_part(p.name, p.stl_path, p.orca_config, part_id=p.part_id)
                    for p in exported_parts
                ]
                compile_meta = _call_compile_orca_3mf(
                    mesh_parts,
                    output_path=compiled_3mf,
                    assembly_name=label or "Print_Prep",
                    bed_size=(bed_w, bed_d),
                    pauses=pauses,
                    project_presets=project_presets,
                )
                part_count = int(compile_meta["part_count"])
                warnings = [str(w) for w in compile_meta.get("warnings", [])]
                if not excluded_names and compile_meta.get("excluded_parts"):
                    excluded_names = [str(x) for x in compile_meta.get("excluded_parts", [])]
                summary = _extract_3mf_summary(compiled_3mf)
                try:
                    cache_meta_path.write_text(
                        json.dumps({"excluded_parts": excluded_names, "warnings": warnings}, indent=2),
                        encoding="utf-8",
                    )
                except OSError:
                    pass

            now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
            plate_count = len(summary["plates"]) or 1
            pause_count = len(summary["pauses"])

            def _upsert_studio(st: dict[str, Any]) -> list[dict[str, Any]]:
                if project_presets:
                    st.setdefault("settings", {})["last_presets"] = dict(project_presets)
                cur_existing = next((s for s in st["studios"] if s.get("id") == studio_id), None)
                record = {
                    "id": studio_id,
                    "label": label
                    or (cur_existing.get("label") if cur_existing else "")
                    or f"Studio {target['eid'][:8]}",
                    "url": url,
                    "did": target["did"],
                    "wvm": target["wvm"],
                    "wvmid": target["wvmid"],
                    "eid": target["eid"],
                    "configuration": target["configuration"],
                    "last_microversion": mid,
                    "last_mid": mid,
                    "latest_microversion": mid,
                    "update_status": "up_to_date",
                    "last_3mf_path": str(compiled_3mf),
                    "last_part_count": part_count,
                    "plate_count": plate_count,
                    "pause_count": pause_count,
                    "last_pulled_at": now_iso,
                }
                ordered = [record] + [s for s in st["studios"] if s.get("id") != studio_id]
                evicted = ordered[MAX_PINNED_STUDIOS:]
                st["studios"] = ordered[:MAX_PINNED_STUDIOS]
                return evicted

            new_state, evicted_studios = self.store.update(_upsert_studio)
            if evicted_studios:
                self.store.prune_export_dirs(evicted_studios, new_state["studios"])

            open_ok = True
            open_note = "Compiled .3mf saved (auto-open disabled)"
            if open_after:
                open_ok, open_note = _open_3mf_in_orca(compiled_3mf)

            self._emit(
                {
                    "type": "pull_complete",
                    "cached": cached,
                    "cache_hit": cached,
                    "unchanged": unchanged,
                    "api_calls": total_api_calls,
                    "open_ok": open_ok,
                    "open_note": open_note,
                    "snapshot": self.store.public_snapshot(new_state),
                    "result": {
                        "microversion_id": mid,
                        "compiled_3mf": str(compiled_3mf),
                        "part_count": part_count,
                        "api_calls": total_api_calls,
                        "object_overrides": summary["object_overrides"],
                        "objects": summary["objects"],
                        "parts": summary["parts"],
                        "plates": summary["plates"],
                        "pauses": summary["pauses"],
                        "excluded_parts": excluded_names,
                        "warnings": warnings,
                    },
                }
            )
        except Exception as exc:
            self._emit({"type": "error", "message": _format_friendly_error(exc)})
        finally:
            if client is not None and callable(getattr(client, "close", None)):
                client.close()


@orca.plugin
class OnshapeBridgePlugin(orca.base):
    """OrcaSlicer 2.5+ plugin entry point."""

    def register_capabilities(self) -> None:
        if hasattr(orca, "request_permissions"):
            proc_cmds: list[str] = []
            orca_exe = _detect_orca_executable()
            if orca_exe is not None:
                proc_cmds.append(str(orca_exe))
            if sys.platform == "darwin":
                proc_cmds.append("open")
            elif sys.platform.startswith("win"):
                proc_cmds.append("explorer")
            else:
                proc_cmds.append("xdg-open")
            orca.request_permissions(
                network_http=_build_network_permissions(),
                process=proc_cmds,
                threading=True,
            )
        orca.register_capability(OnshapeBridgePage)
