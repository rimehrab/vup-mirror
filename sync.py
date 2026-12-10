#!/usr/bin/env python3
"""Fold every VUP category repo for one arch into a single XBPS repo and
publish it as one GitHub release ("<arch>-current") in this repository.

Packages and their .sig2 files are copied byte for byte, so they keep VUP's
signatures. Only the index is rebuilt, and it carries VUP's public key, so
xbps verifies everything against the same key it would trust upstream.

    sync.py build   WORKDIR   fetch upstream indexes, write the merged one
    sync.py publish WORKDIR   upload new packages, then the index, then prune
"""
import hashlib
import io
import json
import os
import plistlib
import re
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from xml.sax.saxutils import unescape

ARCH = os.environ.get("ARCH", "x86_64")
UPSTREAM = os.environ.get("UPSTREAM", "VUP-Linux/vup")
UPSTREAM_SRC = Path(os.environ.get("UPSTREAM_SRC", "upstream"))
TAG = f"{ARCH}-current"
REPODATA = f"{ARCH}-repodata"
KEYFILE = Path(__file__).resolve().with_name("vup.pem")
KEY = KEYFILE.read_bytes()

HEAD_RE = re.compile(rb"\A(.*?<plist[^>]*>\s*<dict>\n)(.*)</dict>\s*</plist>\s*\Z", re.S)
KEY_RE = re.compile(rb"^\t<key>(.*?)</key>\n", re.M)


def log(*args):
    print(*args, flush=True)


def fetch(url, dest=None, tries=4):
    """Return the body (or write it to dest). None on 404."""
    err = None
    for n in range(tries):
        try:
            with urllib.request.urlopen(url, timeout=120) as r:
                if dest is None:
                    return r.read()
                with open(dest, "wb") as f:
                    while chunk := r.read(1 << 20):
                        f.write(chunk)
                return dest
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            err = e
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            err = e
        time.sleep(5 * (n + 1))
    sys.exit(f"giving up on {url}: {err}")


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(1 << 20):
            h.update(chunk)
    return h.hexdigest()


def unpack(blob):
    raw = subprocess.run(["zstd", "-dcq"], input=blob, capture_output=True, check=True).stdout
    with tarfile.open(fileobj=io.BytesIO(raw)) as t:
        return {m.name: t.extractfile(m).read() for m in t.getmembers() if m.isfile()}


def pack(members):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w", format=tarfile.PAX_FORMAT) as t:
        for name, data in members:
            ti = tarfile.TarInfo(name)
            ti.size, ti.mode, ti.uname, ti.gname = len(data), 0o644, "root", "root"
            t.addfile(ti, io.BytesIO(data))
    return subprocess.run(["zstd", "-q", "-19", "-c"], input=buf.getvalue(),
                          capture_output=True, check=True).stdout


def split_index(xml):
    """Cut index.plist into its header and one raw text chunk per package.

    Working on the text keeps xbps' own plist formatting untouched."""
    m = HEAD_RE.match(xml)
    if not m:
        sys.exit("index.plist doesn't look like an xbps index")
    head, body = m.groups()
    starts = [k.start() for k in KEY_RE.finditer(body)]
    chunks = {}
    for a, b in zip(starts, starts[1:] + [len(body)]):
        name = unescape(KEY_RE.match(body, a).group(1).decode())
        chunks[name] = body[a:b]
    return head, chunks


def layout():
    """Template name -> category, from the VUP source tree."""
    root = UPSTREAM_SRC / "vup" / "srcpkgs"
    return {p.name: cat.name for cat in root.iterdir() if cat.is_dir() for p in cat.iterdir()}


def upstream_tags():
    out = subprocess.run(["git", "-C", str(UPSTREAM_SRC), "ls-remote", "--tags", "origin"],
                         capture_output=True, text=True, check=True).stdout
    return {l.split("refs/tags/", 1)[1] for l in out.splitlines() if "refs/tags/" in l}


