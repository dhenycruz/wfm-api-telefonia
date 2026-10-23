import time
from threading import Lock

class SimpleCache:
    def __init__(self):
        self._cache = {}
        self._lock = Lock()

    def get(self, key):
        with self._lock:
            if key in self._cache:
                val, expires = self._cache[key]
                if time.time() < expires:
                    return val
                else:
                    del self._cache[key]
            return None

    def set(self, key, value, ttl_seconds):
        with self._lock:
            self._cache[key] = (value, time.time() + ttl_seconds)

# Global cache instance
simple_cache = SimpleCache()
