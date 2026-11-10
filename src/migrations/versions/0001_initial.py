"""initial schema（压缩自旧版 0001~0041 迁移链）

Revision ID: 0001_initial
Revises:
Create Date: 2026-11-10

对外版本把历史 41 个迁移压成一个起点：DDL 原样取自「在空库上跑完旧迁移链 upgrade head」
后的 mysqldump --no-data 结果，保证新库结构与旧链逐字一致（含外键、默认值、索引名、
各表排序规则）。旧链里的回填 / 时区平移 / 权限码清理等数据迁移在空库上都是空跑，已丢弃；
权限码与内置角色在运行时首次使用时补齐（见 role_pack_operator_svc.ensure_builtin_role）。

注意：这里刻意不用 Base.metadata.create_all——起点迁移必须冻结，不能随 models.py 演进而漂移。
后续结构变更一律新增迁移。
"""
from __future__ import annotations

from alembic import op

revision = "0001_initial"
down_revision = None
branch_labels = None
depends_on = None

_TABLES = [
    # vangogh_admin_role_permissions
    """
CREATE TABLE `vangogh_admin_role_permissions` (
  `role_id` bigint NOT NULL,
  `permission_code` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL,
  PRIMARY KEY (`role_id`,`permission_code`),
  KEY `ix_admin_role_perms_perm` (`permission_code`),
  CONSTRAINT `vangogh_admin_role_permissions_ibfk_1` FOREIGN KEY (`role_id`) REFERENCES `vangogh_admin_roles` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
""",
    # vangogh_admin_roles
    """
CREATE TABLE `vangogh_admin_roles` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `code` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL,
  `name` varchar(128) COLLATE utf8mb4_unicode_ci NOT NULL,
  `description` text COLLATE utf8mb4_unicode_ci,
  `created_at` datetime NOT NULL DEFAULT (now()),
  `updated_at` datetime NOT NULL DEFAULT (now()),
  `created_by` varchar(64) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_admin_roles_code` (`code`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
""",
    # vangogh_admin_tokens
    """
CREATE TABLE `vangogh_admin_tokens` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `token_hash` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL,
  `admin_user_id` bigint NOT NULL,
  `kind` enum('session','pat') COLLATE utf8mb4_unicode_ci NOT NULL,
  `label` varchar(64) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `expires_at` datetime DEFAULT NULL,
  `status` enum('active','revoked','expired') COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'active',
  `last_used_at` datetime DEFAULT NULL,
  `created_at` datetime NOT NULL DEFAULT (now()),
  `created_by` varchar(64) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `revoked_at` datetime DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_admin_tokens_token_hash` (`token_hash`),
  KEY `ix_admin_tokens_user` (`admin_user_id`),
  KEY `ix_admin_tokens_status` (`status`),
  KEY `ix_admin_tokens_kind` (`kind`),
  KEY `ix_admin_tokens_expires_at` (`expires_at`),
  CONSTRAINT `vangogh_admin_tokens_ibfk_1` FOREIGN KEY (`admin_user_id`) REFERENCES `vangogh_admin_users` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
""",
    # vangogh_admin_user_roles
    """
CREATE TABLE `vangogh_admin_user_roles` (
  `user_id` bigint NOT NULL,
  `role_id` bigint NOT NULL,
  `granted_at` datetime NOT NULL DEFAULT (now()),
  `granted_by` varchar(64) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  PRIMARY KEY (`user_id`,`role_id`),
  KEY `ix_admin_user_roles_role` (`role_id`),
  CONSTRAINT `vangogh_admin_user_roles_ibfk_1` FOREIGN KEY (`user_id`) REFERENCES `vangogh_admin_users` (`id`) ON DELETE CASCADE,
  CONSTRAINT `vangogh_admin_user_roles_ibfk_2` FOREIGN KEY (`role_id`) REFERENCES `vangogh_admin_roles` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
""",
    # vangogh_admin_users
    """
CREATE TABLE `vangogh_admin_users` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `username` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL,
  `password_hash` varchar(255) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `display_name` varchar(128) COLLATE utf8mb4_unicode_ci NOT NULL,
  `is_super` smallint NOT NULL DEFAULT '0',
  `status` enum('active','disabled') COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'active',
  `last_login_at` datetime DEFAULT NULL,
  `created_at` datetime NOT NULL DEFAULT (now()),
  `updated_at` datetime NOT NULL DEFAULT (now()),
  `created_by` varchar(64) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `lark_open_id` varchar(64) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `lark_union_id` varchar(64) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `lark_email` varchar(128) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_admin_users_username` (`username`),
  UNIQUE KEY `uq_admin_users_lark_open_id` (`lark_open_id`),
  KEY `ix_admin_users_status` (`status`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
""",
    # vangogh_audit_log
    """
CREATE TABLE `vangogh_audit_log` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `token_hash` varchar(64) DEFAULT NULL,
  `role_pack_id` bigint DEFAULT NULL,
  `tool` varchar(64) NOT NULL,
  `payload_hash` varchar(64) DEFAULT NULL,
  `tables` json DEFAULT NULL,
  `ok` smallint DEFAULT '0',
  `err_code` varchar(32) DEFAULT NULL,
  `latency_ms` int DEFAULT NULL,
  `rows_returned` int DEFAULT NULL,
  `ts` datetime DEFAULT (now()),
  `details` json DEFAULT NULL,
  `data_app_id` bigint DEFAULT NULL,
  `role_code` varchar(64) DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `ix_vangogh_audit_ts` (`ts`),
  KEY `ix_vangogh_audit_role` (`role_pack_id`),
  KEY `ix_audit_data_app` (`data_app_id`,`ts`),
  KEY `ix_audit_ts_role_code` (`ts`,`role_code`),
  KEY `ix_audit_ts_token` (`ts`,`token_hash`),
  KEY `ix_audit_token_ts` (`token_hash`,`ts`),
  KEY `ix_audit_ts_tool` (`ts`,`tool`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
""",
    # vangogh_change_proposal_revisions
    """
CREATE TABLE `vangogh_change_proposal_revisions` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `proposal_id` bigint NOT NULL,
  `source` enum('candidate','agent','human') COLLATE utf8mb4_unicode_ci NOT NULL,
  `author` varchar(64) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `payload` json NOT NULL,
  `rationale` text COLLATE utf8mb4_unicode_ci,
  `model_name` varchar(64) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `created_at` datetime NOT NULL DEFAULT (now()),
  PRIMARY KEY (`id`),
  KEY `ix_change_proposal_revisions_proposal` (`proposal_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
""",
    # vangogh_change_proposals
    """
CREATE TABLE `vangogh_change_proposals` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `source_feedback` bigint DEFAULT NULL,
  `source_material_id` bigint DEFAULT NULL,
  `target_kind` enum('metric','method','sql_template','table_doc','system_prompt','workflow','role_pack_version','system_agent','role_pack_meta') COLLATE utf8mb4_unicode_ci NOT NULL,
  `target_code` varchar(128) COLLATE utf8mb4_unicode_ci NOT NULL,
  `kind` enum('new','update') COLLATE utf8mb4_unicode_ci NOT NULL,
  `summary` varchar(255) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `base_payload` json DEFAULT NULL,
  `status` enum('draft','proposed','merged','rejected') COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'draft',
  `selected_revision_id` bigint DEFAULT NULL,
  `reviewer` varchar(64) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `merged_at` datetime DEFAULT NULL,
  `created_at` datetime NOT NULL DEFAULT (now()),
  `created_by` varchar(64) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `ix_change_proposals_status` (`status`),
  KEY `ix_change_proposals_source_feedback` (`source_feedback`),
  KEY `ix_change_proposals_source_material` (`source_material_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
""",
    # vangogh_data_app_api_keys
    """
CREATE TABLE `vangogh_data_app_api_keys` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `app_id` bigint NOT NULL,
  `key_hash` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL,
  `key_prefix` varchar(12) COLLATE utf8mb4_unicode_ci NOT NULL,
  `name` varchar(64) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `status` enum('active','revoked') COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'active',
  `expires_at` datetime DEFAULT NULL,
  `last_used_at` datetime DEFAULT NULL,
  `created_at` datetime DEFAULT (now()),
  `revoked_at` datetime DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_data_app_keys_hash` (`key_hash`),
  KEY `ix_data_app_keys_app` (`app_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
""",
    # vangogh_data_app_table_acl
    """
CREATE TABLE `vangogh_data_app_table_acl` (
  `app_id` bigint NOT NULL,
  `table_name` varchar(128) COLLATE utf8mb4_unicode_ci NOT NULL,
  `allowed_columns` json NOT NULL,
  `row_filter_sql` text COLLATE utf8mb4_unicode_ci,
  PRIMARY KEY (`app_id`,`table_name`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
""",
    # vangogh_data_app_templates
    """
CREATE TABLE `vangogh_data_app_templates` (
  `app_id` bigint NOT NULL,
  `template_code` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL,
  `granted_at` datetime DEFAULT (now()),
  PRIMARY KEY (`app_id`,`template_code`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
""",
    # vangogh_data_apps
    """
CREATE TABLE `vangogh_data_apps` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `code` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL,
  `name` varchar(128) COLLATE utf8mb4_unicode_ci NOT NULL,
  `description` text COLLATE utf8mb4_unicode_ci,
  `status` enum('active','disabled','archived') COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'active',
  `allow_free_sql` tinyint(1) NOT NULL DEFAULT '0',
  `rate_per_second` int DEFAULT NULL,
  `rate_per_minute` int DEFAULT NULL,
  `created_by` varchar(64) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `created_at` datetime DEFAULT (now()),
  `updated_at` datetime DEFAULT (now()),
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_data_apps_code` (`code`),
  KEY `ix_data_apps_status` (`status`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
""",
    # vangogh_feedback
    """
CREATE TABLE `vangogh_feedback` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `token_hash` varchar(64) DEFAULT NULL,
  `user_label` varchar(64) DEFAULT NULL,
  `role_pack_id` bigint DEFAULT NULL,
  `batch_id` varchar(64) DEFAULT NULL,
  `candidates_json` json NOT NULL,
  `status` enum('new','accepted','rejected') NOT NULL DEFAULT 'new',
  `assignee` varchar(64) DEFAULT NULL,
  `created_at` datetime DEFAULT (now()),
  `session_scenario` text,
  `expected_outcome` text,
  `candidate_decisions_json` json DEFAULT NULL,
  PRIMARY KEY (`id`),
  KEY `ix_vangogh_feedback_status` (`status`),
  KEY `ix_vangogh_feedback_created_at` (`created_at`),
  KEY `ix_vangogh_feedback_batch_id` (`batch_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
""",
    # vangogh_feedback_lark_messages
    """
CREATE TABLE `vangogh_feedback_lark_messages` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `feedback_id` bigint NOT NULL,
  `message_id` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL,
  `receiver_open_id` varchar(64) COLLATE utf8mb4_unicode_ci NOT NULL,
  `created_at` datetime NOT NULL DEFAULT (now()),
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_fb_lark_msg_message_id` (`message_id`),
  KEY `ix_fb_lark_msg_feedback` (`feedback_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
""",
    # vangogh_feedback_materials
    """
CREATE TABLE `vangogh_feedback_materials` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `source_feedback_id` bigint NOT NULL,
  `batch_id` varchar(64) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `role_pack_id` bigint DEFAULT NULL,
  `candidates_json` json NOT NULL,
  `status` enum('available','consumed','archived') COLLATE utf8mb4_unicode_ci NOT NULL DEFAULT 'available',
  `consume_count` int NOT NULL DEFAULT '0',
  `last_consumed_at` datetime DEFAULT NULL,
  `last_proposal_id` bigint DEFAULT NULL,
  `archived_by` varchar(64) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  `archived_reason` text COLLATE utf8mb4_unicode_ci,
  `archived_at` datetime DEFAULT NULL,
  `created_at` datetime NOT NULL DEFAULT (now()),
  `updated_at` datetime NOT NULL DEFAULT (now()),
  `session_scenario` text COLLATE utf8mb4_unicode_ci,
  `expected_outcome` text COLLATE utf8mb4_unicode_ci,
  PRIMARY KEY (`id`),
  KEY `ix_feedback_materials_status` (`status`),
  KEY `ix_feedback_materials_created_at` (`created_at`),
  KEY `ix_feedback_materials_last_proposal` (`last_proposal_id`),
  KEY `ix_feedback_materials_source_fb` (`source_feedback_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
""",
    # vangogh_method_defs
    """
CREATE TABLE `vangogh_method_defs` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `code` varchar(64) NOT NULL,
  `name` varchar(128) NOT NULL,
  `description` text NOT NULL,
  `enabled` tinyint(1) NOT NULL DEFAULT '1',
  `content_hash` varchar(64) NOT NULL DEFAULT '',
  `updated_at` datetime NOT NULL DEFAULT (now()),
  `script_example` mediumtext,
  `script_recommended_deps` varchar(255) DEFAULT NULL,
  `params_schema` json DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_vangogh_method_defs_code` (`code`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
""",
    # vangogh_metric_defs
    """
CREATE TABLE `vangogh_metric_defs` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `code` varchar(64) NOT NULL,
  `name` varchar(128) NOT NULL,
  `definition` text NOT NULL,
  `unit` varchar(32) DEFAULT NULL,
  `drilldown_dims` json DEFAULT NULL,
  `enabled` tinyint(1) NOT NULL DEFAULT '1',
  `content_hash` varchar(64) NOT NULL DEFAULT '',
  `updated_at` datetime NOT NULL DEFAULT (now()),
  `description` varchar(512) DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_vangogh_metric_defs_code` (`code`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
""",
    # vangogh_role_pack_operators
    """
CREATE TABLE `vangogh_role_pack_operators` (
  `role_pack_id` bigint NOT NULL,
  `admin_user_id` bigint NOT NULL,
  `granted_at` datetime NOT NULL DEFAULT (now()),
  `granted_by` varchar(64) COLLATE utf8mb4_unicode_ci DEFAULT NULL,
  PRIMARY KEY (`role_pack_id`),
  UNIQUE KEY `uq_rpo_admin_user` (`admin_user_id`),
  CONSTRAINT `vangogh_role_pack_operators_ibfk_1` FOREIGN KEY (`role_pack_id`) REFERENCES `vangogh_role_packs` (`id`) ON DELETE CASCADE,
  CONSTRAINT `vangogh_role_pack_operators_ibfk_2` FOREIGN KEY (`admin_user_id`) REFERENCES `vangogh_admin_users` (`id`) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
""",
    # vangogh_role_pack_versions
    """
CREATE TABLE `vangogh_role_pack_versions` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `role_pack_id` bigint NOT NULL,
  `version` varchar(32) NOT NULL,
  `manifest_json` json NOT NULL,
  `checksum` varchar(255) NOT NULL,
  `status` enum('draft','released') NOT NULL DEFAULT 'draft',
  `change_summary` text,
  `released_at` datetime DEFAULT NULL,
  `ever_released_at` datetime DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_pack_version` (`role_pack_id`,`version`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
""",
    # vangogh_role_packs
    """
CREATE TABLE `vangogh_role_packs` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `code` varchar(64) NOT NULL,
  `name` varchar(128) NOT NULL,
  `description` text,
  `current_version` varchar(32) DEFAULT NULL,
  `status` enum('draft','active','archived') NOT NULL DEFAULT 'draft',
  PRIMARY KEY (`id`),
  UNIQUE KEY `code` (`code`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
""",
    # vangogh_sql_templates
    """
CREATE TABLE `vangogh_sql_templates` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `code` varchar(64) NOT NULL,
  `name` varchar(128) NOT NULL,
  `sql` mediumtext NOT NULL,
  `params_schema` json DEFAULT NULL,
  `owner` varchar(64) DEFAULT NULL,
  `enabled` tinyint(1) NOT NULL DEFAULT '1',
  `content_hash` varchar(64) NOT NULL DEFAULT '',
  `updated_at` datetime NOT NULL DEFAULT (now()),
  `description` varchar(512) DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_vangogh_sql_templates_code` (`code`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
""",
    # vangogh_system_agents
    """
CREATE TABLE `vangogh_system_agents` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `name` varchar(64) NOT NULL,
  `version` varchar(32) NOT NULL,
  `content_md` mediumtext NOT NULL,
  `checksum` varchar(72) NOT NULL,
  `status` enum('draft','active','archived') NOT NULL DEFAULT 'draft',
  `change_summary` text,
  `updated_by` varchar(64) DEFAULT NULL,
  `created_at` datetime NOT NULL DEFAULT (now()),
  `updated_at` datetime NOT NULL DEFAULT (now()),
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_sys_agent_name_ver` (`name`,`version`),
  KEY `ix_sys_agent_name_status` (`name`,`status`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
""",
    # vangogh_system_prompts
    """
CREATE TABLE `vangogh_system_prompts` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `code` varchar(128) NOT NULL,
  `name` varchar(128) NOT NULL,
  `content` mediumtext NOT NULL,
  `enabled` tinyint(1) NOT NULL DEFAULT '1',
  `content_hash` varchar(64) NOT NULL DEFAULT '',
  `updated_at` datetime NOT NULL DEFAULT (now()),
  `description` varchar(512) DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_system_prompts_code` (`code`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
""",
    # vangogh_table_acl
    """
CREATE TABLE `vangogh_table_acl` (
  `role_pack_id` bigint NOT NULL,
  `table_name` varchar(128) NOT NULL,
  `allowed_columns` json NOT NULL,
  `row_filter_sql` text,
  PRIMARY KEY (`role_pack_id`,`table_name`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
""",
    # vangogh_tables_meta
    """
CREATE TABLE `vangogh_tables_meta` (
  `name` varchar(128) NOT NULL,
  `schema_name` varchar(64) DEFAULT NULL,
  `columns_json` json NOT NULL,
  `sensitivity` enum('public','internal','sensitive') NOT NULL DEFAULT 'internal',
  `description` text,
  `last_synced_at` datetime DEFAULT NULL,
  `source_code` varchar(32) DEFAULT NULL,
  `enabled` tinyint(1) NOT NULL DEFAULT '1',
  PRIMARY KEY (`name`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
""",
    # vangogh_token_role_packs
    """
CREATE TABLE `vangogh_token_role_packs` (
  `token_id` bigint NOT NULL,
  `role_pack_id` bigint NOT NULL,
  `granted_at` datetime DEFAULT (now()),
  `granted_by` varchar(64) DEFAULT NULL,
  `oa_ref` varchar(64) DEFAULT NULL,
  `pinned_version` varchar(32) DEFAULT NULL,
  PRIMARY KEY (`token_id`,`role_pack_id`),
  KEY `ix_vangogh_token_role_packs_role` (`role_pack_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
""",
    # vangogh_tokens
    """
CREATE TABLE `vangogh_tokens` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `token_hash` varchar(64) NOT NULL,
  `user_label` varchar(64) NOT NULL,
  `expires_at` datetime DEFAULT NULL,
  `status` enum('active','revoked','expired') NOT NULL DEFAULT 'active',
  `oa_ref` varchar(64) DEFAULT NULL,
  `created_at` datetime DEFAULT (now()),
  `revoked_at` datetime DEFAULT NULL,
  `last_used_at` datetime DEFAULT NULL,
  `first_used_at` datetime DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `token_hash` (`token_hash`),
  UNIQUE KEY `user_label` (`user_label`),
  KEY `ix_vangogh_tokens_status` (`status`),
  KEY `ix_vangogh_tokens_expires_at` (`expires_at`),
  KEY `ix_tokens_last_used_at` (`last_used_at`),
  KEY `ix_tokens_first_used_at` (`first_used_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
""",
    # vangogh_user_preference_revisions
    """
CREATE TABLE `vangogh_user_preference_revisions` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `token_id` bigint NOT NULL,
  `version` bigint NOT NULL,
  `content_hash` varchar(64) NOT NULL,
  `content_snapshot` mediumtext NOT NULL,
  `source_client` enum('claude','codex','cursor','admin','unknown') NOT NULL DEFAULT 'unknown',
  `created_at` datetime NOT NULL DEFAULT (now()),
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_user_pref_rev_token_ver` (`token_id`,`version`),
  KEY `ix_user_pref_rev_token_created` (`token_id`,`created_at`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
""",
    # vangogh_user_preferences
    """
CREATE TABLE `vangogh_user_preferences` (
  `token_id` bigint NOT NULL AUTO_INCREMENT,
  `content` mediumtext NOT NULL,
  `content_hash` varchar(64) NOT NULL,
  `version` bigint NOT NULL DEFAULT '1',
  `source_client` enum('claude','codex','cursor','admin','unknown') NOT NULL DEFAULT 'unknown',
  `sync_enabled` tinyint(1) NOT NULL DEFAULT '1',
  `created_at` datetime NOT NULL DEFAULT (now()),
  `updated_at` datetime NOT NULL DEFAULT (now()),
  PRIMARY KEY (`token_id`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
""",
    # vangogh_workflows
    """
CREATE TABLE `vangogh_workflows` (
  `id` bigint NOT NULL AUTO_INCREMENT,
  `code` varchar(128) NOT NULL,
  `name` varchar(128) NOT NULL,
  `workflow_md` mediumtext NOT NULL,
  `contract` json NOT NULL,
  `enabled` tinyint(1) NOT NULL DEFAULT '1',
  `content_hash` varchar(64) NOT NULL DEFAULT '',
  `updated_at` datetime NOT NULL DEFAULT (now()),
  `description` varchar(512) DEFAULT NULL,
  PRIMARY KEY (`id`),
  UNIQUE KEY `uq_workflows_code` (`code`)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_0900_ai_ci;
""",
]

