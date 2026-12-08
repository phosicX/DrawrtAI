"""ComfyUI 侧产物清理（#10）：输出图片 + `/history` 条目，best-effort。

为什么删文件要由后端来做：ComfyUI **没有**"删除输出文件"的 HTTP 接口，
`POST /history {"delete": [...]}` 只清历史记录、不动磁盘。v0.1 的后端与 ComfyUI
同机（ADR-0003），所以后端按配置的 `COMFY_OUTPUT_DIR` 直接删；目录没配时只清历史，
并在结果里标出来——不把"没配"伪装成"清理成功"。

两条不变量：

1. **永不向上抛**：任务已经到终态、该交付的图也落盘了，清理失败只能降级成一条 warning，
   不能把一次成功的交付变成错误（AC：不阻塞用户取图）。
2. **只删本任务的产物**：文件名由 `filename_prefix`（`drawrtai_<task_id>`）或 `/history`
   里的精确描述决定，并拒绝逃出 output 目录的路径；绝不整目录清扫。
"""

from __future__ import annotations

import glob as globlib
import logging
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from app.services.comfy import ComfyClient, ComfyFailure

logger = logging.getLogger("drawrtai")


def task_prefix(task_id: str) -> str:
    """保存节点写文件与清理删文件共用的前缀。

    只在这一处定义：两边各写一份 `drawrtai_<id>`，改了一边而忘了另一边时，
    清理会"成功"地漏掉所有文件（前缀对不上），而那正是这套机制要防的事。
    """

    return f"drawrtai_{task_id}"


@dataclass(frozen=True, slots=True)
class ArtifactRef:
    """`/history` 里的一条图片描述；`subfolder` 是保存节点给出的相对目录。"""

    filename: str
    subfolder: str = ""


@dataclass(frozen=True, slots=True)
class CleanupReport:
    """一次清理的结果。`degraded` 只反映**失败**，"目录没配"不算失败。"""

    prompt_id: str | None
    files_removed: int = 0
    files_failed: int = 0
    output_dir_unset: bool = False
    output_dir_missing: bool = False
    history_deleted: bool = False
    history_failed: bool = False

    @property
    def degraded(self) -> bool:
        return self.files_failed > 0 or self.history_failed or self.output_dir_missing


class ComfyArtifacts:
    """删除一个任务在 ComfyUI 侧留下的残渣。构造一次，按任务调用。"""

    def __init__(self, output_dir: Path | None, comfy: ComfyClient) -> None:
        self._output_dir = output_dir
        self._comfy = comfy

    def cleanup(
        self,
        prompt_id: str | None,
        *,
        prefix: str,
        files: Iterable[ArtifactRef] = (),
    ) -> CleanupReport:
        """删掉这个任务的输出图片与 history 条目；任何失败都只记录，不抛异常。

        `files` 是 `/history` 给出的精确描述（能删到带子目录的情况）；`prefix` 是
        保存节点写死的文件名前缀，用来兜住"失败在拿到 history 之前、但文件已经写出来"。
        """

        removed = failed = 0
        output_dir_unset = False
        output_dir_missing = False
        if self._output_dir is None:
            output_dir_unset = True
        elif not self._output_dir.is_dir():
            # 写了 COMFY_OUTPUT_DIR 但目录不存在：这是配置错误，不是"没配"，必须留下警告。
            output_dir_missing = True
            logger.warning("comfy cleanup output dir missing dir=%s", self._output_dir)
        else:
            targets = self._targets(prefix=prefix, files=files)
            for path in sorted(targets):
                try:
                    path.unlink()
                except FileNotFoundError:
                    continue  # 已经不在了：清理的语义是"最终不存在"，不是"必须由我删掉"
                except OSError as exc:
                    failed += 1
                    logger.warning(
                        "comfy cleanup unlink failed file=%s error=%s",
                        path.name,
                        type(exc).__name__,
                    )
                else:
                    removed += 1

        history_deleted = history_failed = False
        if prompt_id is not None:
            try:
                self._comfy.delete_history(prompt_id)
            except ComfyFailure as exc:
                history_failed = True
                logger.warning(
                    "comfy cleanup history failed prompt_id=%s kind=%s",
                    prompt_id,
                    exc.kind,
                )
            else:
                history_deleted = True

        return CleanupReport(
            prompt_id=prompt_id,
            files_removed=removed,
            files_failed=failed,
            output_dir_unset=output_dir_unset,
            output_dir_missing=output_dir_missing,
            history_deleted=history_deleted,
            history_failed=history_failed,
        )

    def _targets(self, *, prefix: str, files: Iterable[ArtifactRef]) -> set[Path]:
        """精确描述 + 前缀兜底，合在一起去重；逃出 output 目录的路径直接忽略。"""

        base = self._output_dir
        assert base is not None  # 调用方已判空
        base = base.resolve()
        targets: set[Path] = set()
        for ref in files:
            candidate = (base / ref.subfolder / ref.filename).resolve()
            if not candidate.is_relative_to(base):
                # 文件名来自远端服务，不该有机会指到 output 目录之外。
                logger.warning("comfy cleanup ignored out-of-tree path file=%s", ref.filename)
                continue
            targets.add(candidate)
        # 前缀只用来兜底：真实 ComfyUI 的保存节点会写成 `drawrtai_<task>_00001_.png`。
        for match in globlib.glob(str(base / f"{globlib.escape(prefix)}*")):
            targets.add(Path(match))
        return targets