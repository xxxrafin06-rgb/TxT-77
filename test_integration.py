# -*- coding: utf-8 -*-
"""Comprehensive verification suite for FINAL CRAFLAND integration.

Addresses the 10 structured tests specified in the Master Prompt:
- Test 01 — Project startup: Startup entrypoints, symbol registry, config defaults, versioning.
- Test 02 — Import validation: All modules & dependencies imported cleanly.
- Test 03 — JSON compatibility: OB56 capture JSON files validation & schema parsing.
- Test 04 — Login integration: OB56 + Legacy login data parsing, JWT claims, Key/IV extraction.
- Test 05 — Session lifecycle: Token cache storage, retrieval, TTL validation, and invalidation.
- Test 06 — Matchmaking architecture: Deterministic state machine, frame buffer, and dispatch.
- Test 07 — Parallel execution: Concurrency limits and in-flight distinct map deduplication.
- Test 08 — Background processing: UDP task lifecycle, wait_bg_udp_tasks, registry pruning.
- Test 09 — Failure recovery: Malformed JSON, missing fields, corrupted packets, idle watchdog.
- Test 10 — Regression testing: 20-map sequence from config.py, distinct progression, success.json.
"""

import asyncio
import base64
import json
import os
import shutil
import sys
import time
import unittest
from pathlib import Path

# Add project root to sys.path
PROJECT_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(PROJECT_ROOT))

import config
import craftland_tracker as ct
import dashboard_server as ds
import matchmaking_protocol as mp
import main as m


