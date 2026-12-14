"""Exercise the installed HTTP service with NOAA US5NY1AI and optional IHO originals."""
import argparse
import contextlib
import hashlib
import io
import json
import math
import os
from pathlib import Path
import queue
import secrets
import shutil
import signal
import struct
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

PNG = b"\x89PNG\r\n\x1a\n"


def expect(value, message):
    if not value:
        raise AssertionError(message)


def check_host():
    # Run the harness in a cgroup with swapping disabled. Each server inherits it.
    group = Path("/sys/fs/cgroup") / Path("/proc/self/cgroup").read_text().split("0::")[1].strip().lstrip("/")
    expect(any((p / "memory.swap.max").is_file() and (p / "memory.swap.max").read_text().strip() == "0"
               for p in (group, *group.parents)), "use a cgroup with MemorySwapMax=0")


@contextlib.contextmanager
def launch(binary, args, hardened):
    prefix = []
    if hardened:
        prefix = ["prlimit", "--core=0:0", "--", "setpriv", "--no-new-privs", "--landlock-access", "fs",
                  "--landlock-rule", "path-beneath:execute,read-file,read-dir:/", "--"]
    process = subprocess.Popen([*prefix, str(binary), "--listen", "127.0.0.1:0", "--wmts", *args],
                               stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    lines = queue.Queue()
    def collect():
        for line in process.stderr:
            lines.put(line.strip())
        lines.put(None)
    reader = threading.Thread(target=collect, daemon=True)
    reader.start()
    def wait_line(prefix):
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            line = lines.get(timeout=max(0.1, deadline-time.monotonic()))
            if line is None:
                raise RuntimeError("server exited during " + prefix)
            if line.startswith(prefix):
                return line
            print(line, flush=True)
        raise RuntimeError("timeout during " + prefix)
    try:
        line = wait_line("Listening on ")
        yield "http://" + line.removeprefix("Listening on "), process, wait_line
    finally:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        reader.join(timeout=3)
        process.stderr.close()


def fetch(base, path, params=None, token=None, status=200):
    req = urllib.request.Request(base + "/" + path + ("?" + urllib.parse.urlencode(params) if params else ""))
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        response = urllib.request.urlopen(req, timeout=30)
    except urllib.error.HTTPError as error:
        response = error
    with response:
        body = response.read()
        expect(response.status == status, f"{path} expected {status}, got {response.status}: {body[:190]!r}")
        expect("no-store" in response.headers.get("Cache-Control", ""), "missing no-store")
        return body


def tile(x, y, zoom):
    n = 1 << zoom
    row = int((1 - math.asinh(math.tan(math.radians(y))) / math.pi) * n / 2)
    return dict(SERVICE="WMTS", REQUEST="GetTile", VERSION="1.0.0", LAYER="enc", FORMAT="image/png",
                STYLE="day", TILEMATRIXSET="WebMercatorQuad", TILEMATRIX=zoom,
                TILECOL=int((x + 180) / 360 * n), TILEROW=row)


def png(body, dimensions):
    expect(body.startswith(PNG) and struct.unpack(">II", body[16:24]) == dimensions, "invalid PNG size")
    return hashlib.sha256(body).hexdigest()


def check_tile_join(base, t, token, chart):
    from PIL import Image
    world = 20037508.342789244
    resolution = 2 * world / (256 * (1 << t["TILEMATRIX"]))
    col, row = t["TILECOL"] // 2 * 2, t["TILEROW"] // 2 * 2
    left = -world + (col * 256 - 64) * resolution
    top = world - (row * 256 - 64) * resolution
    bounds = (left, top - 640 * resolution, left + 640 * resolution, top)
    reference = fetch(base, "wms", {**chart, "SRS":"EPSG:3857", "WIDTH":640, "HEIGHT":640,
                                    "BBOX":",".join(map(str, bounds))}, token)
    with Image.open(io.BytesIO(reference)) as image:
        for dx in range(2):
            for dy in range(2):
                tile_bytes = fetch(base, "wmts", {**t,"TILECOL":col+dx,"TILEROW":row+dy}, token)
                with Image.open(io.BytesIO(tile_bytes)) as single:
                    x, y = 64 + dx*256, 64 + dy*256
                    expect(single.convert("RGBA").tobytes() == image.crop((x,y,x+256,y+256)).convert("RGBA").tobytes(),
                           "neighboring tiles do not reproduce their shared WMS label layout")


def check_warning(body):
    from PIL import Image
    with Image.open(io.BytesIO(body)) as image:
        image = image.convert("RGB")
        expect(image.getpixel((0,image.height-1)) == (255,225,100), "protected warning banner is missing")
        bottom = image.crop((0, image.height-35, image.width, image.height))
        expect(bottom.convert("L").getextrema()[0] < 60, "protected warning text is missing")


def run(options):
    if options.hardened:
        check_host()
    fixture = options.noaa
    with tempfile.TemporaryDirectory(prefix="enc-live-") as path:
        root = Path(path)
        inputs = root / "originals"
        inputs.mkdir()
        shutil.copyfile(fixture / "US5NY1AI.000", inputs / "US5NY1AI.000")
        args = ["--charts", inputs]
        tokens = [secrets.token_urlsafe(32) for _ in range(3)]
        acl = root / "access.json"
        def write_policy():
            grants = []
            for i, token in enumerate(tokens):
                cells = [["NO4D0512"], ["NO5F1615"], []][i] if options.iho else []
                grants.append(dict(token_sha256=hashlib.sha256(token.encode()).hexdigest(),
                                   s63_cells=cells, s63_tiles=i == 1))
            acl.write_text(json.dumps(dict(protected_seats=1, clients=grants)))
        write_policy()
        args += ["--access", acl]
        if options.iho:
            args += ["--s63-test", options.iho]

        caps = dict(SERVICE="WMS", REQUEST="GetCapabilities", VERSION="1.3.0")
        chart = dict(SERVICE="WMS", REQUEST="GetMap", VERSION="1.1.1", LAYERS="enc",
                     STYLES="day", SRS="EPSG:4326", BBOX="-73.650,40.500,-73.575,40.575",
                     WIDTH=768, HEIGHT=640, FORMAT="image/png", TRANSPARENT="TRUE")
        axis = {**chart, "VERSION":"1.3.0", "CRS":"EPSG:4326", "BBOX":"40.500,-73.650,40.575,-73.575"}
        del axis["SRS"]
        tcaps = dict(SERVICE="WMTS", REQUEST="GetCapabilities", VERSION="1.0.0")

        with launch(options.server, args, options.hardened) as (base, process, wait_line):
            fetch(base,"healthz")
            fetch(base,"wms",caps,status=401)
            token = tokens[0]
            def wms(params, status=200):
                return fetch(base,"wms",params,token,status)
            expect(ET.fromstring(wms(caps)).tag.endswith("WMS_Capabilities"), "invalid capabilities")
            expect(ET.fromstring(wms({**caps,"VERSION":"1.1.1"})).tag == "WMT_MS_Capabilities", "wrong 1.1.1 document")
            expect(len(ET.fromstring(fetch(base,"wmts",tcaps,token)).findall(".//{*}TileMatrix")) == 23, "matrix levels")
            start = time.monotonic()
            base_pixels = png(wms(chart), (768,640))
            expect(png(wms(axis), (768,640)) == base_pixels, "axis-order mismatch")
            expect(png(wms({**chart,"STYLES":"night"}),(768,640)) != base_pixels,"palette unchanged")
            expect(png(wms({**chart,"BBOX":"0,0,0.075,0.075"}),(768,640)) != base_pixels,"fixture has no visible features")
            for field, bad in [("WIDTH",0), ("FORMAT","image/svg+xml"), ("STYLES","unknown"), ("BBOX","nan,0,1,1")]:
                ET.fromstring(wms({**chart,field:bad},400))
            wms({**caps, "REQUEST":"GetFeatureInfo"},400)
            t = tile(-73.61,40.54,14)
            pixels = png(fetch(base,"wmts",t,token),(256,256))
            expect(pixels == png(fetch(base,"wmts",t,token),(256,256)), "tile repeat differs")
            fetch(base,"wmts",{**t,"TILECOL":1<<14},token,400)
            if options.check_pixels:
                check_tile_join(base,t,token,chart)
            if options.iho:
                expect(b"enc_s63_test" in wms(caps), "missing protected layer")
                expect(b"enc_s63_test" not in fetch(base,"wms",caps,tokens[2]), "unauthorized layer disclosure")
                expect(b"enc_s63_test" not in fetch(base,"wmts",tcaps,token), "tile permission disclosure")
                a = {**chart,"LAYERS":"enc_s63_test","BBOX":"6.16,57.65,6.22,57.71"}
                b = {**a,"BBOX":"7.8,63.08,7.86,63.14"}
                protected_image = wms(a)
                view_a = png(protected_image,(768,640))
                if options.check_pixels:
                    check_warning(protected_image)
                    check_warning(wms({**a,"LAYERS":"enc_s63_test,enc","STYLES":"day,night"}))
                expect(view_a != png(wms(b),(768,640)), "unauthorized cell rendered")
                expect(b"required chart warnings" in wms({**a,"WIDTH":12,"HEIGHT":12},400), "missing warning diagnostic")
                fetch(base,"wms",b,tokens[1],429)
                fetch(base,"wms",a,tokens[2],400)
                fetch(base,"wmts",{**t,"LAYER":"enc_s63_test"},token,400)
            # Simulate the operator replacing the source delivery outside the service.
            shutil.copyfile(fixture / "US5NY1AI.001", inputs / "US5NY1AI.002")
            process.send_signal(signal.SIGHUP)
            wait_line("Reload failed")
            expect(base_pixels == png(wms(chart),(768,640)), "failed update changed live chart")
            (inputs / "US5NY1AI.002").rename(inputs / "US5NY1AI.001")
            process.send_signal(signal.SIGHUP)
            wait_line("Chart catalogue reloaded")
            updated = png(wms(chart),(768,640))
            expect(updated != base_pixels, "the applied NOAA update had no visible effect in the reference viewport")
            # A broken ACL must never make the open layer anonymous or retain a protected grant.
            acl.write_text("{")
            process.send_signal(signal.SIGHUP)
            wait_line("Reload failed")
            fetch(base,"wms",caps,token,503)
            write_policy()
            process.send_signal(signal.SIGHUP)
            wait_line("Chart catalogue reloaded")
            expect(updated == png(wms(chart),(768,640)), "wrong generation after policy recovery")
            print("WMS, WMTS, access and reload checks passed in %.2fs" % (time.monotonic()-start))

        with launch(options.server, args, options.hardened) as (base, _, _):
            expect(updated == png(fetch(base,"wms",chart,tokens[2]),(768,640)), "restart changed updated image")
            if options.iho:
                expect(b"enc_s63_test" in fetch(base,"wmts",tcaps,tokens[1]), "licensed tiles missing")
                t = {**tile(7.82,63.11,13),"LAYER":"enc_s63_test"}
                protected_tile = fetch(base,"wmts",t,tokens[1])
                png(protected_tile,(256,256))
                if options.check_pixels:
                    check_warning(protected_tile)
                # The second user has no grant over the first user's coverage.
                expect(png(fetch(base,"wms",a,tokens[1]),(768,640)) != view_a, "cross-user access")
        print("Restart checks passed")

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--server", type=Path, required=True)
    parser.add_argument("--noaa", type=Path, required=True, help="Directory with US5NY1AI.000 and .001")
    parser.add_argument("--iho", type=Path, help="Original S-63 Appendix 1 v1.5 ZIP")
    parser.add_argument("--hardened", action="store_true", help="Require a zero-swap cgroup and deny server filesystem writes")
    parser.add_argument("--check-pixels", action="store_true", help="Use Pillow to check tile joins and warning pixels")
    run(parser.parse_args())
