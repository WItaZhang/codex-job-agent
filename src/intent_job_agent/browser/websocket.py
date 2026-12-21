"""Bounded WebSocket frames for browser metadata probes."""

import os
import socket
import struct

MAX_MESSAGE = 32 * 2**20


def send(sock: socket.socket, payload: bytes) -> None:
    """One masked text frame (a client must mask, RFC 6455 5.3)."""
    mask, size = os.urandom(4), len(payload)
    if size < 126:
        length = bytes([0x80 | size])
    elif size < 2**16:
        length = bytes([0x80 | 126]) + struct.pack(">H", size)
    else:
        length = bytes([0x80 | 127]) + struct.pack(">Q", size)
    sock.sendall(bytes([0x81]) + length + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))


def receive(reader) -> bytes:
    """One whole message: its frames joined (text, then continuations); pings and pongs skipped."""
    parts, total = [], 0
    while True:
        head = reader.read(2)
        if len(head) < 2:
            raise ConnectionError("the websocket closed")
        fin, opcode, size = head[0] & 0x80, head[0] & 0x0F, head[1] & 0x7F
        if size == 126:
            size = struct.unpack(">H", reader.read(2))[0]
        elif size == 127:
            size = struct.unpack(">Q", reader.read(8))[0]
        mask = reader.read(4) if head[1] & 0x80 else b""
        total += size
        if total > MAX_MESSAGE:
            raise ConnectionError("the websocket message is too large")
        payload = reader.read(size)
        if mask:
            payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        if opcode == 0x8:
            raise ConnectionError("the websocket closed")
        if opcode in (0x9, 0xA):
            continue
        parts.append(payload)
        if fin:
            return b"".join(parts)
