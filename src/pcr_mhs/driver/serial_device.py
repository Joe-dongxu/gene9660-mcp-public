"""Explicit-port, bounded serial adapter for the report's evidenced subset.

Importing or constructing this class never opens hardware. connect() opens the
single configured COM port and sends only the evidenced direct `g/017`
handshake. No port scanning, vendor executables or DLL loading is performed.
"""

from collections import deque
from dataclasses import asdict
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import threading
import time
from typing import Callable
from uuid import uuid4

from pcr_mhs.protocol import (Command, FrameDecoder, InstrumentFeature, Packet,
                              ProtocolError, UnsupportedCommand, automatic_ack,
                              build_request, encode_packet, parse_packet, validate_reply)
from pcr_mhs.state.models import NodeSnapshot


class SerialDriverError(RuntimeError):
    code = "SERIAL_DRIVER_ERROR"


class DeviceTimeout(SerialDriverError):
    code = "DEVICE_TIMEOUT"


class DeviceCommandError(SerialDriverError):
    code = "DEVICE_COMMAND_ERROR"


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _open_serial_transport(**settings):
    """Set modem-control lines before opening the selected physical port."""
    try:
        from serial import Serial
    except ImportError as error:
        raise SerialDriverError("pyserial is required to open a configured COM port") from error
    selected = settings.pop("port")
    transport = Serial(port=None, **settings)
    try:
        transport.dtr = False
        transport.rts = False
        transport.port = selected
        transport.open()
    except BaseException:
        transport.close()
        raise
    return transport


