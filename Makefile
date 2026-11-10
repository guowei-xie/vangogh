# vangogh 本地一键 demo。依赖：uv、Node.js 18+、Docker。
#
#   make demo          # 生成示范数据 → 起 MySQL → 迁移 → 写入全局资产与示范角色包 → 建超管
#   make run-gateway   # 终端 1：MCP 网关      http://127.0.0.1:8089
#   make run-admin     # 终端 2：运营后台      http://127.0.0.1:8090/vangogh/admin/
#   make db-down       # 停止并清空 demo MySQL

export VANGOGH_CONFIG ?= deploy/config/config.demo.ini
UV       ?= uv
ADMIN_USER ?= admin
WEB_DIR  := src/vangogh/admin/web

.PHONY: help install web demo-data db-up db-down migrate seed create-superuser demo run-gateway run-admin test

help:
	@grep -E '^[a-z-]+:.*?## ' $(MAKEFILE_LIST) | awk 'BEGIN{FS=":.*?## "}{printf "  %-18s %s\n",$$1,$$2}'

web: ## 构建后台前端（Python 包构建依赖其产物）
	cd $(WEB_DIR) && npm ci && npm run build

install: web ## 安装 Python 依赖（按 uv.lock）
	$(UV) sync --extra dev

demo-data: ## 生成虚构电商示范业务库 data/demo.duckdb
	$(UV) run python scripts/build_demo_duckdb.py --force

db-up: ## 启动 demo MySQL（docker compose）
	docker compose up -d --wait

db-down: ## 停止并删除 demo MySQL 数据卷
	docker compose down -v

migrate: ## 平台库迁移到最新
	$(UV) run alembic -c src/migrations/alembic.ini upgrade head

seed: ## 写入平台全局资产 + 示范角色包「电商经营分析师」
	$(UV) run python scripts/seed_globals.py
	$(UV) run python scripts/example_full_compose.py

create-superuser: ## 创建后台本地超管（ADMIN_USER=admin；密码交互输入或取 VANGOGH_ADMIN_PASSWORD）
	$(UV) run vangogh-admin create-superuser --username $(ADMIN_USER)

demo: install demo-data db-up migrate seed create-superuser ## 一键准备 demo 环境
	@echo ""
	@echo "demo 环境已就绪。另开两个终端分别执行：make run-gateway / make run-admin"
	@echo "后台地址：http://127.0.0.1:8090/vangogh/admin/"

run-gateway: ## 启动 MCP 网关（:8089）
	$(UV) run python -m uvicorn vangogh.gateway.server:app --port 8089

run-admin: ## 启动运营后台（:8090，API + SPA 同端口）
	$(UV) run python -m uvicorn vangogh.admin.server:app --port 8090

test: ## 运行测试
	$(UV) run python -m pytest -q
