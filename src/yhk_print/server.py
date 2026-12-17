"""Print images sent over HTTP on a YHK-C304.

There is no authentication: anyone who can reach the port can print.
"""

from __future__ import annotations

import argparse
import io
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

from PIL import Image

from . import (
    DARKEST,
    DOTS_PER_MM,
    LINUX,
    PrintError,
    density_level,
    find_printer,
    halftone_spacing,
    render,
)

MAX_BYTES = 20_000_000
MAX_LENGTH_MM = 1000  # A very tall image sent by mistake would empty the roll.
Image.MAX_IMAGE_PIXELS = 12_500_000  # Pillow refuses twice this; a Pi has little memory.

printer_lock = threading.Lock()  # One job at a time; others wait.
DOCS = (Path(__file__).parent / "API.md").read_bytes()


class RequestError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def use_printer(image: Image.Image | None, density: int = DARKEST) -> float:
    _, printer = find_printer()
    return printer(image, density)


def print_image(data: bytes, query: str) -> dict[str, object]:
    options = dict(parse_qsl(query, keep_blank_values=True))
    rotate, dither = options.pop("rotate", "0"), options.pop("dither", "1")
    spacing, level = options.pop("halftone", None), options.pop("density", str(DARKEST))
    if options or rotate not in ("0", "90", "180", "270") or dither not in ("0", "1"):
        raise RequestError(
            400, "options are rotate=0|90|180|270, dither=0|1, halftone=MM and density=0-31"
        )
    try:
        density = density_level(level)
    except ValueError:
        raise RequestError(400, f"density must be 0 to {DARKEST}") from None
    if spacing is not None and dither == "0":
        raise RequestError(400, "halftone and dither=0 cannot be combined")
    try:
        halftone = None if spacing is None else halftone_spacing(spacing)
    except ValueError:
        raise RequestError(400, "halftone must be 0.5 to 5 (mm)") from None
    with printer_lock:
        try:
            image = render(
                io.BytesIO(data), rotate=int(rotate), dither=dither == "1", halftone=halftone
            )
        except (
            OSError,
            ValueError,
            SyntaxError,
            Image.DecompressionBombError,
        ) as error:
            raise RequestError(400, f"cannot read the image: {error}") from error
        length = round(image.height / DOTS_PER_MM)
        if length > MAX_LENGTH_MM:
            raise RequestError(400, f"the image would be {length} mm long; the limit is 1000")
        return {"printed": True, "length_mm": length, "voltage": use_printer(image, density)}


class Handler(BaseHTTPRequestHandler):
    timeout = 30  # seconds without data from the client

    def do_GET(self) -> None:
        if urlsplit(self.path).path == "/docs":
            self.send(200, "text/markdown; charset=utf-8", DOCS)
        else:
            self.answer("/status", self.status)

    def do_POST(self) -> None:
        self.answer("/print", self.print)

    def status(self) -> dict[str, object]:
        with printer_lock:
            return {"voltage": use_printer(None)}

    def print(self) -> dict[str, object]:
        # Browsers add this header, so other web pages cannot make a visitor's paper print.
        if self.headers.get("Origin"):
            raise RequestError(403, "requests from web pages are not allowed")
        try:
            size = int(self.headers.get("Content-Length", ""))
        except ValueError:
            raise RequestError(411, "send the image file as the request body") from None
        if not 0 < size <= MAX_BYTES:
            raise RequestError(413, f"the image must be 1 to {MAX_BYTES} bytes")
        data = self.rfile.read(size)
        if len(data) < size:
            raise RequestError(400, "the image arrived incomplete")
        return print_image(data, urlsplit(self.path).query)

    def answer(self, path: str, action) -> None:
        try:
            if urlsplit(self.path).path != path:
                raise RequestError(404, "use POST /print, GET /status or GET /docs")
            status, body = 200, action()
        except RequestError as error:
            status, body = error.status, {"error": str(error)}
        except (PrintError, OSError) as error:
            status, body = 503, {"error": str(error)}
        self.send(status, "application/json", json.dumps(body).encode() + b"\n")

    def send(self, status: int, kind: str, data: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    # A Raspberry Pi serves the network, a Mac only itself. IPv4 only: home IPv6 addresses
    # can be reachable from the internet. On a Mac, CatLabel uses port 8000.
    host, port = ("0.0.0.0", 8000) if LINUX else ("127.0.0.1", 8001)
    parser.add_argument("--host", default=host, help="address to listen on (default: %(default)s)")
    parser.add_argument("--port", type=int, default=port, help="(default: %(default)s)")
    args = parser.parse_args()
    print(f"Listening on http://{args.host}:{args.port}", flush=True)
    try:
        ThreadingHTTPServer((args.host, args.port), Handler).serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
