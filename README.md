# OrcaBridge

End-to-end additive-first CAD → Slicer pipeline connecting **Onshape Part Studios** directly to **OrcaSlicer**.

Author print intent right inside Onshape using custom FeatureScripts—modifier shells, custom breakaway supports, anti-wobble fins, tolerance test coupons, composite assemblies, multi-plate layouts, and face-anchored print pauses—then compile multi-part `.3mf` assemblies with full object/part metadata straight into OrcaSlicer via either the **native OrcaSlicer 2.5+ plugin** or the **local FastAPI bridge + offline 3D G-code viewer**.

---

## Repository Layout

| Directory | Role |
| --- | --- |
| [`featurescript/`](featurescript/README.md) | Onshape FeatureScript 3132 toolkit (`OrcaPartConfig.fs`, `OrcaSmartSupport.fs`, `AntiWobbleFin.fs`, `PrintPlateArrange.fs`, `CouponCrop.fs`) that attaches `orca_config` and `orca_pause` attributes to solid/composite bodies and faces. |
| [`orca_plugin/`](orca_plugin/README.md) | Zero-dependency, self-contained **OrcaSlicer 2.5+ native plugin** (`orca.pages`) adding an **Onshape** tab inside OrcaSlicer for direct `.3mf` pulls, microversion change detection, and pinned studios. |
| [`orca_bridge/`](orca_bridge/README.md) | Local **FastAPI daemon**, **CLI (`send_to_orca.py`)**, **headless OrcaSlicer runner + DRC checker**, **Onshape browser bookmarklet**, unified `/export` hub, and **100% offline WebGL2 G-code viewer**. |

---

## Key Capabilities

- **Composite Parts → Orca Assemblies:** Open and closed Onshape Composite Parts automatically group into multi-part Orca `.3mf` assemblies with composite-level settings inherited beneath per-body overrides and explicit `orca_parent_id` companion binding.
- **Face-Anchored Print Pauses:** Tag any face in `OrcaPartConfig.fs` (*Faces (Print Pause)* mode) with an optional Z offset and custom G-code; OrcaBridge resolves the grounded Z height per plate and writes `Metadata/custom_gcode_per_layer.xml` (plus detects pause layers in DRC and the 3D viewer).
- **First-Class Routing Keys & Multi-Plate Support:** Control export behavior from CAD via `exclude`, `plate` (multi-plate `.3mf` + `--slice 0`), `copies` (instanced packing), `keep_bed_xy`, `orca_assembly`, and multi-extruder/AMS `extruder` mapping.
- **Smart Microversion Caching & Low-API Bulk Exports:** Resolves the Onshape microversion first (`1` GET) and skips all STL downloads when unchanged (`Up to date`), keys caches by `(did, eid, mid, configuration + tolerances + bed_size)`, and pulls multi-solid ASCII STLs in a single studio request with automatic concurrent fallback.
- **Offline WebGL2 G-Code Viewer & Spatial DRC:** Zero-CDN WebGL2 G-code viewer with Web Worker parsing, O(1) GPU layer/move scrubbing, Feature Type / Speed / Volumetric Flow / Extruder color modes, pause-layer markers, multi-plate switching, and arc-aware (`G1`/`G2`/`G3`) extrusion DRC.

---

## Quick Start

### Option A: Native OrcaSlicer 2.5+ Plugin (No Daemon Needed)

1. Build and install the self-contained single-file plugin:
   ```bash
   python3 orca_plugin/build_plugin.py --install
   ```
2. Restart **OrcaSlicer 2.5+**, enable **Onshape Bridge** under **File → Plugins**, open the **Onshape** tab, and enter your Onshape API keys (`https://dev-portal.onshape.com/keys`).
3. Paste any Onshape Part Studio URL and click **Pull & Open in Orca**.

See [`orca_plugin/README.md`](orca_plugin/README.md) for manual installation paths and `--check` verification.

### Option B: Local Bridge Daemon, CLI & Offline 3D Viewer

1. Copy credentials and machine config inside `orca_bridge/`:
   ```bash
   cd orca_bridge
   cp .env.example .env
   cp config.example.yaml config.yaml   # edit paths to your OrcaSlicer binary & profiles
   ```
2. Run a direct CLI pull (no server):
   ```bash
   uv run send_to_orca.py "https://cad.onshape.com/documents/<did>/w/<wid>/e/<eid>"
   ```
3. Or start the local FastAPI server + `/export` hub + offline WebGL2 G-code viewer:
   ```bash
   uv run uvicorn app:app --host 127.0.0.1 --port 8765
   ```
   Open `http://127.0.0.1:8765/export` or install [`orca_bridge/bookmarklet.js`](orca_bridge/bookmarklet.js) in your browser bookmarks bar for one-click pulls from Onshape.

See [`orca_bridge/README.md`](orca_bridge/README.md) and [`featurescript/README.md`](featurescript/README.md) for full documentation.

---

## Running Tests

```bash
# Python bridge, .3mf compiler, DRC & FastAPI tests
cd orca_bridge && uv run pytest

# Native OrcaSlicer plugin & single-file bundler tests
python3 -m unittest orca_plugin/test_plugin.py -v

# Verify checked-in plugin bundle is up to date
python3 orca_plugin/build_plugin.py --check
```
