# RQG 开发入口

先读 [SKILL.md](SKILL.md) 和 [开发指南](references/develop_guide.md)。涉及架构与计划时使用[工程规划指南](maintainer/development/engineering-planning-guide.md)，在仓库外维护阶段计划和验收回执。

- 从真实误报、漏报或明确的接口契约确定输入和预期。旧测试变更先说明并取得授权。
- 测试写法见 [TEST.md](references/TEST.md)，规则含义见 [RULES.md](references/RULES.md)。通过公开入口核实行为。
- 发布前验证 Git 基线、受保护文件、Graph 来源和解压后可复现性。构建输出、离线依赖、审计报告与运行缓存留在仓库外。
