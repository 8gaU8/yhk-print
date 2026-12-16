"""Print images sent over HTTP on a YHK-C304 connected by USB.

There is no authentication: anyone who can reach the port can print.
"""

from __future__ import annotations

import argparse
import io
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qsl, urlsplit

from PIL import Image

from . import DOTS_PER_MM, PrintError, find_usb, render

MAX_BYTES = 20_000_000
MAX_LENGTH_MM = 1000  # A very tall image sent by mistake would empty the roll.
Image.MAX_IMAGE_PIXELS = 12_500_000  # Pillow refuses twice this; a Pi has little memory.

printer_lock = threading.Lock()  # One job at a time; others wait.


class RequestError(Exception):
    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


def use_printer(image: Image.Image | None) -> float:
    printer = find_usb()
    if printer is None:
        raise PrintError("no YHK-C304 is connected by USB")
    return printer(image)


def print_image(data: bytes, query: str) -> dict[str, object]:
    options = dict(parse_qsl(query, keep_blank_values=True))
    rotate, dither = options.pop("rotate", "0"), options.pop("dither", "1")
    if options or rotate not in ("0", "90", "180", "270") or dither not in ("0", "1"):
        raise RequestError(400, "options are rotate=0|90|180|270 and dither=0|1")
    with printer_lock:
        try:
            image = render(io.BytesIO(data), rotate=int(rotate), dither=dither == "1")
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
        return {"printed": True, "length_mm": length, "voltage": use_printer(image)}


class Handler(BaseHTTPRequestHandler):
    timeout = 30  # seconds without data from the client

    def do_GET(self) -> None:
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
                raise RequestError(404, "use POST /print or GET /status")
            status, body = 200, action()
        except RequestError as error:
            status, body = error.status, {"error": str(error)}
        except (PrintError, OSError) as error:
            status, body = 503, {"error": str(error)}
        data = json.dumps(body).encode() + b"\n"
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    # IPv4 only: home IPv6 addresses can be reachable from the internet.
    parser.add_argument("--host", default="0.0.0.0", help="address to listen on")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    print(f"Listening on http://{args.host}:{args.port}", flush=True)
    ThreadingHTTPServer((args.host, args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
