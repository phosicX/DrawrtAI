"""图片的行与文件（#48）：通过 L2 的图才有 id，取图只认属主。

两条不变量把所有入口绑在一起：

1. **行与文件同生共死**：worker 先拿到 id 再按 id 落盘；落盘失败就回滚行并删掉已写的文件。
   命中审核的图既不建行也不落盘——没有 id，也就没有能取回来的入口（AGENTS §6）。
2. **按 id 取图只认属主**：别人的图与不存在的图回同一种 404（`ImageNotFound`）；行还在但
   已过保留期、或者文件没了才是 410（`ImageGone`）。路由只翻译异常，不自己判断归属。

#49 起本模块还负责图片的**生命周期**（ADR-0006 §5）：

- 未收藏**且未入资产**的图从 `created_at` 起保留 `retention`（默认 7 天）；过期后取图立刻 410，
  行留作**墓碑**——判定看行不看文件，所以墓碑窗口内恒为 410；
- 清理（启动 + 周期）删文件并清空正负提示词；墓碑期满（2 倍保留期）再由清理线程整行硬删，
  硬删之后 404（墓碑期里始终 410，不因清理线程跑到哪一步而变码）；
- 用户显式删除（`delete`）= 立刻删行 + 文件，不做墓碑；
- 启动时清掉 `var/` 里不在库的无主文件（v0.1 遗留 / `.part` 残片）。

#71 把"是否在资产里"接进这套判据：资产（`asset` 表，只摘标记不删图）与收藏一样免除保留期。
豁免只看**活跃**标记（`removed_at IS NULL`）——移出资产的那一刻起，这张图立刻按原来的
`created_at` 重新受保留期约束（可能当场就过期）。

`asset` 表在这里被直接读，而不是回头调资产服务：保留期的过期判定与清理线程必须在**同一条
SQL 判据**上（`live_asset_exists()`），否则"列表说还在、清理说该删"这种分叉迟早出现；
资产服务反过来依赖本模块的归属判定，互相 import 会成环。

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
from collections.abc import Container, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, cast

from PIL import Image as PILImage
from sqlalchemy import delete, exists, or_, select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError
from sqlalchemy.sql.elements import ColumnElement

from app.core.clock import Clock
from app.core.config import Settings
from app.db.engine import Database
from app.db.models import Asset as AssetRow
from app.db.models import Image as ImageRow

logger = logging.getLogger("drawrtai")

WEBP_QUALITY = 80

#: 墓碑期 = 保留期：过期后再留一个保留期才硬删（ADR-0006 §5：满 7 天 410，满 14 天删行）。
TOMBSTONE_FACTOR = 2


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

    def remove_orphans(self, known_ids: Container[int]) -> int:
        """删掉磁盘上不在库里的文件（无属主）：返回删除个数。

        只认 `<id>.png` / `<id>.webp` 且 id 在库里；其余一律算无主——包括 `.part` 残片
        （上一次进程在改名前崩掉留下的半个文件）和 v0.1 遗留文件。只删文件，不删目录。
        调用点只有启动清理：那时任务还没开始，不存在"正在写的文件"这种竞态。
        """

        removed = 0
        with self._lock:
            for directory, suffix in (
                (self._images_dir, ".png"),
                (self._cache_dir, ".webp"),
            ):
                if not directory.is_dir():
                    continue
                for path in directory.iterdir():
                    if not path.is_file():
                        continue
                    owned = (
                        path.suffix == suffix
                        and path.stem.isdigit()
                        and int(path.stem) in known_ids
                    )
                    if owned:
                        continue
                    try:
                        path.unlink(missing_ok=True)
                    except OSError as exc:
                        # 一个被占用的残留文件不该拖垮启动：跳过它，下一轮启动再试。
                        logger.warning(
                            "image orphan sweep failed path=%s error=%s",
                            path.name,
                            type(exc).__name__,
                        )
                        continue
                    removed += 1
        return removed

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

    def has_original(self, image_id: int) -> bool:
        """原件还在不在：详情与取图同一口径，文件没了就一起 410（#52）。"""

        return self.original_path(image_id).is_file()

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


@dataclass(frozen=True, slots=True)
class ImageSummary:
    """列表里的一张图（#50）：只放卡片要用的字段，详情与复用参数归 #52。

    `in_asset`（#71）让页面决定显示「加入资产」还是「已在资产」，也让历史列表的"还取得到"
    与保留期判据同一口径。
    """

    id: int
    created_at: datetime
    favorited: bool
    in_asset: bool
    width: int
    height: int
    model_name: str


