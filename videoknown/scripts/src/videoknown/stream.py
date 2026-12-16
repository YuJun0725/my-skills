"""Short-lived, loopback-only seekable reader. Media URLs never enter FFmpeg argv."""

import os
import secrets
import threading
from contextlib import ExitStack, contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from . import adapters, media
from .core import DATA, Failure, check


def fetch(url, byte_range=None):
    import requests

    headers = {"Referer": media.REFERER, "User-Agent": media.UA, "Accept-Encoding": "identity"}
    if byte_range:
        headers["Range"] = byte_range
    return requests.get(url, headers=headers, stream=True, timeout=(6, 10), allow_redirects=False)


@contextmanager
def proxy(url, stats):
    endpoint = "/" + secrets.token_hex(24) + ".mp4"

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            import requests

            if self.path != endpoint:
                return self.send_error(404)
            try:
                with fetch(url, self.headers.get("Range")) as response:
                    if response.status_code not in (200, 206):
                        return self.send_error(502)
                    self.send_response(response.status_code)
                    for key in ["Accept-Ranges", "Content-Length", "Content-Range", "Content-Type"]:
                        if key in response.headers:
                            self.send_header(key, response.headers[key])
                    self.end_headers()
                    for block in response.iter_content(65536):
                        stats["media_bytes"] += len(block)
                        self.wfile.write(block)
            except (OSError, requests.RequestException):
                return

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        server.daemon_threads = False
        thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}{endpoint}"
        finally:
            server.shutdown()
            thread.join()


@contextmanager
def spool(url, cap, stats):
    """Serialize fallback transfers. Lock release on process exit allows orphan cleanup."""
    import requests

    root = DATA / "temp"
    root.mkdir(exist_ok=True, parents=True)
    check(not root.is_symlink() and not root.is_junction(), "临时目录不可为链接。", "TEMP_DIR")
    with (root / "transfer.lock").open("a+b") as lock:
        try:
            if os.name == "nt":
                import msvcrt

                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Failure("BUSY", "临时媒体空间正由另一个任务使用。") from None
        path = root / "vk-active-media.tmp"
        marker = root / "vk-active-media.owner"
        if (
            path.exists()
            and marker.is_file()
            and marker.read_bytes() == b"VideoKnown:1"
            and not path.is_symlink()
        ):
            path.unlink()
        check(
            not path.exists()
            and not path.is_symlink()
            and not marker.is_symlink()
            and (not marker.exists() or marker.read_bytes() == b"VideoKnown:1"),
            "临时位置已有未知文件。",
            "TEMP_DIR",
        )
        marker.write_bytes(b"VideoKnown:1")
        remaining = cap
        created = False
        try:
            with fetch(url) as resp:
                check(resp.status_code == 200, "无法取得临时媒体。", "NETWORK")
                check(
                    int(resp.headers.get("Content-Length", 0)) <= remaining,
                    "临时媒体超过全局上限。",
                    "TEMP_LIMIT",
                )
                with path.open("xb") as f:
                    created = True
                    for block in resp.iter_content(65536):
                        stats["media_bytes"] += len(block)
                        check(len(block) <= remaining, "临时媒体超过全局上限。", "TEMP_LIMIT")
                        f.write(block)
                        remaining -= len(block)
            stats["temporary"] = True
            yield str(path)
        except requests.RequestException:
            raise Failure("NETWORK", "临时读取中断。") from None
        finally:
            if created:
                path.unlink(missing_ok=True)
            marker.unlink(missing_ok=True)


class Reader(ExitStack):
    def __init__(self, v, cfg, high, temporary, audio=False):
        self.audio = audio
        super().__init__()
        self.v = v
        self.cfg = cfg
        self.high = high
        self.temp = temporary
        self.stats = {"media_bytes": 0, "temporary": False}
        self.src = v.source if v.platform == "local" else None
        self.urls = None
        self.next_url = 0

    def get(self, t, width, count=1, fps=1, roi=(0.0, 0.0, 1.0, 1.0)):
        return self._access(
            lambda src: media.decode(src, t, width, count, fps, self.cfg.timeout, roi)
        )

    def pcm(self, start, end):
        return self._access(lambda src: media.audio_pcm(src, start, end, self.cfg.timeout))

    def _access(self, decode):
        if self.src is None and self.urls is None:
            self.urls = adapters.stream_urls(self.v, self.high, audio=self.audio)
        while True:
            if self.src is None:
                if self.next_url < len(self.urls):
                    self.src = self.enter_context(proxy(self.urls[self.next_url], self.stats))
                    self.next_url += 1
                elif self.temp and not self.stats["temporary"]:
                    self.src = self.enter_context(
                        spool(self.urls[0], self.cfg.temp_bytes, self.stats)
                    )
                else:
                    raise Failure(
                        "STREAM_FAILED",
                        "在线取帧失败。可重新打开资源，或改用已授权的浏览器播放器；最后才使用 --temporary。",
                    )
            try:
                return decode(self.src)
            except Failure as ex:
                if self.v.platform == "local" or self.stats["temporary"] or ex.code == "DEPENDENCY":
                    raise
                self.src = None
