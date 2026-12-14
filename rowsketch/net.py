"""TCP transport for the sans-IO sessions (stdlib sockets, one thread per peer)."""
from __future__ import annotations

import select
import socket
import socketserver
import time

from . import wire
from .session import Client, ProtocolError, Server


def recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("peer closed connection")
        buf += chunk
    return bytes(buf)


def recv_frame(sock: socket.socket) -> bytes:
    hdr = recv_exact(sock, wire.HEADER.size)
    _, n = wire.HEADER.unpack(hdr)
    if n > wire.MAX_FRAME:
        raise ProtocolError("frame exceeds limit")
    return hdr + recv_exact(sock, n)


def serve_connection(sock: socket.socket, server: Server, timeout: float = 120.0) -> None:
    sock.settimeout(timeout)
    sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    while not server.done:
        if server.wants_to_send():
            readable, _, _ = select.select([sock], [], [], 0)
            if not readable:
                m = server.pump()
                if m is not None:
                    sock.sendall(m)
                continue
        try:
            msg = recv_frame(sock)
        except ConnectionError:
            return
        try:
            out = server.handle(msg)
        except (ProtocolError, ValueError, KeyError) as e:
            sock.sendall(wire.frame(wire.ERR, str(e).encode()[:500]))
            return
        for m in out:
            sock.sendall(m)


def run_client(client: Client, host: str, port: int, timeout: float = 120.0) -> dict:
    t0 = time.perf_counter()
    sent = recv = 0
    with socket.create_connection((host, port), timeout=timeout) as sock:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        for m in client.start():
            sock.sendall(m)
            sent += len(m)
        while not client.done:
            msg = recv_frame(sock)
            recv += len(msg)
            for m in client.handle(msg):
                sock.sendall(m)
                sent += len(m)
    return {"bytes_sent": sent, "bytes_received": recv,
            "wall_seconds": round(time.perf_counter() - t0, 3)}


def make_tcp_server(source, host: str, port: int, threaded: bool = True,
                    **server_kw) -> socketserver.TCPServer:
    """``threaded=False`` serves each session on the calling thread, so
    ``handle_request()`` returns only after the session has finished."""
    class Handler(socketserver.BaseRequestHandler):
        def handle(self):
            serve_connection(self.request, Server(source, **server_kw))

    base = socketserver.ThreadingTCPServer if threaded else socketserver.TCPServer

    class TS(base):
        allow_reuse_address = True
        daemon_threads = True

    return TS((host, port), Handler)