@dataclass(frozen=True, slots=True)
class ImageDetail:
    """详情弹窗要的全部生成参数（#52）：提示词只放**用户可见的那份**。

    负向词不含服务端强制负向词——那七个词只在生成时拼，落库就会从详情里泄露
    （ADR-0006 §8）。`model` 是提交时的模型 key（复用参数用），`model_name` 是展示名。
    """

    id: int
    created_at: datetime
    favorited: bool
    in_asset: bool
    width: int
    height: int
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
    mode: str


@dataclass(frozen=True, slots=True)
class ImagePage:
    """一页图片 + 下一页游标（`None` = 没有更多）。游标就是本页最后一张的 id。"""

    images: list[ImageSummary]
    next_cursor: int | None


@dataclass(frozen=True, slots=True)
class PurgeResult:
    """一轮清理做了什么：`tombstoned` 清空提示词的行数，`removed` 整行硬删的行数。"""

    tombstoned: int
    removed: int


class ImageLibrary:
    """`image` 表 + `ImageStore`：worker 存图、路由取图、清理线程过期回收都走这里。

    线程安全边界与账号服务一致：每个方法各自开一个短事务会话，不跨请求持有。
    """

    def __init__(
        self,
        db: Database,
        store: ImageStore,
        clock: Clock,
        *,
        retention: timedelta,
        cleanup_interval_s: float = 300.0,
    ) -> None:
        self._db = db
        self._store = store
        self._clock = clock
        #: 未收藏的图从 `created_at` 起可被取回的固定时长（ADR-0006 §5）。
        self._retention = retention
        self._cleanup_interval_s = cleanup_interval_s
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # ---- 生命周期 ---------------------------------------------------------
    def start(self) -> None:
        """启动：先清无主文件、再清一次过期行，然后起周期清理线程（ADR-0006 §5）。"""

        self.purge_orphans()
        self.purge_expired()
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._cleanup_loop, name="image-cleanup", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=5)

    def _cleanup_loop(self) -> None:
        while not self._stop.wait(self._cleanup_interval_s):
            try:
                self.purge_expired()
            except Exception:  # noqa: BLE001 - 清理线程不能因为一次 DB 抖动就死掉
                logger.exception("image cleanup failed")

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
        """没有这一行、或者不是你的：同一种 `ImageNotFound`（防枚举，ADR-0006 §4）。

        行是你的但已过保留期 → `ImageGone`（410）。**判据是库里的行，不是文件在不在**：
        清理线程删文件、甚至墓碑期满，只要行还没被硬删，同一张过期图就恒定回 410
        （ADR-0006 §5："取消收藏后立刻 410、下一次清理后硬删，没有宽限"）。
        404 只出现在行真的没了之后。
        """

        now = self._clock.now()
        with self._db.session_factory() as session:
            row = self._owned_row(session, image_id, owner_id)
            if self._is_expired(session, row, now):
                raise ImageGone(str(image_id))

    def _owned_row(self, session: Session, image_id: int, owner_id: int) -> ImageRow:
        """按 id 取属于 `owner_id` 的行；没有或不是他的，都是同一种 `ImageNotFound`。"""

        row = session.get(ImageRow, image_id)
        if row is None or row.owner_id != owner_id:
            raise ImageNotFound(str(image_id))
        return row

    def _is_expired(self, session: Session, row: ImageRow, now: datetime) -> bool:
        """未收藏**且未入资产**、超过保留期：取图 410，行保留（墓碑）。

        两个豁免（收藏 / 资产）都是只看"现在还在不在"：取消收藏或移出资产后，判据立刻回到
        `created_at + retention`，没有宽限（ADR-0006 §5）。
        """

        if row.favorited_at is not None:
            return False
        if row.created_at + self._retention >= now:
            return False
        return not self._in_asset(session, row.id, row.owner_id)

    def _in_asset(self, session: Session, image_id: int, owner_id: int) -> bool:
        """这张图此刻是否在属主的资产里（`removed_at IS NULL` 才算）。

        复用 `live_asset_exists()` 这条 SQL 判据，避免"单行检查"与"列表/清理过滤"各写一份条件。
        """

        return (
            session.scalar(
                select(ImageRow.id).where(
                    ImageRow.id == image_id,
                    ImageRow.owner_id == owner_id,
                    live_asset_exists(),
                )
            )
            is not None
        )

    # ---- 历史与收藏（#50）-------------------------------------------------
    def list_images(
        self,
        owner_id: int,
        *,
        favorites_only: bool = False,
        limit: int = 30,
        before_id: int | None = None,
    ) -> ImagePage:
        """属主的历史 / 收藏，最新在前（按 id 倒序），游标翻页。

        - **历史**：只列还取得到的图——未收藏且满保留期的行不出现（它取图就是 410）；
        - **收藏**：只列收藏中的行；收藏不参与保留期，所以这里不做时间过滤；
        - `before_id` 是上一页最后一张的 id，返回比它更旧的一页；`next_cursor` 为 `None`
          表示没有更多。多取一行用来判断"还有没有"，所以最后一页不会多给一个假游标。
        """

        now = self._clock.now()
        query = select(ImageRow).where(ImageRow.owner_id == owner_id)
        if favorites_only:
            query = query.where(ImageRow.favorited_at.is_not(None))
        else:
            # 与 `_is_expired` 同一条判据：过期条件是 `created_at + retention < now`，
            # 收藏或入资产都免除（#71）。
            query = query.where(
                or_(
                    ImageRow.favorited_at.is_not(None),
                    ImageRow.created_at >= now - self._retention,
                    live_asset_exists(),
                )
            )
        if before_id is not None:
            query = query.where(ImageRow.id < before_id)
        query = query.order_by(ImageRow.id.desc()).limit(limit + 1)

        with self._db.session_factory() as session:
            rows = list(session.scalars(query))
            asset_ids = self._active_asset_ids(session, owner_id)
        page = rows[:limit]
        next_cursor = page[-1].id if len(rows) > limit else None
        return ImagePage(
            images=[summary_of(row, in_asset=row.id in asset_ids) for row in page],
            next_cursor=next_cursor,
        )

    def _active_asset_ids(self, session: Session, owner_id: int) -> set[int]:
        """属主当前在资产里的图片 id：一页卡片只查一次，不在投影里逐行查（#71）。"""

        return set(
            session.scalars(
                select(AssetRow.image_id).where(
                    AssetRow.owner_id == owner_id, AssetRow.removed_at.is_(None)
                )
            )
        )

    def require_card(self, image_id: int, owner_id: int) -> ImageSummary:
        """单张卡的投影（#71 的 `PUT /api/assets/{id}` 用）：归属与过期口径同取图。

        没有这一行 / 不是你的 → `ImageNotFound`（404）；未收藏且未入资产但已过期、或原件被清理
        → `ImageGone`（410）——过期图不能靠"加入资产"复活成一张点不开的卡片。
        """

        now = self._clock.now()
        with self._db.session_factory() as session:
            row = self._owned_row(session, image_id, owner_id)
            if self._is_expired(session, row, now):
                raise ImageGone(str(image_id))
            in_asset = self._in_asset(session, row.id, row.owner_id)
            summary = summary_of(row, in_asset=in_asset)
        if not self._store.has_original(image_id):
            raise ImageGone(str(image_id))
        return summary

    def get_detail(self, image_id: int, owner_id: int) -> ImageDetail:
        """详情（#52）：与取图同一套归属与过期口径，只是返回元数据而不是像素。

        没有这一行 / 不是你的 → `ImageNotFound`（404）；过期（未收藏且满保留期）→
        `ImageGone`（410）——墓碑行里的提示词已被清空，详情不该给一份空壳。
        **原件被清理 / 手工删掉**同样 410：状态码与 §3.5 的"文件没了"保持同一口径，
        否则详情会打开一张取不到的图（ADR-0006 §8 的「查看原图」也会 410）。
        """

        now = self._clock.now()
        with self._db.session_factory() as session:
            row = self._owned_row(session, image_id, owner_id)
            if self._is_expired(session, row, now):
                raise ImageGone(str(image_id))
            detail = _to_detail(row, in_asset=self._in_asset(session, row.id, row.owner_id))
        if not self._store.has_original(image_id):
            raise ImageGone(str(image_id))
        return detail

    def set_favorited(self, image_id: int, owner_id: int, *, favorited: bool) -> ImageSummary:
        """收藏 / 取消收藏：只认属主；幂等（重复收藏不刷新时间，重复取消不报错）。

        已过保留期的图不能再被收藏——像素可能已经清掉了，让它"复活"只会得到一个
        收藏页里点不开的卡片，所以与取图同样回 `ImageGone`（410）。
        取消收藏**不重置** `created_at`：过期图取消后立刻 410，没有宽限（ADR-0006 §5）。
        """

        now = self._clock.now()
        with self._db.session_factory() as session:
            row = self._owned_row(session, image_id, owner_id)
            if self._is_expired(session, row, now):
                raise ImageGone(str(image_id))
            if favorited and row.favorited_at is None:
                row.favorited_at = now
            elif not favorited and row.favorited_at is not None:
                row.favorited_at = None
            try:
                session.commit()
            except StaleDataError as exc:
                # 清理线程可能在读与写之间把这一行硬删了（墓碑期满）：结论仍是"没有这张图"。
                session.rollback()
                raise ImageNotFound(str(image_id)) from exc
            return summary_of(row, in_asset=self._in_asset(session, row.id, row.owner_id))

    # ---- 用户显式删除 -----------------------------------------------------
    def delete(self, image_id: int, owner_id: int) -> None:
        """手动删除 = 立刻硬删（行 + 文件），之后 404；用户明确要求销毁，不做墓碑。

        只认属主：别人的图与不存在的图同一种 `ImageNotFound`（防枚举）。
        过期图（行还在墓碑里）属主也可以提前删掉——那是他自己的东西；行一删，取图就变 404。
        行一定删掉；文件删除是 best-effort，失败只记日志（启动清理会收走无主文件）。

        用 `DELETE ... WHERE id AND owner_id` 而不是先 get 再 delete：清理线程可能在中间
        硬删同一行（墓碑期满），那样 `session.delete` 会抛 `StaleDataError` → 503。
        一条语句 + `rowcount` 判断，删不到就是"没有这张图"（404），天然幂等（#49 复审）。
        """

        with self._db.session_factory() as session:
            result = cast(
                "CursorResult[Any]",
                session.execute(
                    delete(ImageRow).where(
                        ImageRow.id == image_id, ImageRow.owner_id == owner_id
                    )
                ),
            )
            if result.rowcount == 0:
                session.rollback()
                raise ImageNotFound(str(image_id))
            session.commit()
        self._remove_files_quietly([image_id])

    def delete_all_for_owner(self, owner_id: int) -> int:
        """注销账号：删掉这个用户名下的全部图片行与文件，返回删掉的行数。

        归 `ImageLibrary` 管是因为 `image` 表只属于它（账号服务不该自己写这张表）。
        行在事务里删掉，文件在提交后 best-effort 删——文件没删掉也不会让图重新可取回。
        """

        with self._db.session_factory() as session:
            ids = list(
                session.scalars(select(ImageRow.id).where(ImageRow.owner_id == owner_id))
            )
            if not ids:
                return 0
            session.execute(delete(ImageRow).where(ImageRow.id.in_(ids)))
            session.commit()
        self._remove_files_quietly(ids)
        return len(ids)

    def _remove_files_quietly(self, image_ids: Sequence[int]) -> None:
        """行已经删了：文件删不掉只记一条 warning，不再把错误抛给用户。"""

        for image_id in image_ids:
            try:
                self._store.remove(image_id)
            except OSError as exc:
                logger.warning(
                    "image file cleanup failed image=%d error=%s",
                    image_id,
                    type(exc).__name__,
                )

    # ---- 清理（后台线程与启动）--------------------------------------------
    def purge_expired(self) -> PurgeResult:
        """过期两段：先删文件并清空提示词（行留作墓碑），墓碑期满再整行硬删。

        两段都只看 `created_at`，**收藏与入资产的行完全不参与**（ADR-0006 §5 / #71）。
        取消收藏或移出资产不重置保留期：那一刻就回到"原本该过期"的状态，没有宽限。

        先动文件、后动库：中途崩掉时行里的提示词还在，下一轮会重新扫到并补完
        （删文件对不存在的文件是幂等的），不会留下"行说图还在、文件其实没了"又没人收尾的洞。
        """

        now = self._clock.now()
        retention_cutoff = now - self._retention
        #: 墓碑期满的截止点：`created_at` 早于它就该整行消失（404）。
        hard_cutoff = now - self._retention * TOMBSTONE_FACTOR
        tombstoned = self._tombstone(retention_cutoff, hard_cutoff)
        removed = self._remove_rows(hard_cutoff)
        if tombstoned or removed:
            logger.info("image purge tombstoned=%d removed=%d", tombstoned, removed)
        return PurgeResult(tombstoned=tombstoned, removed=removed)

    def purge_orphans(self) -> int:
        """启动清理：删掉 `var/` 里不在库的文件（v0.1 遗留 / 崩溃残片），日志记数量。"""

        with self._db.session_factory() as session:
            known = set(session.scalars(select(ImageRow.id)))
        removed = self._store.remove_orphans(known)
        if removed:
            logger.info("image orphan sweep removed=%d", removed)
        return removed

    def _tombstone(self, expired_before: datetime, hard_cutoff: datetime) -> int:
        """删文件 + 清空正负提示词；窗口是 [hard_cutoff, expired_before)。

        **"提示词已清空"就是墓碑标记**：它只由本方法写入（`positive_prompt` 创建时必非空），
        所以"非空 = 还没墓碑"是自洽的，也省掉了每轮对同一批行重复 UPDATE。
        """

        with self._db.session_factory() as session:
            ids = list(
                session.scalars(
                    select(ImageRow.id).where(
                        ImageRow.favorited_at.is_(None),
                        ImageRow.created_at < expired_before,
                        ImageRow.created_at >= hard_cutoff,
                        ImageRow.positive_prompt != "",
                        ~live_asset_exists(),
                    )
                )
            )
        if not ids:
            return 0
        self._remove_files(ids)
        with self._db.session_factory() as session:
            session.execute(
                update(ImageRow)
                .where(ImageRow.id.in_(ids))
                .values(positive_prompt="", negative_prompt="")
            )
            session.commit()
        return len(ids)

    def _remove_rows(self, hard_cutoff: datetime) -> int:
        """墓碑期满：删文件 + 整行硬删（之后按 id 取图只有 404）。"""

        with self._db.session_factory() as session:
            ids = list(
                session.scalars(
                    select(ImageRow.id).where(
                        ImageRow.favorited_at.is_(None),
                        ImageRow.created_at < hard_cutoff,
                        ~live_asset_exists(),
                    )
                )
            )
        if not ids:
            return 0
        self._remove_files(ids)
        with self._db.session_factory() as session:
            session.execute(delete(ImageRow).where(ImageRow.id.in_(ids)))
            session.commit()
        return len(ids)

    def _remove_files(self, image_ids: Sequence[int]) -> None:
        """过期回收里删文件要抛错：删不掉就让这一轮停下，下一轮按提示词 / 时间再补一次。"""

        for image_id in image_ids:
            self._store.remove(image_id)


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


