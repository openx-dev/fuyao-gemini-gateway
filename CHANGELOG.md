# Changelog

本项目遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/) 与 [Semantic Versioning](https://semver.org/lang/zh-CN/)。

## [1.0.0] - 2026-12-09

### 新增

- 将同花顺扶摇四个 MCP 上游统一代理为只读金融工具面。
- 支持 MCP Streamable HTTP、OAuth 2.0 DCR、PKCE S256 与 Google 身份桥接。
- 支持 Gemini Custom App 默认 DCR 路径和高级手工公共客户端路径。
- 提供目录同步、风险分类、schema 冻结、工具审批、策略版本与回滚。
- 提供 Google `sub` 白名单、候选账号审批、账号级限流和登录 IP 持久化限流。
- 提供中文管理后台、初始化发布门禁、五阶段诊断、健康探针和仪表盘。
- 提供 Fernet 加密备份、密文下载、完整性校验、离线恢复和迁移前自动快照。
- 提供全链路 trace、脱敏审计、工具/账号哈希过滤与脱敏导出。
- 提供熔断、重试、并发闸、超时、2 MiB 响应上限和磁盘低水位写保护。
- 为只读工具输出标准 MCP ToolAnnotations，减少 Gemini 不必要的逐次确认。

### 修复

- 修正官方上游路径连字符与内部服务 ID 下划线不一致导致的 SSRF 校验误拒绝。
- 修正宝塔 ACME `/.well-known/` 规则遮蔽 OAuth 元数据的反向代理问题。
- 修正 Python wheel 未包含子包、管理模板、静态文件和 SQL 迁移的打包问题。

### 文档

- 增加部署、配置、开发、二次开发和代码导览文档。
- 增加贡献指南、安全策略、发布检查清单与自动化 CI。
