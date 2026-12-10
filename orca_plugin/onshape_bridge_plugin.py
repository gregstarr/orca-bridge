"""OrcaSlicer 2.5+ Python Plugin: Onshape Bridge.

Adds an "Onshape" tab directly inside OrcaSlicer (orca.pages) so you can pull
any Onshape Part Studio with Orca Part Config / Orca Smart Support attributes,
compile a multi-part Orca .3mf with object-level overrides intact, and open it
straight in OrcaSlicer without running a separate local daemon or headless slice.

Install (single-file bundle):
  python3 orca_plugin/build_plugin.py --install
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import traceback
from typing import Any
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
    from threemf_compiler import compile_orca_3mf, load_stl_part  # type: ignore[no-redef]


PLUGIN_DISPLAY_NAME = "Onshape"
DEFAULT_BASE_URL = "https://cad.onshape.com"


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


def _extract_3mf_summary(compiled_3mf: Path) -> dict[str, Any]:
    """Read promoted <object> metadata and <part> subtypes back from compiled.3mf."""
    obj_meta: dict[str, str] = {}
    objects_meta: list[dict[str, Any]] = []
    parts_meta: list[dict[str, Any]] = []
    with zipfile.ZipFile(compiled_3mf, "r") as zf:
        if "Metadata/model_settings.config" not in zf.namelist():
            return {"object_overrides": obj_meta, "objects": objects_meta, "parts": parts_meta}
        root = ET.fromstring(zf.read("Metadata/model_settings.config"))
    objs = root.findall("object")
    for obj in objs:
        this_obj_overrides: dict[str, str] = {}
        obj_name = f"Object_{obj.attrib.get('id', '?')}"
        for m in obj.findall("metadata"):
            key = m.attrib.get("key", "")
            val = m.attrib.get("value", "")
            if key == "name" and val:
                obj_name = val
            elif key and key != "extruder":
                this_obj_overrides[key] = val
                obj_meta[key] = val
        objects_meta.append({"name": obj_name, "overrides": this_obj_overrides})
        for p in obj.findall("part"):
            meta = {
                m.attrib["key"]: m.attrib.get("value", "")
                for m in p.findall("metadata")
                if "key" in m.attrib
            }
            name = meta.pop("name", f"Part_{p.attrib.get('id', '?')}")
            meta.pop("matrix", None)
            parts_meta.append(
                {
                    "name": name,
                    "assembly": obj_name,
                    "subtype": p.attrib.get("subtype", "normal_part"),
                    "overrides": meta,
                }
            )
    return {"object_overrides": obj_meta, "objects": objects_meta, "parts": parts_meta}


def _detect_orca_executable() -> Path | None:
    """Locate the running OrcaSlicer executable so .3mf files open in Orca instead of OS default apps."""
    import shutil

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


def _open_3mf_in_orca(target_3mf: Path) -> tuple[bool, str]:
    """Hand compiled.3mf directly to OrcaSlicer (never Windows 3D Builder).

    Checks for any native plater import hook first (future-proof if OrcaSlicer
    exposes mutating plate import on orca.host.plater()), then launches the
    running OrcaSlicer binary directly with the .3mf file.
    """
    try:
        plater_fn = getattr(getattr(orca, "host", None), "plater", None)
        plater = plater_fn() if callable(plater_fn) else None
        if plater is not None:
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
    except Exception:
        pass

    try:
        if sys.platform == "darwin":
            subprocess.Popen(["open", "-a", "OrcaSlicer", str(target_3mf)])
            return True, "Opened in OrcaSlicer"

        orca_exe = _detect_orca_executable()
        if orca_exe is not None:
            subprocess.Popen([str(orca_exe), str(target_3mf)])
            return (
                True,
                f"Sent to {orca_exe.name} (enable Preferences → 'Allow only one OrcaSlicer instance' to load into this window)",
            )

        if sys.platform.startswith("win"):
            return (
                False,
                "Could not locate orca-slicer.exe automatically — click 'Reveal File' and drag the .3mf onto the Prepare tab.",
            )
        subprocess.Popen(["xdg-open", str(target_3mf)])
        return True, "Opened via xdg-open"
    except Exception as exc:
        return False, f"Compiled .3mf ready (auto-open skipped: {exc})"


def _reveal_in_file_manager(target_3mf: Path) -> tuple[bool, str]:
    try:
        if sys.platform == "darwin":
            subprocess.Popen(["open", "-R", str(target_3mf)])
            return True, "Revealed in Finder"
        if sys.platform.startswith("win"):
            subprocess.Popen(["explorer", "/select,", str(target_3mf)])
            return True, "Revealed in Explorer"
        subprocess.Popen(["xdg-open", str(target_3mf.parent)])
        return True, "Opened containing folder"
    except Exception as exc:
        return False, f"Could not reveal file: {exc}"


class OnshapePluginStore:
    """Thread-safe JSON persistence for credentials, settings, and pinned Part Studios."""

    def __init__(self, storage_dir: Path) -> None:
        self.storage_dir = storage_dir
        self.state_path = storage_dir / "state.json"
        self.exports_dir = storage_dir / "exports"
        self.exports_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def _default_state(self) -> dict[str, Any]:
        return {
            "settings": {
                "access_key": os.getenv("ONSHAPE_ACCESS_KEY", "").strip(),
                "secret_key": os.getenv("ONSHAPE_SECRET_KEY", "").strip(),
                "base_url": DEFAULT_BASE_URL,
                "bed_width_mm": 250.0,
                "bed_depth_mm": 250.0,
            },
            "studios": [],
        }

    def load(self) -> dict[str, Any]:
        with self._lock:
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

    def save(self, state: dict[str, Any]) -> None:
        with self._lock:
            self.storage_dir.mkdir(parents=True, exist_ok=True)
            tmp = self.state_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(state, indent=2), encoding="utf-8")
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            tmp.replace(self.state_path)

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
                "bed_width_mm": float(cfg.get("bed_width_mm") or 250.0),
                "bed_depth_mm": float(cfg.get("bed_depth_mm") or 250.0),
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
  .shell { max-width: 980px; margin: 0 auto; display: flex; flex-direction: column; gap: 16px; }
  header {
    display: flex; align-items: center; justify-content: space-between; gap: 12px;
    border-bottom: 1px solid var(--border); padding-bottom: 12px;
  }
  h1 { font-size: 18px; font-weight: 650; letter-spacing: -0.01em; }
  .subtitle { font-size: 12px; color: var(--muted); margin-top: 2px; }
  .row { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }
  .card {
    background: var(--panel); border: 1px solid var(--border);
    border-radius: 10px; padding: 16px; display: flex; flex-direction: column; gap: 12px;
  }
  .card-title { font-size: 13px; font-weight: 600; text-transform: uppercase; letter-spacing: 0.04em; color: var(--muted); }
  label { display: flex; flex-direction: column; gap: 5px; font-size: 12px; color: var(--muted); flex: 1; min-width: 180px; }
  input[type="text"], input[type="password"], input[type="number"] {
    background: var(--panel-2); border: 1px solid var(--border); border-radius: 7px;
    color: var(--text); padding: 9px 11px; font-size: 13px; width: 100%;
  }
  input:focus { outline: none; border-color: var(--accent); }
  button {
    background: var(--accent); color: #09130c; border: none; border-radius: 7px;
    padding: 9px 14px; font-size: 13px; font-weight: 600; cursor: pointer;
  }
  button:hover { background: var(--accent-hover); }
  button:disabled { opacity: 0.5; cursor: not-allowed; }
  button.secondary {
    background: #2b313c; color: var(--text); border: 1px solid var(--border); font-weight: 500;
  }
  button.secondary:hover { background: #343b48; }
  button.danger { background: rgba(239,68,68,0.16); color: #fca5a5; border: 1px solid rgba(239,68,68,0.4); }
  button.danger:hover { background: rgba(239,68,68,0.26); }
  .status-banner {
    display: none; padding: 10px 12px; border-radius: 8px; font-size: 13px;
    border: 1px solid var(--border); background: var(--panel-2);
  }
  .status-banner.visible { display: block; }
  .status-banner.ok { border-color: rgba(0,174,66,0.5); color: #86efac; }
  .status-banner.err { border-color: rgba(239,68,68,0.55); color: #fecaca; white-space: pre-wrap; font-family: var(--mono); font-size: 12px; }
  .settings-drawer { display: none; }
  .settings-drawer.open { display: flex; }
  .studio-list { display: flex; flex-direction: column; gap: 10px; }
  .studio-item {
    background: var(--panel-2); border: 1px solid var(--border); border-radius: 8px;
    padding: 12px; display: flex; flex-direction: column; gap: 8px;
  }
  .studio-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 12px; flex-wrap: wrap; }
  .studio-name { font-size: 14px; font-weight: 600; }
  .mono { font-family: var(--mono); font-size: 11px; color: var(--muted); word-break: break-all; }
  .kv-line { font-family: var(--mono); font-size: 11px; color: #cbd5e1; }
  .parts-table { width: 100%; border-collapse: collapse; font-size: 12px; }
  .parts-table th, .parts-table td { text-align: left; padding: 6px 8px; border-top: 1px solid var(--border); }
  .parts-table th { color: var(--muted); font-weight: 500; border-top: none; }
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
      <div class="subtitle">Pull Part Studios with Orca Part Config roles &amp; object overrides straight into OrcaSlicer (.3mf, no headless slice).</div>
    </div>
    <div class="row">
      <span id="key-state" class="mono">Keys: checking...</span>
      <button id="btn-toggle-settings" class="secondary" type="button">API Settings</button>
    </div>
  </header>

  <section id="settings-drawer" class="card settings-drawer">
    <div class="card-title">Onshape API &amp; Build Plate Settings</div>
    <div class="row">
      <label>Onshape Access Key
        <input id="inp-access-key" type="text" placeholder="Leave blank to keep saved key" autocomplete="off" />
      </label>
      <label>Onshape Secret Key
        <input id="inp-secret-key" type="password" placeholder="Leave blank to keep saved secret" autocomplete="off" />
      </label>
    </div>
    <div class="row">
      <label>Onshape Base URL
        <input id="inp-base-url" type="text" value="https://cad.onshape.com" />
      </label>
      <label style="max-width:150px">Bed Width (mm)
        <input id="inp-bed-w" type="number" step="1" min="50" value="250" />
      </label>
      <label style="max-width:150px">Bed Depth (mm)
        <input id="inp-bed-d" type="number" step="1" min="50" value="250" />
      </label>
    </div>
    <div class="row">
      <button id="btn-save-settings" type="button">Save Settings</button>
      <span class="mono">Stored locally in OrcaSlicer plugin storage. Generate keys at dev-portal.onshape.com/keys.</span>
    </div>
  </section>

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
    <div class="row">
      <button id="btn-pull-open" type="button">Pull &amp; Open in Orca</button>
      <button id="btn-pull-only" class="secondary" type="button">Compile .3mf Only</button>
    </div>
    <div id="status-banner" class="status-banner"></div>
  </section>

  <section id="last-result-card" class="card" style="display:none">
    <div class="row" style="justify-content:space-between">
      <div class="card-title">Latest Compiled .3mf</div>
      <div class="row">
        <button id="btn-last-open" type="button">Open in Orca</button>
        <button id="btn-last-reveal" class="secondary" type="button">Reveal File</button>
      </div>
    </div>
    <div id="last-path" class="mono"></div>
    <div id="last-obj-overrides" class="kv-line"></div>
    <table class="parts-table">
      <thead><tr><th>Part</th><th>Subtype</th><th>Overrides</th></tr></thead>
      <tbody id="last-parts-body"></tbody>
    </table>
  </section>

  <section class="card">
    <div class="card-title">Pinned Part Studios</div>
    <div id="studio-list" class="studio-list">
      <div class="empty">No Part Studios pulled yet. Paste an Onshape URL above to get started.</div>
    </div>
  </section>
</div>

<script>
  const state = { busy: false, lastPath: '', studios: [] };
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
    document.querySelectorAll('.js-reload-btn').forEach((b) => { b.disabled = isBusy; });
  }

  function renderLastResult(info) {
    if (!info || !info.compiled_3mf) return;
    state.lastPath = info.compiled_3mf;
    $('last-result-card').style.display = 'flex';
    $('last-path').textContent = info.compiled_3mf + '  (microversion ' + (info.microversion_id || '').slice(0, 10) + ')';

    const objEntries = Object.entries(info.object_overrides || {});
    $('last-obj-overrides').textContent = objEntries.length
      ? 'Object-level overrides: ' + objEntries.map(([k, v]) => k + '=' + v).join(', ')
      : 'Object-level overrides: none';

    const tbody = $('last-parts-body');
    tbody.innerHTML = '';
    for (const part of (info.parts || [])) {
      const tr = document.createElement('tr');
      const tdName = document.createElement('td');
      tdName.textContent = part.name || '?';
      const tdSub = document.createElement('td');
      const tag = document.createElement('span');
      tag.className = 'role-tag role-' + (part.subtype || 'normal_part');
      tag.textContent = part.subtype || 'normal_part';
      tdSub.appendChild(tag);
      const tdOv = document.createElement('td');
      tdOv.className = 'mono';
      const ovs = Object.entries(part.overrides || {}).map(([k, v]) => k + '=' + v);
      tdOv.textContent = ovs.length ? ovs.join(', ') : '—';
      tr.append(tdName, tdSub, tdOv);
      tbody.appendChild(tr);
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
      title.textContent = s.label || ('Part Studio ' + (s.eid || '').slice(0, 8));
      const urlLine = document.createElement('div');
      urlLine.className = 'mono';
      urlLine.textContent = s.url || '';
      const infoLine = document.createElement('div');
      infoLine.className = 'mono';
      infoLine.textContent =
        'Parts: ' + (s.last_part_count ?? '?') +
        ' · mv: ' + ((s.last_microversion || '').slice(0, 10) || '—') +
        (s.last_pulled_at ? ' · ' + s.last_pulled_at : '');
      meta.append(title, urlLine, infoLine);

      const btns = document.createElement('div');
      btns.className = 'row';

      const btnReload = document.createElement('button');
      btnReload.type = 'button';
      btnReload.className = 'js-reload-btn';
      btnReload.textContent = 'Reload Latest';
      btnReload.disabled = state.busy;
      btnReload.addEventListener('click', () => {
        setBusy(true);
        setStatus('Checking Onshape microversion & compiling .3mf...');
        orca.postMessage({ type: 'reload_studio', id: s.id, open_after: true });
      });

      const btnOpen = document.createElement('button');
      btnOpen.type = 'button';
      btnOpen.className = 'secondary';
      btnOpen.textContent = 'Open .3mf';
      btnOpen.disabled = !s.last_3mf_path;
      btnOpen.addEventListener('click', () => {
        orca.postMessage({ type: 'open_3mf', path: s.last_3mf_path });
      });

      const btnDel = document.createElement('button');
      btnDel.type = 'button';
      btnDel.className = 'danger';
      btnDel.textContent = 'Remove';
      btnDel.addEventListener('click', () => {
        orca.postMessage({ type: 'remove_studio', id: s.id });
      });

      btns.append(btnReload, btnOpen, btnDel);
      head.append(meta, btns);
      item.appendChild(head);
      list.appendChild(item);
    }
  }

  function applySnapshot(snap) {
    const cfg = snap.settings || {};
    $('key-state').textContent = cfg.has_keys
      ? 'Keys: configured (' + (cfg.access_key_preview || 'ok') + ')'
      : 'Keys: not set';
    $('inp-base-url').value = cfg.base_url || 'https://cad.onshape.com';
    $('inp-bed-w').value = cfg.bed_width_mm || 250;
    $('inp-bed-d').value = cfg.bed_depth_mm || 250;
    if (!cfg.has_keys) {
      $('settings-drawer').classList.add('open');
    }
    renderStudios(snap.studios || []);
  }

  $('btn-toggle-settings').addEventListener('click', () => {
    $('settings-drawer').classList.toggle('open');
  });

  $('btn-save-settings').addEventListener('click', () => {
    orca.postMessage({
      type: 'save_settings',
      access_key: $('inp-access-key').value,
      secret_key: $('inp-secret-key').value,
      base_url: $('inp-base-url').value,
      bed_width_mm: Number($('inp-bed-w').value) || 250,
      bed_depth_mm: Number($('inp-bed-d').value) || 250,
    });
    $('inp-access-key').value = '';
    $('inp-secret-key').value = '';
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
    });
  }

  $('btn-pull-open').addEventListener('click', () => triggerPull(true));
  $('btn-pull-only').addEventListener('click', () => triggerPull(false));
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
      setStatus('Settings saved.', 'ok');
      $('settings-drawer').classList.remove('open');
    } else if (msg.type === 'pull_complete') {
      setBusy(false);
      applySnapshot(msg.snapshot || {});
      renderLastResult(msg.result || {});
      const suffix = msg.open_note ? ' — ' + msg.open_note : '';
      const cacheTag = msg.cached ? ' (unchanged microversion, reused cache)' : '';
      setStatus('Ready' + cacheTag + suffix, 'ok');
    } else if (msg.type === 'info') {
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

    def get_name(self) -> str:
        return PLUGIN_DISPLAY_NAME

    def get_ui(self) -> str:
        return PAGE_HTML

    def _emit(self, payload: dict[str, Any]) -> None:
        self.post_message(payload)

    def _dispatch_worker(self, fn: Any, *args: Any) -> None:
        if self._run_async:
            t = threading.Thread(target=fn, args=args, daemon=True)
            t.start()
        else:
            fn(*args)

    def on_message(self, data: dict[str, Any]) -> None:
        if not isinstance(data, dict):
            return
        msg_type = str(data.get("type") or "")

        if msg_type == "ready":
            self._emit({"type": "state", "snapshot": self.store.public_snapshot()})
            return

        if msg_type == "save_settings":
            state = self.store.load()
            cfg = state["settings"]
            ak = str(data.get("access_key") or "").strip()
            sk = str(data.get("secret_key") or "").strip()
            if ak:
                cfg["access_key"] = ak
            if sk:
                cfg["secret_key"] = sk
            base_url = str(data.get("base_url") or DEFAULT_BASE_URL).strip()
            if base_url:
                cfg["base_url"] = base_url.rstrip("/")
            try:
                cfg["bed_width_mm"] = max(50.0, float(data.get("bed_width_mm") or 250.0))
                cfg["bed_depth_mm"] = max(50.0, float(data.get("bed_depth_mm") or 250.0))
            except (TypeError, ValueError):
                pass
            self.store.save(state)
            self._emit({"type": "settings_saved", "snapshot": self.store.public_snapshot(state)})
            return

        if msg_type == "pull_url":
            url = str(data.get("url") or "").strip()
            label = str(data.get("label") or "").strip()
            open_after = bool(data.get("open_after", True))
            self._dispatch_worker(self._run_pull, url, label, open_after, False)
            return

        if msg_type == "reload_studio":
            studio_id = str(data.get("id") or "")
            open_after = bool(data.get("open_after", True))
            state = self.store.load()
            match = next((s for s in state["studios"] if s.get("id") == studio_id), None)
            if not match:
                self._emit({"type": "error", "message": "Saved Part Studio not found."})
                return
            self._dispatch_worker(
                self._run_pull,
                str(match.get("url") or ""),
                str(match.get("label") or ""),
                open_after,
                True,
            )
            return

        if msg_type == "remove_studio":
            studio_id = str(data.get("id") or "")
            state = self.store.load()
            state["studios"] = [s for s in state["studios"] if s.get("id") != studio_id]
            self.store.save(state)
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

    def _run_pull(self, url: str, label: str, open_after: bool, reuse_cache: bool) -> None:
        try:
            target = parse_onshape_url(url)
            state = self.store.load()
            settings = state["settings"]
            client = self._build_client(settings)

            self._emit({"type": "progress", "message": "Locking Onshape microversion..."})
            mid = (
                target["wvmid"]
                if target["wvm"] == "m"
                else client.lock_microversion(target["did"], target["wvm"], target["wvmid"])
            )

            job_dir = self.store.exports_dir / target["did"] / target["eid"] / mid
            compiled_3mf = job_dir / "compiled.3mf"
            cached = False

            if reuse_cache and compiled_3mf.exists():
                cached = True
                summary = _extract_3mf_summary(compiled_3mf)
                part_count = len(summary["parts"])
            else:
                self._emit(
                    {
                        "type": "progress",
                        "message": f"Locked mv {mid[:10]}. Reading Orca Part Config attributes & exporting STLs...",
                    }
                )
                job_dir.mkdir(parents=True, exist_ok=True)
                _, exported_parts = client.export_studio_bundle(
                    did=target["did"],
                    wvm="m",
                    wvmid=mid,
                    eid=target["eid"],
                    out_dir=job_dir,
                    configuration=target["configuration"],
                )
                self._emit(
                    {
                        "type": "progress",
                        "message": f"Compiling {len(exported_parts)} part(s) into Orca .3mf...",
                    }
                )
                mesh_parts = [
                    load_stl_part(p.name, p.stl_path, p.orca_config) for p in exported_parts
                ]
                compile_meta = compile_orca_3mf(
                    mesh_parts,
                    output_path=compiled_3mf,
                    assembly_name=label or "Print_Prep",
                    bed_size=(
                        float(settings.get("bed_width_mm") or 250.0),
                        float(settings.get("bed_depth_mm") or 250.0),
                    ),
                )
                part_count = int(compile_meta["part_count"])
                summary = _extract_3mf_summary(compiled_3mf)

            studio_id = f"{target['did']}:{target['eid']}:{target['configuration']}"
            now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

            state = self.store.load()
            existing = next((s for s in state["studios"] if s.get("id") == studio_id), None)
            record = {
                "id": studio_id,
                "label": label or (existing.get("label") if existing else "") or f"Studio {target['eid'][:8]}",
                "url": url,
                "did": target["did"],
                "wvm": target["wvm"],
                "wvmid": target["wvmid"],
                "eid": target["eid"],
                "configuration": target["configuration"],
                "last_microversion": mid,
                "last_3mf_path": str(compiled_3mf),
                "last_part_count": part_count,
                "last_pulled_at": now_iso,
            }
            state["studios"] = [record] + [s for s in state["studios"] if s.get("id") != studio_id]
            state["studios"] = state["studios"][:25]
            self.store.save(state)

            open_note = "Compiled .3mf saved (auto-open disabled)"
            if open_after:
                _, open_note = _open_3mf_in_orca(compiled_3mf)

            self._emit(
                {
                    "type": "pull_complete",
                    "cached": cached,
                    "open_note": open_note,
                    "snapshot": self.store.public_snapshot(state),
                    "result": {
                        "microversion_id": mid,
                        "compiled_3mf": str(compiled_3mf),
                        "part_count": part_count,
                        "object_overrides": summary["object_overrides"],
                        "parts": summary["parts"],
                    },
                }
            )
        except Exception as exc:
            detail = f"{exc}\n\n{traceback.format_exc(limit=3)}"
            self._emit({"type": "error", "message": detail.strip()})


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
                network_http=[DEFAULT_BASE_URL],
                process=proc_cmds,
                threading=True,
            )
        orca.register_capability(OnshapeBridgePage)
