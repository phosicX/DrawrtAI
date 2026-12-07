"""图片的落盘、取用（展示图 WEBP / 下载图 PNG）与 TTL 清理（#4）。

约定：
- `var/images/<task>/<i>.png` 只放 **PNG 原件**（下载图，也是 ComfyUI 给的字节）；
- `var/cache/<task>/<i>.webp` 放**展示图**，首次请求时从原件转码出来，之后直接命中。

磁盘布局只在本模块拼：worker 用 `write_original()` 落盘，路由用 `read_display()` /
`read_original()` 取图，清理走同一套路径函数。改命名不会漏掉缓存或清理。

TTL 用**文件时间戳**（PNG 的 mtime），不是任务表：任务表在内存里，进程重启就没了，但文件还在盘上，
清理仍要能按文件寿命继续工作。取图判断与后台清理共用这一个时钟，同一个进程内不会出现
「接口说还能取、文件已被删」。

取图返回**字节**而不是路径：`FileResponse` 是延迟打开文件的，README 之外还有清理线程运行，
它可能在打开前把文件删掉——那样用户看到的是 503，而正确答案是 `E_IMAGE_GONE`。v0.1 的图最大
1536px（几百 KB 的 WEBP），整块读进内存没有压力。
"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

from PIL import Image

from app.core.config import Settings

logger = logging.getLogger("drawrtai")

WEBP_QUALITY = 80


class ImageGone(Exception):
    """原件不存在或已过 TTL；取图端点据此返回 `E_IMAGE_GONE`（410）。"""


class ImageStore:
    """图片的写入（worker）、取用（路由）、缓存与删除（后台线程）。

    三个入口共用一把锁：锁只覆盖单张图的毫秒级 IO 与转码，v0.1 的单用户场景不构成瓶颈，
    换来的是「清理不会删掉正在读/正在写的文件」这条简单的不变量。
    """

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        self._images_dir = settings.data_dir / "images"
        self._cache_dir = settings.data_dir / "cache"
        self._ttl_s = float(settings.img_ttl_min) * 60.0
        self._interval_s = float(settings.image_cleanup_interval_s)
        self._lock = threading.Lock()
        self._lifecycle = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ---- 写入（worker）----------------------------------------------------
    def original_path(self, task_id: str, index: int) -> Path:
        return self._images_dir / task_id / f"{index:02d}.png"

    def write_original(self, task_id: str, index: int, data: bytes) -> Path:
        """把 ComfyUI 给的 PNG 字节落盘；先写 `.part` 再改名，不会读到半张图。"""

        path = self.original_path(task_id, index)
        with self._lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            partial = path.with_name(path.name + ".part")
            try:
                partial.write_bytes(data)
                partial.replace(path)
            finally:
                partial.unlink(missing_ok=True)
        return path

    # ---- 取用（路由）------------------------------------------------------
    def read_display(self, original: Path) -> bytes:
        """展示图（WEBP）字节；没有缓存时从原件转码并落盘。"""

        with self._lock:
            self._require_deliverable(original)
            cached = self._cache_path(original)
            if not _is_current(cached, original):
                self._write_display(original, cached)
            return cached.read_bytes()

    def read_original(self, original: Path) -> bytes:
        """下载图：ComfyUI 给的 PNG 原件字节，不经过展示图转码。"""

        with self._lock:
            self._require_deliverable(original)
            return original.read_bytes()

    def _require_deliverable(self, original: Path) -> None:
        if self._expired(original):
            raise ImageGone(original.name)

    def _write_display(self, original: Path, cached: Path) -> None:
        cached.parent.mkdir(parents=True, exist_ok=True)
        partial = cached.with_name(cached.name + ".part")
        try:
            _transcode_to_webp(original, partial)
            partial.replace(cached)
        except FileNotFoundError as exc:
            # 通过 `_require_deliverable` 之后文件才消失：结论仍然是「图没了」，不是 500。
            raise ImageGone(original.name) from exc
        finally:
            partial.unlink(missing_ok=True)

    def _cache_path(self, original: Path) -> Path:
        return self._cache_dir / original.parent.name / f"{original.stem}.webp"

    def _original_for(self, cached: Path) -> Path:
        """`_cache_path` 的逆运算；两个函数放一起，布局只在这里出现一次。"""

        return self._images_dir / cached.parent.name / f"{cached.stem}.png"

    def _expired(self, original: Path) -> bool:
        try:
            return time.time() - original.stat().st_mtime > self._ttl_s
        except FileNotFoundError:
            return True

    # ---- 清理（后台线程）--------------------------------------------------
    def start(self) -> None:
        with self._lifecycle:
            if self._thread is not None:
                return
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._loop, name="drawrtai-image-gc", daemon=True
            )
            self._thread.start()

    def stop(self) -> None:
        with self._lifecycle:
            thread, self._thread = self._thread, None
            self._stop.set()
        if thread is not None:
            thread.join(timeout=10)

    def sweep(self) -> int:
        """删掉过期的原件与它们的展示图，返回删除的文件数。"""

        with self._lock:
            removed = self._sweep_originals()
            removed += self._sweep_orphan_cache()
            _prune_empty(self._images_dir)
            _prune_empty(self._cache_dir)
        if removed:
            logger.info(
                "image gc removed=%d ttl_min=%d", removed, self._settings.img_ttl_min
            )
        return removed

    def _sweep_originals(self) -> int:
        removed = 0
        for original in _files_under(self._images_dir):
            if not self._expired(original):
                continue
            removed += _unlink(original)
            removed += _unlink(self._cache_path(original))
        return removed

    def _sweep_orphan_cache(self) -> int:
        """原件已经不在了的展示图（进程重启后手工删过 `var/images` 之类）也一并清掉。"""

        removed = 0
        for cached in _files_under(self._cache_dir):
            if not self._original_for(cached).is_file():
                removed += _unlink(cached)
        return removed

    def _loop(self) -> None:
        while not self._stop.wait(self._interval_s):
            try:
                self.sweep()
            except Exception:  # noqa: BLE001 - 清理线程绝不能被单次失败打死
                logger.exception("image gc failed")


def _is_current(cached: Path, original: Path) -> bool:
    """缓存比原件新才算命中：原件被重新落盘时缓存自动失效。"""

    try:
        return cached.stat().st_mtime >= original.stat().st_mtime
    except FileNotFoundError:
        return False


def _transcode_to_webp(original: Path, dest: Path) -> None:
    with Image.open(original) as source:
        source.convert("RGB").save(dest, format="WEBP", quality=WEBP_QUALITY)


def _files_under(root: Path) -> list[Path]:
    """两层的「任务目录 / 文件」摊平；根目录不存在时返回空表。"""

    if not root.is_dir():
        return []
    return [
        path
        for task_dir in sorted(root.iterdir())
        if task_dir.is_dir()
        for path in sorted(task_dir.iterdir())
        if path.is_file()
    ]


def _unlink(path: Path) -> int:
    """删除一个文件并返回删掉的数量；并发下另一个线程先删掉也算成功。"""

    try:
        path.unlink()
    except FileNotFoundError:
        return 0
    return 1


def _prune_empty(root: Path) -> None:
    if not root.is_dir():
        return
    for task_dir in root.iterdir():
        if task_dir.is_dir() and not any(task_dir.iterdir()):
            task_dir.rmdir()