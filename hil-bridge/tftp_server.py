from __future__ import annotations

import asyncio
import struct
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

OP_RRQ = 1
OP_WRQ = 2
OP_DATA = 3
OP_ACK = 4
OP_ERROR = 5
OP_OACK = 6

ERR_NOT_DEFINED = 0
ERR_FILE_NOT_FOUND = 1
ERR_ACCESS_VIOLATION = 2
ERR_ILLEGAL_OP = 4

DEFAULT_BLKSIZE = 512
MAX_BLKSIZE = 1468
MIN_BLKSIZE = 8


@dataclass
class _TransferSession:
    filename: str
    data: bytes
    blksize: int = DEFAULT_BLKSIZE
    next_block: int = 1
    offset: int = 0
    finished: bool = False
    last_packet: bytes = b""
    retries: int = 0


@dataclass
class TftpStats:
    requests: int = 0
    completed_files: list[str] = field(default_factory=list)
    bytes_sent: int = 0
    last_client: str | None = None


class ReadOnlyTftpProtocol(asyncio.DatagramProtocol):
    """Minimal RFC 1350 + RFC 2347/2348/2349 read-only TFTP server for RAM-only U-Boot booting."""

    def __init__(
        self,
        allowed_files: dict[str, Path],
        *,
        on_event: Callable[[str], None] | None = None,
    ) -> None:
        self.allowed_files = {name.lstrip("/"): path for name, path in allowed_files.items()}
        self.on_event = on_event
        self.transport: asyncio.DatagramTransport | None = None
        self.sessions: dict[tuple[str, int], _TransferSession] = {}
        self.stats = TftpStats()

    def _emit(self, msg: str) -> None:
        if self.on_event is not None:
            self.on_event(msg)

    def connection_made(self, transport: asyncio.BaseTransport) -> None:
        self.transport = transport  # type: ignore[assignment]

    def _send_error(self, addr: tuple[str, int], code: int, message: str) -> None:
        if self.transport is None:
            return
        pkt = struct.pack("!HH", OP_ERROR, code) + message.encode("ascii", errors="replace") + b"\x00"
        self.transport.sendto(pkt, addr)

    def _send_next_block(self, addr: tuple[str, int], sess: _TransferSession) -> None:
        if self.transport is None:
            return
        chunk = sess.data[sess.offset : sess.offset + sess.blksize]
        block_num = sess.next_block & 0xFFFF
        pkt = struct.pack("!HH", OP_DATA, block_num) + chunk
        sess.last_packet = pkt
        self.transport.sendto(pkt, addr)
        self.stats.bytes_sent += len(chunk)
        if len(chunk) < sess.blksize:
            sess.finished = True

    def datagram_received(self, data: bytes, addr: tuple[str, int]) -> None:
        if len(data) < 2:
            return
        opcode = struct.unpack("!H", data[:2])[0]

        if opcode == OP_WRQ:
            self._emit(f"[tftp] Blocked write request (WRQ) from {addr[0]}:{addr[1]}")
            self._send_error(addr, ERR_ACCESS_VIOLATION, "Read-only TFTP server")
            return

        if opcode == OP_RRQ:
            self._handle_rrq(data[2:], addr)
            return

        if opcode == OP_ACK:
            if len(data) < 4:
                return
            ack_block = struct.unpack("!H", data[2:4])[0]
            self._handle_ack(ack_block, addr)
            return

        if opcode == OP_ERROR:
            self.sessions.pop(addr, None)
            return

        self._send_error(addr, ERR_ILLEGAL_OP, "Unsupported TFTP opcode")

    def _handle_rrq(self, payload: bytes, addr: tuple[str, int]) -> None:
        parts = payload.split(b"\x00")
        if len(parts) < 2:
            self._send_error(addr, ERR_ILLEGAL_OP, "Malformed RRQ")
            return

        raw_name = parts[0].decode("utf-8", errors="replace").lstrip("/")
        mode = parts[1].decode("ascii", errors="replace").lower()
        if mode not in ("octet", "netascii"):
            self._send_error(addr, ERR_ILLEGAL_OP, f"Unsupported transfer mode: {mode}")
            return

        file_path = self.allowed_files.get(raw_name)
        if file_path is None or not file_path.is_file():
            self._emit(f"[tftp] File not found for {addr[0]}: {raw_name}")
            self._send_error(addr, ERR_FILE_NOT_FOUND, f"File not found: {raw_name}")
            return

        file_bytes = file_path.read_bytes()
        # Parse optional RFC 2347 options (blksize, tsize)
        blksize = DEFAULT_BLKSIZE
        oack_pairs: list[tuple[str, str]] = []
        opt_tokens = [p.decode("ascii", errors="replace").lower() for p in parts[2:] if p]
        idx = 0
        while idx + 1 < len(opt_tokens):
            opt_name = opt_tokens[idx]
            opt_val = opt_tokens[idx + 1]
            idx += 2
            if opt_name == "blksize":
                try:
                    req_size = int(opt_val)
                    blksize = max(MIN_BLKSIZE, min(MAX_BLKSIZE, req_size))
                    oack_pairs.append(("blksize", str(blksize)))
                except ValueError:
                    pass
            elif opt_name == "tsize":
                oack_pairs.append(("tsize", str(len(file_bytes))))

        sess = _TransferSession(filename=raw_name, data=file_bytes, blksize=blksize)
        self.sessions[addr] = sess
        self.stats.requests += 1
        self.stats.last_client = addr[0]
        self._emit(
            f"[tftp] Serving '{raw_name}' ({len(file_bytes)} bytes, blksize={blksize}) to {addr[0]}:{addr[1]}"
        )

        if oack_pairs and self.transport is not None:
            oack_body = b"".join(
                k.encode("ascii") + b"\x00" + v.encode("ascii") + b"\x00" for k, v in oack_pairs
            )
            pkt = struct.pack("!H", OP_OACK) + oack_body
            sess.last_packet = pkt
            self.transport.sendto(pkt, addr)
        else:
            self._send_next_block(addr, sess)

    def _handle_ack(self, ack_block: int, addr: tuple[str, int]) -> None:
        sess = self.sessions.get(addr)
        if sess is None:
            return

        # ACK 0 acknowledges OACK -> start sending block 1
        if ack_block == 0 and sess.offset == 0 and sess.next_block == 1:
            self._send_next_block(addr, sess)
            return

        expected = sess.next_block & 0xFFFF
        if ack_block == expected:
            if sess.finished:
                self.stats.completed_files.append(sess.filename)
                self._emit(f"[tftp] Completed transfer of '{sess.filename}' to {addr[0]}:{addr[1]}")
                self.sessions.pop(addr, None)
                return
            sess.offset += sess.blksize
            sess.next_block = (sess.next_block + 1) & 0xFFFF
            if sess.next_block == 0:
                # RFC wrap-around for > 65535 blocks
                sess.next_block = 0
            self._send_next_block(addr, sess)
        elif sess.last_packet and self.transport is not None and sess.retries < 8:
            sess.retries += 1
            self.transport.sendto(sess.last_packet, addr)


class EmbeddedTftpServer:
    """Async UDP read-only TFTP server bound for the lifetime of a single HIL run."""

    def __init__(
        self,
        bind_ip: str,
        allowed_files: dict[str, Path],
        *,
        port: int = 69,
        on_event: Callable[[str], None] | None = None,
    ) -> None:
        self.bind_ip = bind_ip
        self.port = port
        self.allowed_files = allowed_files
        self.on_event = on_event
        self.transport: asyncio.DatagramTransport | None = None
        self.protocol: ReadOnlyTftpProtocol | None = None
        self.bound_port: int = port

    async def start(self) -> None:
        loop = asyncio.get_running_loop()
        transport, protocol = await loop.create_datagram_endpoint(
            lambda: ReadOnlyTftpProtocol(self.allowed_files, on_event=self.on_event),
            local_addr=(self.bind_ip, self.port),
        )
        self.transport = transport  # type: ignore[assignment]
        self.protocol = protocol  # type: ignore[assignment]
        sockname = transport.get_extra_info("sockname")
        if isinstance(sockname, tuple) and len(sockname) >= 2:
            self.bound_port = int(sockname[1])

    def close(self) -> None:
        if self.transport is not None:
            self.transport.close()
            self.transport = None
