#!/usr/bin/env python3
"""Print an image on a YHK-C304 thermal printer over USB or Bluetooth LE."""

from __future__ import annotations

import argparse
import asyncio
import glob
import math
import os
import re
import select
import sys
import time
from collections.abc import Callable
from functools import partial
from typing import Any, BinaryIO

from PIL import Image, ImageChops, ImageOps

LINUX = sys.platform == "linux"
if not LINUX:  # There the kernel's printer driver is enough, and only Pillow is needed.
    import libusb_package
    import usb.core
    import usb.util
    from bleak import BleakClient, BleakScanner
    from bleak.exc import BleakError

WIDTH = 384  # dots, 48 mm
DOTS_PER_MM = 8
START = b"\x1b\x40\x1d\x49\xf0"  # reset, then set the density to the byte that follows
DARKEST = 31  # Higher values print the same. 15 is clearly lighter.
FEED = b"\n\n\n\n"
# Answered in order with "HV=...,VOLT=4022mv,DPI=384,", so a reply means everything
# sent before it arrived. Lost data leaves the printer waiting, and silent.
STATUS = b"\x1e\x47\x03"

# The USB IDs are the chip maker's generic ones, shared with unrelated devices.
USB_VENDOR, USB_PRODUCT, USB_PRINTER_CLASS = 0x4C4A, 0x4155, 7
# Over USB a raster must arrive within about 30 ms, or the printer ignores it and goes
# silent. A first-generation Raspberry Pi needs 15 ms for 24 lines, a Mac 6 ms.
USB_RASTER_LINES = 24
# It holds about 15 of these and overwrites the oldest when full. Once it has printed all it
# holds, it loses the start of what follows. So keep one or two groups waiting in it.
USB_GROUP = 5
USB_GROUPS_AHEAD = 2

BLE_NAME_PREFIX = "YHK-"
BLE_WRITE = "49535343-8841-43f4-a8d4-ecbe34729bb3"
BLE_NOTIFY = "49535343-1e4d-4bd9-ba61-23c647249616"
BLE_CHUNK = 180


class PrintError(Exception):
    """A failure to show to the user without a traceback."""


def density_level(text: str) -> int:
    """Parse a print density, 0 (lightest) to 31 (darkest)."""
    level = int(text)
    if not 0 <= level <= DARKEST:
        raise ValueError(f"the density must be 0 to {DARKEST}")
    return level


def halftone_spacing(text: str) -> float:
    """Parse the distance between halftone dots in mm."""
    spacing = float(text)
    if not 0.5 <= spacing <= 5:  # Also refuses nan.
        raise ValueError("the halftone spacing must be 0.5 to 5 mm")
    return spacing


def apply_halftone(gray: Image.Image, spacing: float) -> Image.Image:
    """Turn gray into round dots on a 45 degree grid, `spacing` mm apart."""
    size = round(spacing * DOTS_PER_MM * math.sqrt(2))  # This square tile holds two dots.
    turn = 2 * math.pi / size

    def height(index: int) -> tuple[float, int]:  # Highest where a dot starts to grow.
        y, x = divmod(index, size)
        wave = math.cos((x + y) * turn) + math.cos((x - y) * turn)
        return round(wave, 9), index * 37 % (size * size)  # Scatters ties, or they form stripes.

    # Ranking the heights makes every gray level blacken its exact share of the tile.
    tile = bytearray(size * size)
    for rank, index in enumerate(sorted(range(size * size), key=height)):
        tile[index] = 1 + rank * 255 // len(tile)
    thresholds = Image.new("L", gray.size)
    square = Image.frombytes("L", (size, size), bytes(tile))
    for x in range(0, gray.width, size):
        thresholds.paste(square, (x, 0))
    row = thresholds.crop((0, 0, gray.width, size))
    for y in range(size, gray.height, size):
        thresholds.paste(row, (0, y))
    darker = ImageChops.subtract(thresholds, gray)
    return darker.point(lambda value: 0 if value else 255).convert("1", dither=Image.Dither.NONE)


