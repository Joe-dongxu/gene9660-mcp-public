"""Injected transports only: these checks never enumerate or open COM ports."""

import json
from pathlib import Path
import queue
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from pcr_mhs.driver.serial_device import (DeviceCommandError, DeviceTimeout,
                                         SerialDeviceDriver, SerialDriverError)
from pcr_mhs.protocol import (Command, InstrumentFeature, Packet, UnsupportedCommand,
                              decode_frame, encode_packet, encode_uint)


def runtime_body():
    return (encode_uint(951) + encode_uint(952) + encode_uint(953) + encode_uint(105)
            + bytes([2, 3, 4, 0, 1, 2]) + encode_uint(960) + bytes([1, 40]))


class MemoryTransport:
    def __init__(self, respond=None):
        self.received = queue.Queue()
        self.sent = []
        self.settings = None
        self.closed = False
        self.respond = respond
        self.lock = threading.Lock()

    def factory(self, **settings):
        self.settings = settings
        self.closed = False
        return self

    def read(self, size):
        try:
            return self.received.get(timeout=0.01)
        except queue.Empty:
            return b""

    def write(self, data):
        packet = decode_frame(data)
        with self.lock:
            self.sent.append(packet)
        if self.respond:
            self.respond(packet, self)
        return len(data)

    def inject(self, packet):
        self.received.put(encode_packet(packet))

    def flush(self):
        pass

    def close(self):
        self.closed = True


def standard_reply(packet, transport):
    if packet.command == Command.CONNECT:
        transport.inject(Packet(Command.CONNECT, b"\1\2"))
    elif packet.command == Command.READ_RUN_TIME:
        transport.inject(Packet(Command.READ_RUN_TIME, bytes([1, 2, 3, 4])))
    elif packet.command == Command.GET_COVER_STATUS:
        transport.inject(Packet(Command.GET_COVER_STATUS, b"\1"))
    elif packet.command == Command.STOP_RUN:
        transport.inject(Packet(Command.STOP_RUN, b"00"))


def wait_for(predicate, timeout=1.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.005)
    raise AssertionError("injected transport did not reach expected state")


