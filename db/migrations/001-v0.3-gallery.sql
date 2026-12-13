-- DrawrtAI v0.2 → v0.3 迁移（#69）：资产 / 投稿 / 作品三张表 + 两处改列
--
-- 谁执行：运维（本项目 phosicX）以 root 执行，`DATABASE()` 必须是 drawrtai 库：
--
--   mysql -u root -p --default-character-set=utf8mb4 drawrtai < db/migrations/001-v0.3-gallery.sql
--
-- 谁不执行：应用。应用账号只有 DML 权限（ADR-0006 §1），本文件不是运行路径。
--
-- 全新安装不需要本文件：db/schema.sql 的生成段由 scripts/gen_schema.py 从 app/db/models.py 生成，
-- 已经包含同样的结构。**改结构先改模型、再重生成生成段、最后同步本文件**（tests/test_migrations.py
-- 断言本文件里的三张 CREATE TABLE 与生成段逐字相同、image / message 的新列 DDL 与模型编译结果相同）。
--
-- 可重复执行：MySQL 8.4 的 ALTER TABLE 没有 IF NOT EXISTS，所以每条改列 / 加约束都先查
-- information_schema，已存在就走 `SELECT 1` 空操作。三张新表用 CREATE TABLE IF NOT EXISTS。
-- 重复跑一遍应该是"什么都不做"，不会报 1060（Duplicate column）/ 1061（Duplicate key name）。
--
-- 只改结构：没有 DROP TABLE / DROP COLUMN / DELETE / TRUNCATE（票面 #69：迁移不写业务逻辑）。
-- 唯一的 DROP 是替换 `message.kind` 的 CHECK 约束（旧 CHECK 不含 work_review），不是删数据。

-- ---- 1. 新表：资产 / 投稿 / 作品 ---------------------------------------------
-- 顺序即依赖顺序：asset ← submission ← work；message 的外键在 §3 才补，所以 work 必须已存在。

