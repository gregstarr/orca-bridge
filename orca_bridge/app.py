"""OrcaBridge Local FastAPI Daemon (Layer 2).

Receives Onshape Part Studio triggers from the browser bookmarklet, locks the
active microversion, reads per-body 'orca_config', Composite Parts, and face
'orca_pause' FeatureScript attributes, exports millimeter STLs (with content-
addressed microversion caching), compiles a multi-part/multi-plate Orca .3mf,
runs Orca Slicer CLI headlessly, and serves the local 3D G-code viewer.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import threading
from typing import Any
from urllib.parse import urlparse
import uuid

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from pydantic import BaseModel
import yaml

from orca_runner import expand_path, open_in_orca_gui, run_headless_slice
from send_to_orca import compile_onshape_studio_to_3mf

BASE_DIR = Path(__file__).resolve().parent
ENV_PATH = BASE_DIR / ".env"
CONFIG_PATH = BASE_DIR / "config.yaml"
STATIC_DIR = BASE_DIR / "static"

load_dotenv(ENV_PATH, override=False)

_CONFIG_LOCK = threading.Lock()
_CONFIG_CACHE: tuple[Path, int, int, dict[str, Any]] | None = None

_JOBS_INDEX_LOCK = threading.Lock()
_SLICE_LOCKS_GUARD = threading.Lock()
_SLICE_LOCKS: dict[str, threading.Lock] = {}


def load_config() -> dict[str, Any]:
    """Load config.yaml cached by (path, mtime_ns, size) to avoid per-request YAML parsing."""
    global _CONFIG_CACHE
    path = CONFIG_PATH
    st = path.stat()
    with _CONFIG_LOCK:
        if (
            _CONFIG_CACHE is not None
            and _CONFIG_CACHE[0] == path
            and _CONFIG_CACHE[1] == st.st_mtime_ns
            and _CONFIG_CACHE[2] == st.st_size
        ):
            return _CONFIG_CACHE[3]
        with path.open("r", encoding="utf-8") as fh:
            parsed = yaml.safe_load(fh)
        _CONFIG_CACHE = (path, st.st_mtime_ns, st.st_size, parsed)
        return parsed


def _origin_from_url(raw_url: str) -> str:
    parsed = urlparse((raw_url or "").strip())
    if parsed.scheme and parsed.netloc:
        return f"{parsed.scheme}://{parsed.netloc}"
    return "https://cad.onshape.com"


def _allowed_origins() -> set[str]:
    cfg = load_config()
    port = int(cfg["server"].get("port", 8765))
    onshape_origin = _origin_from_url(str(cfg.get("onshape", {}).get("base_url") or "https://cad.onshape.com"))
    return {
        onshape_origin,
        "https://cad.onshape.com",
        f"http://127.0.0.1:{port}",
        f"http://localhost:{port}",
    }


def _configured_filaments(cfg: dict[str, Any]) -> str | list[str]:
    orca_cfg = cfg.get("orca") or {}
    fil_list = orca_cfg.get("filament_jsons")
    if isinstance(fil_list, list) and any(str(x).strip() for x in fil_list):
        return [str(x).strip() for x in fil_list if str(x).strip()]
    return str(orca_cfg.get("filament_json") or "")


def _get_slice_lock(job_dir: Path) -> threading.Lock:
    key = str(job_dir.resolve())
    with _SLICE_LOCKS_GUARD:
        lock = _SLICE_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _SLICE_LOCKS[key] = lock
        return lock


def _atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = path.parent / f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    tmp_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    os.replace(tmp_path, path)


app = FastAPI(title="OrcaBridge Local Daemon", version="0.2.0")

# CORSMiddleware is added first so the HTTP middleware below wraps around it,
# allowing CORSMiddleware to handle OPTIONS preflights cleanly while we enforce
# CSRF checks on POSTs and append Chrome Private Network Access headers.
app.add_middleware(
    CORSMiddleware,
    allow_origins=list(_allowed_origins()),
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["Content-Type"],
)


_MUTATING_POST_PREFIXES = (
    "/api/open-orca/",
    "/api/slice-job/",
    "/api/reload/",
    "/api/reslice/",
    "/api/compile",
    "/api/send-to-orca",
    "/api/slice",
)


@app.middleware("http")
async def security_and_pna_middleware(request: Request, call_next: Any) -> Response:
    """Enforce Origin/Sec-Fetch-Site CSRF guard on mutating POSTs and add Chrome PNA headers."""
    allowed = _allowed_origins()
    origin = request.headers.get("origin")
    sec_fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()

    if request.method == "POST" and any(
        request.url.path == p or request.url.path.startswith(p)
        for p in _MUTATING_POST_PREFIXES
    ):
        if origin is not None:
            if origin not in allowed:
                return JSONResponse(
                    status_code=403,
                    content={"detail": f"Cross-site request blocked for origin '{origin}'"},
                )
        elif sec_fetch_site and sec_fetch_site not in ("same-origin", "same-site", "none"):
            return JSONResponse(
                status_code=403,
                content={"detail": f"Cross-site browser request blocked (Sec-Fetch-Site={sec_fetch_site})"},
            )

    response = await call_next(request)
    response.headers["Access-Control-Allow-Private-Network"] = "true"
    if origin in allowed and "access-control-allow-origin" not in {
        k.lower() for k in response.headers.keys()
    }:
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
        response.headers["Access-Control-Allow-Headers"] = "Content-Type"
    return response


JOBS: dict[str, dict[str, Any]] = {}


def _job_index_path(cache_root: Path) -> Path:
    return cache_root / "_jobs_index.json"


def _job_manifest_path(cache_root: Path, job_id: str) -> Path:
    return cache_root / "_jobs" / f"{job_id}.json"


def _persist_job(cache_root: Path, job: dict[str, Any]) -> None:
    job_id = job["job_id"]
    manifest_path = _job_manifest_path(cache_root, job_id)
    with _JOBS_INDEX_LOCK:
        _atomic_write_json(manifest_path, job)
        JOBS[job_id] = job
        idx_path = _job_index_path(cache_root)
        index: dict[str, str] = {}
        if idx_path.exists():
            try:
                loaded = json.loads(idx_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    index = loaded
            except Exception:
                index = {}
        index[job_id] = str(manifest_path)
        _atomic_write_json(idx_path, index)


def _get_job_or_404(job_id: str) -> dict[str, Any]:
    if not job_id or "/" in job_id or "\\" in job_id or ".." in job_id:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")
    with _JOBS_INDEX_LOCK:
        if job_id in JOBS:
            return JOBS[job_id]
        cfg = load_config()
        cache_root = expand_path(cfg["cache"]["root_dir"])
        # Direct per-job manifest lookup first, then _jobs_index.json fallback
        direct_manifest = _job_manifest_path(cache_root, job_id)
        if direct_manifest.exists():
            try:
                job = json.loads(direct_manifest.read_text(encoding="utf-8"))
                if isinstance(job, dict):
                    JOBS[job_id] = job
                    return job
            except (OSError, json.JSONDecodeError, ValueError):
                pass

        idx_path = _job_index_path(cache_root)
        if idx_path.exists():
            try:
                index = json.loads(idx_path.read_text(encoding="utf-8"))
                manifest_raw = index.get(job_id) if isinstance(index, dict) else None
                if manifest_raw and Path(manifest_raw).exists():
                    job = json.loads(Path(manifest_raw).read_text(encoding="utf-8"))
                    if isinstance(job, dict):
                        JOBS[job_id] = job
                        return job
            except (OSError, json.JSONDecodeError, ValueError):
                pass
    raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")


class SliceRequest(BaseModel):
    did: str
    wvm: str = "w"
    wvmid: str
    eid: str
    configuration: str = ""
    force: bool = False


class SendToOrcaRequest(SliceRequest):
    open_gui: bool = False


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


def _slice_existing_job(job: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
    """Run headless Orca Slicer on an already-compiled job's .3mf without re-exporting from Onshape."""
    compiled_3mf = Path(job["compiled_3mf"])
    if not compiled_3mf.exists():
        raise HTTPException(
            status_code=404,
            detail="Compiled .3mf artifact missing; reload microversion first",
        )

    job_dir = Path(job["job_dir"])
    job_dir.mkdir(parents=True, exist_ok=True)
    cache_root = expand_path(cfg["cache"]["root_dir"])
    plate_count = int((job.get("compile_meta") or {}).get("plate_count", 1))

    try:
        with _get_slice_lock(job_dir):
            slice_res = run_headless_slice(
                orca_binary=cfg["orca"]["binary"],
                printer_json=cfg["orca"]["printer_json"],
                process_json=cfg["orca"]["process_json"],
                filament_json=_configured_filaments(cfg),
                compiled_3mf=compiled_3mf,
                output_dir=job_dir,
                arrange=int(cfg["orca"].get("arrange", 0)),
                datadir=cfg["orca"].get("datadir"),
                plate_count=plate_count,
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    plates_gcode_map = {str(k): str(v) for k, v in slice_res.plates_gcode.items()}
    plates_stats_map = {str(k): v for k, v in slice_res.plates_stats.items()}
    plates_drc_map = {str(k): v for k, v in slice_res.plates_drc.items()}

    updated_job: dict[str, Any] = {
        **job,
        "mode": "slice",
        "sliced_3mf": str(slice_res.sliced_3mf_path),
        "gcode_path": str(slice_res.gcode_path),
        "plates_gcode": plates_gcode_map,
        "plates_stats": plates_stats_map,
        "plates_drc": plates_drc_map,
        "build_plate": cfg.get("build_plate", job.get("build_plate", {"width_mm": 250, "depth_mm": 250})),
        "stats": slice_res.stats,
        "drc": slice_res.drc,
    }
    _persist_job(cache_root, updated_job)
    return {
        "job_id": updated_job["job_id"],
        "microversion_id": updated_job["microversion_id"],
        "stats": slice_res.stats,
        "drc": slice_res.drc,
        "plates_stats": plates_stats_map,
        "plates_drc": plates_drc_map,
    }


def _parts_summary(exported_parts: list[Any]) -> list[dict[str, Any]]:
    return [
        {
            "part_id": p.part_id,
            "name": p.name,
            "orca_config": p.orca_config,
        }
        for p in exported_parts
    ]


@app.post("/api/compile")
@app.post("/api/send-to-orca")
def send_to_orca(req: SendToOrcaRequest) -> dict[str, Any]:
    """Compile the Onshape Part Studio into a multi-part Orca .3mf (without opening Orca unless open_gui=True)."""
    cfg = load_config()
    cache_root = expand_path(cfg["cache"]["root_dir"])
    job_id = uuid.uuid4().hex[:10]

    try:
        bundle = compile_onshape_studio_to_3mf(
            did=req.did,
            wvm=req.wvm,
            wvmid=req.wvmid,
            eid=req.eid,
            configuration=req.configuration,
            cfg=cfg,
            reuse_cache=True,
            force=bool(req.force),
        )
        compiled_3mf: Path = bundle["compiled_3mf"]
        if req.open_gui:
            open_in_orca_gui(cfg["orca"]["binary"], compiled_3mf)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    job_dir: Path = bundle["job_dir"]
    parts_summary = _parts_summary(bundle["exported_parts"])
    job_record: dict[str, Any] = {
        "job_id": job_id,
        "mode": "send_only",
        "source": {
            "did": req.did,
            "wvm": req.wvm,
            "wvmid": req.wvmid,
            "eid": req.eid,
            "configuration": req.configuration,
        },
        "microversion_id": bundle["microversion_id"],
        "job_dir": str(job_dir),
        "compiled_3mf": str(compiled_3mf),
        "sliced_3mf": None,
        "gcode_path": None,
        "plates_gcode": {},
        "plates_stats": {},
        "plates_drc": {},
        "compile_meta": bundle["compile_meta"],
        "build_plate": cfg.get("build_plate", {"width_mm": 250, "depth_mm": 250}),
        "stats": None,
        "drc": None,
        "parts": parts_summary,
        "cache_hit": bool(bundle.get("cache_hit", False)),
        "unchanged": bool(bundle.get("unchanged", False)),
        "api_calls": int(bundle.get("api_calls", 0)),
    }
    _persist_job(cache_root, job_record)
    return {
        "job_id": job_id,
        "microversion_id": bundle["microversion_id"],
        "compiled_3mf": str(compiled_3mf),
        "opened_in_orca": bool(req.open_gui),
        "compile_meta": bundle["compile_meta"],
        "parts": parts_summary,
        "cache_hit": job_record["cache_hit"],
        "unchanged": job_record["unchanged"],
        "api_calls": job_record["api_calls"],
    }


@app.post("/api/slice")
def trigger_slice(req: SliceRequest) -> dict[str, Any]:
    cfg = load_config()
    cache_root = expand_path(cfg["cache"]["root_dir"])
    job_id = uuid.uuid4().hex[:10]

    try:
        bundle = compile_onshape_studio_to_3mf(
            did=req.did,
            wvm=req.wvm,
            wvmid=req.wvmid,
            eid=req.eid,
            configuration=req.configuration,
            cfg=cfg,
            reuse_cache=True,
            force=bool(req.force),
        )
        job_dir: Path = bundle["job_dir"]
        compiled_3mf: Path = bundle["compiled_3mf"]
        plate_count = int((bundle.get("compile_meta") or {}).get("plate_count", 1))

        with _get_slice_lock(job_dir):
            slice_res = run_headless_slice(
                orca_binary=cfg["orca"]["binary"],
                printer_json=cfg["orca"]["printer_json"],
                process_json=cfg["orca"]["process_json"],
                filament_json=_configured_filaments(cfg),
                compiled_3mf=compiled_3mf,
                output_dir=job_dir,
                arrange=int(cfg["orca"].get("arrange", 0)),
                datadir=cfg["orca"].get("datadir"),
                plate_count=plate_count,
            )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    plates_gcode_map = {str(k): str(v) for k, v in slice_res.plates_gcode.items()}
    plates_stats_map = {str(k): v for k, v in slice_res.plates_stats.items()}
    plates_drc_map = {str(k): v for k, v in slice_res.plates_drc.items()}

    job_record: dict[str, Any] = {
        "job_id": job_id,
        "mode": "slice",
        "source": {
            "did": req.did,
            "wvm": req.wvm,
            "wvmid": req.wvmid,
            "eid": req.eid,
            "configuration": req.configuration,
        },
        "microversion_id": bundle["microversion_id"],
        "job_dir": str(job_dir),
        "compiled_3mf": str(compiled_3mf),
        "sliced_3mf": str(slice_res.sliced_3mf_path),
        "gcode_path": str(slice_res.gcode_path),
        "plates_gcode": plates_gcode_map,
        "plates_stats": plates_stats_map,
        "plates_drc": plates_drc_map,
        "compile_meta": bundle["compile_meta"],
        "build_plate": cfg.get("build_plate", {"width_mm": 250, "depth_mm": 250}),
        "stats": slice_res.stats,
        "drc": slice_res.drc,
        "parts": _parts_summary(bundle["exported_parts"]),
        "cache_hit": bool(bundle.get("cache_hit", False)),
        "unchanged": bool(bundle.get("unchanged", False)),
        "api_calls": int(bundle.get("api_calls", 0)),
    }
    _persist_job(cache_root, job_record)
    return {
        "job_id": job_id,
        "microversion_id": bundle["microversion_id"],
        "stats": slice_res.stats,
        "drc": slice_res.drc,
        "plates_stats": plates_stats_map,
        "plates_drc": plates_drc_map,
        "cache_hit": job_record["cache_hit"],
        "api_calls": job_record["api_calls"],
    }


@app.post("/api/slice-job/{job_id}")
def slice_existing_job(job_id: str) -> dict[str, Any]:
    """Slice an already-compiled .3mf job in Orca without re-exporting STLs from Onshape."""
    cfg = load_config()
    job = _get_job_or_404(job_id)
    return _slice_existing_job(job, cfg)


@app.post("/api/reload/{job_id}")
async def reload_latest_microversion(
    job_id: str,
    request: Request,
    force: bool = False,
) -> dict[str, Any]:
    """Check latest microversion; skip STL export when unchanged unless force=true."""
    effective_force = bool(force)
    try:
        raw_body = await request.body()
        if raw_body and raw_body.strip():
            payload = json.loads(raw_body.decode("utf-8", errors="replace"))
            if isinstance(payload, dict) and "force" in payload:
                effective_force = bool(payload["force"])
    except Exception:
        pass

    job = _get_job_or_404(job_id)
    cfg = load_config()
    cache_root = expand_path(cfg["cache"]["root_dir"])
    src = job["source"]
    prev_mid = job.get("microversion_id")

    try:
        bundle = compile_onshape_studio_to_3mf(
            did=src["did"],
            wvm=src["wvm"],
            wvmid=src["wvmid"],
            eid=src["eid"],
            configuration=src.get("configuration", ""),
            cfg=cfg,
            reuse_cache=True,
            force=effective_force,
            previous_mid=prev_mid,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    if (
        not effective_force
        and bundle.get("cache_hit")
        and bundle.get("unchanged")
        and bundle["microversion_id"] == prev_mid
        and Path(job["compiled_3mf"]).exists()
    ):
        return {
            "job_id": job["job_id"],
            "microversion_id": job["microversion_id"],
            "compiled_3mf": job["compiled_3mf"],
            "opened_in_orca": False,
            "compile_meta": job.get("compile_meta") or bundle["compile_meta"],
            "parts": job.get("parts") or _parts_summary(bundle["exported_parts"]),
            "unchanged": True,
            "cache_hit": True,
            "api_calls": int(bundle.get("api_calls", 0)),
        }

    new_job_id = uuid.uuid4().hex[:10]
    parts_summary = _parts_summary(bundle["exported_parts"])
    new_record: dict[str, Any] = {
        "job_id": new_job_id,
        "mode": "send_only",
        "source": dict(src),
        "microversion_id": bundle["microversion_id"],
        "job_dir": str(bundle["job_dir"]),
        "compiled_3mf": str(bundle["compiled_3mf"]),
        "sliced_3mf": None,
        "gcode_path": None,
        "plates_gcode": {},
        "plates_stats": {},
        "plates_drc": {},
        "compile_meta": bundle["compile_meta"],
        "build_plate": cfg.get("build_plate", {"width_mm": 250, "depth_mm": 250}),
        "stats": None,
        "drc": None,
        "parts": parts_summary,
        "cache_hit": bool(bundle.get("cache_hit", False)),
        "unchanged": False,
        "api_calls": int(bundle.get("api_calls", 0)),
    }
    _persist_job(cache_root, new_record)
    return {
        "job_id": new_job_id,
        "microversion_id": bundle["microversion_id"],
        "compiled_3mf": str(bundle["compiled_3mf"]),
        "opened_in_orca": False,
        "compile_meta": bundle["compile_meta"],
        "parts": parts_summary,
        "unchanged": False,
        "cache_hit": new_record["cache_hit"],
        "api_calls": new_record["api_calls"],
    }


@app.get("/api/job/{job_id}")
def get_job(job_id: str) -> dict[str, Any]:
    return _get_job_or_404(job_id)


@app.get("/api/job/{job_id}/3mf")
def download_job_3mf(job_id: str) -> FileResponse:
    job = _get_job_or_404(job_id)
    compiled_path = Path(job["compiled_3mf"])
    if not compiled_path.exists():
        raise HTTPException(status_code=404, detail="Compiled .3mf artifact missing")
    return FileResponse(
        compiled_path,
        media_type="model/3mf",
        filename=f"Print_Prep_{job['microversion_id'][:8]}.3mf",
    )


@app.get("/api/job/{job_id}/gcode")
def get_job_gcode(job_id: str, plate: int = 1) -> FileResponse:
    job = _get_job_or_404(job_id)
    plates_map = job.get("plates_gcode") or {}
    gcode_raw = plates_map.get(str(plate))
    if not gcode_raw and plate == 1:
        gcode_raw = job.get("gcode_path")
    if not gcode_raw:
        if not job.get("gcode_path"):
            raise HTTPException(
                status_code=404,
                detail="Job was compiled without slicing (no G-code)",
            )
        raise HTTPException(status_code=404, detail=f"Plate {plate} G-code not found")
    gcode_path = Path(gcode_raw)
    if not gcode_path.exists():
        raise HTTPException(status_code=404, detail="G-code artifact missing")
    return FileResponse(
        gcode_path,
        media_type="text/plain; charset=utf-8",
        filename=f"plate_{plate}.gcode",
    )


@app.post("/api/open-orca/{job_id}")
def open_orca(job_id: str) -> dict[str, str]:
    job = _get_job_or_404(job_id)
    compiled_3mf = Path(job["compiled_3mf"])
    if not compiled_3mf.exists():
        raise HTTPException(status_code=404, detail="Compiled .3mf artifact missing")
    cfg = load_config()
    try:
        open_in_orca_gui(cfg["orca"]["binary"], compiled_3mf)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return {"status": "launched", "file": str(compiled_3mf)}


@app.post("/api/reslice/{job_id}")
def reslice_latest(job_id: str, force: bool = False) -> dict[str, Any]:
    job = _get_job_or_404(job_id)
    return trigger_slice(SliceRequest(**job["source"], force=force))


@app.get("/export", response_class=HTMLResponse)
@app.get("/send", response_class=HTMLResponse)
@app.get("/slice", response_class=HTMLResponse)
def slice_launcher_page() -> FileResponse:
    slice_file = STATIC_DIR / "slice.html"
    if not slice_file.exists():
        raise HTTPException(status_code=500, detail="static/slice.html missing")
    return FileResponse(slice_file)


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
