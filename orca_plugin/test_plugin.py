"""Offline stdlib unit tests for the OrcaSlicer 2.5+ Onshape Bridge plugin & bundler.

Run with:
  python3 -m unittest orca_plugin/test_plugin.py -v
"""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import sys
import tempfile
import threading
import types
import unittest
from unittest.mock import patch
import zipfile

REPO_ROOT = Path(__file__).resolve().parent.parent
BRIDGE_DIR = REPO_ROOT / "orca_bridge"
PLUGIN_DIR = REPO_ROOT / "orca_plugin"


def _make_fake_orca_module(storage_dir: Path) -> tuple[types.ModuleType, dict]:
    """Create a faithful stub of OrcaSlicer 2.5's embedded `orca` module."""
    recorded: dict = {
        "plugins": [],
        "capabilities": [],
        "permissions": [],
        "plater_imports": [],
    }

    orca_mod = types.ModuleType("orca")

    class _Base:
        pass

    class _PagesCapabilityBase:
        def __init__(self) -> None:
            self.sent_messages: list[dict] = []

        def post_message(self, data: dict) -> None:
            self.sent_messages.append(data)

    pages_mod = types.ModuleType("orca.pages")
    pages_mod.PagesPluginCapabilityBase = _PagesCapabilityBase  # type: ignore[attr-defined]

    class _FakePlater:
        def load_files(self, paths: list[str]) -> None:
            recorded["plater_imports"].extend(paths)

    plugin_host = types.SimpleNamespace(storage=lambda: str(storage_dir))
    host_mod = types.SimpleNamespace(
        plugin=plugin_host,
        plater=lambda: _FakePlater(),
    )

    def _plugin_decorator(cls):
        recorded["plugins"].append(cls)
        return cls

    def _register_capability(cls):
        recorded["capabilities"].append(cls)

    def _request_permissions(
        *,
        fs_read=(),
        fs_readwrite=(),
        network_http=(),
        network_socket=(),
        process=(),
        threading: bool = False,
        network=(),
    ):
        for name, val in (
            ("fs_read", fs_read),
            ("fs_readwrite", fs_readwrite),
            ("network_http", network_http),
            ("network_socket", network_socket),
            ("process", process),
            ("network", network),
        ):
            if isinstance(val, (str, bytes)) or not hasattr(val, "__iter__"):
                raise TypeError(f"{name} must be Sequence[str], got {type(val).__name__}")
            if not all(isinstance(item, str) for item in val):
                raise TypeError(f"{name} entries must be str")
        if not isinstance(threading, bool):
            raise TypeError(f"threading must be bool, got {type(threading).__name__}")
        recorded["permissions"].append(
            {
                "fs_read": list(fs_read),
                "fs_readwrite": list(fs_readwrite),
                "network_http": list(network_http),
                "network_socket": list(network_socket),
                "process": list(process),
                "threading": threading,
                "network": list(network),
            }
        )

    orca_mod.base = _Base  # type: ignore[attr-defined]
    orca_mod.pages = pages_mod  # type: ignore[attr-defined]
    orca_mod.host = host_mod  # type: ignore[attr-defined]
    orca_mod.plugin = _plugin_decorator  # type: ignore[attr-defined]
    orca_mod.register_capability = _register_capability  # type: ignore[attr-defined]
    orca_mod.request_permissions = _request_permissions  # type: ignore[attr-defined]
    return orca_mod, recorded


def _load_module_from_file(mod_name: str, file_path: Path) -> types.ModuleType:
    spec = importlib.util.spec_from_file_location(mod_name, str(file_path))
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _make_box_stl(dest: Path, *, x0: float = 0.0, y0: float = 0.0, z0: float = 0.0) -> Path:
    if str(BRIDGE_DIR) not in sys.path:
        sys.path.insert(0, str(BRIDGE_DIR))
    from threemf_compiler import write_binary_stl

    verts = [
        (x0, y0, z0),
        (x0 + 20.0, y0, z0),
        (x0 + 20.0, y0 + 20.0, z0),
        (x0, y0 + 20.0, z0),
        (x0, y0, z0 + 10.0),
        (x0 + 20.0, y0, z0 + 10.0),
        (x0 + 20.0, y0 + 20.0, z0 + 10.0),
        (x0, y0 + 20.0, z0 + 10.0),
    ]
    faces = [
        (0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7),
        (0, 1, 5), (0, 5, 4), (2, 3, 7), (2, 7, 6),
        (0, 4, 7), (0, 7, 3), (1, 2, 6), (1, 6, 5),
    ]
    return write_binary_stl(dest, verts, faces)


def _load_bundled_plugin(
    tmp_dir: Path,
    mod_name: str,
    *,
    storage_dir: Path | None = None,
) -> tuple[types.ModuleType, types.ModuleType, dict, Path]:
    if str(PLUGIN_DIR) not in sys.path:
        sys.path.insert(0, str(PLUGIN_DIR))
    from build_plugin import build_single_file_plugin

    bundle_path = tmp_dir / "dist" / "onshape_bridge.py"
    build_single_file_plugin(bundle_path)
    st_dir = storage_dir or (tmp_dir / "plugin_storage")
    fake_orca, recorded = _make_fake_orca_module(st_dir)

    orig_sys_path = list(sys.path)
    sys.path = [p for p in sys.path if "orca_bridge" not in p]
    try:
        with patch.dict(sys.modules, {"orca": fake_orca, "orca.pages": fake_orca.pages}):
            mod = _load_module_from_file(mod_name, bundle_path)
    finally:
        sys.path = orig_sys_path
    return mod, fake_orca, recorded, bundle_path


