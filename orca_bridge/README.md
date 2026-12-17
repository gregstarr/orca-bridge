# OrcaBridge Local Daemon & Compiler (Layers 1 & 2)

Zero-friction bridge from an Onshape `Print_Prep` Part Studio to OrcaSlicer (`.3mf` compilation, headless CLI slicing, and a local 3D G-code viewer).

## Files Included

- `../featurescript/OrcaPartConfig.fs` — Onshape FeatureScript (`orca_config` body/composite attributes, face modifier shells, and non-destructive `orca_pause` face tags).
- `onshape_client.py` — Pure-stdlib-compatible microversion-locked Onshape REST client with HTTP connection pooling (`httpx` + `urllib` fallback), exponential-backoff retries (`429`/`5xx`), gzip STL transfer, concurrent `/parts` + `/featurescript` evaluation, Composite Parts + Print Pause readback, pre-STL `exclude=1` filtering, and 1-call bulk grouped ASCII STL export (with concurrent binary fallback).
- `threemf_compiler.py` — Pure-Python STL reader & multi-part/multi-plate Orca `.3mf` OPC compiler supporting Composite Part assemblies, `orca_parent_id` binding, `plate` / `copies` / `keep_bed_xy` / `exclude` routing keys, dynamic multi-extruder `filament_maps`, layer print pauses (`Metadata/custom_gcode_per_layer.xml`), and low-RAM XML streaming.
- `orca_runner.py` — Headless `orca-slicer` CLI wrapper supporting multi-filament (`filament_jsons`), multi-plate slicing (`--slice 0`, `plate_*.gcode`), ElementTree multi-extruder `slice_info.config` stats, arc-aware (`G1`/`G2`/`G3`) positive-extrusion G-code DRC with pause-layer detection, and detached GUI launching.
- `send_to_orca.py` — Standalone CLI & shared compile helper with content-addressed microversion caching (`<did>/<eid>/<mid>_<config_hash>`).
- `app.py` + `static/slice.html` + `static/viewer.html` — Local FastAPI daemon (`127.0.0.1:8765`) with cached config loading, CORS + Chrome Private Network Access + Origin/Sec-Fetch-Site CSRF protection, atomic per-job manifests, smart unchanged-microversion reload (`POST /api/reload/{job_id}`), and streaming multi-plate G-code (`GET /api/job/{job_id}/gcode?plate=N`).
- `probe_orca.py` — Ground-truth `.3mf` inspector (objects, parts, plates, print pauses), `cli-check`, `make-sample`, and `slice-test`.
- `config.example.yaml` — Generic configuration template (copy to `config.yaml`).
- `test_bridge.py` — Comprehensive offline test suite (`python3 -m unittest` or `pytest`).

## Quick Start (Managed with `uv`)

1. **Sync dependencies and run the offline test suite:**
   ```bash
   cd orca_bridge
   uv sync
   uv run pytest -v
   # (Or with zero installs: python3 -m unittest test_bridge.py -v)
   ```

2. **Verify `.3mf` & CLI Probe:**
   ```bash
   uv run probe_orca.py make-sample samples/compiled_reference.3mf
   uv run probe_orca.py inspect samples/compiled_reference.3mf --dump-xml
   uv run probe_orca.py cli-check --orca "/path/to/orca-slicer"
   uv run probe_orca.py slice-test --config config.yaml --input samples/compiled_reference.3mf
   ```

3. **Configure credentials & Orca profile paths:**
   ```bash
   cp .env.example .env
   cp config.example.yaml config.yaml
   # Add ONSHAPE_ACCESS_KEY and ONSHAPE_SECRET_KEY to .env
   # Update Orca binary & profile JSON paths in config.yaml
   ```

4. **Run the local daemon & install the unified bookmarklet:**
   ```bash
   uv run app.py
   ```
   Confirm `http://127.0.0.1:8765/api/health`, then install the **OrcaBridge** bookmarklet from `bookmarklet.js`. Clicking it from an Onshape Part Studio tab opens `/export` and gives you:
   - **Open in Orca** — launches OrcaSlicer with the compiled `.3mf`
   - **Download .3mf** — downloads the compiled `.3mf`
   - **Slice** — slices headlessly (all plates) and opens the offline WebGL2 G-code viewer
   - **Reload Latest Microversion** — checks Onshape in 1 API call; reuses the immutable cache instantly when unchanged (or pass `?force=true` to force re-export)

5. **Optional standalone CLI (no daemon needed):**
   ```bash
   uv run send_to_orca.py "https://cad.onshape.com/documents/<did>/w/<wid>/e/<eid>"
   # Add --no-open --out ~/Downloads/part.3mf to save without launching Orca, or --force to bypass cache
   ```
