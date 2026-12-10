"""Native in-app Wi-Fi / LAN file transfer engine (ShareMe / Quick Transfer style).

100% native desktop-to-desktop transfer — no web browser, no HTTP, no internet:
- Automatic nearby PC discovery over local Wi-Fi / LAN via UDP broadcast beacons
- Direct native TCP socket file streaming (up to 1 GB per file, multi-file batch)
- ShareMe / Quick Transfer style Accept / Decline request handshake + optional 6-digit PIN
- Chunked 1 MB streaming with live speed (MB/s), SHA-256 integrity verification, and atomic .part writes
- Strict private LAN IP validation (refuses any public internet address)
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import secrets
import socket
import struct
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from pdf_smart_utility.core.security import (
    format_bytes,
    resolve_safe_output_path,
    sanitize_filename,
)

APP_MAGIC = "PDFSmartUtility"
PROTOCOL_VERSION = 2
MAX_LAN_TRANSFER_BYTES = 1024 * 1024 * 1024  # 1 GB per file
CHUNK_SIZE = 1024 * 1024  # 1 MB streaming chunks
MAX_HEADER_BYTES = 1024 * 1024  # 1 MB max JSON control frame
DEFAULT_LAN_PORT = 45875
DISCOVERY_PORT = 45876
PEER_STALE_SECONDS = 6.5


class LanTransferError(Exception):
    """Raised when a local Wi-Fi / LAN transfer fails or violates security limits."""


@dataclass
class DiscoveredDevice:
    """A nearby PC running PDF Smart Utility on the same Wi-Fi / LAN."""

    device_id: str
    device_name: str
    ip: str
    port: int
    require_pin: bool = False
    last_seen: float = field(default_factory=time.monotonic)


@dataclass
class IncomingFileInfo:
    """Metadata for one file offered by a sending PC."""

    name: str
    size_bytes: int
    sha256: str = ""


@dataclass
class TransferOffer:
    """Incoming file transfer request shown to the receiving user (Accept / Decline)."""

    sender_name: str
    sender_ip: str
    files: list[IncomingFileInfo]
    total_bytes: int


@dataclass
class TransferResult:
    """Outcome of a single file send or receive operation."""

    direction: str  # "send" or "receive"
    file_name: str
    size_bytes: int
    sha256: str
    elapsed_seconds: float
    saved_path: Path | None = None
    peer_ip: str = ""
    peer_name: str = ""
    success: bool = True
    error_message: str = ""


def generate_pin() -> str:
    """Generate a cryptographically random 6-digit pairing PIN."""
    return f"{secrets.randbelow(900000) + 100000:06d}"


def get_default_device_name() -> str:
    """Return a friendly local PC name for Wi-Fi discovery."""
    try:
        name = socket.gethostname().strip()
        if name:
            return name
    except OSError:
        pass
    return "PDF-Utility-PC"


def is_private_lan_host(host: str) -> bool:
    """Return True only if host is a loopback, link-local, or private RFC 1918 LAN IP."""
    cleaned = host.strip().lower()
    if cleaned in {"localhost", "127.0.0.1", "::1"}:
        return True
    try:
        ip = ipaddress.ip_address(cleaned)
        return bool(ip.is_private or ip.is_loopback or ip.is_link_local)
    except ValueError:
        return False


def get_local_lan_ips() -> list[str]:
    """Discover local Wi-Fi / LAN IPv4 addresses without transmitting any packets."""
    ips: list[str] = []

    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 80))
            primary = s.getsockname()[0]
            if primary and not primary.startswith("127.") and is_private_lan_host(primary):
                ips.append(primary)
    except OSError:
        pass

    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            addr = str(info[4][0])
            if addr and not addr.startswith("127.") and is_private_lan_host(addr) and addr not in ips:
                ips.append(addr)
    except OSError:
        pass

    if not ips:
        ips.append("127.0.0.1")
    return ips


def _get_broadcast_targets() -> list[str]:
    """Return local broadcast IPv4 addresses for UDP discovery."""
    targets = ["255.255.255.255"]
    for ip in get_local_lan_ips():
        if ip.startswith("127."):
            continue
        parts = ip.split(".")
        if len(parts) == 4:
            subnet_bcast = f"{parts[0]}.{parts[1]}.{parts[2]}.255"
            if subnet_bcast not in targets:
                targets.append(subnet_bcast)
    return targets


def compute_file_sha256(
    path: Path,
    cancel_check: Callable[[], bool] | None = None,
) -> str:
    """Compute SHA-256 hex digest in 1 MB streaming chunks."""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while True:
            if cancel_check and cancel_check():
                raise LanTransferError("Transfer cancelled by user.")
            chunk = fh.read(CHUNK_SIZE)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def _validate_lan_target(host: str, port: int) -> tuple[str, int]:
    cleaned = host.strip()
    if not is_private_lan_host(cleaned):
        raise LanTransferError(
            f"Refused target '{host}': only local Wi-Fi / LAN IP addresses "
            "(e.g. 192.168.x.x, 10.x.x.x) are allowed."
        )
    if not (1 <= int(port) <= 65535):
        raise LanTransferError("Port must be between 1 and 65535.")
    return cleaned, int(port)


def _send_json_frame(sock: socket.socket, payload: dict) -> None:
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    if len(raw) > MAX_HEADER_BYTES:
        raise LanTransferError("Control frame exceeds maximum allowed size.")
    sock.sendall(struct.pack("!I", len(raw)) + raw)


def _recv_exact(sock: socket.socket, size: int) -> bytes:
    buf = bytearray()
    while len(buf) < size:
        chunk = sock.recv(size - len(buf))
        if not chunk:
            raise LanTransferError("Connection closed unexpectedly by peer.")
        buf.extend(chunk)
    return bytes(buf)


def _recv_json_frame(sock: socket.socket) -> dict:
    length_raw = _recv_exact(sock, 4)
    (length,) = struct.unpack("!I", length_raw)
    if length <= 0 or length > MAX_HEADER_BYTES:
        raise LanTransferError("Invalid control frame size from peer.")
    body = _recv_exact(sock, length)
    try:
        data = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise LanTransferError("Malformed control message from peer.") from exc
    if not isinstance(data, dict):
        raise LanTransferError("Unexpected control message format.")
    return data


class LanDiscoveryService:
    """UDP local-network radar that discovers nearby PCs running PDF Smart Utility."""

    def __init__(
        self,
        device_name: str | None = None,
        discovery_port: int = DISCOVERY_PORT,
        on_peers_changed: Callable[[list[DiscoveredDevice]], None] | None = None,
    ) -> None:
        self.device_id = uuid.uuid4().hex[:12]
        self.device_name = (device_name or get_default_device_name()).strip() or "PDF-Utility-PC"
        self.discovery_port = discovery_port
        self.on_peers_changed = on_peers_changed

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._sock: socket.socket | None = None
        self._listen_thread: threading.Thread | None = None
        self._beacon_thread: threading.Thread | None = None

        self._announce_enabled = False
        self._announce_port = 0
        self._announce_require_pin = False
        self._scan_enabled = False
        self._peers: dict[str, DiscoveredDevice] = {}

    def start(self) -> None:
        if self._sock is not None:
            return
        self._stop_event.clear()
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        if hasattr(socket, "SO_REUSEPORT"):
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEPORT, 1)
            except OSError:
                pass
        try:
            sock.bind(("", self.discovery_port))
        except OSError:
            # Fallback to ephemeral UDP port if another instance already holds discovery_port
            sock.bind(("", 0))
        sock.settimeout(0.5)
        self._sock = sock

        self._listen_thread = threading.Thread(
            target=self._listen_loop,
            daemon=True,
            name="LanDiscoveryListener",
        )
        self._beacon_thread = threading.Thread(
            target=self._beacon_loop,
            daemon=True,
            name="LanDiscoveryBeacon",
        )
        self._listen_thread.start()
        self._beacon_thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        sock = self._sock
        self._sock = None
        if sock is not None:
            try:
                sock.close()
            except OSError:
                pass
        if self._listen_thread is not None:
            self._listen_thread.join(timeout=1.5)
            self._listen_thread = None
        if self._beacon_thread is not None:
            self._beacon_thread.join(timeout=1.5)
            self._beacon_thread = None
        with self._lock:
            self._peers.clear()

    def set_device_name(self, name: str) -> None:
        cleaned = name.strip() or get_default_device_name()
        with self._lock:
            self.device_name = cleaned

    def set_announce(self, enabled: bool, transfer_port: int = 0, require_pin: bool = False) -> None:
        with self._lock:
            self._announce_enabled = enabled
            self._announce_port = transfer_port
            self._announce_require_pin = require_pin
        if enabled:
            self._broadcast_announce()

    def set_scanning(self, enabled: bool) -> None:
        with self._lock:
            self._scan_enabled = enabled
        if enabled:
            self.trigger_scan()

    def trigger_scan(self) -> None:
        """Immediately send a UDP discovery probe to find nearby receiving PCs."""
        sock = self._sock
        if sock is None:
            return
        probe = json.dumps(
            {
                "app": APP_MAGIC,
                "proto": PROTOCOL_VERSION,
                "type": "DISCOVER",
                "device_id": self.device_id,
            }
        ).encode("utf-8")
        for target in _get_broadcast_targets():
            try:
                sock.sendto(probe, (target, self.discovery_port))
            except OSError:
                pass

    def get_peers(self) -> list[DiscoveredDevice]:
        with self._lock:
            return sorted(
                self._peers.values(),
                key=lambda d: (d.device_name.lower(), d.ip),
            )

    def _build_announce_packet(self) -> bytes | None:
        with self._lock:
            if not self._announce_enabled or self._announce_port <= 0:
                return None
            payload = {
                "app": APP_MAGIC,
                "proto": PROTOCOL_VERSION,
                "type": "ANNOUNCE",
                "device_id": self.device_id,
                "device_name": self.device_name,
                "port": self._announce_port,
                "require_pin": self._announce_require_pin,
            }
        return json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def _broadcast_announce(self) -> None:
        sock = self._sock
        if sock is None:
            return
        pkt = self._build_announce_packet()
        if pkt is None:
            return
        for target in _get_broadcast_targets():
            try:
                sock.sendto(pkt, (target, self.discovery_port))
            except OSError:
                pass

    def _emit_peers(self) -> None:
        if self.on_peers_changed:
            try:
                self.on_peers_changed(self.get_peers())
            except Exception:
                pass

    def _listen_loop(self) -> None:
        while not self._stop_event.is_set():
            sock = self._sock
            if sock is None:
                break
            try:
                raw, addr = sock.recvfrom(4096)
            except TimeoutError:
                continue
            except OSError:
                break

            sender_ip = addr[0]
            if not is_private_lan_host(sender_ip):
                continue

            try:
                msg = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError):
                continue

            if not isinstance(msg, dict) or msg.get("app") != APP_MAGIC:
                continue
            remote_id = str(msg.get("device_id", ""))
            if not remote_id or remote_id == self.device_id:
                continue

            msg_type = msg.get("type")
            if msg_type == "DISCOVER":
                pkt = self._build_announce_packet()
                if pkt is not None:
                    try:
                        sock.sendto(pkt, addr)
                    except OSError:
                        pass
            elif msg_type == "ANNOUNCE":
                port = int(msg.get("port", 0) or 0)
                if not (1 <= port <= 65535):
                    continue
                name = str(msg.get("device_name", "")).strip() or sender_ip
                req_pin = bool(msg.get("require_pin", False))
                now = time.monotonic()
                changed = False
                with self._lock:
                    prev = self._peers.get(remote_id)
                    if (
                        prev is None
                        or prev.device_name != name
                        or prev.ip != sender_ip
                        or prev.port != port
                        or prev.require_pin != req_pin
                    ):
                        changed = True
                    self._peers[remote_id] = DiscoveredDevice(
                        device_id=remote_id,
                        device_name=name,
                        ip=sender_ip,
                        port=port,
                        require_pin=req_pin,
                        last_seen=now,
                    )
                if changed:
                    self._emit_peers()

    def _beacon_loop(self) -> None:
        last_announce = 0.0
        last_scan = 0.0
        while not self._stop_event.wait(0.5):
            now = time.monotonic()

            # Prune stale peers
            pruned = False
            with self._lock:
                stale_ids = [
                    pid
                    for pid, dev in self._peers.items()
                    if (now - dev.last_seen) > PEER_STALE_SECONDS
                ]
                for pid in stale_ids:
                    del self._peers[pid]
                    pruned = True
                announce_on = self._announce_enabled
                scan_on = self._scan_enabled
            if pruned:
                self._emit_peers()

            if announce_on and (now - last_announce) >= 1.5:
                self._broadcast_announce()
                last_announce = now

            if scan_on and (now - last_scan) >= 2.5:
                self.trigger_scan()
                last_scan = now


class LanTransferReceiver:
    """Native TCP server that receives direct app-to-app file transfers (up to 1 GB per file)."""

    def __init__(
        self,
        receive_dir: Path,
        device_name: str | None = None,
        port: int = DEFAULT_LAN_PORT,
        bind_host: str = "0.0.0.0",
        require_pin: bool = False,
        pin: str | None = None,
        require_approval: bool = True,
        on_event: Callable[[str], None] | None = None,
        on_incoming_offer: Callable[[TransferOffer], bool] | None = None,
        on_progress: Callable[[int, int, str], None] | None = None,
        on_transfer_complete: Callable[[TransferResult], None] | None = None,
    ) -> None:
        self.receive_dir = Path(receive_dir)
        self.receive_dir.mkdir(parents=True, exist_ok=True)
        self.device_name = (device_name or get_default_device_name()).strip() or "PDF-Utility-PC"
        self.requested_port = port
        self.bind_host = bind_host
        self.require_pin = require_pin
        self.pin = pin or generate_pin()
        self.require_approval = require_approval
        self.on_event = on_event
        self.on_incoming_offer = on_incoming_offer
        self.on_progress = on_progress
        self.on_transfer_complete = on_transfer_complete

        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._server_sock: socket.socket | None = None
        self._accept_thread: threading.Thread | None = None
        self.actual_port: int = 0

    def set_receive_dir(self, receive_dir: Path) -> None:
        with self._lock:
            self.receive_dir = Path(receive_dir)
            self.receive_dir.mkdir(parents=True, exist_ok=True)

    def set_device_name(self, name: str) -> None:
        with self._lock:
            self.device_name = name.strip() or get_default_device_name()

    def _verify_pin(self, supplied: str) -> bool:
        return bool(supplied) and hmac.compare_digest(supplied.strip(), self.pin)

    def _emit_event(self, message: str) -> None:
        if self.on_event:
            try:
                self.on_event(message)
            except Exception:
                pass

    def _emit_progress(self, cur: int, tot: int, msg: str) -> None:
        if self.on_progress:
            try:
                self.on_progress(cur, tot, msg)
            except Exception:
                pass

    def _emit_result(self, result: TransferResult) -> None:
        if self.on_transfer_complete:
            try:
                self.on_transfer_complete(result)
            except Exception:
                pass

    def start(self) -> int:
        if self._server_sock is not None:
            return self.actual_port

        self._stop_event.clear()
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            srv.bind((self.bind_host, self.requested_port))
        except OSError:
            srv.bind((self.bind_host, 0))
        srv.listen(8)
        srv.settimeout(0.5)

        self._server_sock = srv
        self.actual_port = int(srv.getsockname()[1])
        self._accept_thread = threading.Thread(
            target=self._accept_loop,
            daemon=True,
            name="LanTransferReceiver",
        )
        self._accept_thread.start()
        self._emit_event(
            f"Ready to receive as '{self.device_name}' on port {self.actual_port}."
        )
        return self.actual_port

    def stop(self) -> None:
        self._stop_event.set()
        srv = self._server_sock
        self._server_sock = None
        if srv is not None:
            try:
                srv.close()
            except OSError:
                pass
        if self._accept_thread is not None:
            self._accept_thread.join(timeout=2.0)
            self._accept_thread = None
        self.actual_port = 0

    @property
    def is_running(self) -> bool:
        return self._server_sock is not None

    def _accept_loop(self) -> None:
        while not self._stop_event.is_set():
            srv = self._server_sock
            if srv is None:
                break
            try:
                conn, addr = srv.accept()
            except TimeoutError:
                continue
            except OSError:
                break

            peer_ip = addr[0]
            if not is_private_lan_host(peer_ip):
                try:
                    conn.close()
                except OSError:
                    pass
                continue

            worker = threading.Thread(
                target=self._handle_client,
                args=(conn, peer_ip),
                daemon=True,
                name=f"LanRecv-{peer_ip}",
            )
            worker.start()

    def _handle_client(self, conn: socket.socket, peer_ip: str) -> None:
        conn.settimeout(30.0)
        try:
            offer_msg = _recv_json_frame(conn)
            if (
                offer_msg.get("app") != APP_MAGIC
                or offer_msg.get("type") != "TRANSFER_OFFER"
            ):
                _send_json_frame(
                    conn, {"accepted": False, "reason": "Unsupported client protocol."}
                )
                return

            sender_name = str(offer_msg.get("sender_name", "")).strip() or peer_ip
            supplied_pin = str(offer_msg.get("pin", "")).strip()
            raw_files = offer_msg.get("files", [])

            if not isinstance(raw_files, list) or not raw_files:
                _send_json_frame(
                    conn, {"accepted": False, "reason": "No files were offered."}
                )
                return

            if self.require_pin and not self._verify_pin(supplied_pin):
                self._emit_event(f"Rejected connection from {sender_name} ({peer_ip}): invalid PIN.")
                _send_json_frame(
                    conn, {"accepted": False, "reason": "Invalid 6-digit PIN."}
                )
                return

            files: list[IncomingFileInfo] = []
            total_bytes = 0
            for entry in raw_files:
                if not isinstance(entry, dict):
                    _send_json_frame(
                        conn, {"accepted": False, "reason": "Invalid file list entry."}
                    )
                    return
                fname = sanitize_filename(str(entry.get("name", "received_file.bin")))
                fsize = int(entry.get("size_bytes", -1))
                fsha = str(entry.get("sha256", "")).strip().lower()
                if fsize < 0 or fsize > MAX_LAN_TRANSFER_BYTES:
                    _send_json_frame(
                        conn,
                        {
                            "accepted": False,
                            "reason": f"'{fname}' exceeds the 1 GB per-file limit.",
                        },
                    )
                    return
                files.append(IncomingFileInfo(name=fname, size_bytes=fsize, sha256=fsha))
                total_bytes += fsize

            offer = TransferOffer(
                sender_name=sender_name,
                sender_ip=peer_ip,
                files=files,
                total_bytes=total_bytes,
            )

            # ShareMe / Quick Transfer style user approval prompt
            if self.require_approval and self.on_incoming_offer is not None:
                self._emit_event(
                    f"Incoming request from {sender_name} ({peer_ip}): "
                    f"{len(files)} file(s), {format_bytes(total_bytes)}..."
                )
                accepted = bool(self.on_incoming_offer(offer))
                if not accepted:
                    self._emit_event(f"Declined transfer from {sender_name} ({peer_ip}).")
                    _send_json_frame(
                        conn,
                        {"accepted": False, "reason": "Transfer declined by receiver."},
                    )
                    return

            _send_json_frame(
                conn,
                {
                    "accepted": True,
                    "receiver_name": self.device_name,
                },
            )

            with self._lock:
                recv_dir = self.receive_dir
            recv_dir.mkdir(parents=True, exist_ok=True)

            total_received_batch = 0
            batch_start = time.perf_counter()

            for idx, finfo in enumerate(files, start=1):
                stem = Path(finfo.name).stem or "received_file"
                suffix = Path(finfo.name).suffix or ""
                dest_path = resolve_safe_output_path(recv_dir, stem, suffix)
                part_path = dest_path.with_name(
                    f".{dest_path.name}.{secrets.token_hex(4)}.part"
                )

                file_start = time.perf_counter()
                self._emit_event(
                    f"Receiving [{idx}/{len(files)}] '{dest_path.name}' "
                    f"({format_bytes(finfo.size_bytes)}) from {sender_name}..."
                )

                hasher = hashlib.sha256()
                remaining = finfo.size_bytes
                received = 0
                try:
                    with part_path.open("wb") as out_fh:
                        while remaining > 0:
                            if self._stop_event.is_set():
                                raise LanTransferError("Receiver stopped during transfer.")
                            chunk = conn.recv(min(CHUNK_SIZE, remaining))
                            if not chunk:
                                raise LanTransferError("Sender disconnected before file completed.")
                            out_fh.write(chunk)
                            hasher.update(chunk)
                            got = len(chunk)
                            received += got
                            remaining -= got
                            total_received_batch += got

                            elapsed_b = max(0.05, time.perf_counter() - batch_start)
                            speed_mb = (total_received_batch / (1024 * 1024)) / elapsed_b
                            self._emit_progress(
                                total_received_batch,
                                max(total_bytes, 1),
                                f"Receiving [{idx}/{len(files)}] {dest_path.name} — "
                                f"{format_bytes(total_received_batch)} / {format_bytes(total_bytes)} "
                                f"({speed_mb:.1f} MB/s)",
                            )

                    digest = hasher.hexdigest()
                    if finfo.sha256 and finfo.sha256 != digest.lower():
                        raise LanTransferError("SHA-256 integrity mismatch; file discarded.")

                    part_path.replace(dest_path)
                    elapsed = time.perf_counter() - file_start
                    speed_mb = (received / (1024 * 1024)) / max(0.05, elapsed)
                    self._emit_event(
                        f"Received '{dest_path.name}' ({format_bytes(received)}) "
                        f"from {sender_name} in {elapsed:.1f}s ({speed_mb:.1f} MB/s)."
                    )
                    self._emit_result(
                        TransferResult(
                            direction="receive",
                            file_name=dest_path.name,
                            size_bytes=received,
                            sha256=digest,
                            elapsed_seconds=elapsed,
                            saved_path=dest_path,
                            peer_ip=peer_ip,
                            peer_name=sender_name,
                            success=True,
                        )
                    )
                    _send_json_frame(
                        conn,
                        {
                            "status": "ok",
                            "saved_name": dest_path.name,
                            "sha256": digest,
                        },
                    )
                except Exception as exc:
                    try:
                        part_path.unlink(missing_ok=True)
                    except OSError:
                        pass
                    self._emit_event(f"Receive failed for '{finfo.name}' from {sender_name}: {exc}")
                    try:
                        _send_json_frame(conn, {"status": "error", "reason": str(exc)})
                    except OSError:
                        pass
                    return

            self._emit_progress(
                max(total_bytes, 1),
                max(total_bytes, 1),
                f"Received {len(files)} file(s) from {sender_name} successfully.",
            )
        except Exception as exc:
            self._emit_event(f"Transfer error with {peer_ip}: {exc}")
        finally:
            try:
                conn.close()
            except OSError:
                pass


def send_files_to_peer(
    host: str,
    port: int,
    file_paths: list[Path],
    sender_name: str | None = None,
    pin: str = "",
    progress_callback: Callable[[int, int, str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
    timeout: float = 30.0,
) -> list[TransferResult]:
    """Directly stream one or more files (up to 1 GB each) to a nearby PC over native TCP."""
    target_host, target_port = _validate_lan_target(host, port)
    if not file_paths:
        raise LanTransferError("Please select at least one file to send.")

    local_name = (sender_name or get_default_device_name()).strip() or "PDF-Utility-PC"

    # Validate files and compute SHA-256 digests before sending offer
    prepared: list[tuple[Path, int, str]] = []
    total_bytes = 0
    for idx, raw_p in enumerate(file_paths, start=1):
        p = Path(raw_p)
        if not p.is_file():
            raise LanTransferError(f"File not found: {p}")
        sz = p.stat().st_size
        if sz > MAX_LAN_TRANSFER_BYTES:
            raise LanTransferError(
                f"'{p.name}' ({format_bytes(sz)}) exceeds the 1 GB per-file limit."
            )
        if progress_callback:
            progress_callback(
                0,
                1,
                f"Preparing [{idx}/{len(file_paths)}] {p.name} (computing SHA-256)...",
            )
        digest = compute_file_sha256(p, cancel_check=cancel_check)
        prepared.append((p, sz, digest))
        total_bytes += sz

    if progress_callback:
        progress_callback(0, max(total_bytes, 1), f"Connecting to {target_host}:{target_port}...")

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(timeout)
    try:
        try:
            sock.connect((target_host, target_port))
        except OSError as exc:
            raise LanTransferError(
                f"Could not connect to {target_host}:{target_port}. "
                f"Make sure the other PC has Receive mode turned ON ({exc})."
            ) from exc

        offer_payload = {
            "app": APP_MAGIC,
            "proto": PROTOCOL_VERSION,
            "type": "TRANSFER_OFFER",
            "sender_name": local_name,
            "pin": pin.strip(),
            "total_bytes": total_bytes,
            "files": [
                {"name": p.name, "size_bytes": sz, "sha256": digest}
                for p, sz, digest in prepared
            ],
        }
        _send_json_frame(sock, offer_payload)

        if progress_callback:
            progress_callback(
                0,
                max(total_bytes, 1),
                f"Waiting for {target_host} to accept {len(prepared)} file(s)...",
            )

        # Give receiver up to 65 seconds to click Accept / Decline
        sock.settimeout(65.0)
        resp = _recv_json_frame(sock)
        if not resp.get("accepted"):
            reason = str(resp.get("reason", "Transfer was declined by receiver."))
            raise LanTransferError(reason)

        receiver_name = str(resp.get("receiver_name", target_host))
        sock.settimeout(timeout)

        results: list[TransferResult] = []
        sent_total = 0
        batch_start = time.perf_counter()

        for idx, (src_path, fsize, digest) in enumerate(prepared, start=1):
            file_start = time.perf_counter()
            with src_path.open("rb") as fh:
                while True:
                    if cancel_check and cancel_check():
                        raise LanTransferError("Transfer cancelled by user.")
                    chunk = fh.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    sock.sendall(chunk)
                    sent_total += len(chunk)
                    if progress_callback:
                        elapsed_b = max(0.05, time.perf_counter() - batch_start)
                        speed_mb = (sent_total / (1024 * 1024)) / elapsed_b
                        progress_callback(
                            sent_total,
                            max(total_bytes, 1),
                            f"Sending [{idx}/{len(prepared)}] {src_path.name} — "
                            f"{format_bytes(sent_total)} / {format_bytes(total_bytes)} "
                            f"({speed_mb:.1f} MB/s)",
                        )

            ack = _recv_json_frame(sock)
            if ack.get("status") != "ok":
                raise LanTransferError(
                    str(ack.get("reason", f"Receiver failed to save '{src_path.name}'."))
                )

            elapsed = time.perf_counter() - file_start
            results.append(
                TransferResult(
                    direction="send",
                    file_name=src_path.name,
                    size_bytes=fsize,
                    sha256=digest,
                    elapsed_seconds=elapsed,
                    saved_path=src_path,
                    peer_ip=target_host,
                    peer_name=receiver_name,
                    success=True,
                )
            )

        return results
    finally:
        try:
            sock.close()
        except OSError:
            pass
