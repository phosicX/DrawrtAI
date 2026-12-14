-- DrawrtAI v0.3 迁移（#90）：给 work 补「下架人昵称快照」--
--
-- 谁执行：运维（本项目 phosicX）以 root 执行，DATABASE() 必须是 drawrtai 库：
--
--   mysql -u root -p --default-character-set=utf8mb4 drawrtai < db/migrations/004-work-offline-actor.sql
--
-- 谁不执行：应用（ADR-0006 §1）。全新安装不需要本文件：db/schema.sql 的生成段已由
-- scripts/gen_schema.py 从 app/db/models.py 生成，包含同一列。
--
-- 可重复执行：MySQL 8.4 的 ALTER TABLE 没有 IF NOT EXISTS，所以先查 information_schema，
-- 已存在就走 `SELECT 1` 空操作；重复跑不会报 1060（Duplicate column）。
--
-- 只改结构：没有 DROP TABLE / DROP COLUMN / DELETE / TRUNCATE。
--
-- 为什么单独补一列：`offline_at` / `offline_reason` 只回答了「何时、为什么」（#75），「谁」
-- 只写在 `work_review` 消息正文里，而消息随作者账号级联删除（ADR-0006 §7）——作者注销后
-- 作品行还在，却答不出「谁下架的」。与 #86 的 `reviewed_by_nickname` 对称：答案写在作品
-- 自己身上，不靠 join 回消息或账号（ADR-0007 §5 / §7）。
--
-- 语义：下架那一刻的**动作人昵称**——管理员强制下架写管理员，作者自下架写作者。
-- 列可空：迁移前下架的作品没有这份快照，NULL 表示「历史数据」，不伪造。

SET @sql = IF(
  (SELECT COUNT(*) FROM information_schema.COLUMNS
     WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'work'
       AND COLUMN_NAME = 'offline_by_nickname') = 0,
  'ALTER TABLE work ADD COLUMN offline_by_nickname VARCHAR(50) COMMENT ''下架人昵称快照（#90）；迁移前下架的作品为 NULL'' AFTER offline_reason',
  'SELECT 1');
PREPARE drawrtai_migration FROM @sql;
EXECUTE drawrtai_migration;
DEALLOCATE PREPARE drawrtai_migration;