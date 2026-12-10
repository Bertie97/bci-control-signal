"""Read physical X11 key state on the Tk thread to repair missed releases."""
import ctypes
import ctypes.util


class X11Keys:
    def __init__(self):
        self.lib = ctypes.CDLL(ctypes.util.find_library('X11') or 'libX11.so.6')
        self.lib.XOpenDisplay.argtypes = [ctypes.c_char_p]
        self.lib.XOpenDisplay.restype = ctypes.c_void_p
        self.lib.XQueryKeymap.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_char)]
        self.lib.XCloseDisplay.argtypes = [ctypes.c_void_p]
        self.display = self.lib.XOpenDisplay(None)
        if not self.display:
            raise RuntimeError('Cannot open X11 display for keyboard release monitoring')

    def down(self):
        bitmap = ctypes.create_string_buffer(32)
        self.lib.XQueryKeymap(self.display, bitmap)
        data = bitmap.raw
        return {code for code in range(256) if data[code // 8] & (1 << (code % 8))}

    def close(self):
        if self.display:
            self.lib.XCloseDisplay(self.display)
            self.display = None


class PhysicalKeyGuard:
    def __init__(self, state, publish, reader, missing_grace=2):
        self.state, self.publish, self.reader = state, publish, reader
        self.codes = {}
        # XQueryKeymap can briefly observe a stale/partial bitmap while Tk is
        # handling autorepeat. Require two consecutive misses before turning
        # a held movement key into a stop event.
        self.missing_grace = max(1, int(missing_grace))
        self._missing = {}

    def press(self, key, code):
        if code not in self.reader.down():
            return  # Discard queued KeyPress events after the physical release.
        key = self.state.normalize_key(key)
        self.codes[code] = key
        self._missing.pop(code, None)
        event = self.state.key_down(key)
        if event is not None:
            self.publish(event)

    def reconcile(self):
        down = self.reader.down()
        for code, key in tuple(self.codes.items()):
            if code not in down:
                misses = self._missing.get(code, 0) + 1
                if misses < self.missing_grace:
                    self._missing[code] = misses
                    continue
                self.codes.pop(code)
                self._missing.pop(code, None)
                event = self.state.key_up(key)
                if event is not None:
                    self.publish(event)
            else:
                self._missing.pop(code, None)
