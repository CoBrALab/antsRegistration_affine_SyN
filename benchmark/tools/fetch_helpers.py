#!/usr/bin/env python3
"""Checksum-verified downloads for the registration benchmark cohort.

Standard library only. Subcommands:

  zenodo   <record_id> <dest_dir> [--only NAME ...] [--match REGEX]
      Download files of a Zenodo record, verifying the md5 the API reports.
  dataverse <persistent_id> <dest_dir> [--only NAME ...]
      Download files of a Harvard Dataverse dataset, verifying md5.
  url      <url> <dest_file> [--sha256 HEX | --md5 HEX]
      Download a single URL (resumable), optionally verifying a checksum.

Every download appends a line to <dest_dir>/PROVENANCE.tsv with the source,
version information, checksum and retrieval date.
"""
import argparse
import datetime
import hashlib
import json
import os
import re
import shutil
import sys
import urllib.request

UA = {"User-Agent": "antsreg-benchmark-fetch/1.0"}


def _hash(path, algo):
    h = hashlib.new(algo)
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 22), b""):
            h.update(chunk)
    return h.hexdigest()


def _get_json(url):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=120) as r:
        return json.load(r)


def _download(url, dest, size=None):
    """Resumable download to dest. Verifies written byte count against Content-Length / size
    before promoting .part to dest so truncated transfers stay resumable."""
    os.makedirs(os.path.dirname(os.path.abspath(dest)), exist_ok=True)
    if size is not None and os.path.exists(dest) and os.path.getsize(dest) == size:
        return False
    part = dest + ".part"
    have = os.path.getsize(part) if os.path.exists(part) else 0
    if size is not None and have == size:
        os.replace(part, dest)
        return True
    headers = dict(UA)
    if have:
        headers["Range"] = f"bytes={have}-"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=300) as r:
        ctype = r.headers.get("Content-Type", "")
        if ctype.startswith("text/html") and not url.endswith((".html", ".htm")):
            # Login walls / interstitials (e.g. NITRC) answer 200 with an HTML page.
            sys.exit(f"refusing HTML response for {url} (login or agreement required?)")
        resumed = bool(have and r.status == 206)
        mode = "ab" if resumed else "wb"
        base_offset = have if resumed else 0
        cl_hdr = r.headers.get("Content-Length")
        expected_cl = (base_offset + int(cl_hdr)) if cl_hdr and cl_hdr.strip().isdigit() else None
        with open(part, mode) as f:
            shutil.copyfileobj(r, f, length=1 << 22)
    got_size = os.path.getsize(part)
    if expected_cl is not None and got_size != expected_cl:
        raise OSError(
            f"truncated download for {url}: got {got_size} bytes, expected {expected_cl} "
            f"(kept {part} for resume)"
        )
    if size is not None and got_size != size:
        raise OSError(
            f"size mismatch for {url}: got {got_size} bytes, expected {size} "
            f"(kept {part} for resume)"
        )
    os.replace(part, dest)
    return True


def _provenance(dest_dir, row):
    path = os.path.join(dest_dir, "PROVENANCE.tsv")
    new = not os.path.exists(path)
    with open(path, "a") as f:
        if new:
            f.write("file\tsource\tversion\tchecksum\tlicense\tretrieved\n")
        f.write("\t".join(str(x) for x in row) + "\n")


def _today():
    return datetime.date.today().isoformat()


def zenodo(record, dest_dir, only, match=None):
    meta = _get_json(f"https://zenodo.org/api/records/{record}")
    lic = (meta["metadata"].get("license") or {}).get("id", "unknown")
    version = meta["metadata"].get("version") or meta.get("doi") or record
    for f in meta["files"]:
        name = f["key"]
        if only and name not in only:
            continue
        if match and not re.search(match, name):
            continue
        dest = os.path.join(dest_dir, name)
        url = f["links"]["self"]
        algo, expected = f["checksum"].split(":", 1)
        print(f"[zenodo {record}] {name} ({f['size'] / 1e6:.1f} MB)", flush=True)
        _download(url, dest, f["size"])
        got = _hash(dest, algo)
        if got != expected:
            sys.exit(f"checksum mismatch for {dest}: {got} != {expected}")
        _provenance(dest_dir, [name, f"zenodo:{record}", version,
                               f"{algo}:{got}", lic, _today()])


def dataverse(pid, dest_dir, only):
    base = "https://dataverse.harvard.edu/api"
    meta = _get_json(f"{base}/datasets/:persistentId/?persistentId={pid}")
    latest = meta["data"]["latestVersion"]
    version = f"{latest['versionNumber']}.{latest['versionMinorNumber']}"
    lic = (latest.get("license") or {}).get("name", "unknown")
    for entry in latest["files"]:
        df = entry["dataFile"]
        name = df["filename"]
        if only and name not in only:
            continue
        dest = os.path.join(dest_dir, name)
        print(f"[dataverse {pid}] {name} ({df['filesize'] / 1e6:.1f} MB)", flush=True)
        _download(f"{base}/access/datafile/{df['id']}", dest, df["filesize"])
        got = _hash(dest, "md5")
        if df.get("md5") and got != df["md5"]:
            sys.exit(f"checksum mismatch for {dest}: {got} != {df['md5']}")
        _provenance(dest_dir, [name, f"dataverse:{pid}", version,
                               f"md5:{got}", lic, _today()])


def url(src, dest, sha256=None, md5=None):
    if sha256 is not None and not sha256.strip():
        sys.exit(f"refusing empty --sha256 for {src}")
    if md5 is not None and not md5.strip():
        sys.exit(f"refusing empty --md5 for {src}")
    print(f"[url] {src}", flush=True)
    if not os.path.exists(dest):
        _download(src, dest)
    algo, expected = ("sha256", sha256) if sha256 else ("md5", md5) if md5 else ("sha256", None)
    got = _hash(dest, algo)
    if expected and got != expected:
        sys.exit(f"checksum mismatch for {dest}: {got} != {expected}")
    _provenance(os.path.dirname(os.path.abspath(dest)),
                [os.path.basename(dest), src, "unversioned-url", f"{algo}:{got}",
                 "see datasets.tsv", _today()])


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    z = sub.add_parser("zenodo")
    z.add_argument("record")
    z.add_argument("dest_dir")
    z.add_argument("--only", nargs="*", default=[])
    z.add_argument("--match", help="only files whose name matches this regex")
    d = sub.add_parser("dataverse")
    d.add_argument("pid")
    d.add_argument("dest_dir")
    d.add_argument("--only", nargs="*", default=[])
    u = sub.add_parser("url")
    u.add_argument("src")
    u.add_argument("dest")
    g = u.add_mutually_exclusive_group()
    g.add_argument("--sha256")
    g.add_argument("--md5")
    a = p.parse_args()
    if a.cmd == "zenodo":
        zenodo(a.record, a.dest_dir, set(a.only), a.match)
    elif a.cmd == "dataverse":
        dataverse(a.pid, a.dest_dir, set(a.only))
    else:
        url(a.src, a.dest, a.sha256, a.md5)


if __name__ == "__main__":
    main()
