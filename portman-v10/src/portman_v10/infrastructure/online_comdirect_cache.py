from copy import deepcopy
import threading
import time


class MemoryCache:
    def __init__(self, ttl=300, capacity=32, *, clock=time.monotonic):
        self.ttl, self.capacity, self.clock = ttl, capacity, clock
        self.entries = {}
        self.lock = threading.Lock()
        self._timer = None

    def _schedule(self):
        if self._timer:
            self._timer.cancel()
            self._timer = None
        if self.entries and self.clock is time.monotonic:
            delay = max(.01,min(entry[0] for entry in self.entries.values())-self.clock())
            self._timer = threading.Timer(delay,self.prune)
            self._timer.daemon = True
            self._timer.start()

    def prune(self):
        with self.lock:
            now = self.clock()
            self.entries = {key:value for key,value in self.entries.items() if value[0] > now}
            self._schedule()

    def get(self, key):
        with self.lock:
            entry = self.entries.get(key)
            if entry is None:
                return None
            expires, value = entry
            if self.clock() >= expires:
                del self.entries[key]
                return None
            return deepcopy(value)

    def put(self, key, value, *, acquired_at=None):
        with self.lock:
            now = self.clock()
            self.entries = {k: v for k, v in self.entries.items() if v[0] > now and k != key}
            while len(self.entries) >= self.capacity:
                del self.entries[next(iter(self.entries))]
            expires = (now if acquired_at is None else acquired_at) + self.ttl
            if expires > now:
                self.entries[key] = (expires, deepcopy(value))
            self._schedule()

    def clear(self):
        with self.lock:
            self.entries.clear()
            self._schedule()

    def discard(self, key):
        with self.lock:
            self.entries.pop(key, None)
            self._schedule()


FETCH_CACHE = MemoryCache()
