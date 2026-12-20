"""A TCP proxy in front of PostgreSQL that can sever a connection around COMMIT.

Modes:

* ``pass``: forward everything.
* ``drop_after_commit``: forward the client's COMMIT, wait until the server's
  CommandComplete for it has arrived (so the commit is durable on the server),
  then close the client socket without forwarding the acknowledgement. The
  client sees a lost connection although the transaction committed.
* ``drop_before_commit``: when the client sends COMMIT, close both sockets
  without forwarding it. The server sees the client vanish inside an open
  transaction and rolls it back.

The trigger fires once; later connections pass through unless ``refuse_after``
is set, in which case the proxy stops accepting (the database is "unreachable").
Plaintext protocol only: connect through the proxy with ``sslmode=disable``.
"""

from __future__ import annotations

import contextlib
import socket
import threading
from dataclasses import dataclass, field

_COMMIT = b"COMMIT\x00"


@dataclass
class Proxy:
    target_host: str
    target_port: int
    mode: str = "pass"
    refuse_after: bool = False
    triggered: threading.Event = field(default_factory=threading.Event)
    server_committed: threading.Event = field(default_factory=threading.Event)
    _listener: socket.socket | None = None
    _threads: list[threading.Thread] = field(default_factory=list[threading.Thread])
    _closing: bool = False

    def start(self) -> int:
        listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        listener.bind(("127.0.0.1", 0))
        listener.listen(16)
        self._listener = listener
        thread = threading.Thread(target=self._accept, daemon=True)
        thread.start()
        self._threads.append(thread)
        return int(listener.getsockname()[1])

    def stop(self) -> None:
        self._closing = True
        if self._listener is not None:
            with contextlib.suppress(OSError):
                self._listener.close()

    def _accept(self) -> None:
        assert self._listener is not None
        while not self._closing:
            try:
                client, _ = self._listener.accept()
            except OSError:
                return
            if self.refuse_after and self.triggered.is_set():
                client.close()
                self.stop()
                return
            server = socket.create_connection((self.target_host, self.target_port))
            thread = threading.Thread(target=self._pump, args=(client, server), daemon=True)
            thread.start()
            self._threads.append(thread)

    def _pump(self, client: socket.socket, server: socket.socket) -> None:
        armed = self.mode != "pass" and not self.triggered.is_set()
        awaiting_commit_ack = threading.Event()

        def server_to_client() -> None:
            seen = b""
            try:
                while data := server.recv(65536):
                    if awaiting_commit_ack.is_set():
                        seen += data
                        if b"COMMIT\x00" in seen:  # CommandComplete tag for COMMIT
                            self.server_committed.set()
                            _close(client)
                            _close(server)
                            return
                        continue
                    client.sendall(data)
            except OSError:
                pass
            finally:
                _close(client)

        backward = threading.Thread(target=server_to_client, daemon=True)
        backward.start()
        try:
            while data := client.recv(65536):
                if armed and _COMMIT in data and not self.triggered.is_set():
                    self.triggered.set()
                    if self.mode == "drop_before_commit":
                        _close(client)
                        _close(server)
                        return
                    awaiting_commit_ack.set()
                server.sendall(data)
        except OSError:
            pass
        finally:
            if not awaiting_commit_ack.is_set():
                _close(server)
            backward.join(timeout=10)
            _close(server)


def _close(sock: socket.socket) -> None:
    with contextlib.suppress(OSError):
        sock.shutdown(socket.SHUT_RDWR)
    with contextlib.suppress(OSError):
        sock.close()
