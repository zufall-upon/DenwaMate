"""In-memory reception permission. An arm is not a paid-call admission."""
from threading import RLock


class Standby:
    def __init__(self):
        self.lock = RLock()
        self.epoch = 0
        self.enabled = False
        self.pending = None
        self.claimed = False

    def arm(self, *, audio, charges):
        with self.lock:
            if self.enabled or self.pending is not None or audio is not True or charges is not True:
                raise ValueError("phone standby unavailable")
            self.epoch += 1
            self.enabled = True
            return self.epoch

    def bind(self, epoch, binding):
        with self.lock:
            record, generation = binding["call_record_id"], binding["connection_generation"]
            if (not self.enabled or self.epoch != epoch or self.pending is not None or
                    not isinstance(record, str) or not record or type(generation) is not int or generation < 0):
                raise ValueError("phone call binding unavailable")
            # Even if a higher layer repeats a record id, a late event holding
            # the old object must never operate on the later call.
            self.pending = object()
            self.claimed = False
            return self.pending

    def current(self, epoch, call):
        with self.lock:
            return self.enabled and epoch == self.epoch and call is not None and self.pending is call

    def accept(self, epoch, call):
        with self.lock:
            if not self.current(epoch, call) or self.claimed:
                raise ValueError("phone call admission unavailable")
            self.claimed = True

    def stop(self):
        with self.lock:
            self.enabled = False

    def release(self, call, *, resources_released, saved, phone_ended):
        with self.lock:
            if call is None or self.pending is not call:
                raise ValueError("stale phone completion")
            if resources_released is not True or (self.claimed and
                                                  (saved is not True or phone_ended is not True)):
                self.enabled = False
                return False   # Preserve uncertain ownership, never rearm it.
            self.pending = None
            self.claimed = False
            return True