class TestOrcaSlicerOnshapePlugin(unittest.TestCase):
    def test_onshape_client_stdlib_redirect_preserves_and_strips_auth(self) -> None:
        if str(BRIDGE_DIR) not in sys.path:
            sys.path.insert(0, str(BRIDGE_DIR))
        from onshape_client import OnshapeClient, _StdlibResponse

        seen_calls: list[tuple[str, dict[str, str]]] = []

        def fake_stdlib_req(method, url, *, params=None, json_body=None, headers=None, timeout_sec=60.0):
            hdrs = dict(headers or {})
            seen_calls.append((url, hdrs))
            if url == "https://cad.onshape.com/api/v6/start":
                return _StdlibResponse(
                    307,
                    {"Location": "https://cad-eu.onshape.com/api/v6/step2"},
                    url,
                    b"",
                )
            if url == "https://cad-eu.onshape.com/api/v6/step2":
                return _StdlibResponse(
                    307,
                    {"Location": "https://s3.amazonaws.com/bucket/part.stl"},
                    url,
                    b"",
                )
            return _StdlibResponse(200, {}, url, b'{"ok": true}')

        client = OnshapeClient(access_key="ak_test_1234", secret_key="sk_test_5678")
        with patch.object(client, "_get_pooled_client", return_value=None), patch(
            "onshape_client._stdlib_http_request", side_effect=fake_stdlib_req
        ):
            resp = client._request("GET", "/api/v6/start")

        self.assertEqual(resp.json(), {"ok": True})
        self.assertEqual(len(seen_calls), 3)
        self.assertIn("Authorization", seen_calls[0][1])
        self.assertIn("Authorization", seen_calls[1][1])
        self.assertNotIn("Authorization", seen_calls[2][1])

    def test_bundled_plugin_permissions_dynamic_base_url_and_end_to_end_pull(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            storage_dir = tmp_dir / "plugin_storage"
            mod, fake_orca, recorded, _ = _load_bundled_plugin(
                tmp_dir, "bundled_e2e_test", storage_dir=storage_dir
            )

            # Seed a custom enterprise base_url before register_capabilities()
            store = mod.OnshapePluginStore(storage_dir)
            store.update(lambda st: st["settings"].update({"base_url": "https://acme.onshape.com"}))

            self.assertEqual(len(recorded["plugins"]), 1)
            with patch.dict(sys.modules, {"orca": fake_orca, "orca.pages": fake_orca.pages}):
                plugin_instance = recorded["plugins"][0]()
                plugin_instance.register_capabilities()

            self.assertEqual(len(recorded["capabilities"]), 1)
            self.assertEqual(len(recorded["permissions"]), 1)
            net_perms = recorded["permissions"][0]["network_http"]
            self.assertIn("https://cad.onshape.com", net_perms)
            self.assertIn("https://acme.onshape.com", net_perms)
            self.assertIn("https://*.onshape.com", net_perms)
            self.assertIn("https://*.amazonaws.com", net_perms)

            page_cls = recorded["capabilities"][0]
            with patch.dict(sys.modules, {"orca": fake_orca, "orca.pages": fake_orca.pages}):
                page = page_cls(run_async=False)
                self.assertEqual(page.get_name(), "Onshape")
                self.assertIn("orca.postMessage", page.get_ui())
                self.assertIn("180×180 MINI", page.get_config_ui())

                # Default bed is 180x180 (Prusa MINI)
                page.on_message({"type": "ready"})
                snap = page.sent_messages[-1]["snapshot"]
                self.assertEqual(snap["settings"]["bed_width_mm"], 180.0)
                self.assertEqual(snap["settings"]["bed_depth_mm"], 180.0)

                # Reject non-https base_url
                page.on_message({"type": "save_settings", "base_url": "http://insecure.example.com"})
                self.assertEqual(page.sent_messages[-1]["type"], "error")
                self.assertIn("https://", page.sent_messages[-1]["message"])

                # Save valid settings (never leaks secret key)
                page.on_message(
                    {
                        "type": "save_settings",
                        "access_key": "ak_secret_demo_99",
                        "secret_key": "sk_super_secret_88",
                        "base_url": "https://cad.onshape.com",
                        "bed_width_mm": 180,
                        "bed_depth_mm": 180,
                    }
                )
                saved_msg = page.sent_messages[-1]
                self.assertEqual(saved_msg["type"], "settings_saved")
                self.assertTrue(saved_msg["snapshot"]["settings"]["has_keys"])
                self.assertNotIn("sk_super_secret_88", str(saved_msg))

                # Pull with upgraded export_studio_data contract
                export_calls = {"count": 0}
                current_mid = {"val": "mv_abc123456789"}

                class FakeClient:
                    def lock_microversion(self, did: str, wvm: str, wvmid: str) -> str:
                        return current_mid["val"]

                    def export_studio_data(self, **kwargs):
                        export_calls["count"] += 1
                        out_dir: Path = kwargs["out_dir"]
                        stl1 = _make_box_stl(out_dir / "01_Body.stl")
                        stl2 = _make_box_stl(out_dir / "02_Enforcer.stl")
                        return (
                            kwargs["wvmid"],
                            [
                                types.SimpleNamespace(
                                    part_id="P1",
                                    name="Main_Body",
                                    stl_path=stl1,
                                    orca_config={
                                        "subtype": "normal_part",
                                        "enable_support": "1",
                                        "support_type": "tree(manual)",
                                        "counterbore_hole_bridging": "partiallybridge",
                                    },
                                ),
                                types.SimpleNamespace(
                                    part_id="P2",
                                    name="Overhang_Enforcer",
                                    stl_path=stl2,
                                    orca_config={"subtype": "support_enforcer", "orca_parent_id": "P1"},
                                ),
                            ],
                            [
                                mod.PrintPauseInput(
                                    owner_id="P1",
                                    z_mm=5.0,
                                    note="Insert magnet",
                                    mode="at_face",
                                    offset_mm=0.2,
                                )
                            ],
                            ["Ref_Hardware_Bolt"],
                            3,
                        )

                with patch.object(page, "_build_client", return_value=FakeClient()):
                    page.on_message(
                        {
                            "type": "pull_url",
                            "url": "https://cad.onshape.com/documents/d111/w/w222/e/e333",
                            "label": "Bracket",
                            "open_after": True,
                        }
                    )
                    done = page.sent_messages[-1]
                    self.assertEqual(done["type"], "pull_complete")
                    self.assertFalse(done["cached"])
                    self.assertFalse(done["unchanged"])
                    self.assertTrue(done["open_ok"])
                    self.assertEqual(done["api_calls"], 4)
                    self.assertEqual(done["result"]["part_count"], 2)
                    self.assertEqual(done["result"]["excluded_parts"], ["Ref_Hardware_Bolt"])
                    self.assertEqual(len(done["result"]["pauses"]), 1)
                    self.assertEqual(done["result"]["pauses"][0]["note"], "Insert magnet")
                    self.assertAlmostEqual(done["result"]["pauses"][0]["top_z_mm"], 5.2, places=2)
                    self.assertEqual(
                        done["result"]["object_overrides"],
                        {
                            "enable_support": "1",
                            "support_type": "tree(manual)",
                            "counterbore_hole_bridging": "partiallybridge",
                        },
                    )
                    self.assertEqual(len(recorded["plater_imports"]), 1)
                    self.assertEqual(export_calls["count"], 1)

                    # Reload with unchanged microversion -> skips STL download & reports unchanged=True, api_calls=1
                    studio_id = done["snapshot"]["studios"][0]["id"]
                    self.assertIn(":w:w222:", studio_id)
                    page.on_message({"type": "reload_studio", "id": studio_id, "open_after": True})
                    reloaded = page.sent_messages[-1]
                    self.assertEqual(reloaded["type"], "pull_complete")
                    self.assertTrue(reloaded["cached"])
                    self.assertTrue(reloaded["cache_hit"])
                    self.assertTrue(reloaded["unchanged"])
                    self.assertEqual(reloaded["api_calls"], 1)
                    self.assertEqual(export_calls["count"], 1)

                    # Force Pull bypasses cache even on unchanged microversion
                    page.on_message({"type": "reload_studio", "id": studio_id, "open_after": False, "force": True})
                    forced = page.sent_messages[-1]
                    self.assertEqual(forced["type"], "pull_complete")
                    self.assertFalse(forced["cached"])
                    self.assertEqual(export_calls["count"], 2)

                    # Check Updates: unchanged -> up_to_date
                    page.on_message({"type": "check_updates"})
                    chk1 = page.sent_messages[-1]
                    self.assertEqual(chk1["type"], "updates_checked")
                    self.assertEqual(chk1["updates_available"], 0)
                    self.assertEqual(chk1["api_calls"], 1)
                    self.assertEqual(chk1["snapshot"]["studios"][0]["update_status"], "up_to_date")

                    # Simulate new Onshape commit -> Check Updates marks update_available
                    current_mid["val"] = "mv_newcommit999"
                    page.on_message({"type": "check_updates"})
                    chk2 = page.sent_messages[-1]
                    self.assertEqual(chk2["updates_available"], 1)
                    self.assertEqual(chk2["snapshot"]["studios"][0]["update_status"], "update_available")
                    self.assertEqual(chk2["snapshot"]["studios"][0]["latest_microversion"], "mv_newcommit999")

                    # Path traversal guard on open_3mf & pull_url
                    page.on_message({"type": "open_3mf", "path": "/etc/passwd"})
                    self.assertEqual(page.sent_messages[-1]["type"], "error")
                    page.on_message(
                        {
                            "type": "pull_url",
                            "url": "https://cad.onshape.com/documents/d111/m/..bad/e/e333",
                            "open_after": False,
                        }
                    )
                    self.assertEqual(page.sent_messages[-1]["type"], "error")

                    # Remove studio cleans persisted list AND prunes orphaned export folder
                    cached_3mf_path = Path(done["result"]["compiled_3mf"])
                    self.assertTrue(cached_3mf_path.exists())
                    page.on_message({"type": "remove_studio", "id": studio_id})
                    self.assertEqual(page.sent_messages[-1]["snapshot"]["studios"], [])
                    self.assertFalse(cached_3mf_path.parent.exists())

                    # Clear keys removes credentials cleanly
                    page.on_message({"type": "clear_keys"})
                    cleared = page.sent_messages[-1]
                    self.assertEqual(cleared["type"], "settings_saved")
                    self.assertFalse(cleared["snapshot"]["settings"]["has_keys"])

    def test_part_id_forwarding_preserves_orca_parent_id_assembly_grouping(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            mod, fake_orca, recorded, _ = _load_bundled_plugin(tmp_dir, "bundled_part_id_test")

            with patch.dict(sys.modules, {"orca": fake_orca, "orca.pages": fake_orca.pages}):
                page = mod.OnshapeBridgePage(run_async=False)

                class FakeClient:
                    def lock_microversion(self, did: str, wvm: str, wvmid: str) -> str:
                        return "mv_parent_test"

                    def export_studio_bundle(self, **kwargs):
                        out_dir: Path = kwargs["out_dir"]
                        # Two separate normal bodies far apart: Body_A at x=0, Body_B at x=100.
                        # Modifier sits near Body_B spatially (x=95) BUT explicitly declares orca_parent_id="ID_A".
                        stl_a = _make_box_stl(out_dir / "body_a.stl", x0=0.0)
                        stl_b = _make_box_stl(out_dir / "body_b.stl", x0=100.0)
                        stl_mod = _make_box_stl(out_dir / "mod_for_a.stl", x0=95.0)
                        return kwargs["wvmid"], [
                            types.SimpleNamespace(
                                part_id="ID_A",
                                name="Body_A",
                                stl_path=stl_a,
                                orca_config={"subtype": "normal_part"},
                            ),
                            types.SimpleNamespace(
                                part_id="ID_B",
                                name="Body_B",
                                stl_path=stl_b,
                                orca_config={"subtype": "normal_part"},
                            ),
                            types.SimpleNamespace(
                                part_id="ID_MOD",
                                name="Mod_For_A",
                                stl_path=stl_mod,
                                orca_config={
                                    "subtype": "modifier_part",
                                    "orca_parent_id": "ID_A",
                                    "wall_loops": "5",
                                },
                            ),
                        ]

                with patch.object(page, "_build_client", return_value=FakeClient()):
                    page.on_message(
                        {
                            "type": "pull_url",
                            "url": "https://cad.onshape.com/documents/docA/w/wrkA/e/elmA",
                            "open_after": False,
                        }
                    )
                done = page.sent_messages[-1]
                self.assertEqual(done["type"], "pull_complete")
                objects = done["result"]["objects"]
                self.assertEqual(len(objects), 2)
                by_name = {obj["name"]: obj for obj in objects}
                self.assertIn("Body_A", by_name)
                body_a_parts = [p["name"] for p in by_name["Body_A"]["parts"]]
                body_b_parts = [p["name"] for p in by_name["Body_B"]["parts"]]
                self.assertIn("Mod_For_A", body_a_parts)
                self.assertNotIn("Mod_For_A", body_b_parts)

    def test_multi_config_bed_size_cache_isolation_and_branch_version_separation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            mod, fake_orca, _, _ = _load_bundled_plugin(tmp_dir, "bundled_cache_iso_test")

            with patch.dict(sys.modules, {"orca": fake_orca, "orca.pages": fake_orca.pages}):
                page = mod.OnshapeBridgePage(run_async=False)
                export_calls = {"count": 0}

                class FakeClient:
                    def lock_microversion(self, did: str, wvm: str, wvmid: str) -> str:
                        return "mv_shared_same_mid"

                    def export_studio_bundle(self, **kwargs):
                        export_calls["count"] += 1
                        out_dir: Path = kwargs["out_dir"]
                        cfg = kwargs.get("configuration", "")
                        stl = _make_box_stl(out_dir / f"part_{export_calls['count']}.stl")
                        return kwargs["wvmid"], [
                            types.SimpleNamespace(
                                part_id="P1",
                                name=f"Part_{cfg or 'default'}",
                                stl_path=stl,
                                orca_config={"subtype": "normal_part"},
                            )
                        ]

                with patch.object(page, "_build_client", return_value=FakeClient()):
                    # 1. Config A on branch w1
                    page.on_message(
                        {
                            "type": "pull_url",
                            "url": "https://cad.onshape.com/documents/d1/w/w_main/e/e1?configuration=size%3DSmall",
                            "label": "Small",
                            "open_after": False,
                        }
                    )
                    res_a = page.sent_messages[-1]
                    self.assertFalse(res_a["cached"])
                    self.assertEqual(export_calls["count"], 1)

                    # 2. Config B on same mid -> MUST NOT reuse Config A's compiled.3mf!
                    page.on_message(
                        {
                            "type": "pull_url",
                            "url": "https://cad.onshape.com/documents/d1/w/w_main/e/e1?configuration=size%3DLarge",
                            "label": "Large",
                            "open_after": False,
                        }
                    )
                    res_b = page.sent_messages[-1]
                    self.assertFalse(res_b["cached"])
                    self.assertEqual(export_calls["count"], 2)
                    self.assertNotEqual(res_a["result"]["compiled_3mf"], res_b["result"]["compiled_3mf"])

                    # 3. Same Config A on a different branch (w_dev) and version (v_rel) -> distinct pinned studios
                    page.on_message(
                        {
                            "type": "pull_url",
                            "url": "https://cad.onshape.com/documents/d1/w/w_dev/e/e1?configuration=size%3DSmall",
                            "label": "Dev Branch",
                            "open_after": False,
                        }
                    )
                    page.on_message(
                        {
                            "type": "pull_url",
                            "url": "https://cad.onshape.com/documents/d1/v/v_rel1/e/e1?configuration=size%3DSmall",
                            "label": "Release v1",
                            "open_after": False,
                        }
                    )
                    studios = page.sent_messages[-1]["snapshot"]["studios"]
                    self.assertEqual(len(studios), 4)
                    self.assertEqual(len({s["id"] for s in studios}), 4)

                    # 4. Change bed size from 180x180 -> 250x250: Config A must recompile into new cache dir
                    page.on_message(
                        {
                            "type": "save_settings",
                            "base_url": "https://cad.onshape.com",
                            "bed_width_mm": 250,
                            "bed_depth_mm": 250,
                        }
                    )
                    count_before = export_calls["count"]
                    page.on_message(
                        {
                            "type": "pull_url",
                            "url": "https://cad.onshape.com/documents/d1/w/w_main/e/e1?configuration=size%3DSmall",
                            "label": "Small",
                            "open_after": False,
                        }
                    )
                    res_big_bed = page.sent_messages[-1]
                    self.assertFalse(res_big_bed["cached"])
                    self.assertEqual(export_calls["count"], count_before + 1)
                    self.assertNotEqual(res_a["result"]["compiled_3mf"], res_big_bed["result"]["compiled_3mf"])

    def test_extract_3mf_summary_multi_object_multi_plate_and_pauses(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            mod, _, _, _ = _load_bundled_plugin(tmp_dir, "bundled_summary_test")

            sample_3mf = tmp_dir / "multi.3mf"
            model_settings = """<?xml version="1.0" encoding="UTF-8"?>
<config>
  <object id="1">
    <metadata key="name" value="Housing_Asm"/>
    <metadata key="extruder" value="1"/>
    <metadata key="enable_support" value="1"/>
    <metadata key="seam_position" value="aligned"/>
    <part id="1" subtype="normal_part">
      <metadata key="name" value="Housing"/>
      <metadata key="wall_loops" value="4"/>
    </part>
    <part id="2" subtype="modifier_part">
      <metadata key="name" value="Boss_Mod"/>
      <metadata key="sparse_infill_density" value="100%"/>
    </part>
  </object>
  <object id="2">
    <metadata key="name" value="Cap_Asm"/>
    <metadata key="extruder" value="2"/>
    <part id="3" subtype="normal_part">
      <metadata key="name" value="Interface_Cap"/>
      <metadata key="extruder" value="2"/>
    </part>
  </object>
  <plate>
    <metadata key="plater_id" value="1"/>
    <metadata key="plater_name" value="Plate 1"/>
    <metadata key="filament_maps" value="1 2"/>
    <model_instance>
      <metadata key="object_id" value="1"/>
      <metadata key="instance_id" value="0"/>
      <metadata key="identify_id" value="101"/>
    </model_instance>
  </plate>
  <plate>
    <metadata key="plater_id" value="2"/>
    <metadata key="plater_name" value="Plate 2"/>
    <metadata key="filament_maps" value="2"/>
    <model_instance>
      <metadata key="object_id" value="2"/>
      <metadata key="instance_id" value="0"/>
      <metadata key="identify_id" value="201"/>
    </model_instance>
  </plate>
</config>"""
            pauses_xml = """<?xml version="1.0" encoding="utf-8"?>
<custom_gcodes_per_layer>
  <plate id="1">
    <layer top_z="4.20" type="1" extruder="0" color="" extra="Insert M3 nut" gcode="pause_print"/>
    <layer top_z="10.40" type="3" extruder="0" color="" extra="Beep alert" gcode="M300 S440 P200"/>
  </plate>
  <plate id="2">
    <layer top_z="2.00" type="1" extruder="0" color="" extra="Swap filament" gcode="pause_print"/>
  </plate>
</custom_gcodes_per_layer>"""

            with zipfile.ZipFile(sample_3mf, "w") as zf:
                zf.writestr("Metadata/model_settings.config", model_settings)
                zf.writestr("Metadata/custom_gcode_per_layer.xml", pauses_xml)

            summary = mod._extract_3mf_summary(sample_3mf)
            self.assertEqual(len(summary["objects"]), 2)
            # Object 1 preserves its own overrides without colliding with Object 2
            self.assertEqual(summary["objects"][0]["name"], "Housing_Asm")
            self.assertEqual(summary["objects"][0]["extruder"], "1")
            self.assertEqual(
                summary["objects"][0]["overrides"],
                {"enable_support": "1", "seam_position": "aligned"},
            )
            # Object 2 keeps non-default extruder="2" visible
            self.assertEqual(summary["objects"][1]["name"], "Cap_Asm")
            self.assertEqual(summary["objects"][1]["extruder"], "2")
            self.assertEqual(summary["objects"][1]["overrides"], {"extruder": "2"})
            self.assertEqual(summary["objects"][1]["parts"][0]["extruder"], "2")

            # Multi-plate extraction
            self.assertEqual(len(summary["plates"]), 2)
            self.assertEqual(summary["plates"][0]["plater_id"], 1)
            self.assertEqual(summary["plates"][0]["filament_maps"], "1 2")
            self.assertEqual(summary["plates"][0]["instances"][0]["object_name"], "Housing_Asm")
            self.assertEqual(summary["plates"][1]["plater_id"], 2)
            self.assertEqual(summary["plates"][1]["instances"][0]["object_name"], "Cap_Asm")

            # Pause extraction
            self.assertEqual(len(summary["pauses"]), 3)
            self.assertEqual(summary["pauses"][0]["plate_id"], 1)
            self.assertAlmostEqual(summary["pauses"][0]["top_z_mm"], 4.20)
            self.assertEqual(summary["pauses"][0]["note"], "Insert M3 nut")
            self.assertFalse(summary["pauses"][0]["is_custom_gcode"])
            self.assertTrue(summary["pauses"][1]["is_custom_gcode"])
            self.assertEqual(summary["pauses"][1]["gcode"], "M300 S440 P200")
            self.assertEqual(summary["pauses"][2]["plate_id"], 2)

            # Plate-2-only Orca XML format: <plate><plate_info id="2"/><layer .../></plate>
            plate2_only_3mf = tmp_dir / "plate2_only_pause.3mf"
            plate2_pauses_xml = """<?xml version="1.0" encoding="utf-8"?>
<custom_gcodes_per_layer>
  <plate>
    <plate_info id="2"/>
    <layer top_z="6.40" type="1" extruder="0" color="" extra="Plate 2 Magnet" gcode="pause_print"/>
  </plate>
</custom_gcodes_per_layer>"""
            with zipfile.ZipFile(plate2_only_3mf, "w") as zf:
                zf.writestr("Metadata/custom_gcode_per_layer.xml", plate2_pauses_xml)

            summary_p2 = mod._extract_3mf_summary(plate2_only_3mf)
            self.assertEqual(len(summary_p2["pauses"]), 1)
            self.assertEqual(summary_p2["pauses"][0]["plate_id"], 2)
            self.assertAlmostEqual(summary_p2["pauses"][0]["top_z_mm"], 6.40)
            self.assertEqual(summary_p2["pauses"][0]["note"], "Plate 2 Magnet")

    def test_empty_check_updates_and_missing_keys_test_connection_no_unbound_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            mod, fake_orca, _, _ = _load_bundled_plugin(tmp_dir, "bundled_guard_regressions")

            with patch.dict(sys.modules, {"orca": fake_orca, "orca.pages": fake_orca.pages}):
                page = mod.OnshapeBridgePage(run_async=False)

                # 1. Check Updates with 0 pinned studios succeeds cleanly (no UnboundLocalError)
                page.on_message({"type": "check_updates"})
                chk = page.sent_messages[-1]
                self.assertEqual(chk["type"], "updates_checked")
                self.assertEqual(chk["checked"], 0)
                self.assertEqual(chk["updates_available"], 0)
                self.assertEqual(chk["api_calls"], 0)

                # 2. Test Connection with missing keys emits friendly error (no UnboundLocalError)
                page.on_message({"type": "test_connection", "access_key": "", "secret_key": ""})
                err1 = page.sent_messages[-1]
                self.assertEqual(err1["type"], "error")
                self.assertIn("Access Key", err1["message"])

                # 3. Test Connection with invalid http:// base_url emits friendly error cleanly
                page.on_message(
                    {
                        "type": "test_connection",
                        "access_key": "ak",
                        "secret_key": "sk",
                        "base_url": "http://bad.example.com",
                    }
                )
                err2 = page.sent_messages[-1]
                self.assertEqual(err2["type"], "error")
                self.assertIn("https://", err2["message"])

    def test_windows_explorer_reveal_single_arg_and_linux_appimage_detection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            mod, _, _, _ = _load_bundled_plugin(tmp_dir, "bundled_os_launch_test")

            spaced_path = tmp_dir / "My Part, v2" / "compiled.3mf"
            spaced_path.parent.mkdir(parents=True, exist_ok=True)
            spaced_path.write_bytes(b"PK")

            with patch.object(mod.subprocess, "Popen") as mock_popen, patch.object(
                mod.sys, "platform", "win32"
            ):
                ok, note = mod._reveal_in_file_manager(spaced_path)
            self.assertTrue(ok)
            self.assertIn("Explorer", note)
            mock_popen.assert_called_once_with(["explorer", f"/select,{spaced_path}"])

            # Linux AppImage env var takes precedence over /proc/self/exe
            fake_appimage = tmp_dir / "OrcaSlicer_Linux_V2.5.0.AppImage"
            fake_appimage.write_bytes(b"ELF")
            with patch.object(mod.sys, "platform", "linux"), patch.dict(
                os.environ, {"APPIMAGE": str(fake_appimage)}
            ):
                detected = mod._detect_orca_executable()
            self.assertEqual(detected, fake_appimage.resolve())

    def test_open_3mf_launches_orca_exe_and_reports_launch_failure(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            mod, fake_orca, _, _ = _load_bundled_plugin(tmp_dir, "bundled_readonly_plater_test")
            fake_orca.host.plater = lambda: object()

            with patch.dict(sys.modules, {"orca": fake_orca, "orca.pages": fake_orca.pages}):
                fake_exe = tmp_dir / "orca-slicer.exe"
                fake_exe.write_bytes(b"MZ")
                target_3mf = tmp_dir / "compiled.3mf"
                target_3mf.write_bytes(b"PK")

                with patch.object(mod, "_detect_orca_executable", return_value=fake_exe), patch.object(
                    mod.subprocess, "Popen"
                ) as mock_popen, patch.object(mod.sys, "platform", "win32"):
                    ok, note = mod._open_3mf_in_orca(target_3mf)

                self.assertTrue(ok)
                self.assertIn("orca-slicer.exe", note)
                mock_popen.assert_called_once_with([str(fake_exe), str(target_3mf)])

                # When open fails during _run_pull, pull_complete surfaces open_ok=False
                page = mod.OnshapeBridgePage(run_async=False)

                class FakeClient:
                    def lock_microversion(self, did: str, wvm: str, wvmid: str) -> str:
                        return "mv_open_fail"

                    def export_studio_bundle(self, **kwargs):
                        stl = _make_box_stl(kwargs["out_dir"] / "b.stl")
                        return kwargs["wvmid"], [
                            types.SimpleNamespace(part_id="P1", name="B", stl_path=stl, orca_config={})
                        ]

                with patch.object(page, "_build_client", return_value=FakeClient()), patch.object(
                    mod, "_open_3mf_in_orca", return_value=(False, "Orca binary not found")
                ):
                    page.on_message(
                        {
                            "type": "pull_url",
                            "url": "https://cad.onshape.com/documents/d9/w/w9/e/e9",
                            "open_after": True,
                        }
                    )
                done = page.sent_messages[-1]
                self.assertEqual(done["type"], "pull_complete")
                self.assertFalse(done["open_ok"])
                self.assertIn("not found", done["open_note"])

    def test_store_atomic_rmw_under_concurrency(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            mod, _, _, _ = _load_bundled_plugin(tmp_dir, "bundled_rmw_test")
            store = mod.OnshapePluginStore(tmp_dir / "store")

            errors: list[Exception] = []

            def worker(idx: int) -> None:
                try:
                    for j in range(5):
                        key = f"studio_{idx}_{j}"
                        store.update(lambda st, k=key: st["studios"].append({"id": k}))
                except Exception as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=worker, args=(i,)) for i in range(6)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            self.assertEqual(errors, [])
            final_state = store.load()
            self.assertEqual(len(final_state["studios"]), 30)
            self.assertEqual(len({s["id"] for s in final_state["studios"]}), 30)

    def test_bundler_ast_validation_check_mode_and_datadir_detection(self) -> None:
        if str(PLUGIN_DIR) not in sys.path:
            sys.path.insert(0, str(PLUGIN_DIR))
        import build_plugin

        # 1. AST validator rejects third-party top-level import
        with self.assertRaises(ValueError):
            build_plugin.validate_bundle_ast("import requests\ndef f():\n    return 1\n")

        # 2. AST validator rejects duplicate top-level definitions
        with self.assertRaises(ValueError):
            build_plugin.validate_bundle_ast("def helper():\n    return 1\ndef helper():\n    return 2\n")

        # 3. --check returns 1 on missing/stale bundle and 0 on fresh bundle
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            out_file = tmp_dir / "onshape_bridge.py"
            self.assertEqual(build_plugin.main(["--check", "--out", str(out_file)]), 1)
            self.assertEqual(build_plugin.main(["--out", str(out_file)]), 0)
            self.assertEqual(build_plugin.main(["--check", "--out", str(out_file)]), 0)
            out_file.write_text("# stale\n", encoding="utf-8")
            self.assertEqual(build_plugin.main(["--check", "--out", str(out_file)]), 1)

            # 4. detect_orca_datadir respects XDG_CONFIG_HOME and Snap paths on Linux
            xdg_dir = tmp_dir / "xdg_cfg"
            (xdg_dir / "OrcaSlicer").mkdir(parents=True)
            with patch.object(build_plugin.sys, "platform", "linux"), patch.dict(
                os.environ, {"XDG_CONFIG_HOME": str(xdg_dir)}
            ):
                found = build_plugin.detect_orca_datadir()
            self.assertEqual(found, (xdg_dir / "OrcaSlicer").resolve())

            fake_home = tmp_dir / "home"
            snap_dir = fake_home / "snap" / "orca-slicer" / "current" / ".config" / "OrcaSlicer"
            snap_dir.mkdir(parents=True)
            with patch.object(build_plugin.sys, "platform", "linux"), patch.dict(
                os.environ, {"XDG_CONFIG_HOME": ""}, clear=False
            ), patch.object(build_plugin.Path, "home", return_value=fake_home):
                found_snap = build_plugin.detect_orca_datadir()
            self.assertEqual(found_snap, snap_dir.resolve())

    def test_pep723_plugin_metadata_and_native_orca_config_hooks(self) -> None:
        if str(PLUGIN_DIR) not in sys.path:
            sys.path.insert(0, str(PLUGIN_DIR))
        import build_plugin
        import re

        bundle_src = build_plugin.render_single_file_plugin()
        # Exactly one PEP 723 script metadata header at the top of the bundle
        self.assertTrue(bundle_src.startswith("# /// script\n"))
        blocks = re.findall(r"^# /// script\n(?:#[^\n]*\n)*?# ///\n", bundle_src, flags=re.MULTILINE)
        self.assertEqual(len(blocks), 1)
        toml_body = "\n".join(
            ln[2:] if ln.startswith("# ") else ln[1:]
            for ln in blocks[0].splitlines()[1:-1]
        )
        self.assertIn("[tool.orcaslicer.plugin]", toml_body)
        for field in ('id = "onshape_bridge"', 'name = "Onshape Bridge"', 'version = "', 'author = "', 'description = "'):
            self.assertIn(field, toml_body)

        # Native OrcaSlicer Config tab hooks (get_default_config / get_config / save_config)
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            mod, fake_orca, _, _ = _load_bundled_plugin(tmp_dir, "bundled_native_config_test")
            saved_host_cfgs: list[str] = []

            with patch.dict(sys.modules, {"orca": fake_orca, "orca.pages": fake_orca.pages}):
                page = mod.OnshapeBridgePage(run_async=False)
                defaults = page.get_default_config()
                self.assertEqual(defaults["access_key"], "")
                self.assertEqual(defaults["secret_key"], "")
                self.assertEqual(defaults["base_url"], "https://cad.onshape.com")
                self.assertEqual(defaults["bed_width_mm"], 180.0)
                self.assertEqual(defaults["bed_depth_mm"], 180.0)
                self.assertTrue(page.has_config_ui())
                cfg_ui = page.get_config_ui()
                self.assertIn("window.orca.getConfig", cfg_ui)
                self.assertIn("window.orca.saveConfig", cfg_ui)
                # Main Onshape tab should NOT contain the old inline settings drawer
                page_ui = page.get_ui()
                self.assertNotIn("settings-drawer", page_ui)
                self.assertNotIn("btn-toggle-settings", page_ui)

                page.get_config = lambda: '{"access_key": "ak_host_1234", "secret_key": "sk_host_5678", "bed_width_mm": 256, "bed_depth_mm": 256}'  # type: ignore[attr-defined]
                page.save_config = lambda s: saved_host_cfgs.append(s) or True  # type: ignore[attr-defined]

                page.on_message({"type": "ready"})
                snap = page.sent_messages[-1]["snapshot"]
                self.assertTrue(snap["settings"]["has_keys"])
                self.assertEqual(snap["settings"]["access_key_preview"], "ak_h...34")
                self.assertEqual(snap["settings"]["bed_width_mm"], 256.0)
                self.assertEqual(snap["settings"]["bed_depth_mm"], 256.0)

                page.on_message(
                    {
                        "type": "save_settings",
                        "base_url": "https://cad.onshape.com",
                        "bed_width_mm": 180,
                        "bed_depth_mm": 180,
                    }
                )
                self.assertEqual(len(saved_host_cfgs), 1)
                self.assertIn('"bed_width_mm": 180.0', saved_host_cfgs[0])

    def test_detect_host_orca_presets_reads_preset_bundle_without_disk_conf(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            mod, fake_orca, _, _ = _load_bundled_plugin(tmp_dir, "bundled_host_presets_test")

            class FakePresetBundle:
                def __init__(self, values: dict[str, Any]) -> None:
                    self._values = values

                def full_config_keys(self) -> list[str]:
                    return list(self._values.keys())

                def full_config_value(self, key: str) -> Any:
                    return self._values.get(key)

            class FakeFilamentPreset:
                def __init__(self, values: dict[str, Any]) -> None:
                    self._values = values

                def config_keys(self) -> list[str]:
                    return list(self._values.keys())

                def config_value(self, key: str) -> Any:
                    return self._values.get(key)

            fake_orca.host.current_filament_preset = lambda: FakeFilamentPreset(
                {
                    "nozzle_temperature": "250,250,250,235,250,250",
                    "pressure_advance": "0.02,0.02,0.02,0.2,0.02,0.02",
                    "filament_extruder_variant": '"Direct Drive Standard";"Direct Drive High Flow";"Bowden Standard"',
                    "compatible_printers": "",
                }
            )
            fake_orca.host.preset_bundle = lambda: FakePresetBundle(
                {
                    "printer_settings_id": "Prusa MINI 0.4 nozzle - greg",
                    "print_settings_id": "0.20mm Standard @MINI - Copy",
                    "filament_settings_id": '"PETG MINI GREG"',
                    "printer_model": "Prusa MINI",
                    "printer_variant": "0.4",
                    "printer_technology": "FFF",
                    "nozzle_diameter": "0.4",
                    "nozzle_type": "brass",
                    "filament_colour": '"#26A69A"',
                    "filament_type": "PETG",
                    "line_width": "110%",
                    "nozzle_temperature": "235",
                    "pressure_advance": "0.2",
                    "filament_extruder_variant": '"Bowden Standard"',
                    "filament_self_index": "1",
                    "before_layer_change_gcode": ";BEFORE_LAYER_CHANGE\\nG92 E0\\n",
                }
            )
            detected = mod._detect_host_orca_presets()
            self.assertEqual(detected["printer_settings_id"], "Prusa MINI 0.4 nozzle - greg")
            self.assertEqual(detected["print_settings_id"], "0.20mm Standard @MINI - Copy")
            self.assertEqual(detected["filament_settings_id"], ["PETG MINI GREG"])
            self.assertEqual(detected["printer_model"], "Prusa MINI")
            self.assertEqual(detected["printer_variant"], "0.4")
            self.assertEqual(detected["nozzle_type"], ["brass"])
            self.assertEqual(detected["nozzle_diameter"], ["0.4"])
            self.assertEqual(detected["filament_colour"], ["#26A69A"])
            self.assertEqual(detected["filament_type"], ["PETG"])
            self.assertEqual(detected["full_config"]["line_width"], "110%")
            self.assertEqual(detected["full_config"]["nozzle_temperature"], "250,250,250,235,250,250")
            self.assertEqual(detected["full_config"]["pressure_advance"], "0.02,0.02,0.02,0.2,0.02,0.02")
            self.assertEqual(detected["full_config"]["filament_self_index"], ["1", "1", "1"])
            self.assertNotIn("compatible_printers", detected["full_config"])
            self.assertIn("G92 E0", detected["full_config"]["before_layer_change_gcode"])

            # Project-embedded (.3mf) names must be filtered out
            fake_orca.host.preset_bundle = lambda: FakePresetBundle(
                {
                    "printer_settings_id": "(compiled.3mf)",
                    "print_settings_id": "(compiled.3mf)",
                    "filament_settings_id": ["(compiled.3mf)"],
                }
            )
            self.assertEqual(mod._detect_host_orca_presets(), {})


if __name__ == "__main__":
    unittest.main()
