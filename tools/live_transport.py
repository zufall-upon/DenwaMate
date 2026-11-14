"""Cancellable synchronous WebSocket writes shared by local and future Live IO.

Importing this module never connects, discovers a key, or starts a thread.
"""
import queue
import socket
import threading
import media_diagnostics as md


class BoundedWebSocketTransport:
    """One cancellable writer: sync websockets sendall has no write deadline."""
    def __init__(self, connection, timeout=0.5):
        self.connection, self.timeout = connection, timeout
        self.queue = queue.Queue(maxsize=8)
        self.stopped = threading.Event()
        self.in_flight = threading.Event()
        self.first_write_fault = None
        self.fault_lock = threading.Lock()
        self.thread = threading.Thread(target=self._write, daemon=True)
        self.thread.start()

    def _write(self):
        while not self.stopped.is_set():
            try:
                message, done, result = self.queue.get(timeout=0.05)
            except queue.Empty:
                continue
            try:
                self.in_flight.set()
                self.connection.send(message)
            except Exception as error:
                if not self.stopped.is_set():
                    self._record_fault('writer-failed', error)
                result.append(error)
            finally:
                self.in_flight.clear()
                done.set()

    def abort(self):
        self.stopped.set()
        try:
            self.connection.socket.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass

    def _record_fault(self, code, error=None):
        with self.fault_lock:
            if self.first_write_fault is None:
                self.first_write_fault = md.fault('live-transport', code, error)

    def send(self, message):
        if self.stopped.is_set():
            raise OSError("Live WebSocket writer stopped")
        done, result = threading.Event(), []
        try:
            self.queue.put_nowait((message, done, result))
        except queue.Full:
            self._record_fault('writer-overflow')
            self.abort()
            raise OSError("Live WebSocket writer queue overflow") from None
        if not done.wait(self.timeout):
            self._record_fault('writer-timeout', TimeoutError())
            self.abort()
            raise TimeoutError("Live WebSocket write timed out")
        if result:
            raise OSError("Live WebSocket write failed") from result[0]

    def recv(self, timeout):
        return self.connection.recv(timeout=timeout)

    def close(self):
        # Normal close happens only after the writer is idle. A timed-out send
        # has already shut down the socket, releasing sendall and the receiver.
        self.stopped.set()
        self.thread.join(timeout=1)
        if self.thread.is_alive():
            self.abort()
            self.thread.join(timeout=1)
        self.connection.close()
