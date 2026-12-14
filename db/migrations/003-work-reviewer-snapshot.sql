-- DrawrtAI v0.3 迁移（#86）：给 work 补「审批人昵称快照」--
--
-- 谁执行：运维（本项目 phosicX）以 root 执行，DATABASE() 必须是 drawrtai 库：
--
--   mysql -u root -p --default-character-set=utf8mb4 drawrtai < db/migrations/003-work-reviewer-snapshot.sql
--
-- 谁不执行：应用（ADR-0006 §1）。全新安装不需要本文件：db/schema.sql 的生成段已由
-- scripts/gen_schema.py 从 app/db/models.py 生成，包含同一列。
--
-- 可重复执行：MySQL 8.4 的 ALTER TABLE 没有 IF NOT EXISTS，所以先查 information_schema，
-- 已存在就走 `SELECT 1` 空操作；重复跑不会报 1060（Duplicate column）。
--
-- 只改结构：没有 DROP TABLE / DROP COLUMN / DELETE / TRUNCATE。
--
-- 为什么单独补一列：001 / 002 已合并并可能在别人的开发库上执行过，迁移按「只追加、不改历史」走。
-- 语义：审批通过那一刻的**审批人昵称**。作品比源图、比审批人账号活得久——
-- `submission.reviewed_by` 只是外键，源图删除会级联删掉投稿行、审批人注销会把外键置空，
-- 那条「谁批的」就没了（#86）。列可空：迁移前通过的作品没有这份快照，NULL 表示「历史数据」。
--
-- 消息侧：`work_review` 的正文也带上了审批人与时间（#86），被拒的投稿没有 work 行，
-- 只能靠这条永久保留的消息回答「谁、何时、为什么」。

SET @sql = IF(
  (SELECT COUNT(*) FROM information_schema.COLUMNS
     WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'work'
       AND COLUMN_NAME = 'reviewed_by_nickname') = 0,
  'ALTER TABLE work ADD COLUMN reviewed_by_nickname VARCHAR(50) COMMENT ''审批人昵称快照（#86）：审批人注销后仍能回答「谁批的」；迁移前通过的作品为 NULL'' AFTER approved_at',
  'SELECT 1');
PREPARE drawrtai_migration FROM @sql;
EXECUTE drawrtai_migration;
DEALLOCATE PREPARE drawrtai_migration;