# 建表顺序无关：外键检查在建表期间临时关闭。
_TABLE_NAMES = [
    "vangogh_admin_role_permissions",
    "vangogh_admin_roles",
    "vangogh_admin_tokens",
    "vangogh_admin_user_roles",
    "vangogh_admin_users",
    "vangogh_audit_log",
    "vangogh_change_proposal_revisions",
    "vangogh_change_proposals",
    "vangogh_data_app_api_keys",
    "vangogh_data_app_table_acl",
    "vangogh_data_app_templates",
    "vangogh_data_apps",
    "vangogh_feedback",
    "vangogh_feedback_lark_messages",
    "vangogh_feedback_materials",
    "vangogh_method_defs",
    "vangogh_metric_defs",
    "vangogh_role_pack_operators",
    "vangogh_role_pack_versions",
    "vangogh_role_packs",
    "vangogh_sql_templates",
    "vangogh_system_agents",
    "vangogh_system_prompts",
    "vangogh_table_acl",
    "vangogh_tables_meta",
    "vangogh_token_role_packs",
    "vangogh_tokens",
    "vangogh_user_preference_revisions",
    "vangogh_user_preferences",
    "vangogh_workflows",
]


def upgrade() -> None:
    op.execute("SET FOREIGN_KEY_CHECKS=0")
    try:
        for ddl in _TABLES:
            op.execute(ddl)
    finally:
        op.execute("SET FOREIGN_KEY_CHECKS=1")


def downgrade() -> None:
    op.execute("SET FOREIGN_KEY_CHECKS=0")
    try:
        for name in reversed(_TABLE_NAMES):
            op.execute(f"DROP TABLE IF EXISTS `{name}`")
    finally:
        op.execute("SET FOREIGN_KEY_CHECKS=1")
