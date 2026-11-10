"""对外 SQL 取数服务（/api/v1）：数据应用通道。

外部系统（BI/ETL/业务工具）以 API key 身份取数，与 AI 角色包完全解耦；
安全链路（validate_sql / ACL / 脱敏 / 审计）与 MCP 链路同等强度，
见 gateway/query_service.py。
"""
