-- DrawrtAI v0.3 → v0.4 迁移（#105）：词库词条与词库版本两张表
--
-- 谁执行：运维（本项目 phosicX）以 root 执行，DATABASE() 必须是 drawrtai 库：
--
--   mysql -u root -p --default-character-set=utf8mb4 drawrtai < db/migrations/005-lexicon.sql
--
-- 谁不执行：应用。应用账号只有 DML 权限（ADR-0006 §1），本文件不是运行路径。
--
-- 全新安装不需要本文件：db/schema.sql 的生成段由 scripts/gen_schema.py 从 app/db/models.py 生成，
-- 已经包含同样的两张表。**改结构先改模型、再重生成生成段、最后同步本文件**。
--
-- 可重复执行：两张新表都用 CREATE TABLE IF NOT EXISTS；本文件不改已有表，所以没有
-- ALTER TABLE 守卫。重复跑一遍是空操作。
--
-- 只改结构：没有 DROP TABLE / DROP COLUMN / DELETE / TRUNCATE。
--
-- migration 之后执行一次幂等 seed（只插缺失 id，不覆盖已有行）：
--
--   .\.venv\Scripts\python.exe scripts\lexicon\seed.py
--
-- 应用启动不会自动 seed（避免把管理员删掉的词又种回来）。

CREATE TABLE IF NOT EXISTS lexicon_tag (
  id VARCHAR(255) NOT NULL COMMENT 'en 派生的稳定 slug；冲突加后缀，编辑 en 不改 id',
  category VARCHAR(32) NOT NULL,
  en VARCHAR(200) NOT NULL COMMENT '英文写法；MySQL utf8mb4_0900_ai_ci 保证大小写不敏感唯一',
  zh VARCHAR(200) NOT NULL,
  aliases_zh JSON COMMENT '中文检索别名 JSON 数组；只参与检索，不作为可选词条',
  created_by BIGINT UNSIGNED,
  created_by_nickname VARCHAR(50) NOT NULL COMMENT '创建者昵称快照；seed 导入记 ''seed''',
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  updated_by BIGINT UNSIGNED,
  updated_by_nickname VARCHAR(50) NOT NULL COMMENT '最后修改者昵称快照（软删也算一次修改）',
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
  deleted_at DATETIME(6),
  deleted_by BIGINT UNSIGNED,
  deleted_by_nickname VARCHAR(50),
  PRIMARY KEY (id),
  CONSTRAINT uk_lexicon_tag_en UNIQUE (en),
  CONSTRAINT ck_lexicon_tag_category CHECK (category IN ('style', 'artist', 'composition', 'camera', 'lighting', 'base', 'body', 'pose', 'expression', 'hair', 'face', 'clothing', 'accessory', 'environment', 'weather', 'props', 'negative', 'extra', 'text')),
  CONSTRAINT fk_lexicon_tag_created_by FOREIGN KEY (created_by) REFERENCES app_user (id) ON DELETE SET NULL,
  CONSTRAINT fk_lexicon_tag_updated_by FOREIGN KEY (updated_by) REFERENCES app_user (id) ON DELETE SET NULL,
  CONSTRAINT fk_lexicon_tag_deleted_by FOREIGN KEY (deleted_by) REFERENCES app_user (id) ON DELETE SET NULL,
  KEY ix_lexicon_tag_category_deleted (category, deleted_at)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS lexicon_meta (
  id SMALLINT UNSIGNED NOT NULL,
  version BIGINT UNSIGNED NOT NULL COMMENT '每次成功写入（增 / 改 / 软删 / 非空 seed 导入）递增' DEFAULT 0,
  updated_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  PRIMARY KEY (id),
  CONSTRAINT ck_lexicon_meta_singleton CHECK (id = 1)
) ENGINE=InnoDB;
