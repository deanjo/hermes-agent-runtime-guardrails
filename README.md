# Hermes Agent Runtime Guardrails

结论：插件侧能力已经实现；缺凭据、401、403 在第一次、普通同根失败在第 4 次发出通用停止请求，真正停止本轮仍由 Hermes core（核心源码）consumer（消费方）完成。该 consumer 已在 fork 提交 `dd45532f563e72adcf0f605ff11ea441187232fc` 并提交官方 [PR #64895](https://github.com/NousResearch/hermes-agent/pull/64895)，但官方尚未合并，因此插件单独安装时仍只发请求，不会冒充已经停止。

## 当前状态

| 项目 | 状态 | 证据 |
|---|---|---|
| 文本结果上限 | `IMPLEMENTED` | `8192 UTF-8 bytes / 200 lines`，见 `hermes_runtime_guardrails/budget.py` |
| 多模态结果 | `IMPLEMENTED` | 官方顶层 `{_multimodal: true, content: [...]}` 保持同一对象；图片字段不变，只限制 `type=text` 的合计文本 |
| 跨包装根因计数 | `IMPLEMENTED` | `terminal` 与 `execute_code` 不进入根因键，第 4 次发通用 halt request |
| 普通重复失败 | `CORE_CONSUMER_REQUIRED` | count 1-3 不发停止请求，count 4 发 `hermes.tool_guardrail.request/v1` |
| 缺凭据、401、403 停止请求 | `IMPLEMENTED` | 首次结果带 `hermes.tool_guardrail.request/v1` |
| Hermes 真正停止本轮 | `REQUEST_CONSUMER_COMPLETE / REPEATED_WORDING_ADAPT_REQUIRED` | fork `dd45532f...` 已读取通用 request；发布前还需让 core 文案区分“首次不可重试”与“第 4 次普通重复” |
| 远程运行态 | `NOT_DEPLOYED` | 本仓库不执行 H1/H3 部署、重启或真实消息验收 |

## 插件做什么

1. 普通文本和 JSON（结构化文本）超过 `8192 bytes` 或 `200 lines` 时保留头尾并截断；再次处理截断结果不会继续变化。
2. 只有顶层 dict 同时满足 `_multimodal is True` 且 `content` 是 list，才按 Hermes 官方形状处理；保持同一对象并逐字节保留 `image/image_url/input_image`，只把所有 `type=text` 文本合计限制到 `8192 bytes / 200 lines`。普通业务 JSON 内嵌 `type: image` 仍受普通预算。
3. `NO_READY_POD` 这类明确错误码按 `错误码 + 业务目标摘要 + 环境 + 认证域` 计数；同一轮中，`terminal → execute_code → terminal → execute_code` 的同根计数为 `1 → 2 → 3 → 4`，前三次不发停止请求，第 4 次发通用 halt request；agong 与 payment 不会误合并。
4. 缺凭据、HTTP 401、HTTP 403 仍在第一次出现时写入通用 `guardrail_request`。

## 通用停止请求

插件通过 Hermes 公开的 `transform_tool_result`（工具结果转换钩子）返回 JSON。外层 `version` 只标识本插件 envelope；Hermes core 以后只应识别内层通用 schema，不能专门判断 `runtime-guardrails` 插件名。

```json
{
  "version": "hermes.runtime_guardrails/v1",
  "_runtime_guardrails_envelope": {
    "schema": "hermes.runtime_guardrails/v1",
    "kind": "failure_result"
  },
  "result": "{\"error\":\"missing API key\"}",
  "error": "MISSING_CREDENTIALS: missing API key",
  "failure": {
    "code": "MISSING_CREDENTIALS",
    "message": "missing API key",
    "tool_name": "terminal",
    "root_cause_key": "MISSING_CREDENTIALS|target=-|scope=-|auth=openai",
    "target_fingerprint": "-",
    "count": 1,
    "retryable": false
  },
  "native_guardrail": {
    "ordinary_repeats": "delegated",
    "consumer": "Hermes ToolCallGuardrailController.after_call"
  },
  "guardrail_request": {
    "schema": "hermes.tool_guardrail.request/v1",
    "action": "halt",
    "code": "missing_credentials",
    "message": "missing API key",
    "tool_name": "terminal",
    "root_cause_key": "MISSING_CREDENTIALS|target=-|scope=-|auth=openai",
    "count": 1,
    "first_seen": true,
    "turn_id": "turn-1",
    "tool_call_id": "call-1",
    "consumer_required": true
  }
}
```

通用 consumer（消费方）只接受 `schema="hermes.tool_guardrail.request/v1"` 且 `action="halt"`；错误 schema、未知 action、缺少 `code/message/tool_name/count` 都必须忽略。插件自身的幂等识别还会核对 marker、`failure/native_guardrail/result/error` 及 request 一致性；仅碰巧带同名 `version` 的业务 JSON 不会绕过预算。纯函数入口是 `hermes_runtime_guardrails.protocol.parse_halt_request()`。

当前官方提交 `569b912d7d0931c7256e9f5fb326609e9deda377` 尚不解析这个 request；fork `dd45532f...` 已用通用 controller seam（接缝：两部分连接点）消费 request，使首次不可重试错误或第 4 次普通同根失败都能在下一次模型调用前停止。该 fork 现有用户文案原本只面向不可重试错误，发布前还要适配普通重复停止的真实原因。core 只识别通用 schema，不读取本插件私有外层版本；在官方 PR #64895 合并前，发布清单必须同时固定兼容的 fork SHA，不能只装插件就声称“Hermes 已停止”。

## 正常安装流程

仓库发布到 GitHub 后，使用 Hermes 官方插件命令；不要向远程容器散落替换 Python 文件：

```bash
hermes plugins install deanjo/hermes-agent-runtime-guardrails --enable
hermes plugins update runtime-guardrails
hermes plugins remove runtime-guardrails
```

需要离线、固定文件哈希或演练回滚时，使用仓库内脚本。它只操作指定的 `HERMES_HOME`，不会编辑 `config.yaml`：

```bash
python3 scripts/manage_plugin.py install --source . --hermes-home /path/to/.hermes
python3 scripts/manage_plugin.py verify --source . --hermes-home /path/to/.hermes
python3 scripts/manage_plugin.py uninstall --source . --hermes-home /path/to/.hermes
python3 scripts/manage_plugin.py rollback --source . --hermes-home /path/to/.hermes
```

`release/plugin-files.json` 固定每个安装文件的 SHA-256；重复 install/uninstall/rollback 返回 `changed_count=0`，已有目录会先备份到 `$HERMES_HOME/plugin-backups/runtime-guardrails/`。

## 验证

测试只用 Python 标准库，不修改 Hermes 共用虚拟环境：

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s tests -v
```

覆盖项包括：中文 UTF-8 字节上限、200 行上限、合法 JSON、官方多模态同一对象与三类图片逐字节不变、多模态文本限流、内嵌 `type:image` 业务 JSON 仍截断、官方 `terminal/execute_code` 包装第 4 次发停止请求、agong/payment 隔离、分页/会话/业务 token 不误停、说明文字和否定句不误判为缺凭据、4015 不误判为 401、私有 envelope 严格识别、通用 request 严格解析、错误 schema/未知 action 忽略、安装/卸载/回滚幂等（重复执行结果不变）。当前全量为 `48/48 PASS`。

## 升级原则

升级 Hermes 时逐项归类，不永久保留补丁：

- 官方已经提供等价能力：以官方最新实现为准，删除本地重复实现。
- 官方没有等价能力：保留独立插件，并在新官方提交上重新跑全部测试。
- 官方接口改变但目标仍未覆盖：适配插件，不直接替换远程 core 文件。
- 真正停止能力进入官方前：使用最小、通用的两文件 core PR；`agent/tool_guardrails.py` 解析 `hermes.tool_guardrail.request/v1`，`run_agent.py` 区分“首次不可重试阻塞”“第 4 次普通同根重复”和“原生重复检测”的真实文案，两处都不 special-case（专门识别）第三方插件。

兼容基线和能力归类记录在 `release/compatibility.json`。本项目不包含 DingTalk 平台适配，也不负责 H1/H3 部署、重启或真实消息发送。

## License

[MIT](LICENSE)
