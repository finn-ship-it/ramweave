"""Preview the journal and network pages on loopback with Python 3.9 or later."""

import argparse
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit, urlunsplit


HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
FILES = {
    "/": ("network-web/index.html", "text/html"),
    "/site.css": ("network-web/site.css", "text/css"),
    "/network.js": ("network-web/network.js", "text/javascript"),
    "/handoff-demo.js": ("network-web/handoff-demo.js", "text/javascript"),
    "/community-count.js": ("network-web/community-count.js", "text/javascript"),
    "/story": ("journal/index.html", "text/html"),
    "/story/": ("journal/index.html", "text/html"),
    "/story/journal.css": ("journal/journal.css", "text/css"),
    "/story/community-count.js": ("network-web/community-count.js", "text/javascript"),
    "/downloads/ramweave-worker.py": ("network/ramweave-worker.py", "text/plain"),
    "/downloads/studio.sqlite": ("network-web/example/studio.sqlite", "application/vnd.sqlite3"),
    "/downloads/mac-handoff.json": ("network-web/example/mac-handoff.json", "application/json"),
}
ART = {
    "/brand.webp": ("RamWeave", 440, 74, 46),
    "/favicon.svg": ("R", 64, 64, 38),
    "/story/icon.svg": ("O", 64, 64, 38),
    "/story/story-desk.webp": ("Journal illustration · preview", 960, 640, 32),
    "/story/story-desk-small.webp": ("Journal illustration · preview", 480, 320, 16),
}
API_MESSAGE = "This editorial preview has no report coordinator. Use the live RamWeave site for a real job."


def local_links(page, journal):
    """Keep links between the two previewed pages local. Other projects stay external."""
    def local_anchor(match):
        prefix, href = match.groups()
        url = urlsplit(href)
        if url.netloc == "oar.fish" and url.path.rstrip("/") in ("", "/story"):
            href = "/story/"
        elif url.netloc == "ramweave.com" and url.path in (
            "/", "/downloads/studio.sqlite", "/downloads/mac-handoff.json"
        ):
            href = url.path
        elif journal and href == "/":
            return prefix + '/story/"'
        elif journal and url.path == "/ask" and not url.netloc:
            return prefix + 'https://oar.fish' + href + '"'
        else:
            return match.group()
        return prefix + urlunsplit(("", "", href, url.query, url.fragment)) + '"'

    return re.sub(r'(<a\b[^>]*?\bhref=")([^"]*)"', local_anchor, page)


def placeholder(label, width, height, size):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {width} {height}">'
            f'<rect width="{width}" height="{height}" rx="5" fill="#e4e9df"/>'
            f'<text x="50%" y="52%" text-anchor="middle" dominant-baseline="middle" '
            f'font-size="{size}" font-family="sans-serif" fill="#38524d">{label}</text></svg>').encode()


def saved_counts():
    # The maintainer command writes a JSON object as this module's default export.
    source = (HERE / "community-readings.mjs").read_text(encoding="utf-8")
    readings = json.loads(source.split("export default ", 1)[1].strip().removesuffix(";"))
    payload = {name: reading["count"] for name, reading in readings.items()}
    payload["observations"] = {name: dict(reading, source="last_verified") for name, reading in readings.items()}
    return json.dumps(payload).encode()


class Preview(BaseHTTPRequestHandler):
    def __init__(self, *args, kit, **kwargs):
        self.kit = kit
        super().__init__(*args, **kwargs)

    def reply(self, status, content_type, data, filename=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; worker-src 'self' blob:; object-src 'none'; base-uri 'none'")
        if filename:
            self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def do_GET(self):
        path = urlsplit(self.path).path
        if path in FILES:
            name, media_type = FILES[path]
            data = (HERE / name).read_bytes()
            if media_type == "text/html":
                data = local_links(data.decode(), name.startswith("journal/")).encode()
            if media_type.startswith("text/"):
                media_type += "; charset=utf-8"
            filename = "studio.sqlite" if path == "/downloads/studio.sqlite" else None
            self.reply(200, media_type, data, filename)
        elif path in ART:
            self.reply(200, "image/svg+xml", placeholder(*ART[path]))
        elif path == "/downloads/RamWeave-Mesh.zip":
            self.reply(200, "application/zip", self.kit)
        elif path == "/api/community":
            self.reply(200, "application/json", saved_counts())
        elif path.startswith("/api/v1/"):
            self.coordinator_unavailable()
        else:
            self.send_error(404)

    do_HEAD = do_GET

    def coordinator_unavailable(self):
        self.reply(503, "application/json", json.dumps({"error": API_MESSAGE}).encode())

    def do_POST(self):
        if urlsplit(self.path).path.startswith("/api/v1/"):
            self.coordinator_unavailable()
        else:
            self.send_error(405)

    do_PATCH = do_POST
    do_DELETE = do_POST


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8000, help="Loopback port, or 0 to pick an available port")
    args = parser.parse_args()
    work = ROOT / ".work"
    work.mkdir(mode=0o700, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=work) as scratch:
        archive = Path(scratch) / "RamWeave-Mesh.zip"
        subprocess.run([sys.executable, "-B", str(ROOT / "bundle.py"), str(archive)], check=True)
        handler = partial(Preview, kit=archive.read_bytes())
    with ThreadingHTTPServer(("127.0.0.1", args.port), handler) as server:
        origin = f"http://127.0.0.1:{server.server_port}"
        print(f"RamWeave {origin}/\nOar journal {origin}/story/\nPress Ctrl+C to stop.", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