def summary_of(row: ImageRow, *, in_asset: bool) -> ImageSummary:
    """列表卡片用的投影；不把提示词带出去（详情是 #52 的事）。"""

    return ImageSummary(
        id=row.id,
        created_at=row.created_at,
        favorited=row.favorited_at is not None,
        in_asset=in_asset,
        width=row.width,
        height=row.height,
        model_name=row.model_name,
    )


def _to_detail(row: ImageRow, *, in_asset: bool) -> ImageDetail:
    """详情投影：只在这里把行翻译成对外可用的元数据（#52）。"""

    return ImageDetail(
        id=row.id,
        created_at=row.created_at,
        favorited=row.favorited_at is not None,
        in_asset=in_asset,
        width=row.width,
        height=row.height,
        model=row.model,
        model_name=row.model_name,
        positive_prompt=row.positive_prompt,
        negative_prompt=row.negative_prompt,
        steps=row.steps,
        cfg=row.cfg,
        sampler=row.sampler,
        scheduler=row.scheduler,
        denoise=row.denoise,
        seed=row.seed,
        mode=row.mode,
    )


def live_asset_exists() -> ColumnElement[bool]:
    """SQL 子查询：这张 `image` 行此刻是否在属主的资产里（#71 的保留期豁免）。

    与 `ImageLibrary._in_asset` 是同一条判据，只是放进 SQL：历史列表与清理线程要在库里过滤，
    不能把几百行取回内存再逐行判断。`removed_at IS NULL` 才算——移出资产立刻重新受保留期约束。
    """

    return exists().where(
        AssetRow.image_id == ImageRow.id,
        AssetRow.owner_id == ImageRow.owner_id,
        AssetRow.removed_at.is_(None),
    )


def _is_current(cached: Path, original: Path) -> bool:
    """缓存比原件新才算命中：原件被重新落盘时缓存自动失效。"""

    try:
        return cached.stat().st_mtime >= original.stat().st_mtime
    except FileNotFoundError:
        return False


def _transcode_to_webp(original: Path, dest: Path) -> None:
    with PILImage.open(original) as source:
        source.convert("RGB").save(dest, format="WEBP", quality=WEBP_QUALITY)