def build(work):
    work.mkdir(parents=True, exist_ok=True)
    (work / "repo").mkdir(exist_ok=True)
    where = layout()
    head, meta, chosen = None, None, {}

    tags = upstream_tags()

    for cat in sorted(set(where.values())):
        if f"{cat}-{ARCH}-current" not in tags:
            log(f"{cat}: nothing built for {ARCH} yet")
            continue
        # The release exists, so a missing index means VUP is mid-upload.
        # Wait it out, and never treat it as "category gone".
        for wait in (0, 30, 60, 120):
            time.sleep(wait)
            blob = fetch(f"https://github.com/{UPSTREAM}/releases/download/{cat}-{ARCH}-current/{REPODATA}")
            if blob is not None:
                break
        else:
            sys.exit(f"{cat}: release has no {REPODATA} right now, leaving the mirror alone")
        files = unpack(blob)
        if plistlib.loads(files["index-meta.plist"]).get("public-key") != KEY:
            sys.exit(f"{cat}: signed with a key that isn't vup.pem, refusing to mirror it")
        parsed = plistlib.loads(files["index.plist"])
        if not parsed:
            continue
        h, chunks = split_index(files["index.plist"])
        if set(chunks) != set(parsed):
            sys.exit(f"{cat}: couldn't split index.plist cleanly")
        head, meta = head or h, meta or files["index-meta.plist"]

        for name, text in chunks.items():
            pkg = parsed[name]
            home = where.get(pkg.get("sourcepkg", name))
            if home != cat:
                why = f"template moved to {home}" if home else "template removed"
                log(f"{cat}: skipping leftover {pkg['pkgver']} ({why})")
            elif name in chosen:
                log(f"{cat}: {name} already taken from {chosen[name]['cat']}")
            else:
                chosen[name] = {"cat": cat, "text": text, "pkg": pkg}
        log(f"{cat}: {len(parsed)} packages")

    if not chosen:
        sys.exit("found no packages upstream")

    names = sorted(chosen)
    index = head + b"".join(chosen[n]["text"] for n in names) + b"</dict>\n</plist>\n"
    if plistlib.loads(index) != {n: chosen[n]["pkg"] for n in names}:
        sys.exit("merged index.plist doesn't match its parts")
    (work / "repo" / REPODATA).write_bytes(
        pack([("index.plist", index), ("index-meta.plist", meta), ("stage.plist", b"")]))

    plan = [{
        "cat": chosen[n]["cat"],
        "file": f"{chosen[n]['pkg']['pkgver']}.{chosen[n]['pkg']['architecture']}.xbps",
        "sha256": chosen[n]["pkg"]["filename-sha256"],
    } for n in names]
    (work / "plan.json").write_text(json.dumps(plan, indent=1))
    (work / "expected.txt").write_text("".join(f"{n} {chosen[n]['pkg']['pkgver']}\n" for n in names))
    log(f"merged {len(names)} packages into {REPODATA}")


def gh(*args, capture=False):
    cmd = ["gh", *args, "-R", os.environ["MIRROR"]]
    return subprocess.run(cmd, check=True, text=True, capture_output=capture).stdout


def publish(work):
    plan = json.loads((work / "plan.json").read_text())
    try:
        have = {a["name"] for a in json.loads(gh("release", "view", TAG, "--json", "assets", capture=True))["assets"]}
    except subprocess.CalledProcessError:
        gh("release", "create", TAG, "--title", f"VUP ({ARCH})", "--latest=false",
           "--notes", f"All VUP packages for {ARCH} in one XBPS repo. Synced automatically.")
        have = set()

    old, prev = {}, None
    if REPODATA in have:
        gh("release", "download", TAG, "-p", REPODATA, "-D", str(work / "old"), "--clobber")
        prev = (work / "old" / REPODATA).read_bytes()
        for p in plistlib.loads(unpack(prev)["index.plist"]).values():
            old[f"{p['pkgver']}.{p['architecture']}.xbps"] = p["filename-sha256"]

    dl = work / "dl"
    dl.mkdir(exist_ok=True)
    for p in plan:
        f = p["file"]
        if f in have and f + ".sig2" in have and old.get(f) == p["sha256"]:
            continue
        log(f"copying {f}")
        base = f"https://github.com/{UPSTREAM}/releases/download/{p['cat']}-{ARCH}-current/"
        pkg, sig = dl / f, dl / (f + ".sig2")
        if fetch(base + f, pkg) is None or fetch(base + f + ".sig2", sig) is None:
            sys.exit(f"{f} is in the upstream index but not downloadable (mid-release?)")
        if sha256(pkg) != p["sha256"]:
            sys.exit(f"{f}: checksum doesn't match the upstream index")
        check = subprocess.run(["openssl", "dgst", "-sha256", "-verify", str(KEYFILE),
                                "-signature", str(sig), str(pkg)], capture_output=True, text=True)
        if check.returncode != 0:
            sys.exit(f"{f}: signature doesn't verify against vup.pem\n{check.stderr}")
        gh("release", "upload", TAG, str(pkg), str(sig), "--clobber")
        pkg.unlink()
        sig.unlink()

    # The index goes up only once every file it lists is in place.
    new = work / "repo" / REPODATA
    if new.read_bytes() != prev:
        gh("release", "upload", TAG, str(new), "--clobber")

    keep = {REPODATA} | {p["file"] for p in plan} | {p["file"] + ".sig2" for p in plan}
    for name in sorted(have - keep):
        log(f"removing {name}")
        gh("release", "delete-asset", TAG, name, "-y")
    log(f"{TAG}: {len(plan)} packages")


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] not in ("build", "publish"):
        sys.exit(__doc__)
    {"build": build, "publish": publish}[sys.argv[1]](Path(sys.argv[2]))
