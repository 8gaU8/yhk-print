import io
import json
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from PIL import Image

import yhk_print as yhk
from yhk_print import server


def picture(size: tuple[int, int] = (96, 48), kind: str = "PNG") -> bytes:
    file = io.BytesIO()
    Image.new("RGB", size, "gray").save(file, kind)
    return file.getvalue()


class ServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.jobs: list[Image.Image | None] = []
        self.densities: list[int] = []
        self.failure: Exception | None = None
        self.active = 0

        def printer(image: Image.Image | None, density: int = yhk.DARKEST) -> float:
            self.active += 1
            self.assertEqual(self.active, 1, "two jobs reached the printer at once")
            threading.Event().wait(0.02)
            self.active -= 1
            if self.failure:
                raise self.failure
            self.jobs.append(image)
            self.densities.append(density)
            return 4.1

        for target, name, value in (
            (server, "find_printer", lambda: ("USB", printer)),
            (server.Handler, "log_message", lambda *_: None),
        ):
            patcher = patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=self.http.serve_forever, args=(0.01,), daemon=True).start()
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)

    def call(self, path: str, data: bytes | None = None, **headers: str) -> tuple[int, dict]:
        url = f"http://127.0.0.1:{self.http.server_port}{path}"
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data, headers)) as reply:
                return reply.status, json.load(reply)
        except urllib.error.HTTPError as error:
            with error:
                return error.code, json.load(error)

    def test_prints_with_options(self) -> None:
        expected = {"printed": True, "length_mm": 24, "voltage": 4.1}
        self.assertEqual(self.call("/print", picture()), (200, expected))
        self.assertEqual(self.call("/print?rotate=90&dither=0", picture())[1]["length_mm"], 96)
        self.assertEqual([job.size for job in self.jobs], [(384, 192), (384, 768)])
        self.assertEqual(self.call("/print?halftone=1.5", picture()), (200, expected))
        self.assertNotEqual(self.jobs[2].tobytes(), self.jobs[0].tobytes())
        self.assertEqual(self.call("/print?density=0", picture())[0], 200)
        self.assertEqual(self.densities, [31, 31, 31, 0])

    def test_status_does_not_print(self) -> None:
        self.assertEqual(self.call("/status"), (200, {"voltage": 4.1}))
        self.assertEqual(self.jobs, [None])

    def test_serves_the_docs(self) -> None:
        url = f"http://127.0.0.1:{self.http.server_port}/docs"
        with urllib.request.urlopen(url) as reply:
            self.assertEqual(reply.headers["Content-Type"], "text/markdown; charset=utf-8")
            self.assertIn("## GET /docs", reply.read().decode())
        self.assertEqual(self.jobs, [])

    def test_refuses_bad_requests_before_the_printer(self) -> None:
        for path, data, headers, status in (
            ("/print", b"not an image", {}, 400),
            ("/print", picture()[:60], {}, 400),
            ("/print?rotate=45", picture(), {}, 400),
            ("/print?rotat=90", picture(), {}, 400),
            ("/print?halftone=0.1", picture(), {}, 400),
            ("/print?halftone=nan", picture(), {}, 400),
            ("/print?halftone=big", picture(), {}, 400),
            ("/print?halftone=1&dither=0", picture(), {}, 400),
            ("/print?density=32", picture(), {}, 400),
            ("/print?density=-1", picture(), {}, 400),
            ("/print?density=dark", picture(), {}, 400),
            ("/print", picture((10, 2000)), {}, 400),
            ("/print", b"", {}, 413),
            ("/print", picture(), {"Origin": "https://example.com"}, 403),
            ("/other", picture(), {}, 404),
        ):
            with self.subTest(path=path, status=status):
                self.assertEqual(self.call(path, data, **headers)[0], status)
        self.assertEqual(self.jobs, [])

    def test_reports_printer_failures(self) -> None:
        for self.failure in (yhk.PrintError("no reply"), OSError(19, "No such device")):
            self.assertEqual(self.call("/print", picture())[0], 503)

    def test_simultaneous_jobs_take_turns(self) -> None:
        results: list[int] = []
        threads = [
            threading.Thread(target=lambda: results.append(self.call("/print", picture())[0]))
            for _ in range(4)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(results, [200] * 4)

    def test_large_photos_are_decoded_small(self) -> None:
        self.assertEqual(self.call("/print", picture((5712, 4284), "JPEG"))[0], 200)


if __name__ == "__main__":
    unittest.main()