class TestFinalCraftlandIntegration(unittest.TestCase):

    def setUp(self):
        self.ob56_dir = Path(r"C:\Users\ITZ JAHID X\Desktop\capture\CF OB56_decoded")
        self.ob56_login_path = self.ob56_dir / "login.json"
        self.ob56_match_path = self.ob56_dir / "match.json"
        self.ob56_udp_path = self.ob56_dir / "udp_capture.json"

    # ==========================================
    # TEST 01: Project Startup & Entrypoints
    # ==========================================
    def test_01_project_startup(self):
        """Verify startup entrypoints, default configuration, and runtime symbols exist."""
        self.assertTrue(callable(getattr(m, "main", None)))
        self.assertTrue(callable(getattr(m, "load_accounts", None)))
        self.assertTrue(callable(getattr(m, "account_loop_guest", None)))
        self.assertTrue(callable(getattr(m, "account_loop_token", None)))
        self.assertTrue(callable(getattr(m, "run_account_worker", None)))
        self.assertTrue(callable(getattr(m, "functional_lone_wolf", None)))
        self.assertTrue(callable(getattr(m, "play_game", None)))
        self.assertTrue(callable(getattr(m, "wait_bg_udp_tasks", None)))
        self.assertTrue(hasattr(m, "bot_state"))
        self.assertEqual(config.TOTAL_MATCHES, 20)
        self.assertEqual(len(config.MAP_CODES), 20)
        self.assertEqual(mp.DEFAULT_CLIENT_VERSION, "1.135.8")
        self.assertEqual(mp.DEFAULT_CLIENT_VERSION_CODE, "2019121489")

    # ==========================================
    # TEST 02: Import Validation
    # ==========================================
    def test_02_import_validation(self):
        """Verify all project modules and external dependencies import cleanly."""
        modules_to_test = [
            "config",
            "craftland_tracker",
            "dashboard_server",
            "matchmaking_protocol",
            "message_ids",
            "auth_layer",
            "main",
        ]
        for mod_name in modules_to_test:
            mod = sys.modules.get(mod_name)
            self.assertIsNotNone(mod, f"Module '{mod_name}' not loaded in sys.modules")

        # Verify protobuf stubs
        import JXEFF_pb2
        import JXETeam_pb2
        self.assertTrue(hasattr(JXEFF_pb2, "DESCRIPTOR"))
        self.assertTrue(hasattr(JXETeam_pb2, "DESCRIPTOR"))

    # ==========================================
    # TEST 03: OB56 Capture JSON Compatibility
    # ==========================================
    def test_03_json_compatibility(self):
        """Verify OB56 capture JSON files exist and have valid structure and payload."""
        for path in [self.ob56_login_path, self.ob56_match_path, self.ob56_udp_path]:
            self.assertTrue(path.exists(), f"Missing file: {path}")
            with open(path, "r", encoding="utf-8") as f:
                d = json.load(f)
            self.assertIsInstance(d, dict)

        with open(self.ob56_login_path, "r", encoding="utf-8") as f:
            login_doc = json.load(f)
        self.assertIn("GetLoginData_Response_Payload", login_doc)
        self.assertIn("working_session_info", login_doc)
        gl_resp = login_doc["GetLoginData_Response_Payload"]
        self.assertEqual(gl_resp.get("region"), "BD")
        self.assertEqual(gl_resp.get("nickname"), "JXE_PMX")

    # ==========================================
    # TEST 04: Login Integration & Key/IV Extraction
    # ==========================================
    def test_04_login_integration(self):
        """Test login parsing (OB56 + Legacy) and Key/IV extraction robustness."""
        # 1. Real OB56 capture GetLoginData_Response_Payload parsing
        with open(self.ob56_login_path, "r", encoding="utf-8") as f:
            login_doc = json.load(f)
        gl_pb = login_doc["GetLoginData_Response_Payload"]["protobuf_fields"]
        ml_sim = {
            "1": {"data": 19377837647},
            "2": {"data": "BD"},
            "8": {"data": "eyJhbGciOiJIUzI1NiJ9.eyJjbGllbnRfdmVyc2lvbiI6IjEuMTM1LjgiLCJjbGllbnRfdmVyc2lvbl9jb2RlIjoiMjAxOTEyMTQ4OSJ9.sig"},
            "10": {"data": "https://clientbp.ppmainecoonghj.com"},
            "21": {"data": 1798352636},
            "22": {"data": b"0123456789abcdef"},
            "23": {"data": b"fedcba9876543210"},
        }
        parsed = m.parse_login_result_data(ml_sim, gl_pb, fallback_region="BD")
        self.assertEqual(parsed["account_id"], 19377837647)
        self.assertEqual(parsed["region"], "BD")
        self.assertEqual(parsed["nickname"], "JXE_PMX")
        self.assertEqual(parsed["server_url"], "https://clientbp.ppmainecoonghj.com")
        self.assertEqual(parsed["functional_addrs"], "202.81.106.63:39698")
        self.assertEqual(parsed["client_version"], "1.135.8")
        self.assertEqual(parsed["client_version_code"], "2019121489")
        self.assertEqual(len(parsed["aes_ak"]), 16)
        self.assertEqual(len(parsed["iv_i"]), 16)

        # 2. Key/IV extraction across hex string representations (32 hex characters)
        dict_hex = {
            "22": {"data": "00112233445566778899aabbccddeeff"},
            "23": {"data": "ffeeddccbbaa99887766554433221100"}
        }
        k2, iv2 = m._extract_key_iv(dict_hex)
        self.assertEqual(k2, bytes.fromhex("00112233445566778899aabbccddeeff"))
        self.assertEqual(iv2, bytes.fromhex("ffeeddccbbaa99887766554433221100"))

        # 3. Stringified bytes format (b'...')
        dict_str_bytes = {
            "22": "b'0123456789abcdef'",
            "23": "b'fedcba9876543210'"
        }
        k3, iv3 = m._extract_key_iv(dict_str_bytes)
        self.assertEqual(k3, b"0123456789abcdef")
        self.assertEqual(iv3, b"fedcba9876543210")

        # 4. Integer keys support
        dict_int_keys = {
            22: b"1234567890abcdef",
            23: b"fedcba0987654321"
        }
        k4, iv4 = m._extract_key_iv(dict_int_keys)
        self.assertEqual(k4, b"1234567890abcdef")
        self.assertEqual(iv4, b"fedcba0987654321")

        # 5. Legacy root-level fields backwards compatibility
        legacy_ml = {
            "1": {"data": 999888777},
            "2": {"data": "SG"},
            "8": {"data": "legacy_jwt_token"},
            "10": {"data": "https://legacy-server.com"},
            "21": {"data": 1234567890},
            "22": {"data": b"0123456789ABCDEF"},
            "23": {"data": b"FEDCBA9876543210"}
        }
        legacy_gl = {
            "1": {"data": 999888777},
            "3": {"data": "SG"},
            "4": {"data": "LegacyPlayer"},
            "6": {"data": 50},
            "7": {"data": 99999},
            "14": {"data": "1.2.3.4:5678"},
            "32": {"data": "1.2.3.4:9012"}
        }
        parsed_legacy = m.parse_login_result_data(legacy_ml, legacy_gl)
        self.assertEqual(parsed_legacy["account_id"], 999888777)
        self.assertEqual(parsed_legacy["region"], "SG")
        self.assertEqual(parsed_legacy["nickname"], "LegacyPlayer")
        self.assertEqual(parsed_legacy["level"], 50)
        self.assertEqual(parsed_legacy["exp"], 99999)
        self.assertEqual(parsed_legacy["functional_addrs"], "1.2.3.4:5678")

    # ==========================================
    # TEST 05: Session Lifecycle & Cache
    # ==========================================
    def test_05_session_lifecycle(self):
        """Test cache storage, retrieval, TTL validation, and invalidation."""
        test_uid = "test_user_session_999"
        test_data = {
            "account_id": 99999,
            "nickname": "SessionTester",
            "token": "test_jwt_token_sample",
            "server_time": int(time.time()),
            "aes_ak": b"1234567890abcdef",
            "iv_i": b"fedcba0987654321",
            "login_payload_data": b"dummy_payload"
        }
        # Set cache
        m.cache_set(test_uid, test_data)

        # Get cache
        retrieved = m.cache_get(test_uid)
        self.assertIsNotNone(retrieved)
        self.assertEqual(retrieved["account_id"], 99999)
        self.assertEqual(retrieved["nickname"], "SessionTester")

        # Invalidate cache
        m.cache_invalidate(test_uid)
        self.assertIsNone(m.cache_get(test_uid))

    # ==========================================
    # TEST 06: Matchmaking Architecture & State Machine
    # ==========================================
    def test_06_matchmaking_architecture(self):
        """Test MatchmakingStateMachine transitions and dispatch parsing."""
        sm = mp.MatchmakingStateMachine(expected_map_code="C8CE29B64FFB1991868E4D3E89973807K675")
        self.assertEqual(sm.state, mp.STATE_DISCONNECTED)

        # Transition to CONNECTED
        sm.mark_connected()
        self.assertEqual(sm.state, mp.STATE_CONNECTED)
        self.assertTrue(sm.can_send_search(time.monotonic()))

        # Transition to SEARCHING
        sm.mark_searching(time.monotonic())
        self.assertEqual(sm.state, mp.STATE_SEARCHING)
        self.assertFalse(sm.can_send_search(time.monotonic()))

        # Simulate 0x0e sub=1 QUEUE_JOINED frame
        frame_queue = {
            "cmd": mp.CMD_MATCHMAKING,
            "length": 32,
            "pb": {4: 1, 5: {2: 0}}
        }
        res_q = sm.on_frame(frame_queue)
        self.assertEqual(res_q.event, "QUEUE_JOINED")
        self.assertEqual(sm.state, mp.STATE_QUEUED)

        # Simulate 0x0e sub=16 MATCH_DISPATCHED frame
        frame_dispatch = {
            "cmd": mp.CMD_MATCHMAKING,
            "length": 350,
            "pb": {
                4: 16,
                5: {
                    1: 8888,                     # match_id
                    2: "127.0.0.1:448",          # server_ip_port
                    3: "0102030405060708090a0b0c0d0e0f10",  # udp_key
                    4: "leg_token_123",          # legacy_token
                    6: mp.CRAFTLAND_MODE_ID,     # mode_id
                    7: mp.CRAFTLAND_QUEUE_ID,    # queue_id
                    19: "C8CE29B64FFB1991868E4D3E89973807K675", # map_code
                    42: "01234"                  # match_code
                }
            }
        }
        res_d = sm.on_frame(frame_dispatch)
        self.assertEqual(res_d.event, "MATCH_DISPATCHED")
        self.assertTrue(res_d.dispatch_valid)
        self.assertEqual(res_d.server_ip_port, "127.0.0.1:448")
        self.assertEqual(sm.state, mp.STATE_MATCH_DISPATCHED)

    # ==========================================
    # TEST 07: Parallel Execution & Distinct Map Deduplication
    # ==========================================
    def test_07_parallel_execution(self):
        """Verify parallel match concurrency and distinct in-flight map coordination without duplicates."""
        test_dir = Path("./tmp_test_parallel_data")
        test_dir.mkdir(exist_ok=True)
        try:
            tracker = ct.CraftlandProgressTracker(data_dir=test_dir)
            test_uid = "par_user_123"
            valid, _ = ct.audit_configured_maps(config.MAP_CODES)

            # When no matches are in-flight, selects map 1
            in_flight = set()
            m1 = tracker.get_next_unplayed_map(test_uid, valid, total_required=20, exclude_maps=in_flight)
            self.assertIsNotNone(m1)
            code1 = m1["clean_code"]
            self.assertEqual(code1, valid[0]["clean_code"])

            # Map 1 is now in flight
            in_flight.add(code1)

            # Parallel search: should select map 2, NOT duplicating map 1
            m2 = tracker.get_next_unplayed_map(test_uid, valid, total_required=20, exclude_maps=in_flight)
            self.assertIsNotNone(m2)
            code2 = m2["clean_code"]
            self.assertNotEqual(code1, code2)
            self.assertEqual(code2, valid[1]["clean_code"])

            # Map 2 is now in flight
            in_flight.add(code2)

            # Third parallel search: should select map 3
            m3 = tracker.get_next_unplayed_map(test_uid, valid, total_required=20, exclude_maps=in_flight)
            self.assertIsNotNone(m3)
            code3 = m3["clean_code"]
            self.assertNotIn(code3, (code1, code2))
            self.assertEqual(code3, valid[2]["clean_code"])

            # Concurrency match counter verification
            async def run_counter_check():
                await m._inc_match(test_uid)
                await m._inc_match(test_uid)
                cnt = await m._get_match_count(test_uid)
                self.assertEqual(cnt, 2)
                await m._dec_match(test_uid)
                await m._dec_match(test_uid)
                cnt2 = await m._get_match_count(test_uid)
                self.assertEqual(cnt2, 0)

            asyncio.run(run_counter_check())
        finally:
            shutil.rmtree(test_dir, ignore_errors=True)

    # ==========================================
    # TEST 08: Background Processing & Task Lifecycle
    # ==========================================
    def test_08_background_processing(self):
        """Verify background task management, wait_bg_udp_tasks, cancellation, and registry pruning."""
        async def run_bg_test():
            test_uid = "bg_user_456"

            async def dummy_bg_match():
                await asyncio.sleep(0.05)
                return "match #1 finished map=TESTMAP duration=0.05s"

            t1 = asyncio.create_task(dummy_bg_match())
            t2 = asyncio.create_task(dummy_bg_match())
            m._account_bg_tasks.setdefault(test_uid, []).extend([t1, t2])

            # Wait for tasks with wait_bg_udp_tasks
            await m.wait_bg_udp_tasks(test_uid, timeout=1.0)
            self.assertTrue(t1.done())
            self.assertTrue(t2.done())
            self.assertEqual(t1.result(), "match #1 finished map=TESTMAP duration=0.05s")

            # Verify registry pruning (no memory leak)
            self.assertNotIn(test_uid, m._account_bg_tasks)

            # Test safe cancellation of running background task
            async def long_bg_match():
                await asyncio.sleep(10.0)

            t3 = asyncio.create_task(long_bg_match())
            m._account_bg_tasks.setdefault(test_uid, []).append(t3)
            t3.cancel()
            try:
                await t3
            except asyncio.CancelledError:
                pass
            await m.wait_bg_udp_tasks(test_uid, timeout=0.1)
            self.assertNotIn(test_uid, m._account_bg_tasks)

        asyncio.run(run_bg_test())

    # ==========================================
    # TEST 09: Failure Recovery & Edge Cases
    # ==========================================
    def test_09_failure_recovery(self):
        """Test resilience to invalid JSON, missing fields, bad protobuf data, and timeouts."""
        # 1. Invalid / empty JSON to parse_login_result_data
        res_empty = m.parse_login_result_data({}, {})
        self.assertIsNone(res_empty.get("account_id"))
        self.assertEqual(res_empty.get("region"), "BD")
        self.assertEqual(res_empty.get("level"), 1)

        # 2. Key/IV extraction on empty or malformed dict
        k_none, iv_none = m._extract_key_iv({})
        self.assertIsNone(k_none)
        self.assertIsNone(iv_none)

        # 3. Clean string with edge cases
        self.assertEqual(m.clean_proto_str(None), "")
        self.assertEqual(m.clean_proto_str(""), "")
        self.assertEqual(m.clean_proto_str(b"hello"), "hello")
        self.assertEqual(m.clean_proto_str("b'world'"), "world")
        self.assertEqual(m.clean_proto_str('b"quoted"'), "quoted")
        self.assertEqual(m.clean_proto_str({"data": "b'nested'"}), "nested")

        # 4. State machine timeout checks
        sm = mp.MatchmakingStateMachine(expected_map_code="TESTMAP")
        sm.mark_searching(100.0)
        self.assertTrue(sm.is_ack_timed_out(110.0, 3.0))
        self.assertTrue(sm.is_search_timed_out(125.0, 20.0))

    # ==========================================
    # TEST 10: Regression Testing (Craftland 20 Distinct Maps)
    # ==========================================
    def test_10_regression_testing(self):
        """Verify that existing Craftland 20-map sequence, completion tracking, and exports remain intact."""
        test_dir = Path("./tmp_test_regression_data")
        test_dir.mkdir(exist_ok=True)
        try:
            tracker = ct.CraftlandProgressTracker(data_dir=test_dir)
            test_uid = "regression_test_acc"

            # Audit config maps
            valid, invalid = ct.audit_configured_maps(config.MAP_CODES)
            self.assertEqual(len(valid), 20)
            self.assertEqual(len(invalid), 0)

            # Account starts uncompleted
            self.assertFalse(tracker.is_account_completed(test_uid, total_required=20))

            # Record maps 1 through 19
            for i in range(19):
                m_code = valid[i]["clean_code"]
                done = tracker.record_map_completed(test_uid, m_code, total_required=20)
                self.assertFalse(done)

            self.assertFalse(tracker.is_account_completed(test_uid, total_required=20))

            # Record 20th map
            done20 = tracker.record_map_completed(test_uid, valid[19]["clean_code"], total_required=20)
            self.assertTrue(done20)
            self.assertTrue(tracker.is_account_completed(test_uid, total_required=20))

            # Save success account
            tracker.save_success_account(test_uid, {"account_id": test_uid, "nickname": "FinishedPlayer"}, total_required=20)
            success_list = tracker.get_all_success_accounts()
            self.assertTrue(any(item.get("uid") == test_uid for item in success_list))

            # Bot state update verification
            m.bot_state.register_account(test_uid, "FinishedPlayer", "BD", 1, 0, 0)
            m.bot_state.update_status(test_uid, "COMPLETED (20/20)")
            acc_status = m.bot_state.accounts.get(test_uid, {}).get("status")
            self.assertEqual(acc_status, "COMPLETED (20/20)")
        finally:
            shutil.rmtree(test_dir, ignore_errors=True)

    # ==========================================
    # TEST 11: Capture-Aligned Protocol & Persistent Device
    # ==========================================
    def test_11_capture_aligned_protocol_and_device(self):
        """Verify OB56 capture-aligned RUDP 67-field join, quit sequence (771+191->192), ack/sync builders, and safe concurrency."""
        # 1. OB56 RUDP_JOIN_MATCH_POST 67-field alignment (9=902000030, 14=2, 27=1.135.8, 28=2019121489, 32=3, 55=0)
        raw_join_1 = mp.build_rudp_join_match_post(
            account_id=19377837647,
            match_id=445566,
            map_code="9A882B03B35E14585D76F7907FC25C2FK675",
            access_token="tok_abc",
            nickname="JXE_PMX",
        )
        raw_join_2 = mp.build_rudp_join_match_post(
            account_id=19377837647,
            match_id=445566,
            map_code="9A882B03B35E14585D76F7907FC25C2FK675",
            access_token="tok_abc",
            nickname="JXE_PMX",
        )
        decoded_1 = mp.decode_rudp_join_match_post(raw_join_1)
        decoded_2 = mp.decode_rudp_join_match_post(raw_join_2)
        self.assertNotIn("68", decoded_1)
        self.assertEqual(decoded_1["9"], mp.DEFAULT_AVATAR_ID)
        self.assertEqual(decoded_1["14"], 2)
        self.assertEqual(decoded_1["27"], "1.135.8")
        self.assertEqual(decoded_1["28"], "2019121489")
        self.assertEqual(decoded_1["32"], 3)
        self.assertEqual(decoded_1["34"], 19377837647)
        self.assertEqual(decoded_1["35"], "JXE_PMX")
        self.assertEqual(decoded_1["52"], 814)
        self.assertEqual(decoded_1["55"], 0)
        self.assertNotEqual(decoded_1["63"], decoded_2["63"])

        # Decode live captured OB56 RUDP_JOIN_MATCH_POST packets (1717, 3645, 4983)
        if self.ob56_match_path.exists() and self.ob56_udp_path.exists():
            m_doc = json.loads(self.ob56_match_path.read_text(encoding="utf-8"))
            u_doc = json.loads(self.ob56_udp_path.read_text(encoding="utf-8"))
            srv_map = {
                ev["raw_fields"]["5"]["2"]: (
                    bytes.fromhex(ev["raw_fields"]["5"]["3"]),
                    ev["raw_fields"]["5"]["42"],
                )
                for ev in m_doc["events"]
            }
            for pkt in u_doc["packets"]:
                if pkt.get("packet") in (1717, 3645, 4983):
                    srv = f"{pkt['destination']}:{pkt['destination_port']}"
                    uk, mask = srv_map[srv]
                    dec_p = mp.decode_rudp_packet_sync(bytes.fromhex(pkt["payload_hex"]), uk, mask=mask)
                    self.assertIsNotNone(dec_p)
                    self.assertEqual(dec_p["cmd"], 448)
                    jfields = mp.decode_rudp_join_match_post(dec_p["content"])
                    self.assertEqual(jfields["27"], "1.135.8")
                    self.assertEqual(jfields["28"], "2019121489")
                    self.assertNotIn("68", jfields)

        # 2. RUDP ACK (cmd=2), QuitFeedback (771), PlayerQuitReq (191), and UDP_SYNC_SERVER_TIME (2000) roundtrip
        udp_key = bytes.fromhex("fc9cbee9cd8e2e55cd5089fe08bf6ab5")
        ru_layout, nr_layout = mp.layouts_from_mask_sync("31204")
        ack_pkt = mp.build_rudp_ack_packet(7, nr_layout, udp_key)
        dec_ack = mp.decode_rudp_packet_sync(ack_pkt, udp_key, mask="31204")
        self.assertIsNotNone(dec_ack)
        self.assertEqual(dec_ack["cmd"], 2)
        self.assertEqual(dec_ack["content"], b"\x07\x00")

        q771 = mp.build_rudp_quit_feedback_packet(19, ru_layout, udp_key)
        dec_771 = mp.decode_rudp_packet_sync(q771, udp_key, mask="31204")
        self.assertIsNotNone(dec_771)
        self.assertEqual(dec_771["cmd"], mp.CMD_RUDP_QUIT_FEEDBACK)

        q191 = mp.build_rudp_player_quit_req_packet(20, ru_layout, udp_key)
        dec_191 = mp.decode_rudp_packet_sync(q191, udp_key, mask="31204")
        self.assertIsNotNone(dec_191)
        self.assertEqual(dec_191["cmd"], mp.CMD_RUDP_PLAYER_QUIT_REQ)

        raw_16 = bytes.fromhex("72e971572fb03e73b23a60cdbe664bf6")
        q191_raw = mp.build_rudp_raw_body_packet(21, ru_layout, mp.CMD_RUDP_PLAYER_QUIT_REQ, raw_16, udp_key)
        dec_191_raw = mp.decode_rudp_packet_sync(q191_raw, udp_key, mask="31204")
        self.assertIsNotNone(dec_191_raw)
        self.assertEqual(dec_191_raw["cmd"], mp.CMD_RUDP_PLAYER_QUIT_REQ)
        self.assertEqual(dec_191_raw["rawBody"], raw_16)
        self.assertEqual(dec_191_raw["orderId"], 21)

        # Verify OB56 26-byte OnLine vs 18-byte ChaT TCP auth packet headers
        online_hex = mp.build_tcp_auth_packet(19574305642, "tok_abc", 1798354511, b"0" * 16, b"1" * 16, "BD", "OnLine")
        chat_hex = mp.build_tcp_auth_packet(19574305642, "tok_abc", 1798354511, b"0" * 16, b"1" * 16, "BD", "ChaT")
        online_b = bytes.fromhex(online_hex)
        chat_b = bytes.fromhex(chat_hex)
        self.assertEqual(online_b[:2], b"\x8d\x19")
        self.assertEqual(online_b[14:22], b"\x00" * 8)
        self.assertEqual(chat_b[:2], b"\x79\x19")
        self.assertEqual(len(online_b) - len(chat_b), 8)

        # Verify SendWorkshopLike endpoint default & exact byte-for-byte AES-CBC payload against live capture
        self.assertEqual(m.CRAFTLAND_LIKE_ENDPOINT, "SendWorkshopLike")
        captured_like_hex = (
            "f49aa6d4286f50728e102fa35a2fcdd3"
            "59e28b40429954e937e882900366860b"
            "c37c0aee96aa1f5125477d7cbec5a678"
            "893da87f054be62f8f7ca0bcbf7cd898"
        )
        built_like = m.build_workshop_like_payload(
            map_code="A727E08F790298E68DC67FDC5155971EK062",
            match_id=2136506277286619136,
            sub_mode=12,
            queue_id=53,
            duration_val=30,
        )
        self.assertEqual(built_like.hex(), captured_like_hex)

        sync_pkt = mp.build_udp_sync_time_packet(2500, nr_layout, udp_key)
        dec_sync = mp.decode_rudp_packet_sync(sync_pkt, udp_key, mask="31204")
        self.assertIsNotNone(dec_sync)
        self.assertEqual(dec_sync["cmd"], 2000)

        # 3. OB56 lobby frames (0x28 sub=6, 0x25, 0x08, 0x0d, 0x27, 0xc3) handled cleanly
        sm = mp.MatchmakingStateMachine(expected_map_code="9A882B03B35E14585D76F7907FC25C2FK675")
        sm.mark_connected()
        res_telem = sm.on_frame({"cmd": mp.CMD_TELEMETRY, "length": 16, "pb": {4: 6, 5: {1: 100}}})
        self.assertEqual(res_telem.event, "TELEMETRY_ACK")
        self.assertEqual(sm.on_frame({"cmd": mp.CMD_ROOM_CREATION, "length": 16, "pb": {4: 2}}).event, "ROOM_STATE_SYNC")
        self.assertEqual(sm.on_frame({"cmd": mp.CMD_SOCIAL_SYNC, "length": 16, "pb": {4: 7}}).event, "SOCIAL_SYNC")
        self.assertEqual(sm.on_frame({"cmd": mp.CMD_LOBBY_RECONNECT, "length": 10, "pb": {4: 3}}).event, "LOBBY_RECONNECT_SYNC")
        self.assertEqual(sm.on_frame({"cmd": 0xC3, "length": 4, "is_pong": True}).event, "PONG")
        self.assertEqual(sm.on_frame({"cmd": mp.CMD_ROOM_CONFIG_SYNC, "length": 4, "pb": {2: 11, 4: 11}}).event, "SESSION_KICKED")

        # 4. Unlimited parallel matches + FAST_MATCH_EXIT defaults & persistent device
        self.assertEqual(m.MAX_CONCURRENT_MATCHES, 1)
        self.assertTrue(m.FAST_MATCH_EXIT)
        self.assertGreaterEqual(m.ACK_TIMEOUT, 8.0)
        self.assertGreaterEqual(m.MATCH_IDLE_TIMEOUT, 10.0)
        test_dev_uid = "persist_check_uid_001"
        dev_a = m.get_device_for_account(test_dev_uid)
        dev_b = m.get_device_for_account(test_dev_uid)
        self.assertEqual(dev_a["unique_device_id"], dev_b["unique_device_id"])
        self.assertEqual(dev_a["model"], dev_b["model"])
        self.assertEqual(dev_a["android_id"], dev_b["android_id"])
        self.assertGreater(dev_a["screen_width"], dev_a["screen_height"])
        self.assertIn("(", dev_a["system_software"])

        # 5. Legacy portrait device auto-repair + MajorLogin payload validation
        m._devices_cache["broken_portrait_uid"] = {
            "unique_device_id": "Google|test-portrait-uuid",
            "brand": "OnePlus",
            "model": "CPH2451",
            "gpu_renderer": "Adreno (TM) 740",
            "system_software": "Android OS 13 / API-33",
            "screen_width": 1440,
            "screen_height": 2400,
            "screen_dpi": "306",
            "memory": 4504,
            "processor_details": "ARM64 FP ASIMD AES VMH | 2676 | 9",
            "client_ip": "103.87.225.160",
            "android_id": "a18ddeac3f57f458",
        }
        repaired = m.get_device_for_account("broken_portrait_uid")
        self.assertEqual(repaired["screen_width"], 1672)
        self.assertEqual(repaired["screen_height"], 750)
        self.assertEqual(repaired["model"], "SM-E135F")
        self.assertNotIn("VMH", repaired["processor_details"])

        async def check_payload_fields():
            p1, p2 = await m.get_payload("tok_test", "oid_test", 4, "1.135.3", account_identifier=test_dev_uid)
            from Crypto.Cipher import AES
            from Crypto.Util.Padding import unpad
            pt1 = unpad(AES.new(m.AES_KEY, AES.MODE_CBC, m.AES_IV).decrypt(p1), 16)
            rf1 = m.extract_raw_fields(pt1)
            self.assertEqual(list(rf1.keys()), sorted(rf1.keys()))
            self.assertEqual(rf1[7], b"1.135.3")
            self.assertEqual(rf1[26], m.FORCE_REGION.encode("utf-8"))
            self.assertEqual(rf1[12], 1672)
            self.assertEqual(rf1[13], 750)
            self.assertEqual(rf1[83], m.OB56_CLIENT_VERSION_CODE.encode("utf-8"))
            self.assertIn(90, rf1)
            self.assertIn(91, rf1)
            self.assertEqual(rf1[102], m._OB56_102)
            self.assertEqual(rf1[107], m.DEFAULT_VERCFG_SIGN.encode("utf-8"))
            self.assertEqual(rf1[108], m._OB56_108)
            pt2 = unpad(AES.new(m.AES_KEY, AES.MODE_CBC, m.AES_IV).decrypt(p2), 16)
            rf2 = m.extract_raw_fields(pt2)
            self.assertIn(90, rf2)
            self.assertIn(91, rf2)
            self.assertEqual(rf2[99], b"0")
            self.assertEqual(rf2[103], 1)

            # Verify OB56 1060 JWT split + ext join prepare packet + Craftland empty-token ext packet
            long_tok = "A" * 1060 + "B" * 240
            th_hex, sh_hex = await m.build_match_startup_packets(
                long_tok, "fc9cbee9cd8e2e55cd5089fe08bf6ab5", "31204",
                19377837647, 9911, server_ip="127.0.0.1:10015",
                client_version="1.135.3", mode_id=mp.CRAFTLAND_MODE_ID,
            )
            self.assertIn("|", th_hex)
            th_parts = th_hex.split("|")
            self.assertEqual(len(th_parts), 2)
            dec_447_a = mp.decode_rudp_packet_sync(bytes.fromhex(th_parts[0]), bytes.fromhex("fc9cbee9cd8e2e55cd5089fe08bf6ab5"), mask="31204")
            self.assertEqual(dec_447_a["cmd"], 447)
            self.assertTrue(dec_447_a["content"].endswith(b"\x00\x00"))
            dec_447_ext = mp.decode_rudp_packet_sync(bytes.fromhex(th_parts[1]), bytes.fromhex("fc9cbee9cd8e2e55cd5089fe08bf6ab5"), mask="31204")
            self.assertEqual(dec_447_ext["cmd"], 447)
            self.assertEqual(dec_447_ext["content"], bytes.fromhex(m._OB56_JOIN_PREPARE_EXT_HEX))
            dec_448 = mp.decode_rudp_packet_sync(bytes.fromhex(sh_hex), bytes.fromhex("fc9cbee9cd8e2e55cd5089fe08bf6ab5"), mask="31204")
            self.assertEqual(dec_448["cmd"], 448)
            post_decoded = mp.decode_rudp_join_match_post(dec_448["content"])
            self.assertEqual(post_decoded["67"], "B" * 240)

            empty_th, empty_sh = await m.build_match_startup_packets(
                "", "fc9cbee9cd8e2e55cd5089fe08bf6ab5", "31204",
                19377837647, 9911, server_ip="127.0.0.1:10015",
                client_version="1.135.3", mode_id=mp.CRAFTLAND_MODE_ID,
            )
            dec_empty_th = mp.decode_rudp_packet_sync(bytes.fromhex(empty_th), bytes.fromhex("fc9cbee9cd8e2e55cd5089fe08bf6ab5"), mask="31204")
            dec_empty_sh = mp.decode_rudp_packet_sync(bytes.fromhex(empty_sh), bytes.fromhex("fc9cbee9cd8e2e55cd5089fe08bf6ab5"), mask="31204")
            self.assertEqual(dec_empty_th["cmd"], 447)
            self.assertEqual(dec_empty_th["orderId"], 2)
            self.assertEqual(dec_empty_sh["cmd"], 448)
            self.assertEqual(dec_empty_sh["orderId"], 3)

        # Verify StartMatch workshop telemetry + minimal toggle
        ws_pkt_telem = mp.build_workshop_matchmaking_request(
            map_code="9A882B03B35E14585D76F7907FC25C2FK675",
            client_version="1.135.3",
            include_security_telemetry=True,
        )
        ws_top_t = mp.decode_protobuf_strict(ws_pkt_telem)
        ws_main_t = ws_top_t[2] if isinstance(ws_top_t[2], dict) else mp.decode_protobuf_strict(ws_top_t[2])
        ws_f15_t = ws_main_t[15] if isinstance(ws_main_t[15], dict) else mp.decode_protobuf_strict(ws_main_t[15])
        self.assertEqual(ws_f15_t[8], "1.135.3")
        for tk in (1, 3, 4, 6, 7, 11):
            self.assertIn(tk, ws_f15_t)

        ws_pkt = mp.build_workshop_matchmaking_request(
            map_code="9A882B03B35E14585D76F7907FC25C2FK675",
            client_version="1.135.8",
        )
        ws_top = mp.decode_protobuf_strict(ws_pkt)
        ws_main = ws_top[2] if isinstance(ws_top[2], dict) else mp.decode_protobuf_strict(ws_top[2])
        ws_f15 = ws_main[15] if isinstance(ws_main[15], dict) else mp.decode_protobuf_strict(ws_main[15])
        self.assertEqual(ws_f15, {8: "1.135.8"})

        asyncio.run(check_payload_fields())

        # 6. End-to-end LW FLOW parallel TCP dispatch simulation (dispatches 2+ distinct maps in parallel without TCP error)
        async def check_lw_parallel_flow():
            orig_play = m.play_game
            orig_max_conc = m.MAX_CONCURRENT_MATCHES
            orig_delay = m.NEW_MATCH_DELAY
            orig_build_pkt = m.build_tcp_startup_packet
            orig_ka = m.send_keep_alive
            orig_prof = m.send_profile_sync
            orig_cat = m.send_catalog_sync
            orig_start = m.start_craftland_matchmaking
            orig_match_start = m.build_match_startup_packets
            dispatched_maps = []
            server_conns = 0
            test_dir = Path("./tmp_test_lw_parallel")
            test_dir.mkdir(exist_ok=True)
            orig_tracker_cls = ct.CraftlandProgressTracker

            class TempTracker(orig_tracker_cls):
                def __init__(self, *a, **kw):
                    super().__init__(data_dir=test_dir)

            try:
                m.MAX_CONCURRENT_MATCHES = 0
                m.NEW_MATCH_DELAY = 0.05
                ct.CraftlandProgressTracker = TempTracker
                key16 = b"0123456789abcdef"
                iv16 = b"fedcba9876543210"
                valid_maps, _ = ct.audit_configured_maps(config.MAP_CODES)

                async def fake_build_tcp(*a, **kw):
                    return "0102"

                async def fake_ka(*a, **kw):
                    return b"\x00\x00"

                async def fake_noop(*a, **kw):
                    return None

                async def fake_start(region, cv, writer, key, iv, **kw):
                    dispatched_maps.append(kw.get("map_code"))

                async def fake_match_startup(*a, **kw):
                    return "aa", "bb"

                async def fake_play_game(srv, th, sh, uk, mc, uid, reg, cv, k, iv, match_index=1, map_code="", **kw):
                    dispatched_maps.append(map_code)
                    await asyncio.sleep(0.25)
                    return f"match #{match_index} finished map={map_code} duration=0.25s"

                m.build_tcp_startup_packet = fake_build_tcp
                m.send_keep_alive = fake_ka
                m.send_profile_sync = fake_noop
                m.send_catalog_sync = fake_noop
                m.start_craftland_matchmaking = fake_start
                m.build_match_startup_packets = fake_match_startup
                m.play_game = fake_play_game

                async def handle_client(reader, writer):
                    nonlocal server_conns
                    server_conns += 1
                    conn_idx = server_conns
                    try:
                        await reader.read(4096)
                        await asyncio.sleep(0.08)
                        idx = min(conn_idx - 1, len(valid_maps) - 1)
                        target_map = valid_maps[idx]["clean_code"]
                        dispatch_pb = {
                            4: 16,
                            5: {
                                1: 7000 + conn_idx,
                                2: "127.0.0.1:10015",
                                3: "3e014bdc689000ee248297b865de3932",
                                4: "leg_tok",
                                6: mp.CRAFTLAND_MODE_ID,
                                7: mp.CRAFTLAND_QUEUE_ID,
                                19: target_map,
                                42: "03142",
                            }
                        }
                        pb_bytes = m.create_proto(dispatch_pb)
                        frame = bytes([
                            mp.CMD_MATCHMAKING,
                            0x00,
                            0x00,
                            (len(pb_bytes) >> 8) & 0xFF,
                            len(pb_bytes) & 0xFF,
                        ]) + pb_bytes
                        writer.write(frame)
                        await writer.drain()
                        await asyncio.sleep(0.5)
                    finally:
                        writer.close()

                srv = await asyncio.start_server(handle_client, "127.0.0.1", 0)
                port = srv.sockets[0].getsockname()[1]
                task = asyncio.create_task(
                    m.functional_lone_wolf(
                        f"127.0.0.1:{port}", "0102", "BD", "1.135.8", key16, iv16,
                        account_id="99887766", account_data={"account_id": 99887766, "nickname": "ParBot"}
                    )
                )
                await asyncio.sleep(0.45)
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
                srv.close()
                await srv.wait_closed()
                self.assertGreaterEqual(server_conns, 2)
                self.assertGreaterEqual(len(set(dispatched_maps)), 2)
            finally:
                m.MAX_CONCURRENT_MATCHES = orig_max_conc
                m.play_game = orig_play
                m.NEW_MATCH_DELAY = orig_delay
                m.build_tcp_startup_packet = orig_build_pkt
                m.send_keep_alive = orig_ka
                m.send_profile_sync = orig_prof
                m.send_catalog_sync = orig_cat
                m.start_craftland_matchmaking = orig_start
                m.build_match_startup_packets = orig_match_start
                ct.CraftlandProgressTracker = orig_tracker_cls
                m._match_counters.pop("99887766", None)
                m._account_bg_tasks.pop("99887766", None)
                shutil.rmtree(test_dir, ignore_errors=True)

        asyncio.run(check_lw_parallel_flow())

        # 7. End-to-end play_game immediate leave -> RUDP quit (771 + 191) -> 192 QUIT_RES confirmation
        async def check_play_game_fast_exit():
            import socket as _sock
            udp_key_hex = "fc9cbee9cd8e2e55cd5089fe08bf6ab5"
            udp_key_b = bytes.fromhex(udp_key_hex)
            mask = "31204"
            ru_l, nr_l = mp.layouts_from_mask_sync(mask)
            srv_sock = _sock.socket(_sock.AF_INET, _sock.SOCK_DGRAM)
            srv_sock.bind(("127.0.0.1", 0))
            srv_sock.setblocking(False)
            srv_port = srv_sock.getsockname()[1]
            loop = asyncio.get_running_loop()
            seen_cmds = []

            async def udp_mock_server():
                while True:
                    try:
                        data, addr = await asyncio.wait_for(loop.sock_recvfrom(srv_sock, 65535), timeout=3.0)
                    except asyncio.TimeoutError:
                        break
                    dec = mp.decode_rudp_packet_sync(data, udp_key_b, mask=mask)
                    if not dec:
                        continue
                    c = dec["cmd"]
                    seen_cmds.append(c)
                    if c == 1:  # UDP_HELLO -> send ACK + server HELLO
                        ack_h = mp.build_rudp_ack_packet(1, nr_l, udp_key_b)
                        srv_hello = mp.build_rudp_packet_sync(0x5A, ru_l, 1, 1, 0, 1, dec["content"], udp_key_b)
                        await loop.sock_sendto(srv_sock, ack_h, addr)
                        await loop.sock_sendto(srv_sock, srv_hello, addr)
                    elif c == 448:  # RUDP_JOIN_MATCH_POST -> send RUDP_JOIN_MATCH_FINISHED (130)
                        fin = mp.build_rudp_packet_sync(0x63, ru_l, 2, 130, 1, 1, b"\x01\x01\x01\x76", udp_key_b)
                        await loop.sock_sendto(srv_sock, fin, addr)
                    elif c == mp.CMD_RUDP_PLAYER_QUIT_REQ:  # 191 -> send 192 RUDP_PLAYER_QUIT_RES
                        qres = mp.build_rudp_packet_sync(0x60, ru_l, 2, mp.CMD_RUDP_PLAYER_QUIT_RES, 2, 1, b"\x01", udp_key_b)
                        await loop.sock_sendto(srv_sock, qres, addr)
                    elif c == 2 and mp.CMD_RUDP_PLAYER_QUIT_RES in seen_cmds:
                        break

            orig_hold = m.FAST_EXIT_HOLD_SEC
            m.FAST_EXIT_HOLD_SEC = 0.05
            srv_task = asyncio.create_task(udp_mock_server())
            try:
                join_body = mp.build_rudp_join_match_post(
                    account_id=19377837647, match_id=9911, server_ip="127.0.0.1"
                )
                sharma_pkt = mp.build_rudp_packet_sync(0x5D, ru_l, 2, 448, 2, 1, join_body, udp_key_b).hex()
                res_str = await m.play_game(
                    f"127.0.0.1:{srv_port}", "", sharma_pkt, udp_key_hex, mask,
                    19377837647, "BD", "1.135.8", b"0"*16, b"0"*16,
                    match_index=1, match_id=9911, map_code="9A882B03B35E14585D76F7907FC25C2FK675",
                    use_ugc_sync=False,
                )
                self.assertIn("finished", res_str)
                self.assertIn(mp.CMD_RUDP_QUIT_FEEDBACK, seen_cmds)
                self.assertIn(mp.CMD_RUDP_PLAYER_QUIT_REQ, seen_cmds)
            finally:
                m.FAST_EXIT_HOLD_SEC = orig_hold
                srv_task.cancel()
                try:
                    await srv_task
                except asyncio.CancelledError:
                    pass
                srv_sock.close()
                m._match_counters.pop("19377837647", None)

        asyncio.run(check_play_game_fast_exit())

        # Clean up temporary test fingerprint entries
        m._devices_cache.pop(test_dev_uid, None)
        m._devices_cache.pop("broken_portrait_uid", None)
        if os.path.exists(m.DEVICES_FILE):
            try:
                with open(m.DEVICES_FILE, "w", encoding="utf-8") as df:
                    json.dump(m._devices_cache, df, indent=2)
            except Exception:
                pass


if __name__ == "__main__":
    unittest.main(verbosity=2)
