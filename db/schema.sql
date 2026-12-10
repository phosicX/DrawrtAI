-- DrawrtAI v0.2 schema —— MySQL 8.4
--
-- 谁执行：本项目由 phosicX 以 root 执行一次（幂等，可重复跑）。
-- 谁不执行：应用。应用账号只有 DML 权限，启动时只校验"连得上 + 表在"，缺表就拒绝启动。
-- 详见 docs/adr/0006-accounts-and-mysql.md。
--
-- 时间：所有 DATETIME(6) 均为 UTC。应用连接后执行 SET time_zone = '+00:00'，
--       因此下面的 DEFAULT CURRENT_TIMESTAMP(6) 也是 UTC；手工插入请自己写 UTC 值。
--
-- 改表：v0.2 是首次建库，直接改本文件即可（仅限尚无实例时）。
--       一旦有人跑过，后续变更写 db/migrations/NNN-*.sql 手写 ALTER，不改本文件的历史语义。

CREATE DATABASE IF NOT EXISTS drawrtai
  CHARACTER SET utf8mb4 COLLATE utf8mb4_0900_ai_ci;

-- 应用账号：只授 DML。没有 CREATE/ALTER/DROP，出不了"应用顺手改表"的事故。
-- 密码请改掉；若账号已存在，IF NOT EXISTS 不会更新密码，需另行 ALTER USER。
CREATE USER IF NOT EXISTS 'drawrtai_app'@'localhost'
  IDENTIFIED BY 'CHANGE_ME_before_first_run';
GRANT SELECT, INSERT, UPDATE, DELETE ON drawrtai.* TO 'drawrtai_app'@'localhost';
-- 若要让其它机器直连本机库（v0.2 默认不这么做），把上一行换成 '@%' 并开防火墙：
-- CREATE USER IF NOT EXISTS 'drawrtai_app'@'%' IDENTIFIED BY 'CHANGE_ME_before_first_run';
-- GRANT SELECT, INSERT, UPDATE, DELETE ON drawrtai.* TO 'drawrtai_app'@'%';

USE drawrtai;

-- 用户。昵称必填（注册时留空由服务端取邮箱 @ 前部分）。
CREATE TABLE IF NOT EXISTS app_user (
  id            BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  email         VARCHAR(254) NOT NULL COMMENT '存小写；唯一性由 utf8mb4_0900_ai_ci 保证大小写不敏感',
  nickname      VARCHAR(50)  NOT NULL,
  password_hash VARCHAR(72)  NOT NULL COMMENT 'bcrypt，60 字符，留余量',
  role          VARCHAR(16)  NOT NULL DEFAULT 'user',
  status        VARCHAR(16)  NOT NULL DEFAULT 'active',
  frozen_reason VARCHAR(200) NULL,
  frozen_at     DATETIME(6)  NULL,
  last_login_at DATETIME(6)  NULL,
  created_at    DATETIME(6)  NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  updated_at    DATETIME(6)  NOT NULL DEFAULT CURRENT_TIMESTAMP(6) ON UPDATE CURRENT_TIMESTAMP(6),
  PRIMARY KEY (id),
  UNIQUE KEY uk_app_user_email (email),
  CONSTRAINT ck_app_user_role   CHECK (role IN ('user', 'admin')),
  CONSTRAINT ck_app_user_status CHECK (status IN ('active', 'frozen'))
) ENGINE=InnoDB;

-- 会话。浏览器持随机 token，这里只存 sha256(token) 的十六进制串（64 字符）。
CREATE TABLE IF NOT EXISTS user_session (
  id           BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  token_hash   CHAR(64) NOT NULL,
  user_id      BIGINT UNSIGNED NOT NULL,
  created_at   DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  last_seen_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  expires_at   DATETIME(6) NOT NULL,
  PRIMARY KEY (id),
  UNIQUE KEY uk_user_session_token (token_hash),
  KEY ix_user_session_user (user_id, expires_at),
  KEY ix_user_session_expires (expires_at),
  CONSTRAINT fk_user_session_user FOREIGN KEY (user_id)
    REFERENCES app_user (id) ON DELETE CASCADE
) ENGINE=InnoDB;

-- 图片。只存通过 L2 审核的图；被拦截的图不落库、不落文件。
CREATE TABLE IF NOT EXISTS image (
  id              BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  owner_id        BIGINT UNSIGNED NOT NULL,
  task_id         CHAR(32) NOT NULL COMMENT '生成它的任务号（uuid4().hex，非外键；任务本身不落库）',
  ordinal         SMALLINT UNSIGNED NOT NULL COMMENT '该任务内的原始序号（0 起）；被拦截的序号缺席',
  model           VARCHAR(64)  NOT NULL COMMENT '模型 id',
  model_name      VARCHAR(120) NOT NULL COMMENT '显示名',
  positive_prompt TEXT NOT NULL,
  negative_prompt TEXT NOT NULL COMMENT '用户可见的那份，不含服务端强制负向词',
  steps           SMALLINT UNSIGNED NOT NULL,
  cfg             FLOAT    NOT NULL,
  sampler         VARCHAR(64) NOT NULL,
  scheduler       VARCHAR(64) NOT NULL,
  denoise         FLOAT    NOT NULL,
  seed            BIGINT UNSIGNED NOT NULL COMMENT '0 .. 2^32-1',
  width           SMALLINT UNSIGNED NOT NULL,
  height          SMALLINT UNSIGNED NOT NULL,
  mode            VARCHAR(16) NOT NULL,
  favorited_at    DATETIME(6) NULL COMMENT '非空 = 已收藏，免于保留期',
  created_at      DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6)
                  COMMENT '过期规则见 ADR-0006 §5：未收藏且 7 天后接口恒 410，14 天后整行硬删',
  PRIMARY KEY (id),
  KEY ix_image_owner_created (owner_id, created_at),
  KEY ix_image_owner_fav     (owner_id, favorited_at),
  KEY ix_image_task          (task_id),
  KEY ix_image_created       (created_at),
  CONSTRAINT ck_image_mode CHECK (mode IN ('normal', 'advanced')),
  CONSTRAINT fk_image_owner FOREIGN KEY (owner_id)
    REFERENCES app_user (id) ON DELETE CASCADE
) ENGINE=InnoDB;

-- 消息。只能由账号状态变化（冻结 / 解冻）产生。
CREATE TABLE IF NOT EXISTS message (
  id         BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  user_id    BIGINT UNSIGNED NOT NULL,
  kind       VARCHAR(16) NOT NULL,
  body       VARCHAR(500) NOT NULL,
  created_at DATETIME(6) NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  read_at    DATETIME(6) NULL,
  PRIMARY KEY (id),
  KEY ix_message_user_created (user_id, created_at),
  KEY ix_message_user_read    (user_id, read_at),
  CONSTRAINT ck_message_kind CHECK (kind IN ('frozen', 'unfrozen')),
  CONSTRAINT fk_message_user FOREIGN KEY (user_id)
    REFERENCES app_user (id) ON DELETE CASCADE
) ENGINE=InnoDB;
