"""One synthetic Windows process and a WSL loopback server; no phone or AI."""
import json
import struct
import subprocess
import sys
import threading
import time

from websockets.sync.server import serve
from phone_peer import PhonePeer
from worker_link import OwnedWorker


def main(exe):
    binding = {"call_record_id": "synthetic", "connection_generation": 3}
    # No WebSocket is listening at this port. A premature attach fails.
    skipped=PhonePeer(1,binding,lambda: True)
    with subprocess.Popen([exe,"not-admitted"],stdin=subprocess.PIPE,stdout=subprocess.PIPE,bufsize=0) as unused:
        owner=OwnedWorker(unused)
        owner.run(skipped,time.monotonic()+5)
        assert owner.exit_confirmed and owner.outcome=="not-admitted" and not skipped.used
    class WaitingOnly:
        def __init__(self): self.waiting = self.attached = self.closed = False
        def live(self): pass
        def idle_route_observed(self): self.waiting = True
        def attach(self): self.attached = True; raise AssertionError("unexpected admission")
        def close(self): self.closed = True
    waiting=WaitingOnly()
    with subprocess.Popen([exe,"not-admitted-cannot"],stdin=subprocess.PIPE,stdout=subprocess.PIPE,bufsize=0) as unused:
        owner=OwnedWorker(unused)
        owner.run(waiting,time.monotonic()+5)
        assert owner.exit_confirmed and owner.completed and owner.outcome=="not-admitted"
        assert waiting.waiting and waiting.closed and not waiting.attached
    print("idle Cannot: private pipe stays waiting; skipped call does not attach")
    finished = threading.Event()
    def handle(ws):
        assert ws.request.path == "/external-caller"
        assert json.loads(ws.recv(timeout=2)) == {"type": "external-pcm", **binding}
        ws.send(json.dumps({"type": "ready", "rate": 8000, "frame_samples": 160}))
        assert json.loads(ws.recv(timeout=2)) == {"type": "duplex-ready"}
        for _ in range(8):
            payload = ws.recv(timeout=2)
            assert len(payload) == 328 and any(payload[8:])
            assert 0 <= time.monotonic()-struct.unpack("!d",payload[:8])[0] <= .2
            ws.send(struct.pack("!d",time.monotonic())+struct.pack("<160h",*([1700]*160)))
        ws.send('{"type":"stopped"}')
        finished.set()
    with serve(handle,"127.0.0.1",0,compression=None) as server:
        server_thread=threading.Thread(target=server.serve_forever)
        server_thread.start()
        worker=None
        try:
            peer=PhonePeer(server.socket.getsockname()[1],binding,lambda: True)
            worker=subprocess.Popen([exe,"exchange"],stdin=subprocess.PIPE,stdout=subprocess.PIPE,bufsize=0)
            owned=OwnedWorker(worker)
            owned.run(peer,time.monotonic()+6)
            if not owned.exit_confirmed or not owned.completed or not finished.is_set():
                raise RuntimeError("worker roundtrip unconfirmed")
        finally:
            if worker:
                worker.stdin.close()
                worker.stdout.close()
                if worker.poll() is None:
                    worker.wait(timeout=4)
            server.shutdown()
            server_thread.join(3)
    print("one Windows process: capture, WSL reply, playback, stop and exit passed")


if __name__=="__main__":
    main(sys.argv[1])