def render(
    path: str | BinaryIO, *, rotate: int = 0, dither: bool = True, halftone: float | None = None
) -> Image.Image:
    """Load an image as black and white, scaled to the full paper width."""
    with Image.open(path) as source:
        source.draft(None, (2 * WIDTH, 2 * WIDTH))  # Decodes large JPEGs at a reduced size.
        image = ImageOps.exif_transpose(source).convert("RGBA")
    if rotate:
        image = image.rotate(-rotate, expand=True)
    gray = Image.new("L", image.size, "white")
    gray.paste(image.convert("L"), mask=image.getchannel("A"))
    height = max(1, round(gray.height * WIDTH / gray.width))
    gray = gray.resize((WIDTH, height), Image.Resampling.LANCZOS)
    if halftone:
        return apply_halftone(gray, halftone)
    return gray.convert("1", dither=Image.Dither.FLOYDSTEINBERG if dither else Image.Dither.NONE)


def build_blocks(image: Image.Image, lines: int, density: int = DARKEST) -> list[bytes]:
    """Split a rendered image into raster commands of at most `lines` rows."""
    blocks = []
    for top in range(0, image.height, lines):
        part = image.crop((0, top, WIDTH, min(top + lines, image.height)))
        size = (WIDTH // 8).to_bytes(2, "little") + part.height.to_bytes(2, "little")
        # The printer burns 1 bits; Pillow stores white as 1.
        blocks.append(b"\x1d\x76\x30\x00" + size + ImageChops.invert(part).tobytes())
    blocks[0] = START + bytes([density]) + blocks[0]
    blocks[-1] += FEED
    return blocks


def check_reply(reply: bytes) -> float:
    """Return the battery voltage, or fail if the printer did not confirm."""
    if match := re.search(rb"VOLT=(\d+)mv", reply):
        return int(match[1]) / 1000
    detail = f"unexpected reply {reply!r}" if reply else "no reply"
    raise PrintError(
        f"the printer did not confirm the image ({detail}). Check the paper; "
        "if the printer stays silent, turn it off and on."
    )


Printer = Callable[..., float]  # (image or None, density=DARKEST) -> battery voltage


def find_usb() -> Printer | None:
    """Return a function that prints on the connected printer, if there is one."""
    if LINUX:
        paths = sorted(glob.glob("/dev/usb/lp*"))
        return partial(print_lp, paths[0]) if paths else None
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
                    return partial(print_usb, device, interface)
    return None


def print_blocks(
    read: Callable[[float], bytes],
    write: Callable[[bytes], None],
    image: Image.Image | None,
    density: int = DARKEST,
) -> float:
    """Print over USB and return the battery voltage; without an image only ask for it.

    `read` returns what arrives in some seconds, or b"" when silent.
    """

    received = b""

    def reply(timeout: float) -> bytes:
        """Return one reply, keeping any that arrived together with it."""
        nonlocal received
        deadline = time.monotonic() + timeout
        while not (end := re.search(rb"VOLT=\d+mv,DPI=\d+,|err:", received)):
            if time.monotonic() >= deadline:
                data, received = received, b""
                return data
            received += read(0.1)
        data, received = received[: end.end()], received[end.end() :]
        return data

    rasters = build_blocks(image, USB_RASTER_LINES, density) if image else []
    while reply(0.1):
        pass  # A late reply to a failed job must not confirm this one.
    write(STATUS)
    hello = reply(5)
    if b"VOLT=" not in hello:
        raise PrintError(
            "the USB device did not answer as a YHK-C304. If it is one, turn it off and on."
        )
    voltage = check_reply(hello)
    waiting = 0
    for start in range(0, len(rasters), USB_GROUP):
        if waiting == USB_GROUPS_AHEAD:
            voltage = check_reply(reply(15))
            waiting -= 1
        write(b"".join(rasters[start : start + USB_GROUP]) + STATUS)
        waiting += 1
    for _ in range(waiting):
        voltage = check_reply(reply(15))
    return voltage


def print_usb(
    device: Any, interface: Any, image: Image.Image | None, density: int = DARKEST
) -> float:
    def endpoint(direction: int) -> Any:
        return next(
            item
            for item in interface
            if usb.util.endpoint_direction(item.bEndpointAddress) == direction
        )

    def read(timeout: float) -> bytes:
        try:
            return bytes(incoming.read(512, round(timeout * 1000)))
        except usb.core.USBTimeoutError:
            return b""

    def write(data: bytes) -> None:
        while data:
            data = data[outgoing.write(data, 20_000) :]

    incoming, outgoing = endpoint(usb.util.ENDPOINT_IN), endpoint(usb.util.ENDPOINT_OUT)
    usb.util.claim_interface(device, interface.bInterfaceNumber)
    try:
        return print_blocks(read, write, image, density)
    finally:
        usb.util.dispose_resources(device)


def print_lp(path: str, image: Image.Image | None, density: int = DARKEST) -> float:
    """Print through the Linux kernel's USB printer device, such as /dev/usb/lp0."""
    try:
        device = os.open(path, os.O_RDWR | os.O_NONBLOCK)
    except PermissionError:
        raise PrintError(
            f"no permission to use {path}. Run: sudo usermod -aG lp $USER, then log in again."
        ) from None

    def read(timeout: float) -> bytes:
        try:
            if select.select([device], [], [], timeout)[0] and (data := os.read(device, 512)):
                return data
        except BlockingIOError:
            pass
        time.sleep(0.01)  # An empty packet also counts as readable.
        return b""

    def write(data: bytes) -> None:
        while data:
            if not select.select([], [device], [], 20)[1]:
                raise PrintError("the printer stopped accepting data. Turn it off and on.")
            data = data[os.write(device, data) :]

    try:
        return print_blocks(read, write, image, density)
    finally:
        os.close(device)


async def print_ble(image: Image.Image | None, density: int = DARKEST) -> float:
    """Print over Bluetooth and return the voltage; without an image only ask for it."""
    device = await BleakScanner.find_device_by_filter(
        lambda found, seen: (seen.local_name or found.name or "").startswith(BLE_NAME_PREFIX),
        timeout=10,
    )
    if device is None:
        raise PrintError("no YHK- printer was found over Bluetooth. Check that it is on.")
    replies: asyncio.Queue[bytes] = asyncio.Queue()
    async with BleakClient(device) as client:
        await client.start_notify(BLE_NOTIFY, lambda _, data: replies.put_nowait(bytes(data)))
        [job] = build_blocks(image, image.height, density) if image else [b""]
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
        return check_reply(reply)


def find_printer(via: str = "auto") -> tuple[str, Printer]:
    """Return the connection's name and a function that prints and returns the voltage."""
    if LINUX and via == "ble":
        raise PrintError("Bluetooth is not supported on Linux")
    if via != "ble" and (usb_printer := find_usb()):
        return "USB", usb_printer
    if LINUX or via == "usb":
        raise PrintError("no YHK-C304 is connected by USB")

    def ble_printer(image: Image.Image | None, density: int = DARKEST) -> float:
        try:
            return asyncio.run(print_ble(image, density))
        except BleakError as error:
            raise PrintError(error) from error

    return "Bluetooth", ble_printer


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
        "--rotate",
        type=int,
        choices=(0, 90, 180, 270),
        default=0,
        help="degrees clockwise",
    )
    tone = parser.add_mutually_exclusive_group()
    tone.add_argument(
        "--no-dither", action="store_true", help="plain black and white, for text and QR codes"
    )
    tone.add_argument(
        "--halftone",
        metavar="MM",
        type=halftone_spacing,
        help="print round dots this far apart (0.5 to 5; try 1)",
    )
    parser.add_argument(
        "--density",
        type=density_level,
        default=DARKEST,
        help=f"0 (lightest) to {DARKEST} (darkest, default); lower it to spare the print head",
    )
    parser.add_argument(
        "--preview",
        metavar="FILE",
        help="save the result as an image instead of printing",
    )
    args = parser.parse_args()
    try:
        image = render(
            args.image, rotate=args.rotate, dither=not args.no_dither, halftone=args.halftone
        )
        length = f"{WIDTH // DOTS_PER_MM} x {image.height / DOTS_PER_MM:.0f} mm"
        if args.preview:
            image.save(args.preview)
            print(f"Saved {args.preview} ({length})")
            return
        if image.height > 0xFFFF:
            raise PrintError(f"the image is too long to print ({length})")
        name, printer = find_printer(args.via)
        print(f"Printing {length} over {name}...")
        printer(image, args.density)
        print("Done")
    except (PrintError, OSError, ValueError) as error:
        sys.exit(f"yhk-print: {error}")
    except KeyboardInterrupt:
        sys.exit("yhk-print: cancelled. If the printer stays silent, turn it off and on.")


if __name__ == "__main__":
    main()
