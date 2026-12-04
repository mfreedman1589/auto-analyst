"""Run one version of the app script headlessly on one upload and write what
it produced: the facts JSON it offers for download, every text run on the
summary deck, and the two CSV downloads.

    python proof/drive_app.py --app <app.py> --export <xlsx|csv> --cassette <dir>
        [--domain <dealer domain>] [--mc off|fake] [--mc-big-domain <domain>]
        [--secret NAME=VALUE ...] [--engine-path <repo>] --out <result.json>

The original script and the refactored one go through this same driver. The
network is replayed from the cassette; with --mc fake the MarketCheck API is
the deterministic fake. Paths to real data are arguments: nothing real is in
this file.
"""
import argparse
import hashlib
import io
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import pandas as pd


def load_page_visits(path, domain=None):
    """The 'unique page visits by URL' table from the export, as a DataFrame."""
    if path.lower().endswith(".csv"):
        df = pd.read_csv(path)
    else:
        df = None
        for name, sheet in pd.read_excel(path, sheet_name=None).items():
            cols = {str(c).strip() for c in sheet.columns}
            if {"Page Url", "Attributed Unique Visitors"} <= cols:
                df = sheet[["Page Url", "Attributed Unique Visitors"]]
                break
        if df is None:
            raise SystemExit("no sheet with Page Url + Attributed Unique Visitors in the export")
    df = df.dropna(subset=["Page Url"])
    if domain:
        from urllib.parse import urlparse
        dom = df["Page Url"].map(lambda u: urlparse(str(u)).netloc.replace("www.", "").lower())
        df = df[dom == domain.replace("www.", "").lower()]
    return df


def deck_text(pptx_bytes):
    from pptx import Presentation
    slides = []
    for slide in Presentation(io.BytesIO(pptx_bytes)).slides:
        texts = []
        for shape in slide.shapes:
            if shape.has_text_frame:
                for p in shape.text_frame.paragraphs:
                    t = "".join(r.text for r in p.runs).strip()
                    if t:
                        texts.append(t)
            if getattr(shape, "has_table", False) and shape.has_table:
                for row in shape.table.rows:
                    texts.append(" | ".join(c.text.strip() for c in row.cells))
        slides.append(texts)
    return slides


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--app", required=True)
    ap.add_argument("--export", required=True)
    ap.add_argument("--cassette", required=True)
    ap.add_argument("--domain")
    ap.add_argument("--mc", choices=["off", "fake"], default="off")
    ap.add_argument("--mc-big-domain")
    ap.add_argument("--secret", action="append", default=[])
    ap.add_argument("--engine-path")
    ap.add_argument("--month", default=None, help="YYYY-MM campaign month (default: last month)")
    ap.add_argument("--out", required=True)
    a = ap.parse_args()

    if a.engine_path:
        sys.path.insert(0, a.engine_path)
    df = load_page_visits(a.export, a.domain)
    csv_bytes = df.to_csv(index=False).encode("utf-8")

    from cassette import Cassette
    cas = Cassette(a.cassette)
    secrets = dict(s.split("=", 1) for s in a.secret)
    fake = None
    if a.mc == "fake":
        from fake_marketcheck import FakeMarketCheck
        fake = FakeMarketCheck(df["Page Url"].tolist(), big_domain=a.mc_big_domain)
        cas.handlers.append((fake.is_marketcheck, fake.handle))
        secrets.setdefault("MARKETCHECK_KEY", "fake-key-for-the-proof")
    cas.install("replay")

    import fake_streamlit
    st = fake_streamlit.install(secrets=secrets, upload=fake_streamlit.Upload(csv_bytes, "upload.csv"))
    import datetime
    if a.month:
        month = tuple(int(x) for x in a.month.split("-"))
    else:
        first = datetime.date.today().replace(day=1) - datetime.timedelta(days=1)
        month = (first.year, first.month)
    st.session_state.update({
        "password_correct": True, "_is_admin": True, "report_month_sel": month,
        "_scan_job": {"file": ("upload.csv", len(csv_bytes)), "attempts": 0},
        "_scan_partial": {},
    })
    seconds = fake_streamlit.run_script(a.app, st)

    out = {"app": os.path.basename(a.app), "rows": int(len(df)), "script_runs": len(seconds),
           "seconds": seconds, "scan_seconds": seconds[0],
           "cassette_hits": cas.hits, "cassette_misses": sorted(set(cas.misses)),
           "mc_calls": fake.calls if fake else 0,
           "messages": [t for k, t in st.log if k in ("error", "warning")],
           "facts": None, "deck": None, "csv": {}}
    for d in st.downloads:
        label, data = d["label"], d["data"]
        if "facts" in label.lower():
            out["facts"] = json.loads(data.decode("utf-8") if isinstance(data, bytes) else data)
        elif "PowerPoint" in label:
            out["deck"] = deck_text(data() if callable(data) else data)
        elif "CSV" in label:
            text = data if isinstance(data, str) else data.decode("utf-8")
            kind = "sold" if "Sold" in label else "full"
            out["csv"][kind] = {"sha1": hashlib.sha1(text.encode("utf-8")).hexdigest(),
                                "rows": text.count("\n")}
            with open(a.out.replace(".json", f".{kind}.csv"), "w", encoding="utf-8", newline="") as f:
                f.write(text)
    with open(a.out, "w", encoding="utf-8") as f:
        json.dump(out, f, indent=1)
    print(f"{out['app']}: scan {seconds[0]}s, facts={'yes' if out['facts'] else 'NO'}, "
          f"deck slides={len(out['deck'] or [])}, misses={len(out['cassette_misses'])}, "
          f"mc_calls={out['mc_calls']}")


if __name__ == "__main__":
    main()
