"""Record every HTTP response once, then replay it with no network.

Works by replacing requests.adapters.HTTPAdapter.send, so it sees each hop of
a redirect chain and applies to any Session either version of the app builds.
A cassette is a folder: index.json plus one gzipped body per response. It holds
real pages, so it lives OUTSIDE the repo and is never committed.
"""
import gzip
import hashlib
import io
import json
import os
import threading

import requests
from requests.adapters import HTTPAdapter
from requests.structures import CaseInsensitiveDict
from requests.utils import get_encoding_from_headers

_REAL_SEND = HTTPAdapter.send
_KEEP_HEADERS = ("content-type", "location")


def _key(request):
    return f"{request.method} {request.url}"


class Cassette:
    def __init__(self, folder):
        self.folder = folder
        self.lock = threading.Lock()
        self.index = {}
        self.misses = []
        self.hits = 0
        self.new = 0
        self.handlers = []        # [(predicate(request), handler(request) -> Response)]
        p = os.path.join(folder, "index.json")
        if os.path.exists(p):
            with open(p, encoding="utf-8") as f:
                self.index = json.load(f)

    def save(self):
        os.makedirs(self.folder, exist_ok=True)
        with self.lock:
            tmp = os.path.join(self.folder, "index.json.tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.index, f)
            os.replace(tmp, os.path.join(self.folder, "index.json"))

    # ---- record ----
    def _store(self, request, response=None, exc=None):
        key = _key(request)
        entry = {"url": request.url}
        if exc is not None:
            entry["exc"] = type(exc).__name__
        else:
            body = response.content or b""
            name = hashlib.sha1(key.encode("utf-8")).hexdigest() + ".gz"
            os.makedirs(self.folder, exist_ok=True)
            with gzip.open(os.path.join(self.folder, name), "wb", compresslevel=6) as f:
                f.write(body)
            entry.update(status=response.status_code, reason=response.reason, body=name,
                         headers={k: v for k, v in response.headers.items()
                                  if k.lower() in _KEEP_HEADERS})
        with self.lock:
            if key not in self.index:          # first answer wins
                self.index[key] = entry
                self.new += 1

    # ---- replay ----
    def _build(self, request, entry):
        if "exc" in entry:
            cls = getattr(requests.exceptions, entry["exc"], requests.exceptions.ConnectionError)
            raise cls(f"recorded {entry['exc']}", request=request)
        r = requests.Response()
        r.status_code = entry["status"]
        r.reason = entry.get("reason")
        r.headers = CaseInsensitiveDict(entry.get("headers") or {})
        r.url = request.url
        r.request = request
        r.encoding = get_encoding_from_headers(r.headers)
        with gzip.open(os.path.join(self.folder, entry["body"]), "rb") as f:
            r._content = f.read()
        r._content_consumed = True
        r.raw = io.BytesIO()
        return r

    def install(self, mode):
        """mode: 'record' (live network, responses saved) or 'replay' (no network:
        an unrecorded request raises ConnectionError and is listed in .misses)."""
        cassette = self

        def send(adapter, request, **kw):
            for pred, handler in cassette.handlers:
                if pred(request):
                    return handler(request)
            key = _key(request)
            entry = cassette.index.get(key)
            if entry is not None:
                with cassette.lock:
                    cassette.hits += 1
                return cassette._build(request, entry)
            if mode == "replay":
                with cassette.lock:
                    cassette.misses.append(key)
                raise requests.exceptions.ConnectionError("not in cassette", request=request)
            try:
                response = _REAL_SEND(adapter, request, **kw)
            except Exception as e:
                cassette._store(request, exc=e)
                raise
            cassette._store(request, response=response)
            return response

        HTTPAdapter.send = send


def json_response(request, payload, status=200):
    r = requests.Response()
    r.status_code = status
    r.headers = CaseInsensitiveDict({"content-type": "application/json"})
    r.url = request.url
    r.request = request
    r.encoding = "utf-8"
    r._content = json.dumps(payload).encode("utf-8")
    r._content_consumed = True
    r.raw = io.BytesIO()
    return r
