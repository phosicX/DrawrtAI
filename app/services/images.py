"""图片的行与文件（#48）：通过 L2 的图才有 id，取图只认属主。

两条不变量把所有入口绑在一起：

1. **行与文件同生共死**：worker 先拿到 id 再按 id 落盘；落盘失败就回滚行并删掉已写的文件。
   命中审核的图既不建行也不落盘——没有 id，也就没有能取回来的入口（AGENTS §6）。
2. **按 id 取图只认属主**：别人的图与不存在的图回同一种 404（`ImageNotFound`）；行还在但
   文件没了才是 410（`ImageGone`）。路由只翻译异常，不自己判断归属。

磁盘布局只在本模块拼：`var/images/<id>.png` 放 PNG 原件（下载图，也是 ComfyUI 给的字节），
`var/cache/<id>.webp` 放展示图，首次请求时从原件转码，之后直接命中。派生文件与原件分开放，
是为了让「命中图不落盘」的断言始终只盯 `var/images/`。

取图返回**字节**而不是路径：`FileResponse` 是延迟打开文件的，另一个线程可能在打开前把文件删掉
——那样用户看到的是 503，而正确答案是 `E_IMAGE_GONE`。v0.2 的图最大 1536px（几百 KB 的 WEBP），
整块读进内存没有压力。
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from PIL import Image as PILImage

from app.core.clock import Clock
from app.core.config import Settings
from app.db.engine import Database
from app.db.models import Image as ImageRow

logger = logging.getLogger("drawrtai")

WEBP_QUALITY = 80


class ImageNotFound(Exception):
    """没有这一行，或者这一行不是你的：统一 404（防枚举，ADR-0006 §4）。"""


class ImageGone(Exception):
    """行在、文件没了（被清理 / 手工删除）：取图端点返回 `E_IMAGE_GONE`（410）。"""


@dataclass(frozen=True, slots=True)
class ImageMetadata:
    """一行 `image` 的全部生成元数据；负向词只放**用户可见的那份**（不含强制负向词）。"""

    owner_id: int
    task_id: str
    ordinal: int
    model: str
    model_name: str
    positive_prompt: str
    negative_prompt: str
    steps: int
    cfg: float
    sampler: str
    scheduler: str
    denoise: float
    seed: int
    width: int
    height: int
    mode: str


@dataclass(frozen=True, slots=True)
class StoredImage:
    """一张已落库的图：`store_batch` 用它把批次里的序号对回图片 id。"""

    id: int
    ordinal: int


class ImageStore:
    """PNG 原件与 WEBP 展示图。只按图片 id 拼路径，不再认任务号 + 序号。"""

    def __init__(self, settings: Settings) -> None:
        self._images_dir = settings.data_dir / "images"
        self._cache_dir = settings.data_dir / "cache"
        # 两个请求同时要同一张展示图时，避免它们写同一个 `.part` 文件互相踩。
        self._lock = threading.Lock()

    def original_path(self, image_id: int) -> Path:
        return self._images_dir / f"{image_id}.png"

    def display_path(self, image_id: int) -> Path:
        return self._cache_dir / f"{image_id}.webp"

    # ---- 写入（worker）----------------------------------------------------
    def write_original(self, image_id: int, data: bytes) -> Path:
        """把 ComfyUI 给的 PNG 字节落盘；先写 `.part` 再改名，不会读到半张图。"""

        path = self.original_path(image_id)
        with self._lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            partial = path.with_name(path.name + ".part")
            try:
                partial.write_bytes(data)
                partial.replace(path)
            finally:
                partial.unlink(missing_ok=True)
        return path

    def remove(self, image_id: int) -> None:
        """删掉一张图的两个文件；不存在算成功（回滚与删除共用这一个入口）。"""

        with self._lock:
            self.original_path(image_id).unlink(missing_ok=True)
            self.display_path(image_id).unlink(missing_ok=True)

    # ---- 取用（路由）------------------------------------------------------
    def read_display(self, image_id: int) -> bytes:
        """展示图（WEBP）字节；缓存缺失或过期时从原件重建。"""

        with self._lock:
            self._ensure_display_locked(image_id)
            return self.display_path(image_id).read_bytes()

    def ensure_display(self, image_id: int) -> None:
        """把展示图物化出来（落库时预热；失败不连累交付，取图时会重试）。

        展示图是派生文件：`var/cache/<id>.webp` 由 PNG 转码得到，不改变原件。
        """

        with self._lock:
            self._ensure_display_locked(image_id)

    def read_original(self, image_id: int) -> bytes:
        """下载图：ComfyUI 给的 PNG 原件字节，不经过展示图转码。"""

        with self._lock:
            original = self.original_path(image_id)
            self._require_deliverable(original)
            return original.read_bytes()

    def _ensure_display_locked(self, image_id: int) -> None:
        original = self.original_path(image_id)
        self._require_deliverable(original)
        cached = self.display_path(image_id)
        if not _is_current(cached, original):
            self._write_display(original, cached)

    def _require_deliverable(self, original: Path) -> None:
        if not original.is_file():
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


class ImageLibrary:
    """`image` 表 + `ImageStore`：worker 存图、路由取图都走这里。

    线程安全边界与账号服务一致：每个方法各自开一个短事务会话，不跨请求持有。
    """

    def __init__(self, db: Database, store: ImageStore, clock: Clock) -> None:
        self._db = db
        self._store = store
        self._clock = clock

    # ---- 写入（worker）----------------------------------------------------
    def store_batch(self, items: Sequence[tuple[ImageMetadata, bytes]]) -> list[StoredImage]:
        """一个任务里通过审核的图一起入库：要么全有行与文件，要么都没有。

        先把行 flush 出 id，再按 id 写 PNG 原件；任何一步失败都回滚事务并删掉已写的文件。
        提交后顺手把展示图（WEBP）物化出来——AC 要求"一张图 = 一行 + 原件 + 展示图"；
        转码失败只降级成一条 warning，不把一次成功的生成变成错误（取图时会重建）。
        `items` 为空时什么也不做（整批命中）。
        """

        if not items:
            return []
        created_at = self._clock.now()
        written: list[int] = []
        stored: list[StoredImage] = []
        with self._db.session_factory() as session:
            rows: list[tuple[ImageRow, bytes]] = []
            for metadata, data in items:
                row = _to_row(metadata, created_at=created_at)
                session.add(row)
                rows.append((row, data))
            try:
                session.flush()  # 分配 id：文件名要用它
                for row, data in rows:
                    self._store.write_original(row.id, data)
                    written.append(row.id)
                stored = [_to_stored(row) for row, _ in rows]
                session.commit()
            except Exception:
                session.rollback()
                for image_id in written:
                    self._store.remove(image_id)
                raise

        for image in stored:
            try:
                self._store.ensure_display(image.id)
            except (ImageGone, OSError) as exc:
                logger.warning(
                    "display prewarm failed image=%d error=%s", image.id, type(exc).__name__
                )
        return stored

    # ---- 取用（路由）------------------------------------------------------
    def read_display(self, image_id: int, owner_id: int) -> bytes:
        self._require_owner(image_id, owner_id)
        return self._store.read_display(image_id)

    def read_original(self, image_id: int, owner_id: int) -> bytes:
        self._require_owner(image_id, owner_id)
        return self._store.read_original(image_id)

    def _require_owner(self, image_id: int, owner_id: int) -> None:
        """没有这一行、或者不是你的：同一种 `ImageNotFound`（防枚举，ADR-0006 §4）。"""

        with self._db.session_factory() as session:
            row = session.get(ImageRow, image_id)
            if row is None or row.owner_id != owner_id:
                raise ImageNotFound(str(image_id))


def _to_row(metadata: ImageMetadata, *, created_at: datetime) -> ImageRow:
    return ImageRow(
        owner_id=metadata.owner_id,
        task_id=metadata.task_id,
        ordinal=metadata.ordinal,
        model=metadata.model,
        model_name=metadata.model_name,
        positive_prompt=metadata.positive_prompt,
        negative_prompt=metadata.negative_prompt,
        steps=metadata.steps,
        cfg=metadata.cfg,
        sampler=metadata.sampler,
        scheduler=metadata.scheduler,
        denoise=metadata.denoise,
        seed=metadata.seed,
        width=metadata.width,
        height=metadata.height,
        mode=metadata.mode,
        created_at=created_at,
    )


def _to_stored(row: ImageRow) -> StoredImage:
    return StoredImage(id=row.id, ordinal=row.ordinal)


def _is_current(cached: Path, original: Path) -> bool:
    """缓存比原件新才算命中：原件被重新落盘时缓存自动失效。"""

    try:
        return cached.stat().st_mtime >= original.stat().st_mtime
    except FileNotFoundError:
        return False


def _transcode_to_webp(original: Path, dest: Path) -> None:
    with PILImage.open(original) as source:
        source.convert("RGB").save(dest, format="WEBP", quality=WEBP_QUALITY)