class SerialDriverTests(unittest.TestCase):
    def test_physical_port_opens_only_after_control_lines_are_disabled(self):
        observed = []

        class DeferredTransport(MemoryTransport):
            def __init__(self, **settings):
                super().__init__(standard_reply)
                self.port = settings["port"]
                self.dtr = True
                self.rts = True
                observed.append(("construct", self.port))

            def open(self):
                observed.append(("open", self.port, self.dtr, self.rts))

        with patch("serial.Serial", side_effect=DeferredTransport):
            driver = SerialDeviceDriver("COM99", min_send_interval=0,
                                        request_timeout=.1, absolute_timeout=.3)
            self.addCleanup(driver.disconnect)
            driver.connect()
        self.assertEqual(observed, [("construct", None), ("open", "COM99", False, False)])

    def test_failed_physical_open_closes_constructed_transport(self):
        transport = MemoryTransport()
        transport.open = lambda: (_ for _ in ()).throw(OSError("synthetic open failure"))
        with patch("serial.Serial", return_value=transport):
            driver = SerialDeviceDriver("COM99")
            with self.assertRaises(OSError):
                driver.connect()
        self.assertTrue(transport.closed)
        self.assertFalse(driver.diagnostics()["connected"])

    def make_driver(self, transport=None, **settings):
        transport = transport or MemoryTransport(standard_reply)
        driver = SerialDeviceDriver("COM99", transport_factory=transport.factory,
                                    min_send_interval=0, request_timeout=0.08,
                                    absolute_timeout=0.3, **settings)
        self.addCleanup(driver.disconnect)
        return driver, transport

    def test_constructing_does_not_open_or_guess_a_port(self):
        for port in ("", "auto", "COM0", "COM1;bad", "tcp://localhost:32145"):
            with self.assertRaises(ValueError):
                SerialDeviceDriver(port)
        driver, transport = self.make_driver()
        self.assertIsNone(transport.settings)
        self.assertEqual(driver.snapshot().connection_state, "not_connected")
        self.assertIsNone(driver.snapshot().observed_at)
        self.assertTrue(driver.diagnostics()["stale"])

    def test_only_explicit_serial_settings_and_evidenced_handshake(self):
        driver, transport = self.make_driver()
        handshake = driver.connect()
        self.assertEqual(transport.settings["port"], "COM99")
        self.assertEqual(transport.settings["baudrate"], 19200)
        self.assertEqual(transport.settings["bytesize"], 8)
        self.assertEqual(transport.settings["stopbits"], 1)
        self.assertEqual(transport.sent, [Packet(Command.CONNECT, b"017")])
        self.assertEqual(handshake["instrument_version"], 1)
        self.assertFalse(handshake["feature_mapping_verified"])
        self.assertEqual(driver.snapshot().connection_state, "connected")
        self.assertIsNone(driver.snapshot().block_temperature_c)
        self.assertFalse(driver.snapshot().hardware_verified)

    def test_runtime_updates_raw_fault_and_end_keep_source_and_freshness(self):
        driver, transport = self.make_driver(stale_after_seconds=0.03)
        driver.connect()
        transport.inject(Packet(Command.RECEIVED_RUNTIME, runtime_body()))
        wait_for(lambda: driver.snapshot().observed_at is not None)
        snapshot = driver.snapshot()
        self.assertEqual(snapshot.source, "injected_transport")
        self.assertEqual(snapshot.block_temperature_c, 95.2)
        self.assertEqual(snapshot.lid_temperature_c, 105)
        self.assertEqual(snapshot.cycle, 3)
        self.assertEqual(snapshot.run_state, "unknown")
        self.assertFalse(driver.diagnostics()["stale"])
        transport.inject(Packet(Command.RECEIVED_FALT, b"\x07"))
        wait_for(lambda: driver.snapshot().device_error == "raw_fault_code:7")
        transport.inject(Packet(Command.RECEIVED_DRY_OR_RUN_END, b"x0"))
        wait_for(lambda: driver.snapshot().run_state == "completed_event_observed")
        wait_for(lambda: driver.diagnostics()["stale"])
        self.assertEqual(driver.snapshot().block_temperature_c, 95.2)
        self.assertEqual(driver.snapshot().observed_at, snapshot.observed_at)

    def test_unknown_fluorescence_profile_still_archives_and_acknowledges_channel(self):
        driver, transport = self.make_driver()
        driver.connect()
        raw_body = bytes([1, 2, 3]) + b"opaque fluorescence bytes"
        transport.inject(Packet(Command.RECEIVED_FLUORESCENCE, raw_body))
        wait_for(lambda: Packet(Command.RECEIVED_FLUORESCENCE, b"\3") in transport.sent)
        capture = driver.get_run_data("unverified-run")
        events = [entry for entry in capture["entries"] if entry["direction"] == "receive" and entry["command"] == ord("l")]
        self.assertEqual(events[0]["body_hex"], raw_body.hex())
        self.assertIn("FeatureUnknown", events[0]["parse_error"])
        self.assertIsNone(events[0]["parsed"])
        self.assertFalse(capture["association_verified"])
        self.assertIsNone(capture["run_id"])
        self.assertEqual(capture["requested_run_id"], "unverified-run")
        self.assertFalse(capture["calibrated"])

    def test_automatic_ack_rules_and_no_runtime_ack(self):
        driver, transport = self.make_driver()
        driver.connect()
        for packet in (Packet(ord("t"), runtime_body()), Packet(ord("o"), b"\5"),
                       Packet(ord("v"), b"\0" * 48), Packet(ord("d"), b"x1")):
            transport.inject(packet)
        wait_for(lambda: Packet(ord("d"), b"00") in transport.sent)
        self.assertNotIn(ord("t"), [packet.command for packet in transport.sent])
        self.assertIn(Packet(ord("o"), b"\5"), transport.sent)
        self.assertIn(Packet(ord("v"), b"00"), transport.sent)
        # Too-short fluorescence cannot crash the reader or index Body[2].
        transport.inject(Packet(ord("l"), b"x"))
        transport.inject(Packet(ord("t"), runtime_body()))
        wait_for(lambda: len([entry for entry in driver.get_run_data()["entries"]
                             if entry["direction"] == "receive" and entry["command"] == ord("t")]) == 2)
        self.assertTrue(driver.diagnostics()["connected"])

    def test_queries_do_not_confuse_stale_or_unrelated_replies(self):
        driver, transport = self.make_driver()
        driver.connect()
        transport.inject(Packet(ord("p"), b"\0\0\0\1"))
        wait_for(lambda: any(entry["command"] == ord("p") for entry in driver.get_run_data()["entries"]))
        self.assertEqual(driver.read_run_minutes()["run_minutes"], 147064)
        self.assertEqual(driver.get_cover_status(), {"raw_cover_state": 1, "is_open": None})
        self.assertTrue(driver.stop_run("external")["acknowledged"])
        self.assertEqual(driver.snapshot().run_state, "unknown")

    def test_start_run_never_sends_bare_start(self):
        driver, transport = self.make_driver()
        driver.connect()
        before = list(transport.sent)
        with self.assertRaises(UnsupportedCommand):
            driver.start_run({"stages": []})
        self.assertEqual(transport.sent, before)

    def test_timeout_and_error_notice_are_bounded(self):
        def error_reply(packet, transport):
            if packet.command == ord("g"):
                standard_reply(packet, transport)
            elif packet.command == ord("p"):
                transport.inject(Packet(ord("9"), b"p\1"))
        driver, transport = self.make_driver(MemoryTransport(error_reply))
        driver.connect()
        with self.assertRaises(DeviceCommandError):
            driver.read_run_minutes()
        started = time.monotonic()
        with self.assertRaises(DeviceTimeout):
            driver.get_cover_status()
        self.assertLess(time.monotonic() - started, 0.5)

    def test_bad_handshake_closes_transport(self):
        transport = MemoryTransport(lambda packet, trans: trans.inject(Packet(ord("g"), b"bad")))
        driver, transport = self.make_driver(transport)
        with self.assertRaises(ValueError):
            driver.connect()
        self.assertTrue(transport.closed)
        self.assertFalse(driver.diagnostics()["connected"])

    def test_incoming_activity_cannot_extend_absolute_deadline_forever(self):
        noise_stop = threading.Event()
        noise_threads = []
        def reply_and_noise(packet, transport):
            if packet.command == ord("g"):
                standard_reply(packet, transport)
            elif packet.command == ord("p"):
                def feed_noise():
                    while not noise_stop.wait(0.01):
                        transport.received.put(b"x")
                thread = threading.Thread(target=feed_noise, daemon=True)
                noise_threads.append(thread)
                thread.start()
        transport = MemoryTransport(reply_and_noise)
        driver = SerialDeviceDriver("COM99", transport_factory=transport.factory,
                                    request_timeout=0.035, absolute_timeout=0.12, min_send_interval=0)
        self.addCleanup(driver.disconnect)
        driver.connect()
        started = time.monotonic()
        try:
            with self.assertRaises(DeviceTimeout):
                driver.read_run_minutes()
        finally:
            noise_stop.set()
            for thread in noise_threads:
                thread.join(timeout=1)
        elapsed = time.monotonic() - started
        self.assertGreater(elapsed, 0.08)
        self.assertLess(elapsed, 0.5)

    def test_invalid_wire_frame_never_updates_observed_temperature(self):
        driver, transport = self.make_driver()
        driver.connect()
        damaged = bytearray(encode_packet(Packet(ord("t"), runtime_body())))
        damaged[-4] ^= 1
        transport.received.put(bytes(damaged))
        wait_for(lambda: driver.diagnostics()["rejected_frames"] > 0)
        self.assertIsNone(driver.snapshot().block_temperature_c)
        self.assertIsNone(driver.snapshot().observed_at)
        transport.inject(Packet(ord("t"), runtime_body()))
        wait_for(lambda: driver.snapshot().observed_at is not None)
        self.assertEqual(driver.snapshot().block_temperature_c, 95.2)

    def test_reader_failure_marks_transport_error_and_data_stale(self):
        class FailingTransport(MemoryTransport):
            def read(self, size):
                value = super().read(size)
                if value == b"FAIL":
                    raise OSError("synthetic cable removal")
                return value
        driver, transport = self.make_driver(FailingTransport(standard_reply))
        driver.connect()
        transport.received.put(b"FAIL")
        wait_for(lambda: driver.snapshot().connection_state == "error")
        self.assertTrue(driver.diagnostics()["stale"])
        self.assertIn("synthetic cable removal", driver.diagnostics()["last_error"])
        with self.assertRaises(SerialDriverError):
            driver.read_run_minutes()

    def test_requests_are_serialized_without_transaction_ids(self):
        # Delayed replies make overlap visible if the driver's request lock is missing.
        outstanding = []
        overlap = []
        timers = []
        def delayed_reply(packet, transport):
            if packet.command == ord("g"):
                standard_reply(packet, transport)
                return
            if packet.command == ord("p"):
                if outstanding:
                    overlap.append(True)
                outstanding.append(packet)
                def respond():
                    outstanding.pop()
                    transport.inject(Packet(ord("p"), b"\0\0\0\7"))
                timer = threading.Timer(0.02, respond)
                timers.append(timer)
                timer.start()
        driver, transport = self.make_driver(MemoryTransport(delayed_reply))
        driver.connect()
        results, failures = [], []
        def query():
            try:
                results.append(driver.read_run_minutes()["run_minutes"])
            except Exception as error:
                failures.append(error)
        threads = [threading.Thread(target=query) for _ in range(3)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=1)
        for timer in timers:
            timer.join(timeout=1)
        self.assertEqual(failures, [])
        self.assertEqual(results, [7, 7, 7])
        self.assertEqual(overlap, [])

    def test_journal_and_bounded_capture_preserve_original_wire_frames(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "runtime") as folder:
            journal = Path(folder) / "wire.jsonl"
            driver, transport = self.make_driver(capture_path=journal, capture_limit=2)
            driver.connect()
            driver.read_run_minutes()
            capture = driver.get_run_data()
            self.assertEqual(len(capture["entries"]), 2)
            self.assertGreaterEqual(capture["in_memory_dropped_entries"], 2)
            driver.disconnect()
            entries = [json.loads(line) for line in journal.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(len(entries), 4)
            for entry in entries:
                frame = bytes.fromhex(entry["frame_hex"])
                self.assertEqual(decode_frame(frame).body.hex(), entry["body_hex"])

    def test_disconnected_snapshots_are_stale_and_queries_fail(self):
        driver, transport = self.make_driver()
        driver.connect()
        transport.inject(Packet(ord("t"), runtime_body()))
        wait_for(lambda: driver.snapshot().observed_at is not None)
        driver.disconnect()
        self.assertTrue(driver.diagnostics()["stale"])
        self.assertEqual(driver.snapshot().connection_state, "not_connected")
        self.assertEqual(driver.snapshot().block_temperature_c, 95.2)
        with self.assertRaises(SerialDriverError):
            driver.read_run_minutes()


if __name__ == "__main__":
    unittest.main()
