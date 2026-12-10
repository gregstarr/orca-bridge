"""Offline stdlib unit tests for the OrcaSlicer 2.5+ Onshape Bridge plugin & bundler.

Run with:
  python3 -m unittest orca_plugin/test_plugin.py -v
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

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


def _make_box_stl(dest: Path) -> Path:
    if str(BRIDGE_DIR) not in sys.path:
        sys.path.insert(0, str(BRIDGE_DIR))
    from threemf_compiler import write_binary_stl

    verts = [
        (0.0, 0.0, 0.0), (20.0, 0.0, 0.0), (20.0, 20.0, 0.0), (0.0, 20.0, 0.0),
        (0.0, 0.0, 10.0), (20.0, 0.0, 10.0), (20.0, 20.0, 10.0), (0.0, 20.0, 10.0),
    ]
    faces = [
        (0, 2, 1), (0, 3, 2), (4, 5, 6), (4, 6, 7),
        (0, 1, 5), (0, 5, 4), (2, 3, 7), (2, 7, 6),
        (0, 4, 7), (0, 7, 3), (1, 2, 6), (1, 6, 5),
    ]
    return write_binary_stl(dest, verts, faces)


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
        with patch.object(client, "_client", return_value=None), patch(
            "onshape_client._stdlib_http_request", side_effect=fake_stdlib_req
        ):
            resp = client._request("GET", "/api/v6/start")

        self.assertEqual(resp.json(), {"ok": True})
        self.assertEqual(len(seen_calls), 3)
        # First hop & *.onshape.com hop keep Authorization
        self.assertIn("Authorization", seen_calls[0][1])
        self.assertIn("Authorization", seen_calls[1][1])
        # External S3 hop strips Authorization
        self.assertNotIn("Authorization", seen_calls[2][1])

    def test_bundled_single_file_plugin_registers_and_pulls_end_to_end(self) -> None:
        if str(PLUGIN_DIR) not in sys.path:
            sys.path.insert(0, str(PLUGIN_DIR))
        from build_plugin import build_single_file_plugin

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            storage_dir = tmp_dir / "plugin_storage"
            bundle_path = tmp_dir / "dist" / "onshape_bridge.py"
            build_single_file_plugin(bundle_path)
            self.assertTrue(bundle_path.exists())

            fake_orca, recorded = _make_fake_orca_module(storage_dir)

            # Load bundled single-file plugin with orca_bridge removed from sys.path
            # to prove 100% zero-dependency self-contained execution inside Orca's CPython.
            orig_sys_path = list(sys.path)
            sys.path = [p for p in sys.path if "orca_bridge" not in p]
            try:
                with patch.dict(sys.modules, {"orca": fake_orca, "orca.pages": fake_orca.pages}):
                    mod = _load_module_from_file("bundled_onshape_bridge_test", bundle_path)
            finally:
                sys.path = orig_sys_path

            # 1. Verify @orca.plugin & register_capabilities()
            self.assertEqual(len(recorded["plugins"]), 1)
            plugin_instance = recorded["plugins"][0]()
            plugin_instance.register_capabilities()
            self.assertEqual(len(recorded["capabilities"]), 1)
            self.assertEqual(len(recorded["permissions"]), 1)
            self.assertEqual(recorded["permissions"][0]["network_http"], ["https://cad.onshape.com"])

            # 2. Verify Page capability UI & settings persistence (never leaks secret key)
            page_cls = recorded["capabilities"][0]
            with patch.dict(sys.modules, {"orca": fake_orca, "orca.pages": fake_orca.pages}):
                page = page_cls(run_async=False)
                self.assertEqual(page.get_name(), "Onshape")
                self.assertIn("orca.postMessage", page.get_ui())

                page.on_message({"type": "ready"})
                self.assertEqual(page.sent_messages[-1]["type"], "state")
                self.assertFalse(page.sent_messages[-1]["snapshot"]["settings"]["has_keys"])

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

                # 3. Pull Part Studio end-to-end with mocked Onshape client
                export_calls = {"count": 0}

                class FakeClient:
                    def lock_microversion(self, did: str, wvm: str, wvmid: str) -> str:
                        return "mv_abc123456789"

                    def export_studio_bundle(self, **kwargs):
                        export_calls["count"] += 1
                        out_dir: Path = kwargs["out_dir"]
                        stl1 = _make_box_stl(out_dir / "01_Body.stl")
                        stl2 = _make_box_stl(out_dir / "02_Enforcer.stl")
                        return kwargs["wvmid"], [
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
                                orca_config={"subtype": "support_enforcer"},
                            ),
                        ]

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
                    self.assertEqual(done["result"]["part_count"], 2)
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

                    # 4. Reload with unchanged microversion reuses cached compiled.3mf without re-exporting
                    studio_id = done["snapshot"]["studios"][0]["id"]
                    page.on_message({"type": "reload_studio", "id": studio_id, "open_after": True})
                    reloaded = page.sent_messages[-1]
                    self.assertEqual(reloaded["type"], "pull_complete")
                    self.assertTrue(reloaded["cached"])
                    self.assertEqual(export_calls["count"], 1)

                    # 5. Path traversal guard on open_3mf rejects unmanaged paths
                    page.on_message({"type": "open_3mf", "path": "/etc/passwd"})
                    self.assertEqual(page.sent_messages[-1]["type"], "error")

                    # 6. Remove studio cleans persisted list
                    page.on_message({"type": "remove_studio", "id": studio_id})
                    self.assertEqual(page.sent_messages[-1]["snapshot"]["studios"], [])

    def test_open_3mf_launches_orca_exe_directly_when_plater_is_readonly(self) -> None:
        if str(PLUGIN_DIR) not in sys.path:
            sys.path.insert(0, str(PLUGIN_DIR))
        from build_plugin import build_single_file_plugin

        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            bundle_path = tmp_dir / "onshape_bridge.py"
            build_single_file_plugin(bundle_path)
            fake_orca, _ = _make_fake_orca_module(tmp_dir / "storage")
            # Simulate live OrcaSlicer 2.5 read-only plater (no load_files method)
            fake_orca.host.plater = lambda: object()

            with patch.dict(sys.modules, {"orca": fake_orca, "orca.pages": fake_orca.pages}):
                mod = _load_module_from_file("bundled_readonly_plater_test", bundle_path)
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


if __name__ == "__main__":
    unittest.main()