class SerialDeviceDriver:
    """Serial requests are serialized because the wire has no transaction ID.

    request_timeout is an idle timeout reset by incoming bytes, matching the
    recovered behavior. absolute_timeout independently bounds a transaction so
    an endless byte stream cannot hold a calling MCP tool forever. Frame/event
    parsing is synchronous on one reader thread. A transport_factory can supply
    an in-memory test transport; this source is labeled injected_transport.

    The journal, if configured, persists every complete received/transmitted
    frame before parsing. The bounded in-memory view is explicitly a capture,
    not a reconstructed or calibrated experiment result.
    """

    def __init__(self, port: str, *, feature: InstrumentFeature | None = None,
                 transport_factory: Callable | None = None,
                 capture_path: str | Path | None = None,
                 request_timeout: float = 6.0, absolute_timeout: float = 30.0,
                 min_send_interval: float = 0.1, stale_after_seconds: float = 30.0,
                 capture_limit: int = 2048):
        if not isinstance(port, str) or not re.fullmatch(r"COM[1-9][0-9]*", port, re.IGNORECASE):
            raise ValueError("an explicit Windows COM port, such as COM3, is required")
        for name, value in (("request_timeout", request_timeout), ("absolute_timeout", absolute_timeout),
                            ("stale_after_seconds", stale_after_seconds)):
            if isinstance(value, bool) or not isinstance(value, (float, int)) or not 0 < value <= 300:
                raise ValueError(f"{name} must be positive and no more than 300 seconds")
        if (isinstance(min_send_interval, bool) or not isinstance(min_send_interval, (float, int))
                or not 0 <= min_send_interval <= 5):
            raise ValueError("min_send_interval must be in 0..5 seconds")
        if isinstance(capture_limit, bool) or not isinstance(capture_limit, int) or not 1 <= capture_limit <= 100000:
            raise ValueError("capture_limit must be an integer in 1..100000")
        if feature is not None and not isinstance(feature, InstrumentFeature):
            raise ValueError("feature must be an explicit InstrumentFeature or null")
        self.port = port.upper()
        self.feature = feature
        self.transport_factory = transport_factory
        self.capture_path = Path(capture_path).resolve() if capture_path else None
        self.request_timeout = float(request_timeout)
        self.absolute_timeout = float(absolute_timeout)
        self.min_send_interval = float(min_send_interval)
        self.stale_after_seconds = float(stale_after_seconds)
        self.source = "injected_transport" if transport_factory else "serial_observation"
        self._condition = threading.Condition(threading.RLock())
        self._request_lock = threading.RLock()
        self._send_lock = threading.Lock()
        self._capture_lock = threading.RLock()
        self._stop = threading.Event()
        self._transport = None
        self._reader = None
        self._decoder = FrameDecoder(2)
        self._connected = False
        self._connection_state = "not_connected"
        self._handshake = None
        self._last_send = 0.0
        self._last_byte_at = 0.0
        self._runtime_at = None
        self._runtime_monotonic = None
        self._last_runtime = None
        self._last_fault = None
        self._last_error = None
        self._run_state = "unknown"
        self._sequence = 0
        self._replies = deque(maxlen=64)
        self._capture = deque(maxlen=capture_limit)
        self._capture_dropped = 0
        self.capture_id = str(uuid4())

    def connect(self) -> dict:
        with self._request_lock:
            if self._connected:
                return dict(self._handshake)
            if self._transport is not None:
                self.disconnect()
            factory = self.transport_factory
            if factory is None:
                factory = _open_serial_transport
            if self.capture_path:
                self.capture_path.parent.mkdir(parents=True, exist_ok=True)
            self._decoder.reset()
            self._stop.clear()
            with self._condition:
                self._connection_state = "connecting"
                self._handshake = None
                self._last_error = None
                self._replies.clear()
                self._last_runtime = None
                self._last_fault = None
                self._runtime_at = None
                self._runtime_monotonic = None
                self._run_state = "unknown"
            try:
                self._transport = factory(port=self.port, baudrate=19200, bytesize=8,
                                          stopbits=1, parity="N", timeout=0.05,
                                          write_timeout=3.0, xonxoff=False, rtscts=False, dsrdtr=False)
                self._reader = threading.Thread(target=self._read_loop, name="gene9660-serial-reader", daemon=True)
                self._reader.start()
                reply = self._request(build_request(Command.CONNECT))
                handshake = validate_reply(reply)
                with self._condition:
                    if self._last_error or self._stop.is_set():
                        raise SerialDriverError(self._last_error or "transport closed during handshake")
                    self._handshake = handshake
                    self._connected = True
                    self._connection_state = "connected"
                return dict(handshake)
            except Exception:
                self.disconnect()
                raise

    def disconnect(self) -> None:
        self._stop.set()
        transport, self._transport = self._transport, None
        with self._condition:
            self._connected = False
            self._connection_state = "not_connected"
            self._condition.notify_all()
        if transport is not None:
            try:
                transport.close()
            except (OSError, RuntimeError):
                pass
        reader, self._reader = self._reader, None
        if reader and reader is not threading.current_thread():
            reader.join(timeout=1.0)
        if not reader or not reader.is_alive():
            self._decoder.reset()

    close = disconnect

    def _read_loop(self) -> None:
        while not self._stop.is_set():
            transport = self._transport
            if transport is None:
                return
            try:
                data = transport.read(4096)
                if not data:
                    continue
                with self._condition:
                    self._last_byte_at = time.monotonic()
                    self._condition.notify_all()
                for packet in self._decoder.feed(data):
                    self._handle_packet(packet)
            except Exception as error:
                if not self._stop.is_set():
                    with self._condition:
                        self._last_error = f"{type(error).__name__}: {error}"
                        self._connected = False
                        self._connection_state = "error"
                        self._condition.notify_all()
                return

    def _record(self, packet: Packet, direction: str, **details) -> dict:
        with self._capture_lock:
            entry = {"capture_id": self.capture_id, "observed_at": _utc_now(),
                     "source": self.source, "direction": direction,
                     "command": packet.command, "command_char": chr(packet.command),
                     "body_hex": packet.body.hex(), "frame_hex": encode_packet(packet).hex(), **details}
            if self.capture_path:
                with self.capture_path.open("a", encoding="utf-8") as stream:
                    stream.write(json.dumps(entry, ensure_ascii=False) + "\n")
            if len(self._capture) == self._capture.maxlen:
                self._capture_dropped += 1
            self._capture.append(entry)
            return entry

    def _handle_packet(self, packet: Packet) -> None:
        parsed = None
        parse_error = None
        try:
            parsed = parse_packet(packet, self.feature)
        except (ProtocolError, UnsupportedCommand, ValueError) as error:
            parse_error = f"{type(error).__name__}: {error}"
        # Preserve the original frame even when a feature-dependent parser fails.
        entry = self._record(packet, "receive", parsed=parsed, parse_error=parse_error)
        with self._condition:
            self._sequence += 1
            self._replies.append((self._sequence, packet))
            if parsed:
                if parsed["kind"] == "runtime":
                    self._last_runtime = parsed["data"]
                    self._runtime_at = entry["observed_at"]
                    self._runtime_monotonic = time.monotonic()
                elif parsed["kind"] == "fault":
                    self._last_fault = parsed["data"]
                elif parsed["kind"] == "end" and parsed["data"]["run_completed"]:
                    self._run_state = "completed_event_observed"
            self._condition.notify_all()
        # ACK uses the channel/fault byte as recovered, even if full parsing is
        # unavailable. A too-short malformed event is never indexed blindly.
        try:
            acknowledgement = automatic_ack(packet)
            if acknowledgement:
                self._send_packet(acknowledgement, purpose="automatic_ack")
        except ProtocolError:
            pass

    def _send_packet(self, packet: Packet, *, purpose: str = "request") -> None:
        data = encode_packet(packet)
        with self._send_lock:
            remaining = self.min_send_interval - (time.monotonic() - self._last_send)
            if remaining > 0:
                self._stop.wait(remaining)
            transport = self._transport
            if transport is None or self._stop.is_set():
                raise SerialDriverError("the configured serial transport is not open")
            written = transport.write(data)
            if written != len(data):
                raise SerialDriverError(f"short serial write: {written!r} of {len(data)} bytes")
            transport.flush()
            self._last_send = time.monotonic()
            self._record(packet, "send", purpose=purpose)

    def _request(self, packet: Packet) -> Packet:
        with self._request_lock:
            with self._condition:
                baseline = self._sequence
                started = time.monotonic()
            self._send_packet(packet)
            with self._condition:
                while True:
                    for sequence, reply in self._replies:
                        if sequence <= baseline:
                            continue
                        if reply.command == Command.ERROR_NOTICE and reply.body and reply.body[0] == packet.command:
                            raise DeviceCommandError(f"device error for {chr(packet.command)}: {reply.body.hex()}")
                        if reply.command == packet.command:
                            return reply
                    if self._last_error:
                        raise SerialDriverError(self._last_error)
                    if self._transport is None or self._stop.is_set():
                        raise SerialDriverError("serial transport closed while awaiting reply")
                    now = time.monotonic()
                    idle_remaining = self.request_timeout - (now - max(started, self._last_byte_at))
                    absolute_remaining = self.absolute_timeout - (now - started)
                    if min(idle_remaining, absolute_remaining) <= 0:
                        raise DeviceTimeout(f"no matching reply for command {chr(packet.command)!r} within the configured timeout")
                    self._condition.wait(min(idle_remaining, absolute_remaining))

    def _require_connected(self) -> None:
        if not self._connected:
            raise SerialDriverError("connect the explicitly configured COM port before requesting device data")

    def read_run_minutes(self) -> dict:
        self._require_connected()
        return validate_reply(self._request(build_request(Command.READ_RUN_TIME)))

    def read_serial_number(self) -> dict:
        self._require_connected()
        return validate_reply(self._request(build_request(Command.READ_SERIAL_NO)))

    def get_cover_status(self) -> dict:
        self._require_connected()
        return validate_reply(self._request(build_request(Command.GET_COVER_STATUS)))

    def start_run(self, prepared_program: dict) -> str:
        raise UnsupportedCommand(
            "starting an experiment requires the recovered Stop/PMT/Light/Alarm/Cover/Stages/Start chain; "
            "the report does not contain all payload layouts, so no start command was sent")

    def stop_run(self, run_id: str | None = None) -> dict:
        self._require_connected()
        result = validate_reply(self._request(build_request(Command.STOP_RUN)))
        return {**result, "requested_run_id": run_id, "association_verified": False,
                "run_state_verified": False}

    def snapshot(self) -> NodeSnapshot:
        with self._condition:
            runtime = self._last_runtime or {}
            return NodeSnapshot(
                source=self.source if self._last_runtime is not None else "no_observation",
                connection_state=self._connection_state, hardware_verified=False,
                instrument_model=None, run_id=None, run_state=self._run_state,
                # The recovered protocol exposes left/middle/right separately;
                # the representative block value is explicitly the middle sensor.
                block_temperature_c=runtime.get("middle_temperature_c"),
                lid_temperature_c=runtime.get("cover_temperature_c"),
                cycle=runtime.get("run_cycle"),
                device_error=(f"raw_fault_code:{self._last_fault['fault_code_raw']}" if self._last_fault else self._last_error),
                observed_at=self._runtime_at)

    def diagnostics(self) -> dict:
        with self._condition:
            age = None if self._runtime_monotonic is None else max(0.0, time.monotonic() - self._runtime_monotonic)
            return {"port": self.port, "connected": self._connected,
                    "connection_state": self._connection_state,
                    "handshake": self._handshake,
                    "feature_profile": asdict(self.feature) if self.feature else None,
                    "feature_source": "explicit_configuration" if self.feature else "unknown",
                    "feature_mapping_verified": False, "hardware_verified": False,
                    "runtime": self._last_runtime, "runtime_age_seconds": age,
                    "stale": age is None or age > self.stale_after_seconds or not self._connected,
                    "block_temperature_sensor": "middle", "last_error": self._last_error,
                    "rejected_frames": self._decoder.rejected_frames,
                    "discarded_stream_bytes": self._decoder.discarded_bytes,
                    "capture_id": self.capture_id,
                    "capture_path": str(self.capture_path) if self.capture_path else None,
                    "request_correlation": "serialized_command_only_no_wire_transaction_id"}

    def poll(self) -> dict:
        """Reader runs continuously; this returns the latest bounded observation."""
        return self.diagnostics()

    def get_run_data(self, run_id: str | None = None) -> dict:
        with self._capture_lock:
            return {"source": self.source, "capture_id": self.capture_id,
                    "run_id": None, "requested_run_id": run_id, "association_verified": False,
                    "data_kind": "wire_packet_capture", "calibrated": False,
                    "complete_experiment": False, "in_memory_dropped_entries": self._capture_dropped,
                    "persistent_journal": str(self.capture_path) if self.capture_path else None,
                    "entries": list(self._capture)}
