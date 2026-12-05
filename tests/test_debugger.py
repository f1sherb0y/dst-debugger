"""Offline unit tests for dst-debugger core modules (no live game needed).

Run from the dst-debugger repository root:
    python3 -m unittest discover -s tests -v
"""
from __future__ import annotations

import asyncio
import http.client
import json
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from dbg import api, daemon, mods, rig, scenario, udp_relay


class SaveSlotSafetyTests(unittest.TestCase):
    """DBG-C1: host-mode save slot parsing and checksum verification."""

    def test_slot_number_rejects_non_numeric_folders(self) -> None:
        self.assertEqual(rig.slot_number(Path("Cluster_1")), 1)
        self.assertEqual(rig.slot_number(Path("Cluster_42")), 42)
        self.assertIsNone(rig.slot_number(Path("Cluster_backup")))
        self.assertIsNone(rig.slot_number(Path("Cluster_1_old")))
        self.assertIsNone(rig.slot_number(Path("Other")))

    def test_host_slots_scans_local_and_cloud_and_ignores_backups(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for rel, name in (
                ("Cluster_1/cluster.ini", "[NETWORK]\ncluster_name = My Real World\n"),
                ("Cluster_2/cluster.ini", "[NETWORK]\ncluster_name = dst-debugger host\n"),
                ("Cluster_backup/cluster.ini", "[NETWORK]\ncluster_name = dst-debugger host\n"),
                ("CloudSaves/Cluster_5/cluster.ini", "[NETWORK]\ncluster_name = dst-debugger host\n"),
            ):
                p = root / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(name, encoding="utf-8")
            with mock.patch("dbg.config.client_user_dir", return_value=root):
                self.assertEqual([rig.slot_number(p) for p in rig.host_slots("dst-debugger host")], [2])
                self.assertEqual(
                    [rig.slot_number(p) for p in rig.host_slots("dst-debugger host", include_cloud=True)],
                    [2, 5],
                )

    def test_verify_hosted_slot_blocks_new_world_overwriting_existing_slot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            p1 = root / "Cluster_1" / "cluster.ini"
            p1.parent.mkdir(parents=True)
            p1.write_text("[NETWORK]\ncluster_name = Player World\n", encoding="utf-8")
            with mock.patch("dbg.config.client_user_dir", return_value=root):
                before = rig.save_slot_marks()
                # Simulate a bug overwriting existing Cluster_1 when expected_slot=None (new world)
                p1.write_text("[NETWORK]\ncluster_name = dst-debugger host\n", encoding="utf-8")
                reason, changed = rig.verify_hosted_slot(before, 1, expected_slot=None)
                self.assertIsNotNone(reason)
                self.assertIn("already existed", reason)

    def test_verify_hosted_slot_allows_genuinely_new_slot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            p1 = root / "Cluster_1" / "cluster.ini"
            p1.parent.mkdir(parents=True)
            p1.write_text("[NETWORK]\ncluster_name = Player World\n", encoding="utf-8")
            with mock.patch("dbg.config.client_user_dir", return_value=root):
                before = rig.save_slot_marks()
                p2 = root / "Cluster_2" / "cluster.ini"
                p2.parent.mkdir(parents=True)
                p2.write_text("[NETWORK]\ncluster_name = dst-debugger host\n", encoding="utf-8")
                reason, changed = rig.verify_hosted_slot(before, 2, expected_slot=None)
                self.assertIsNone(reason)
                self.assertEqual(changed, [])

    def test_verify_hosted_slot_blocks_wrong_existing_slot_and_cloud_tamper(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for rel, body in (
                ("Cluster_1/cluster.ini", "one\n"),
                ("Cluster_2/cluster.ini", "two\n"),
                ("CloudSaves/Cluster_3/cluster.ini", "three\n"),
            ):
                p = root / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(body, encoding="utf-8")
            with mock.patch("dbg.config.client_user_dir", return_value=root):
                before = rig.save_slot_marks()
                reason, _ = rig.verify_hosted_slot(before, 1, expected_slot=2)
                self.assertIsNotNone(reason)
                self.assertIn("expected existing host slot 2", reason)

                # Tamper with CloudSaves/Cluster_3 while hosting slot 2
                (root / "CloudSaves/Cluster_3/cluster.ini").write_text("tampered\n", encoding="utf-8")
                reason2, changed2 = rig.verify_hosted_slot(before, 2, expected_slot=2)
                self.assertIsNone(reason2)
                self.assertIn("CloudSaves/Cluster_3/cluster.ini", changed2)


class RigModsAndQuotingTests(unittest.TestCase):
    """DBG-H10 & DBG-H14: server mods options/tombstones, traversal, symlink safety, tail_file."""

    def test_server_mods_named_rejects_traversal(self) -> None:
        with self.assertRaises(SystemExit):
            rig.server_mods_named(["workshop-../../etc"])
        with self.assertRaises(SystemExit):
            rig.server_mods_named(["workshop-abc"])
        ok = rig.server_mods_named(["workshop-123456"])
        self.assertIn("workshop-123456", ok)

    def test_server_mod_install_local_name_and_client_sync_cleanup(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / "src_mod"
            src.mkdir()
            (src / "modinfo.lua").write_text('name = "local"\nall_clients_require_mod = true\n', encoding="utf-8")
            srv_mods = root / "srv_mods"
            cli_mods = root / "cli_mods"
            emu_root = root / "emu"
            emu_c2 = emu_root / "c2"
            (emu_c2 / "bin64" / "steam_settings" / "mods").mkdir(parents=True)
            (emu_c2 / "mods").mkdir(parents=True)
            srv_mods.mkdir()
            cli_mods.mkdir()
            # Pre-existing unmarked user mod on client must NEVER be pruned
            user_mod = cli_mods / "user_own_mod"
            user_mod.mkdir()
            (user_mod / "modinfo.lua").write_text('name = "mine"\n', encoding="utf-8")

            state_file = root / "server_mods.json"
            shard_dir = root / "Master"
            caves_dir = root / "Caves"
            fake_cfg = dict(
                rig.CFG,
                server_mods={},
                server_mod_install={
                    "workshop-999999": {
                        "source": str(src),
                        "local_name": "sample_local_mod",
                    },
                },
            )
            with (
                mock.patch.object(rig, "SERVER_MODS_STATE", state_file),
                mock.patch.object(rig, "SERVER_MODS_DIR", srv_mods),
                mock.patch.object(rig, "CLIENT_MODS_DIR", cli_mods),
                mock.patch.object(rig, "CFG", fake_cfg),
                mock.patch.object(rig, "extra_clients_prepared", return_value=[2]),
                mock.patch.object(rig, "emu_game_dir", return_value=emu_c2),
                mock.patch.object(rig.config, "SHARD_DIR", shard_dir),
                mock.patch.object(rig.config, "CAVES_DIR", caves_dir),
            ):
                # server_mods_named resolves local_name alias
                named = rig.server_mods_named({"workshop-999999": {"opt": 1}})
                self.assertEqual(set(named), {"sample_local_mod"})
                self.assertTrue(rig.server_mods_set(named))
                self.assertTrue((srv_mods / "sample_local_mod" / rig.SERVER_MOD_MARK).exists())
                self.assertTrue((cli_mods / "sample_local_mod" / rig.SERVER_MOD_MARK).exists())
                self.assertTrue((emu_c2 / "mods" / "sample_local_mod" / rig.SERVER_MOD_MARK).exists())
                self.assertIn('"sample_local_mod"', (shard_dir / "modoverrides.lua").read_text(encoding="utf-8"))

                # Switching off via workshop id cleans up server, client 1, AND extra client, keeping user mod
                rig.server_mods_switch("workshop-999999", False)
                rig.install_server_mods()
                self.assertFalse((srv_mods / "sample_local_mod").exists())
                self.assertFalse((cli_mods / "sample_local_mod").exists())
                self.assertFalse((emu_c2 / "mods" / "sample_local_mod").exists())
                self.assertTrue(user_mod.exists())

                # Direct CLI switch on via workshop id inherits source + local_name from server_mod_install
                rig.server_mods_switch("workshop-999999", True)
                self.assertEqual(set(rig.server_mods()), {"sample_local_mod"})

    def test_server_mod_local_name_validation(self) -> None:
        bad_workshop = dict(
            rig.CFG,
            server_mod_install={"workshop-1": {"source": "/tmp/x", "local_name": "workshop-1"}},
        )
        with mock.patch.object(rig, "CFG", bad_workshop):
            with self.assertRaises(SystemExit):
                rig.server_mods_named(["workshop-1"])
        bad_traversal = dict(
            rig.CFG,
            server_mod_install={"workshop-1": {"source": "/tmp/x", "local_name": "../escape"}},
        )
        with mock.patch.object(rig, "CFG", bad_traversal):
            with self.assertRaises(SystemExit):
                rig.server_mods_named(["workshop-1"])

    def test_server_mods_set_tracks_options_and_keeps_toml_tombstones(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state_file = Path(tmp) / "server_mods.json"
            fake_cfg = dict(rig.CFG, server_mods={"workshop-111": {"opt": 1}})
            with (
                mock.patch.object(rig, "SERVER_MODS_STATE", state_file),
                mock.patch.object(rig, "CFG", fake_cfg),
                mock.patch.object(rig, "install_server_mods"),
            ):
                # Switch to no mods -> tombstones workshop-111
                self.assertTrue(rig.server_mods_set({}))
                self.assertEqual(rig.server_mods(), {})
                # Switch to workshop-222 -> workshop-111 MUST remain off!
                self.assertTrue(rig.server_mods_set({"workshop-222": {"x": 1}}))
                self.assertEqual(set(rig.server_mods()), {"workshop-222"})
                # Re-setting identical options returns False
                self.assertFalse(rig.server_mods_set({"workshop-222": {"x": 1}}))
                # Changing option value returns True!
                self.assertTrue(rig.server_mods_set({"workshop-222": {"x": 2}}))
                self.assertEqual(rig.server_mods()["workshop-222"]["options"], {"x": 2})

    def test_copy_mod_server_only_does_not_mutate_symlink_target(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            real_modinfo = root / "real_modinfo.lua"
            real_modinfo.write_text('name = "test"\n', encoding="utf-8")
            src = root / "src"
            src.mkdir()
            (src / "modinfo.lua").symlink_to(real_modinfo)
            dst = root / "dst"
            rig.copy_mod(src, dst, server_only=True)
            self.assertEqual(real_modinfo.read_text(encoding="utf-8"), 'name = "test"\n')
            self.assertFalse((dst / "modinfo.lua").is_symlink())
            self.assertIn("all_clients_require_mod = false", (dst / "modinfo.lua").read_text(encoding="utf-8"))

    def test_tail_file_with_spaces_and_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "dir with spaces" / "client log.txt"
            p.parent.mkdir(parents=True)
            p.write_text("a\nb\nc\nd\n", encoding="utf-8")
            self.assertEqual(rig.tail_file(p, 2), "c\nd\n")
            self.assertEqual(rig.tail_file(Path(tmp) / "nonexistent.txt", 5), "")


class DaemonHubAndHttpTests(unittest.TestCase):
    """DBG-H8 & DBG-H9: waiters/SERVER_SIDE wakeup, eval deadlines, ready gate, logs, HTTP validation."""

    def _make_hub(self, tmp: str) -> daemon.Hub:
        run_dir = Path(tmp)
        with (
            mock.patch.object(daemon.config, "RUN", run_dir),
            mock.patch.object(daemon.config, "TIMELINE", run_dir / "timeline.log"),
        ):
            return daemon.Hub()

    def test_touch_wakes_host_server_waiter_without_leaking_results(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            hub = self._make_hub(tmp)
            try:
                with hub.cond:
                    hub.want["host"] = {"name": "test host"}
                    hub.touch("client", "boot1", (0, None, None, 0))
                    # Queue an active host server-side eval and a non-waiter prelude
                    hub.waiters.add("eval1")
                    hub.queues["client"].append((daemon.SERVER_SIDE + "eval1", "return 1"))
                    hub.queues["client"].append(("prelude:boot1:trace.lua", "return true"))
                    # Restart client -> boot2
                    hub.touch("client", "boot2", (0, None, None, 0))
                    self.assertIn("eval1", hub.results)
                    self.assertFalse(hub.results["eval1"]["ok"])
                    self.assertIn("restarted", hub.results["eval1"]["error"])
                    self.assertEqual(set(hub.results.keys()), {"eval1"})
            finally:
                hub.timeline.close()

    def test_eval_connect_wait_does_not_starve_execution_timeout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            hub = self._make_hub(tmp)
            try:
                def fake_instance() -> None:
                    time.sleep(0.18)
                    with hub.cond:
                        session = hub.touch("client", "b1", (0, None, None, 0))
                        hub.queues["client"].clear()
                        hub.cond.notify_all()
                    # Wait for eval command then answer after 0.1s
                    deadline = time.monotonic() + 2.0
                    while time.monotonic() < deadline:
                        with hub.cond:
                            if hub.queues["client"]:
                                cmd_id, _ = hub.queues["client"].popleft()
                                time.sleep(0.08)
                                hub.on_result(session, {"id": cmd_id, "ok": True, "values": [42]})
                                hub.cond.notify_all()
                                return
                        time.sleep(0.01)

                t = threading.Thread(target=fake_instance, daemon=True)
                t.start()
                # timeout (0.2s) < connect_delay (0.18s) + exec (0.08s) = 0.26s
                # With connect counted separately, this MUST succeed!
                res = hub.eval("client", "return 42", timeout=0.2, wait_for_instance=0.5)
                t.join(timeout=2.0)
                self.assertTrue(res["ok"], res)
                self.assertEqual(res["values"], [42])
                self.assertEqual(hub.waiters, set())
                self.assertEqual(hub.results, {})
            finally:
                hub.timeline.close()

    def test_on_result_gates_ready_on_boot_and_no_prelude_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            hub = self._make_hub(tmp)
            try:
                with hub.cond:
                    s = hub.touch("client", "b2", (0, None, None, 0))
                    # Stale boot result ignored
                    hub.on_result(s, {"id": "prelude:b1:trace.lua", "ok": True})
                    self.assertFalse(s.ready)
                    # Earlier prelude failed -> trace.lua succeeding must NOT flip ready=True
                    hub.on_result(s, {"id": "prelude:b2:prelude_common.lua", "ok": False, "error": "boom"})
                    hub.on_result(s, {"id": "prelude:b2:trace.lua", "ok": True})
                    self.assertFalse(s.ready)
                    self.assertIsNotNone(s.prelude_error)
                    # Fresh boot where all preludes succeed -> ready=True
                    s2 = hub.touch("client", "b3", (0, None, None, 0))
                    hub.on_result(s2, {"id": "prelude:b3:trace.lua", "ok": True})
                    self.assertTrue(s2.ready)
            finally:
                hub.timeline.close()

    def test_query_logs_preserves_reorder_window(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            hub = self._make_hub(tmp)
            try:
                with hub.cond:
                    hub.add_line("C", "fresh client line")
                # Unsettled query sees pending line in-memory WITHOUT draining hub.pending
                res = hub.query_logs(0, None, None, None, None, settled=False)
                self.assertEqual(len(res["lines"]), 1)
                self.assertEqual(len(hub.pending), 1)
                self.assertEqual(hub.seq, 0)
                # Settled query (`logs -f`) waits for REORDER_WINDOW without returning duplicates
                res_settled = hub.query_logs(0, None, None, None, None, settled=True)
                self.assertEqual(res_settled["lines"], [])
                self.assertEqual(len(hub.pending), 1)
            finally:
                hub.timeline.close()

    def test_fast_ipc_handshake_roundtrip_and_timeout_noop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            hub = self._make_hub(tmp)
            ipc_dir = Path(tmp) / "save"
            ipc_dir.mkdir()
            try:
                tag = "server_123_1"
                # Write a Klei-headed v2 handshake file
                (ipc_dir / f"dstd_h_{tag}").write_bytes(
                    daemon.KLEI_HEADER + b"server-123-1\n1\nipc2"
                )
                with mock.patch.object(hub, "_ipc_candidate_dirs", return_value=[ipc_dir]):
                    with hub.cond:
                        session = hub.touch("server", "server-123-1", (0, None, None, 0))
                        hub.queues["server"].clear()
                        hub.set_state(session, {"phase": "world", "ipc": tag})
                    self.assertEqual(session.ipc_dir, ipc_dir)
                    self.assertEqual(session.ipc_seq, 1)

                    # Simulate Lua kernel answering seq 1 over persistent-string IPC
                    def fake_lua_kernel() -> None:
                        in_file = ipc_dir / f"dstd_i_{tag}_1"
                        deadline = time.monotonic() + 2.0
                        while time.monotonic() < deadline and not in_file.exists():
                            time.sleep(0.002)
                        raw = in_file.read_bytes()
                        assert raw.startswith(daemon.KLEI_HEADER)
                        cmd_id, code = raw[len(daemon.KLEI_HEADER):].decode().split("\n", 1)
                        assert code == "return 99"
                        reply = json.dumps({
                            "first": 0,
                            "logs": [[100.0, "ipc log line"]],
                            "results": [{"id": cmd_id, "ok": True, "values": [99], "ms": 0}],
                            "clock": {"now": 100.0, "ce": 0},
                        }).encode("utf-8")
                        framed = daemon.KLEI_HEADER + f"{len(reply)}\n".encode() + reply
                        (ipc_dir / f"dstd_o_{tag}_1").write_bytes(framed)

                    t = threading.Thread(target=fake_lua_kernel, daemon=True)
                    t.start()
                    res = hub.eval("server", "return 99", timeout=2.0, wait_for_instance=0.5)
                    t.join(timeout=2.0)
                    self.assertTrue(res["ok"], res)
                    self.assertEqual(res["values"], [99])
                    self.assertFalse((ipc_dir / f"dstd_i_{tag}_1").exists())
                    self.assertFalse((ipc_dir / f"dstd_o_{tag}_1").exists())

                    # Timeout case: unread dstd_i_<tag>_2 must be overwritten with empty Klei noop (never deleted)
                    res_to = hub.eval("server", "return 1", timeout=0.05, wait_for_instance=0.5)
                    self.assertFalse(res_to["ok"])
                    self.assertTrue(res_to.get("timeout"))
                    self.assertEqual((ipc_dir / f"dstd_i_{tag}_2").read_bytes(), daemon.KLEI_HEADER)
            finally:
                hub.timeline.close()

    def test_eval_ipc_does_not_resurrect_replaced_session(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            hub = self._make_hub(tmp)
            ipc_dir = Path(tmp) / "save"
            ipc_dir.mkdir()
            try:
                with hub.cond:
                    s1 = hub.touch("server", "boot-old", (None, None, None, 0))
                    hub.queues["server"].clear()
                    s1.ipc_dir = ipc_dir
                    s1.ipc_tag = "oldtag"
                    s1.ipc_seq = 1
                    s1.ready = True

                orig_read = hub._read_ipc_reply

                def read_while_restarting(path: Path):
                    parsed = orig_read(path)
                    if parsed is not None:
                        # Simulate new Lua state connecting while _eval_ipc just finished parsing out_path
                        with hub.cond:
                            hub.touch("server", "boot-new", (None, None, None, 0))
                    return parsed

                def fake_lua_reply() -> None:
                    in_path = ipc_dir / "dstd_i_oldtag_1"
                    out_path = ipc_dir / "dstd_o_oldtag_1"
                    deadline = time.monotonic() + 2.0
                    while not in_path.exists() and time.monotonic() < deadline:
                        time.sleep(0.005)
                    raw = in_path.read_bytes()[len(daemon.KLEI_HEADER):].decode("utf-8")
                    cmd_id, _ = raw.split("\n", 1)
                    payload = json.dumps({
                        "first": 0, "logs": [], "clock": {"now": 1.0, "ce": 0},
                        "results": [{"id": cmd_id, "ok": True, "values": [True]}],
                    }).encode("utf-8")
                    out_path.write_bytes(daemon.KLEI_HEADER + f"{len(payload)}\n".encode("ascii") + payload)

                t = threading.Thread(target=fake_lua_reply, daemon=True)
                t.start()
                with mock.patch.object(hub, "_read_ipc_reply", side_effect=read_while_restarting):
                    res = hub.eval("server", "c_reset() return true", timeout=2.0, wait_for_instance=1.0)
                t.join(timeout=2.0)
                self.assertTrue(res["ok"], res)
                with hub.cond:
                    self.assertEqual(hub.sessions["server"].boot, "boot-new")
            finally:
                hub.timeline.close()

    def test_fast_ipc_survives_daemon_restart_with_stale_handshake(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            hub = self._make_hub(tmp)
            ipc_dir = Path(tmp) / "save"
            ipc_dir.mkdir()
            try:
                tag = "server_99_1"
                # Stale handshake on disk still says seq=1, while live reconnecting game reports iseq=64
                (ipc_dir / f"dstd_h_{tag}").write_bytes(
                    daemon.KLEI_HEADER + b"server-99-1\n1\nipc2"
                )
                with mock.patch.object(hub, "_ipc_candidate_dirs", return_value=[ipc_dir]):
                    hub.push(
                        "server", "server-99-1", (0, None, None, 0),
                        {"state": {"phase": "world", "ipc": tag}},
                        iseq=64,
                    )
                    with hub.cond:
                        session = hub.sessions["server"]
                        self.assertEqual(session.ipc_dir, ipc_dir)
                        self.assertEqual(session.ipc_seq, 64)
            finally:
                hub.timeline.close()

    def test_stale_http_state_cannot_overwrite_newer_ipc_state(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            hub = self._make_hub(tmp)
            try:
                with hub.cond:
                    session = hub.touch("client", "c-1", (0, None, None, 0))
                    # Newer IPC reply arrives first with state_seq=13 (phase=world)
                    hub.set_state(session, {"phase": "world", "screen": "HUD"}, state_seq=13)
                    self.assertEqual(session.state["phase"], "world")
                    # Older in-flight HTTP push/poll arrives late with state_seq=12 (phase=loading)
                    hub.set_state(session, {"phase": "loading"}, state_seq=12)
                    self.assertEqual(session.state["phase"], "world")
                    # Even newer state_seq=14 DOES update state
                    hub.set_state(session, {"phase": "lobby"}, state_seq=14)
                    self.assertEqual(session.state["phase"], "lobby")
            finally:
                hub.timeline.close()

    def test_http_handler_validates_inputs_and_api_errors(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            hub = self._make_hub(tmp)
            prev_hub = getattr(daemon.Handler, "hub", None)
            daemon.Handler.hub = hub
            server = daemon.Server(("127.0.0.1", 0), daemon.Handler)
            port = server.server_address[1]
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            client = api.Debugger(port=port)
            try:
                # Bad regex -> HTTP 400 -> DebuggerError (not crash / raw text)
                with self.assertRaises(api.DebuggerError) as ctx:
                    client.logs(grep="[unclosed")
                self.assertIn("invalid regex", str(ctx.exception))

                # Bad integer -> HTTP 400 -> DebuggerError
                with self.assertRaises(api.DebuggerError):
                    client.request("GET", "/logs", query={"since": "notanint"})

                # Non-object /want -> HTTP 400 -> DebuggerError
                with self.assertRaises(api.DebuggerError):
                    client.request("POST", "/want", "[1,2,3]")

                # Oversized Content-Length -> HTTP 413
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                try:
                    conn.putrequest("POST", "/note")
                    conn.putheader("Content-Length", str(daemon.MAX_BODY_BYTES + 1))
                    conn.endheaders()
                    resp = conn.getresponse()
                    self.assertEqual(resp.status, 413)
                    resp.read()
                finally:
                    conn.close()
            finally:
                server.shutdown()
                server.server_close()
                thread.join(timeout=2.0)
                daemon.Handler.hub = prev_hub
                hub.timeline.close()


class ApiTransportTests(unittest.TestCase):
    """DBG-H15: TimeoutError vs DaemonDown and HTTPException handling."""

    def test_timeout_error_is_debugger_error_not_daemon_down(self) -> None:
        # Listen on a socket that accepts and never replies so client hits TimeoutError
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        accepted = []

        def hold() -> None:
            try:
                conn, _ = srv.accept()
                accepted.append(conn)
                time.sleep(0.5)
            except OSError:
                pass

        t = threading.Thread(target=hold, daemon=True)
        t.start()
        try:
            client = api.Debugger(port=port)
            with self.assertRaises(api.DebuggerError) as ctx:
                client.request("GET", "/health", timeout=0.05)
            self.assertNotIsInstance(ctx.exception, api.DaemonDown)
            self.assertIn("timed out", str(ctx.exception))
        finally:
            for c in accepted:
                c.close()
            srv.close()
            t.join(timeout=2.0)


class UdpRelayTests(unittest.TestCase):
    """DBG-H12: _open OSError cleanup, packet queue cap, ClientLink.connection_lost."""

    def test_open_error_cleans_opening_and_caps_queue(self) -> None:
        async def run() -> None:
            relay = udp_relay.Relay("127.0.0.1", ("127.0.0.1", 10999))
            started = asyncio.Event()
            release = asyncio.Event()

            async def failing_endpoint(*args, **kwargs):
                started.set()
                await release.wait()
                raise OSError("ephemeral port exhausted")

            with mock.patch.object(relay.loop, "create_datagram_endpoint", side_effect=failing_endpoint):
                addr = ("127.0.0.1", 40000)
                relay.datagram_received(b"p0", addr)
                await started.wait()
                for i in range(udp_relay.MAX_OPENING_PACKETS + 50):
                    relay.datagram_received(b"x", addr)
                self.assertEqual(len(relay.opening[addr]), udp_relay.MAX_OPENING_PACKETS)
                release.set()
                await asyncio.gather(*list(relay.tasks))
                self.assertNotIn(addr, relay.opening)
                self.assertNotIn(addr, relay.links)

        asyncio.run(run())

    def test_connection_lost_removes_link(self) -> None:
        async def run() -> None:
            relay = udp_relay.Relay("127.0.0.1", ("127.0.0.1", 10999))
            addr = ("127.0.0.1", 40001)
            link = udp_relay.ClientLink(relay, addr)
            relay.links[addr] = (mock.Mock(), link)
            link.connection_lost(None)
            self.assertNotIn(addr, relay.links)

        asyncio.run(run())


class ModsTests(unittest.TestCase):
    """DBG-H13: sync empty release guard, missing reload snippet, wait_joined empty dict."""

    def test_sync_rejects_empty_release(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            spec = {
                "name": "demo",
                "modname": "demo",
                "repo": root,
                "release": ["does_not_exist.lua"],
                "dist": root / "dist",
                "deploy": root / "deploy",
            }
            with self.assertRaises(mods.SyncError):
                mods.sync(spec)

    def test_hot_reload_handles_missing_reload_snippet(self) -> None:
        ok, msg = mods.hot_reload(mock.Mock(), {"modname": "demo"})
        self.assertFalse(ok)
        self.assertIn("reload", msg)

    def test_deploy_drift_detects_overwritten_files(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dist = root / "dist"
            deploy = root / "deploy"
            dist.mkdir()
            deploy.mkdir()
            (dist / "a.lua").write_text("return 1\n", encoding="utf-8")
            (deploy / "a.lua").write_text("return 1\n", encoding="utf-8")
            spec = {"dist": dist, "deploy": deploy}
            self.assertEqual(mods.deploy_drift(spec), [])
            # Simulate Steam overwriting deploy/a.lua with an older revision
            (deploy / "a.lua").write_text("return 0\n", encoding="utf-8")
            self.assertEqual(mods.deploy_drift(spec), ["a.lua"])

    def test_wait_joined_returns_false_for_empty_boots(self) -> None:
        self.assertFalse(mods.wait_joined(mock.Mock(), {}, 1.0))


class ScenarioLogicTests(unittest.TestCase):
    """DBG-C2, DBG-H7, DBG-H16: view_age coalescing, host T.lines mirroring, clean_link restore."""

    def test_view_age_resilient_to_coalesced_dirty_flag(self) -> None:
        # r0=1000 and r1=1080 (> NET_TICK=70) coalesced into single s0=1150;
        # subsequent flags at 5000->5080 and 10000->10080 must NOT be shifted off by 1!
        lines = [
            (1, 1000.0, "S", "[t] <C> flag ok"),
            (2, 1080.0, "S", "[t] <C> flag ok"),
            (3, 1150.0, "C", "[t] flag seen ok"),
            (4, 5000.0, "S", "[t] <C> flag ok"),
            (5, 5080.0, "C", "[t] flag seen ok"),
            (6, 10000.0, "S", "[t] <C> flag ok"),
            (7, 10080.0, "C", "[t] flag seen ok"),
        ]
        view = scenario.view_age(lines)
        self.assertIsNotNone(view)
        self.assertEqual(view["stale"], 0)
        self.assertEqual(view["worst"], 150.0)
        self.assertEqual(view["median"], 80.0)

    def test_view_age_still_detects_backed_up_stream_and_never_seen(self) -> None:
        backed_up = [
            (1, 1000.0, "S", "[t] <C> flag ok"),
            (2, 3000.0, "S", "[t] <C> flag ok"),
            (3, 5000.0, "S", "[t] <C> flag ok"),
            (4, 8000.0, "C", "[t] flag seen ok"),
            (5, 10000.0, "C", "[t] flag seen ok"),
            (6, 12000.0, "C", "[t] flag seen ok"),
        ]
        view = scenario.view_age(backed_up)
        self.assertEqual(view["stale"], 3)
        self.assertEqual(view["worst"], 7000.0)

        never_seen = [
            (1, 1000.0, "S", "[t] <C> flag ok"),
            (2, 1100.0, "C", "[t] flag seen ok"),
            (3, 5000.0, "S", "[t] <C> flag ok"),
            (4, 10000.0, "=", "end"),
        ]
        view2 = scenario.view_age(never_seen)
        self.assertEqual(view2["stale"], 1)
        self.assertEqual(view2["worst"], 5000.0)

    def test_host_lines_mirrors_trace_and_debugger_hook_lines(self) -> None:
        fake_dbg = mock.Mock()
        fake_dbg.status.return_value = {"shard": "server"}
        fake_dbg.session.return_value = None
        fake_dbg.logs.return_value = {
            "lines": [
                (1, 100.0, "C", "[t] perform PICK -> OK"),
                (2, 200.0, "C", "[dst-debugger] hurt: wilson -10"),
                (3, 300.0, "C", "ordinary print"),
            ]
        }
        t = scenario.T(fake_dbg, "demo", None, scenario.HOST_NET, False)
        rows = t.lines("m1", role="server", settle=0)
        self.assertEqual([(tag, text) for _, tag, text in rows], [
            ("S", "[t] perform PICK -> OK"),
            ("S", "[dst-debugger] hurt: wilson -10"),
        ])

    def test_clean_link_always_restores_net_on_exit_error(self) -> None:
        fake_dbg = mock.Mock()
        fake_dbg.status.return_value = {"shard": "server"}
        fake_dbg.session.return_value = None
        t = scenario.T(fake_dbg, "demo", None, "poor", False)
        calls = []

        def fake_set_net(_dbg, name, settle=3.0):
            calls.append(name)

        with (
            mock.patch.object(scenario, "set_net", side_effect=fake_set_net),
            mock.patch.object(t, "server", side_effect=api.DebuggerError("boom during marker")),
        ):
            with self.assertRaises(api.DebuggerError):
                with t.clean_link(True):
                    pass
        self.assertEqual(calls, ["good", "poor"])

    def test_linkage_scenario_declares_host_false(self) -> None:
        import scenarios.linkage as linkage
        self.assertIs(getattr(linkage, "HOST", None), False)

    def test_slot_prefixes_separates_local_and_cloud_slots(self) -> None:
        # Local slot 1 must NEVER match or exempt CloudSaves/Cluster_1/!
        before = {"CloudSaves/Cluster_1/cluster.ini": "aaa"}
        after = {"CloudSaves/Cluster_1/cluster.ini": "aaa", "Cluster_1/cluster.ini": "bbb"}
        reason, changed = rig.verify_hosted_slot(before, 1, None, after=after)
        self.assertIsNone(reason)
        self.assertEqual(changed, [])
        # Modifying CloudSaves/Cluster_1/ while hosting local Cluster_1/ MUST be flagged!
        after_clobbered = {"CloudSaves/Cluster_1/cluster.ini": "zzz", "Cluster_1/cluster.ini": "bbb"}
        reason2, changed2 = rig.verify_hosted_slot(before, 1, 1, after=after_clobbered)
        self.assertIsNone(reason2)
        self.assertEqual(changed2, ["CloudSaves/Cluster_1/cluster.ini"])


if __name__ == "__main__":
    unittest.main()
