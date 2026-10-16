# AI 能力应用

本目录现属于独立 `neopm_ai` 后端。启动、账号、模型配置及 API 见 [项目说明](../README.md)。

核心文件：`models.py`（配置与任务）、`services.py`（执行编排）、`context.py`（文本文件及业务适配边界）、`scenarios.py`（场景）、`provider.py`（通用模型接入）、`security.py`（凭证和输入加密）。

原业务读取仅在测试替身中保留。`docs` 中保留历史需求、测试和目标架构，运行方式以根文档为准。原覆盖部署文件仅为历史记录，不适用于独立服务。
