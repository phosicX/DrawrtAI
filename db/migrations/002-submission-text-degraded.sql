-- DrawrtAI v0.3 迁移（#73）：投稿表补「文本审核降级」标记
--
-- 谁执行：运维（本项目 phosicX）以 root 执行，`DATABASE()` 必须是 drawrtai 库：
--
--   mysql -u root -p --default-character-set=utf8mb4 drawrtai < db/migrations/002-submission-text-degraded.sql
--
-- 谁不执行：应用（ADR-0006 §1）。全新安装不需要本文件：db/schema.sql 的生成段已经由
-- scripts/gen_schema.py 从 app/db/models.py 生成，包含同一列。
--
-- 可重复执行：MySQL 8.4 的 ALTER TABLE 没有 IF NOT EXISTS，所以先查 information_schema，
-- 已存在就走 `SELECT 1` 空操作；重复跑不会报 1060（Duplicate column）。
--
-- 只改结构：没有 DROP TABLE / DROP COLUMN / DELETE / TRUNCATE。
--
-- 为什么单独补一列：001 已合并且可能在别人的开发库上执行过，迁移按"只追加、不改历史"走。
-- `text_degraded=1` 表示投稿时云端复核不可用、只过了本地 L1（ADR-0007 §3）；审批页必须据此提示。

SET @sql = IF(
  (SELECT COUNT(*) FROM information_schema.COLUMNS
     WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'submission'
       AND COLUMN_NAME = 'text_degraded') = 0,
  'ALTER TABLE submission ADD COLUMN text_degraded BOOL NOT NULL COMMENT ''1 = 投稿时云端复核不可用（只过了本地闸），审批页必须标出（ADR-0007 §3）'' DEFAULT 0 AFTER work_id',
  'SELECT 1');
PREPARE drawrtai_migration FROM @sql;
EXECUTE drawrtai_migration;
DEALLOCATE PREPARE drawrtai_migration;