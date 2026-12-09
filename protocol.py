"""Fixed-length TCP experiment frames; no per-message disk I/O."""
import hashlib
import json
import socket
import struct
import time

HEADER = struct.Struct('!4s16sQI')
ACK = struct.Struct('!4s16sQqq32s')
MAX_SIZE = 1024 * 1024
VERSION = 1


def recv_exact(sock, size, timeout):
    deadline = time.monotonic() + timeout
    chunks = bytearray()
    while len(chunks) < size:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError('message receive deadline exceeded')
        sock.settimeout(remaining)
        part = sock.recv(size - len(chunks))
        if not part:
            raise ConnectionError('peer closed before complete message')
        chunks.extend(part)
    return bytes(chunks)


def send_json(sock, value, timeout):
    raw = json.dumps(value, ensure_ascii=False).encode()
    if len(raw) > 16 * MAX_SIZE:
        raise ValueError('metadata too large')
    sock.settimeout(timeout)
    sock.sendall(struct.pack('!I', len(raw)) + raw)


def recv_json(sock, timeout):
    length = struct.unpack('!I', recv_exact(sock, 4, timeout))[0]
    if length > 16 * MAX_SIZE:
        raise ValueError('metadata too large')
    return json.loads(recv_exact(sock, length, timeout))


def connect(host, port, timeout, nodelay=True):
    sock = socket.create_connection((host, port), timeout)
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, int(nodelay))
    return sock


def frame(run_bytes, sequence, size):
    if not HEADER.size <= size <= MAX_SIZE:
        raise ValueError('invalid message size')
    return HEADER.pack(b'MEAS', run_bytes, sequence, size) + bytes(size - HEADER.size)


def receive_frame(sock, timeout):
    head = recv_exact(sock, HEADER.size, timeout)
    magic, run_id, seq, length = HEADER.unpack(head)
    if magic == b'END!' and length == HEADER.size:
        return magic, run_id, seq, head, time.time_ns()
    if magic != b'MEAS' or not HEADER.size <= length <= MAX_SIZE:
        raise ValueError('invalid frame')
    body = recv_exact(sock, length - HEADER.size, timeout)
    received_ns = time.time_ns()  # Before parsing, hashing, logging or responding.
    return magic, run_id, seq, head + body, received_ns


def digest(data):
    return hashlib.sha256(data).digest()
