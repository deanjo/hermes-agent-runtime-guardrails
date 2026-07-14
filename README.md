# Hermes Agent Runtime Guardrails

Hermes Agent Runtime Guardrails 将与消息平台无关的工具结果治理和失败收敛能力做成独立、可复用的 Hermes 插件。

## Planned V1

- 普通文本和结构化文本最多 `8192 bytes / 200 lines`。
- 多模态结果中的图片等非文本内容保持原样。
- 将不同工具包装下的同根因失败归并计数。
- 缺凭据、401/403 等明确不可恢复失败可在第一次出现时停止。
- 普通重复失败优先复用 Hermes 原生 guardrail 配置。

## Current Status

`SCAFFOLD_ONLY`：仓库和 MIT License 已建立，插件实现与兼容测试将在工作区迁移 T4 中完成。本状态不代表功能已经实现或部署。

## Boundaries

- 本项目不包含 DingTalk 平台适配；DingTalk 能力归 `hermes-dingtalk-kit`。
- 默认只使用 Hermes 的公开 middleware/hook。
- 只有最新版公开接口无法表达首次 halt 时，才单独评估最小核心 PR。

## License

[MIT](LICENSE)
