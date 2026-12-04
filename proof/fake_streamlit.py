"""A stand-in `streamlit` module, enough to execute the app script headlessly.

Both the original script and the refactored one are driven through this same
stub, so any difference in their output comes from the scripts themselves.
Widgets return their stored/default value, buttons are never clicked, and
every download the script offers is captured in `downloads`.
"""
import io
import sys
import types


class RerunException(Exception):
    pass


class StopException(Exception):
    pass


class SessionState(dict):
    def __getattr__(self, k):
        try:
            return self[k]
        except KeyError:
            raise AttributeError(k)

    def __setattr__(self, k, v):
        self[k] = v

    def __delattr__(self, k):
        del self[k]


class Dummy:
    """Anything: a container, a column, a placeholder, a column config."""
    def __getattr__(self, name):
        return Dummy()

    def __call__(self, *a, **k):
        return Dummy()

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def __bool__(self):
        return False


class Upload(io.BytesIO):
    def __init__(self, data, name):
        super().__init__(data)
        self.name = name
        self.size = len(data)


class _CacheData:
    def __call__(self, fn=None, **k):
        return fn if fn is not None else (lambda f: f)

    def clear(self):
        pass


class FakeStreamlit(types.ModuleType):
    def __init__(self, secrets=None, upload=None):
        super().__init__("streamlit")
        self.session_state = SessionState()
        self.secrets = dict(secrets or {})
        self.query_params = {}
        self.upload = upload
        self.log = []          # (kind, text)
        self.downloads = []    # {"label", "data", "file_name"}
        self.sidebar = self
        self.cache_data = _CacheData()
        self.cache_resource = _CacheData()
        self.column_config = Dummy()

    # ---- text ----
    def _text(kind):
        def f(self, *a, **k):
            self.log.append((kind, " ".join(str(x) for x in a)))
            return Dummy()
        return f
    for _k in ("markdown", "caption", "error", "warning", "info", "success", "title",
               "subheader", "write", "code", "header"):
        locals()[_k] = _text(_k)
    del _k, _text

    # ---- layout ----
    def columns(self, spec, **k):
        return [Dummy() for _ in range(spec if isinstance(spec, int) else len(spec))]

    def tabs(self, labels, **k):
        return [Dummy() for _ in labels]

    # ---- widgets ----
    def _keyed(self, key, default):
        if key is None:
            return default
        if key not in self.session_state:
            self.session_state[key] = default
        return self.session_state[key]

    def file_uploader(self, label, key=None, **k):
        if key is not None:
            self.session_state[key] = self.upload
        return self.upload

    def button(self, *a, **k):
        return False

    def text_input(self, label, value="", key=None, **k):
        return self._keyed(key, value)

    def text_area(self, label, value="", key=None, **k):
        return self._keyed(key, value)

    def number_input(self, label, min_value=0, value=None, key=None, **k):
        return self._keyed(key, min_value if value is None else value)

    def selectbox(self, label, options=(), index=0, key=None, **k):
        options = list(options)
        return self._keyed(key, options[index] if options and index is not None else None)

    def radio(self, label, options=(), index=0, key=None, **k):
        options = list(options)
        return self._keyed(key, options[index] if options else None)

    def slider(self, label, min_value=0, value=None, key=None, **k):
        return self._keyed(key, min_value if value is None else value)

    def segmented_control(self, label, options=(), key=None, **k):
        options = list(options)
        return self._keyed(key, options[0] if options else None)

    def toggle(self, label, value=False, key=None, **k):
        return self._keyed(key, value)

    checkbox = toggle

    def download_button(self, label, data=None, file_name=None, mime=None, **k):
        """Captured. `data` may be bytes, str or a callable (deferred build)."""
        self.downloads.append({"label": label, "data": data, "file_name": file_name})
        return False

    # ---- control flow ----
    def rerun(self, *a, **k):
        raise RerunException()

    def stop(self):
        raise StopException()

    def connection(self, *a, **k):
        raise RuntimeError("no connections in the headless harness")

    def __getattr__(self, name):          # everything else: a no-op element
        if name.startswith("__"):
            raise AttributeError(name)
        return Dummy()


def install(secrets=None, upload=None):
    """Put the stub (and stub streamlit_gsheets) in sys.modules. Returns it."""
    st = FakeStreamlit(secrets=secrets, upload=upload)
    comp = types.ModuleType("streamlit.components")
    v1 = types.ModuleType("streamlit.components.v1")
    v1.html = lambda *a, **k: None
    comp.v1 = v1
    st.components = comp
    sys.modules["streamlit"] = st
    sys.modules["streamlit.components"] = comp
    sys.modules["streamlit.components.v1"] = v1
    gs = types.ModuleType("streamlit_gsheets")
    gs.GSheetsConnection = type("GSheetsConnection", (), {})
    sys.modules["streamlit_gsheets"] = gs
    return st


def run_script(path, st, max_runs=6):
    """Execute the script the way Streamlit does: again after every st.rerun().
    Returns the seconds each execution took (the first is the scan)."""
    import time
    src = open(path, encoding="utf-8").read()
    code = compile(src, path, "exec")
    seconds = []
    for _ in range(max_runs):
        st.downloads.clear()
        t0 = time.monotonic()
        try:
            exec(code, {"__name__": "__main__", "__file__": path})
        except RerunException:
            seconds.append(round(time.monotonic() - t0, 2))
            continue
        except StopException:
            pass
        seconds.append(round(time.monotonic() - t0, 2))
        return seconds
    raise RuntimeError("the script kept asking for a rerun")
