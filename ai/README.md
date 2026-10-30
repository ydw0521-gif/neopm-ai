# AI 能力应用

本目录属于独立 `neopm_ai` 后端。当前功能、账号初始化和部署步骤见 [项目 README](../README.md)。

核心文件：`models.py`（配置与任务）、`services.py`（执行编排）、`context.py`（文本文件及业务适配边界）、`scenarios.py`（场景）、`provider.py`（通用模型接入）、`security.py`（凭证和输入加密）。助手、合同草稿与知识库实现分别位于对应子模块。

原业务数据读取与正式合同保存默认未接入，需配置实际业务适配器。需求与设计、修改记录、测试记录统一维护在项目根目录的 [docs](../docs/PRD.md)，本目录不再保留独立 docs。