CREATE TABLE IF NOT EXISTS asset (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  owner_id BIGINT UNSIGNED NOT NULL,
  image_id BIGINT UNSIGNED NOT NULL,
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  removed_at DATETIME(6) COMMENT 'NULL = 在资产里；非空 = 已移出（只摘标记）',
  PRIMARY KEY (id),
  CONSTRAINT uk_asset_owner_image UNIQUE (owner_id, image_id),
  CONSTRAINT fk_asset_owner FOREIGN KEY (owner_id) REFERENCES app_user (id) ON DELETE CASCADE,
  CONSTRAINT fk_asset_image FOREIGN KEY (image_id) REFERENCES image (id) ON DELETE CASCADE,
  KEY ix_asset_owner_removed (owner_id, removed_at)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS submission (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  owner_id BIGINT UNSIGNED NOT NULL,
  asset_id BIGINT UNSIGNED NOT NULL,
  image_id BIGINT UNSIGNED NOT NULL,
  title VARCHAR(40) NOT NULL,
  description VARCHAR(300),
  hide_prompt BOOL NOT NULL COMMENT '1 = 通过后作品行不存正负提示词（ADR-0007 §6）' DEFAULT 0,
  status VARCHAR(16) NOT NULL DEFAULT 'pending',
  attempt_no SMALLINT UNSIGNED NOT NULL COMMENT '该资产第几次投稿（累计被拒 3 次后锁定）' DEFAULT 1,
  review_image_path VARCHAR(300) COMMENT '审阅副本路径；通过时 move 到作品目录，是同一份字节',
  model VARCHAR(64) NOT NULL,
  model_name VARCHAR(120) NOT NULL,
  positive_prompt TEXT COMMENT 'hide_prompt=1 时写 NULL，快照里不留',
  negative_prompt TEXT,
  steps SMALLINT UNSIGNED NOT NULL,
  cfg FLOAT NOT NULL,
  sampler VARCHAR(64) NOT NULL,
  scheduler VARCHAR(64) NOT NULL,
  denoise FLOAT NOT NULL,
  seed BIGINT UNSIGNED NOT NULL,
  width SMALLINT UNSIGNED NOT NULL,
  height SMALLINT UNSIGNED NOT NULL,
  source_created_at DATETIME(6) NOT NULL COMMENT '源图的生成时间（详情页展示用）',
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  reviewed_at DATETIME(6),
  reviewed_by BIGINT UNSIGNED,
  reason VARCHAR(200) COMMENT '拒绝 / 强制下架理由，必填由服务层保证',
  work_id BIGINT UNSIGNED COMMENT '通过后指向 work.id；与 work.submission_id 互为反向指针（不加外键，避免循环）',
  PRIMARY KEY (id),
  CONSTRAINT ck_submission_status CHECK (status IN ('pending', 'approved', 'rejected', 'withdrawn', 'offline')),
  CONSTRAINT fk_submission_owner FOREIGN KEY (owner_id) REFERENCES app_user (id) ON DELETE CASCADE,
  CONSTRAINT fk_submission_asset FOREIGN KEY (asset_id) REFERENCES asset (id) ON DELETE CASCADE,
  CONSTRAINT fk_submission_image FOREIGN KEY (image_id) REFERENCES image (id) ON DELETE CASCADE,
  CONSTRAINT fk_submission_reviewer FOREIGN KEY (reviewed_by) REFERENCES app_user (id) ON DELETE SET NULL,
  KEY ix_submission_owner_created (owner_id, created_at),
  KEY ix_submission_status_created (status, created_at)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS work (
  id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  submission_id BIGINT UNSIGNED COMMENT '投稿删除（注销）后置空，作品必须活下来',
  owner_id BIGINT UNSIGNED COMMENT '作者注销后置空，对外显示「已注销」',
  author_nickname VARCHAR(50) NOT NULL COMMENT '通过时的昵称快照',
  title VARCHAR(40) NOT NULL,
  description VARCHAR(300),
  hide_prompt BOOL NOT NULL COMMENT '1 = 提示词从未入库' DEFAULT 0,
  model VARCHAR(64) NOT NULL,
  model_name VARCHAR(120) NOT NULL,
  positive_prompt TEXT COMMENT 'hide_prompt=1 时为 NULL，不是「存着不返回」',
  negative_prompt TEXT,
  steps SMALLINT UNSIGNED NOT NULL,
  cfg FLOAT NOT NULL,
  sampler VARCHAR(64) NOT NULL,
  scheduler VARCHAR(64) NOT NULL,
  denoise FLOAT NOT NULL,
  seed BIGINT UNSIGNED NOT NULL,
  width SMALLINT UNSIGNED NOT NULL,
  height SMALLINT UNSIGNED NOT NULL,
  source_created_at DATETIME(6) NOT NULL COMMENT '源图的生成时间（详情页展示用）',
  image_path VARCHAR(300) NOT NULL COMMENT '公开副本路径（var/works/<id>.webp）；没有下载端点',
  approved_at DATETIME(6) NOT NULL,
  offline_at DATETIME(6),
  offline_reason VARCHAR(200),
  PRIMARY KEY (id),
  CONSTRAINT fk_work_submission FOREIGN KEY (submission_id) REFERENCES submission (id) ON DELETE SET NULL,
  CONSTRAINT fk_work_owner FOREIGN KEY (owner_id) REFERENCES app_user (id) ON DELETE SET NULL,
  KEY ix_work_approved (approved_at),
  KEY ix_work_owner_approved (owner_id, approved_at)
) ENGINE=InnoDB;

-- ---- 2. image：超分的父子指针与类型（ADR-0008） ------------------------------

SET @sql = IF(
  (SELECT COUNT(*) FROM information_schema.COLUMNS
     WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'image' AND COLUMN_NAME = 'kind') = 0,
  'ALTER TABLE image ADD COLUMN kind VARCHAR(16) NOT NULL COMMENT ''normal = 生成的图；upscale = 超分产物（ADR-0008）'' DEFAULT ''normal''',
  'SELECT 1');
PREPARE drawrtai_migration FROM @sql;
EXECUTE drawrtai_migration;
DEALLOCATE PREPARE drawrtai_migration;

SET @sql = IF(
  (SELECT COUNT(*) FROM information_schema.COLUMNS
     WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'image'
       AND COLUMN_NAME = 'parent_image_id') = 0,
  'ALTER TABLE image ADD COLUMN parent_image_id BIGINT UNSIGNED COMMENT ''超分产物的源图；来源图删除后置空。UNIQUE 保证源图最多一份产物''',
  'SELECT 1');
PREPARE drawrtai_migration FROM @sql;
EXECUTE drawrtai_migration;
DEALLOCATE PREPARE drawrtai_migration;

SET @sql = IF(
  (SELECT COUNT(*) FROM information_schema.TABLE_CONSTRAINTS
     WHERE CONSTRAINT_SCHEMA = DATABASE() AND TABLE_NAME = 'image'
       AND CONSTRAINT_NAME = 'ck_image_kind') = 0,
  'ALTER TABLE image ADD CONSTRAINT ck_image_kind CHECK (kind IN (''normal'', ''upscale''))',
  'SELECT 1');
PREPARE drawrtai_migration FROM @sql;
EXECUTE drawrtai_migration;
DEALLOCATE PREPARE drawrtai_migration;

-- 源图 1:0..1 产物：唯一索引兜底幂等（ADR-0008 决定 3）。UNIQUE 允许多个 NULL。
SET @sql = IF(
  (SELECT COUNT(*) FROM information_schema.TABLE_CONSTRAINTS
     WHERE CONSTRAINT_SCHEMA = DATABASE() AND TABLE_NAME = 'image'
       AND CONSTRAINT_NAME = 'uk_image_parent') = 0,
  'ALTER TABLE image ADD CONSTRAINT uk_image_parent UNIQUE (parent_image_id)',
  'SELECT 1');
PREPARE drawrtai_migration FROM @sql;
EXECUTE drawrtai_migration;
DEALLOCATE PREPARE drawrtai_migration;

SET @sql = IF(
  (SELECT COUNT(*) FROM information_schema.TABLE_CONSTRAINTS
     WHERE CONSTRAINT_SCHEMA = DATABASE() AND TABLE_NAME = 'image'
       AND CONSTRAINT_NAME = 'fk_image_parent') = 0,
  'ALTER TABLE image ADD CONSTRAINT fk_image_parent FOREIGN KEY (parent_image_id) REFERENCES image (id) ON DELETE SET NULL',
  'SELECT 1');
PREPARE drawrtai_migration FROM @sql;
EXECUTE drawrtai_migration;
DEALLOCATE PREPARE drawrtai_migration;

-- ---- 3. message：审批结果消息的跳转列与 work_review 类型（ADR-0006 §7 / ADR-0007 §8） ----

SET @sql = IF(
  (SELECT COUNT(*) FROM information_schema.COLUMNS
     WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'message'
       AND COLUMN_NAME = 'submission_id') = 0,
  'ALTER TABLE message ADD COLUMN submission_id BIGINT UNSIGNED COMMENT ''审批结果消息关联的投稿；其余消息为空''',
  'SELECT 1');
PREPARE drawrtai_migration FROM @sql;
EXECUTE drawrtai_migration;
DEALLOCATE PREPARE drawrtai_migration;

SET @sql = IF(
  (SELECT COUNT(*) FROM information_schema.COLUMNS
     WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = 'message'
       AND COLUMN_NAME = 'work_id') = 0,
  'ALTER TABLE message ADD COLUMN work_id BIGINT UNSIGNED COMMENT ''审批通过 / 下架后关联的作品；被拒绝的投稿没有作品，为空''',
  'SELECT 1');
PREPARE drawrtai_migration FROM @sql;
EXECUTE drawrtai_migration;
DEALLOCATE PREPARE drawrtai_migration;

-- v0.2 的 CHECK 只有 frozen / unfrozen：先摘掉，再按新枚举装回去（只换约束，不动数据）。
SET @sql = IF(
  (SELECT COUNT(*) FROM information_schema.CHECK_CONSTRAINTS
     WHERE CONSTRAINT_SCHEMA = DATABASE() AND CONSTRAINT_NAME = 'ck_message_kind'
       AND CHECK_CLAUSE NOT LIKE '%work_review%') > 0,
  'ALTER TABLE message DROP CHECK ck_message_kind',
  'SELECT 1');
PREPARE drawrtai_migration FROM @sql;
EXECUTE drawrtai_migration;
DEALLOCATE PREPARE drawrtai_migration;

SET @sql = IF(
  (SELECT COUNT(*) FROM information_schema.TABLE_CONSTRAINTS
     WHERE CONSTRAINT_SCHEMA = DATABASE() AND TABLE_NAME = 'message'
       AND CONSTRAINT_NAME = 'ck_message_kind') = 0,
  'ALTER TABLE message ADD CONSTRAINT ck_message_kind CHECK (kind IN (''frozen'', ''unfrozen'', ''work_review''))',
  'SELECT 1');
PREPARE drawrtai_migration FROM @sql;
EXECUTE drawrtai_migration;
DEALLOCATE PREPARE drawrtai_migration;

SET @sql = IF(
  (SELECT COUNT(*) FROM information_schema.TABLE_CONSTRAINTS
     WHERE CONSTRAINT_SCHEMA = DATABASE() AND TABLE_NAME = 'message'
       AND CONSTRAINT_NAME = 'fk_message_submission') = 0,
  'ALTER TABLE message ADD CONSTRAINT fk_message_submission FOREIGN KEY (submission_id) REFERENCES submission (id) ON DELETE SET NULL',
  'SELECT 1');
PREPARE drawrtai_migration FROM @sql;
EXECUTE drawrtai_migration;
DEALLOCATE PREPARE drawrtai_migration;

SET @sql = IF(
  (SELECT COUNT(*) FROM information_schema.TABLE_CONSTRAINTS
     WHERE CONSTRAINT_SCHEMA = DATABASE() AND TABLE_NAME = 'message'
       AND CONSTRAINT_NAME = 'fk_message_work') = 0,
  'ALTER TABLE message ADD CONSTRAINT fk_message_work FOREIGN KEY (work_id) REFERENCES work (id) ON DELETE SET NULL',
  'SELECT 1');
PREPARE drawrtai_migration FROM @sql;
EXECUTE drawrtai_migration;
DEALLOCATE PREPARE drawrtai_migration;

SELECT '001-v0.3-gallery applied' AS result;
