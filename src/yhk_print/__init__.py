"""Print an image on a YHK-C304 thermal printer over USB or Bluetooth LE."""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
from typing import Any

import libusb_package
import usb.core
import usb.util
from bleak import BleakClient, BleakScanner
from bleak.exc import BleakError
from PIL import Image, ImageChops, ImageOps

WIDTH = 384  # dots, 48 mm
DOTS_PER_MM = 8
START = b"\x1b\x40\x1d\x49\xf0\x0f"  # reset, then density 15
FEED = b"\n\n\n\n"
# Answered in order with "HV=...,VOLT=4022mv,DPI=384,", so a reply means everything
# sent before it arrived. Lost data leaves the printer waiting, and silent.
STATUS = b"\x1e\x47\x03"

# The USB IDs are the chip maker's generic ones, shared with unrelated devices.
USB_VENDOR, USB_PRODUCT, USB_PRINTER_CLASS = 0x4C4A, 0x4155, 7
# Over USB the printer ignores a raster of 480 lines, or one sent with pauses.
USB_BLOCK_LINES = 120

BLE_NAME_PREFIX = "YHK-"
BLE_WRITE = "49535343-8841-43f4-a8d4-ecbe34729bb3"
BLE_NOTIFY = "49535343-1e4d-4bd9-ba61-23c647249616"
BLE_CHUNK = 180


class PrintError(Exception):
    """A failure to show to the user without a traceback."""


def render(path: str, *, rotate: int = 0, dither: bool = True) -> Image.Image:
    """Load an image as black and white, scaled to the full paper width."""
    with Image.open(path) as source:
        image = ImageOps.exif_transpose(source).convert("RGBA")
    if rotate:
        image = image.rotate(-rotate, expand=True)
    paper = Image.new("RGBA", image.size, "white")
    gray = Image.alpha_composite(paper, image).convert("L")
    height = max(1, round(gray.height * WIDTH / gray.width))
    mode = Image.Dither.FLOYDSTEINBERG if dither else Image.Dither.NONE
    return gray.resize((WIDTH, height), Image.Resampling.LANCZOS).convert("1", dither=mode)


def build_blocks(image: Image.Image, lines: int) -> list[bytes]:
    """Split a rendered image into raster commands of at most `lines` rows."""
    blocks = []
    for top in range(0, image.height, lines):
        part = image.crop((0, top, WIDTH, min(top + lines, image.height)))
        size = (WIDTH // 8).to_bytes(2, "little") + part.height.to_bytes(2, "little")
        # The printer burns 1 bits; Pillow stores white as 1.
        blocks.append(b"\x1d\x76\x30\x00" + size + ImageChops.invert(part).tobytes())
    blocks[0] = START + blocks[0]
    blocks[-1] += FEED
    return blocks


def check_reply(reply: bytes) -> None:
    if b"VOLT=" in reply:
        return
    detail = f"unexpected reply {reply!r}" if reply else "no reply"
    raise PrintError(
        f"the printer did not confirm the image ({detail}). Check the paper; "
        "if the printer stays silent, turn it off and on."
    )


def find_usb() -> tuple[Any, Any] | None:
    devices = usb.core.find(
        find_all=True,
        idVendor=USB_VENDOR,
        idProduct=USB_PRODUCT,
        backend=libusb_package.get_libusb1_backend(),
    )
    for device in devices or ():
        for configuration in device:
            for interface in configuration:
                if interface.bInterfaceClass == USB_PRINTER_CLASS:
                    return device, interface
    return None


def print_usb(device: Any, interface: Any, image: Image.Image) -> None:
    def endpoint(direction: int) -> Any:
        return next(
            item
            for item in interface
            if usb.util.endpoint_direction(item.bEndpointAddress) == direction
        )

    def read(timeout: float) -> bytes:
        reply, deadline = b"", time.monotonic() + timeout
        while time.monotonic() < deadline and b"VOLT=" not in reply and b"err:" not in reply:
            try:
                reply += bytes(incoming.read(512, 100))
            except usb.core.USBTimeoutError:
                continue
        return reply

    def write(data: bytes) -> None:
        while data:
            data = data[outgoing.write(data, 20_000) :]

    incoming, outgoing = endpoint(usb.util.ENDPOINT_IN), endpoint(usb.util.ENDPOINT_OUT)
    usb.util.claim_interface(device, interface.bInterfaceNumber)
    try:
        while read(0.1):
            pass  # A late reply to a failed job must not confirm this one.
        write(STATUS)
        if b"VOLT=" not in read(5):
            raise PrintError(
                "the USB device did not answer as a YHK-C304. If it is one, turn it off and on."
            )
        for block in build_blocks(image, USB_BLOCK_LINES):
            write(block)
            write(STATUS)
            check_reply(read(15))
    finally:
        usb.util.dispose_resources(device)


async def print_ble(image: Image.Image) -> None:
    device = await BleakScanner.find_device_by_filter(
        lambda found, seen: (seen.local_name or found.name or "").startswith(BLE_NAME_PREFIX),
        timeout=10,
    )
    if device is None:
        raise PrintError("no YHK- printer was found over Bluetooth. Check that it is on.")
    replies: asyncio.Queue[bytes] = asyncio.Queue()
    async with BleakClient(device) as client:
        await client.start_notify(BLE_NOTIFY, lambda _, data: replies.put_nowait(bytes(data)))
        [job] = build_blocks(image, image.height)
        data = job + STATUS
        for start in range(0, len(data), BLE_CHUNK):
            # Unacknowledged writes overrun the printer and cut long images short.
            await client.write_gatt_char(BLE_WRITE, data[start : start + BLE_CHUNK], response=True)
        reply = b""
        try:
            async with asyncio.timeout(10 + len(data) / 1000):
                while b"VOLT=" not in reply and b"err:" not in reply:
                    reply += await replies.get()
        except TimeoutError:
            pass
        check_reply(reply)


def main() -> None:
    parser = argparse.ArgumentParser(prog="yhk-print", description=__doc__)
    parser.add_argument("image", help="image file (PNG, JPEG, ...)")
    parser.add_argument(
        "--via",
        choices=("auto", "usb", "ble"),
        default="auto",
        help="connection; auto uses USB when plugged in, otherwise Bluetooth (default)",
    )
    parser.add_argument(
        "--rotate", type=int, choices=(0, 90, 180, 270), default=0, help="degrees clockwise"
    )
    parser.add_argument(
        "--no-dither", action="store_true", help="plain black and white, for text and QR codes"
    )
    parser.add_argument(
        "--preview", metavar="FILE", help="save the result as an image instead of printing"
    )
    args = parser.parse_args()
    try:
        image = render(args.image, rotate=args.rotate, dither=not args.no_dither)
        length = f"{WIDTH // DOTS_PER_MM} x {image.height / DOTS_PER_MM:.0f} mm"
        if args.preview:
            image.save(args.preview)
            print(f"Saved {args.preview} ({length})")
            return
        if image.height > 0xFFFF:
            raise PrintError(f"the image is too long to print ({length})")
        found = None if args.via == "ble" else find_usb()
        if args.via == "usb" and found is None:
            raise PrintError("no YHK-C304 is connected by USB")
        print(f"Printing {length} over {'USB' if found else 'Bluetooth'}...")
        if found:
            print_usb(*found, image)
        else:
            asyncio.run(print_ble(image))
        print("Done")
    except (PrintError, BleakError, OSError, ValueError) as error:
        sys.exit(f"yhk-print: {error}")
    except KeyboardInterrupt:
        sys.exit("yhk-print: cancelled. If the printer stays silent, turn it off and on.")
