# Changelog

本项目遵循 [Conventional Commits](https://www.conventionalcommits.org/)，版本号遵循语义化版本。

## [2.3.12] - 2026-12-12

### Added
- 品类基线扩充至 19 个：新增投影仪、制冰机、空气净化器、除湿机的核心参数、追问问题与问题维度。
- 扫码前置确认（`login_consent`）：未登录时先弹窗询问是否采集评论，用户同意后才出扫码；不再一上来直接弹码。
- 需求级回归测试 `tests/test_requirements.py`：漏斗档位、副本一致性、打分权重、预算硬约束、未知品类基线、同款去重、信源边界、链接核验、报告可解释性、尽调档位、CLI 端到端、文档-实现一致性。
- 扫码前置确认测试 `tests/test_login_consent.py`。

### Changed
- 交互契约：S1 需求澄清、P1 选型、登录确认三个节点优先使用宿主自带弹窗工具（`interaction.ask`）。
- `compare` / `analyze` 遇到 `needs_login` 返回 `login_consent` 询问结构，不再直接生成二维码。
- 报告链接核验：来源文只标「参考来源原文」，错配隐藏外链并提供「复制名称」。

### Fixed
- 三对打包副本（SKILL.md / data / fixtures）同步一致性由测试守门。

### Notes
- 已知阻塞：机房/云主机 IP 登录京东等平台易被风控，评论尽调建议在住宅网络或本地评论文件档（`--input`）下运行。
