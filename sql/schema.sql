-- Iranian Courses Central — unified catalog schema (multiple Iranian learning platforms).
-- MySQL 8.0+ recommended (utf8mb4, JSON, functional indexes).

CREATE DATABASE IF NOT EXISTS course_hub
  DEFAULT CHARACTER SET utf8mb4
  COLLATE utf8mb4_unicode_ci;

USE course_hub;

-- ---------------------------------------------------------------------------
-- Subjects / categories (seeded + future AI assignments)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS subjects (
  id          SMALLINT UNSIGNED NOT NULL AUTO_INCREMENT,
  slug        VARCHAR(64) NOT NULL,
  label_fa    VARCHAR(128) NOT NULL,
  label_en    VARCHAR(128) NULL,
  sort_order  SMALLINT NOT NULL DEFAULT 0,
  PRIMARY KEY (id),
  UNIQUE KEY uq_subjects_slug (slug)
) ENGINE=InnoDB;

CREATE TABLE IF NOT EXISTS courses (
  id               BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  source           VARCHAR(32) NOT NULL COMMENT 'faradars, git_ir, hamamooz, sabzlearn, maktabkhooneh',
  external_id      VARCHAR(191) NOT NULL,
  title            VARCHAR(512) NOT NULL,
  title_short      VARCHAR(512) NULL,
  description      MEDIUMTEXT NULL,
  subtitle         MEDIUMTEXT NULL,
  url              VARCHAR(2048) NOT NULL,
  image_url        VARCHAR(2048) NULL,
  images_json      JSON NULL,
  price_current    DECIMAL(14,2) NULL,
  price_original   DECIMAL(14,2) NULL,
  price_display    VARCHAR(64) NULL COMMENT 'raw list price when not numeric IRR',
  currency         VARCHAR(16) NULL,
  is_free          TINYINT(1) NOT NULL DEFAULT 0,
  rating           DECIMAL(4,2) NULL,
  rating_count     INT UNSIGNED NULL,
  students_count   INT UNSIGNED NULL,
  duration_minutes INT UNSIGNED NULL,
  duration_text    VARCHAR(128) NULL,
  lessons_count    INT UNSIGNED NULL,
  level            VARCHAR(64) NULL,
  language         VARCHAR(16) NOT NULL DEFAULT 'fa',
  instructors_json JSON NULL,
  organization_json JSON NULL,
  tags_json        JSON NULL,
  source_category  VARCHAR(255) NULL COMMENT 'provider-native category path/label',
  search_blob      MEDIUMTEXT NULL COMMENT 'denormalized text for FULLTEXT',
  content_hash     CHAR(64) NOT NULL COMMENT 'sha256 of normalized comparable fields',
  raw_json         JSON NULL COMMENT 'original provider payload',
  fetched_at       DATETIME NOT NULL,
  last_seen_at     DATETIME NULL COMMENT 'set on every crawl when still present',
  is_deleted       TINYINT(1) NOT NULL DEFAULT 0 COMMENT 'soft delete when missing from latest crawl',
  created_at       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at       DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  PRIMARY KEY (id),
  UNIQUE KEY uq_source_external (source, external_id),
  KEY idx_source (source),
  KEY idx_deleted (is_deleted),
  KEY idx_last_seen (last_seen_at),
  KEY idx_is_free (is_free),
  KEY idx_price (price_current),
  KEY idx_rating (rating),
  KEY idx_students (students_count),
  KEY idx_fetched (fetched_at),
  FULLTEXT KEY ft_search (title, description, search_blob)
) ENGINE=InnoDB;

-- Optional bridge for fast subject filters (AI vs heuristic).
CREATE TABLE IF NOT EXISTS course_subject (
  course_id          BIGINT UNSIGNED NOT NULL,
  subject_id         SMALLINT UNSIGNED NOT NULL,
  assignment_method  ENUM('heuristic', 'ai', 'provider') NOT NULL DEFAULT 'heuristic',
  weight             DECIMAL(5,4) NOT NULL DEFAULT 1.0000,
  PRIMARY KEY (course_id, subject_id, assignment_method),
  KEY idx_cs_subject (subject_id),
  CONSTRAINT fk_cs_course FOREIGN KEY (course_id) REFERENCES courses (id) ON DELETE CASCADE,
  CONSTRAINT fk_cs_subject FOREIGN KEY (subject_id) REFERENCES subjects (id) ON DELETE CASCADE
) ENGINE=InnoDB;

-- Crawl audit (optional diagnostics)
CREATE TABLE IF NOT EXISTS crawl_runs (
  id           BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  started_at   DATETIME NOT NULL,
  finished_at  DATETIME NULL,
  source       VARCHAR(32) NULL,
  status       VARCHAR(32) NOT NULL,
  message      VARCHAR(512) NULL,
  courses_seen INT UNSIGNED NOT NULL DEFAULT 0,
  inserted     INT UNSIGNED NOT NULL DEFAULT 0,
  updated      INT UNSIGNED NOT NULL DEFAULT 0,
  unchanged    INT UNSIGNED NOT NULL DEFAULT 0,
  PRIMARY KEY (id)
) ENGINE=InnoDB;
