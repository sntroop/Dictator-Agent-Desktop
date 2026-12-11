import time

from .jsonstore import JsonStore

WINDOW = 30 * 24 * 3600


class NavigationHistory:
    """Opt-in history of screens opened in Dictator, without message bodies."""
    def __init__(self, path):
        self.store = JsonStore(path)
        state = self.store.value
        if state.get("visits") and state["visits"][0]["at"] < time.time() - WINDOW:
            self.store.update(lambda d: {**d, "visits": self.recent()})

    @property
    def enabled(self):
        return bool(self.store.value.get("enabled"))

    def enable(self, on):
        self.store.update(lambda d: {"enabled": bool(on), "visits": self.recent() if on else []})

    def recent(self):
        return [v for v in self.store.value.get("visits", []) if v["at"] >= time.time() - WINDOW]

    def add(self, kind, key):
        if not self.enabled or not key or key.startswith("temp-"):
            return
        now = time.time()
        def append(data):
            visits = [v for v in data.get("visits", []) if v["at"] >= now - WINDOW]
            if visits and visits[-1]["kind"] == kind and visits[-1]["key"] == key and now - visits[-1]["at"] < 3:
                return data
            return {**data, "visits": [*visits[-9999:], {"kind": kind, "key": key, "at": now}]}
        self.store.update(append)

    def forget(self, chat):
        if self.enabled:
            self.store.update(lambda d: {**d, "visits": [v for v in self.recent() if v["key"] != chat]})
