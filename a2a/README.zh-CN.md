# OpenAN Observability SDK for A2A（Python）

可选包，将官方 [`a2a-sdk`](https://pypi.org/project/a2a-sdk/) 的 OpenTelemetry
插件与 OpenAN A2A-T 属性增强组合使用。它**不复制**官方插件逻辑：主 Span、W3C
Trace 上下文传播和流生命周期仍由 `a2a.plugins.otel.OpenTelemetryPlugin` 负责。

依赖：`a2a-sdk[telemetry]>=1.4.1,<1.5`、`openan-observability-sdk>=1.0.0,<2`。

## 安装

该可选包尚未发布到 PyPI。请先安装核心 SDK（`openan-observability-sdk` 1.0.0），
再从本仓库安装适配包：

```bash
pip install -e a2a
```

## 用法

必须在创建 A2A 客户端或 `DefaultRequestHandlerV2` **之前**注册组合插件；它们在
构造时捕获全局插件管理器。

```python
from a2a import plugins
from openan_observability_sdk import ObservabilitySdk
from openan_observability_sdk_a2a import create_a2a_plugin

sdk = ObservabilitySdk.start()

# 必须在创建客户端 / 请求处理器之前调用。
plugins.set_global(create_a2a_plugin(sdk))

# 之后按常规方式创建 A2A 客户端或 DefaultRequestHandlerV2。
```

`create_a2a_plugin` 返回一个 `SequentialPluginManager`，其中顺序固定：

1. 官方 `OpenTelemetryPlugin(tracer_provider=observe.get_tracer_provider())`；
2. `OpenanEnrichmentPlugin(observe, options)`。

官方插件负责每次 A2A 调用的 `CLIENT`/`SERVER` 主 Span，以及 W3C Trace 上下文的
注入与提取。主 Span 的 instrumentation scope 保持官方值 `a2a-python-sdk.otel`。
增强插件只在官方 Span 为当前 Span 期间借用它：不会创建替代主 Span，也不会结束
官方主 Span。

### 增强内容

- 在官方 Span 上写入经核心校验的 OpenAN A2A 属性：`operation.name`
  （`gen_ai.agent.a2a.operation.name`）、任务/上下文/消息 ID、角色、分片数、扩展
  标识和推送通知配置 ID，均取自协议请求载荷。
- 仅对 `SendStreamingMessage` 和 `SubscribeToTask`：每个流事件创建一个
  `${operation}-event` 子 Span，流结束、出错或取消时创建一个 `${operation}-end`
  子 Span。子 Span 的 kind 与调用侧一致（`CLIENT`/`SERVER`），parent 为借用的官方
  Span，scope 为 `a2at.observability`。
- 流事件属性包括 `streaming-event`（proto 消息名，如
  `TaskStatusUpdateEvent`、`TaskArtifactUpdateEvent`、`Message`、`Task`）、任务
  状态（`task.status.state`，小写并去掉 `TASK_STATE_` 前缀）以及存在时的
  artifact 名称/append/last-chunk 标记。
- 仅客户端记录耗时指标：所有操作记录 `gen_ai.client.operation.duration`，流式调用
  额外记录 `gen_ai.agent.a2a.streaming.duration`。维度只有 `operation.name`，失败时
  增加 `error.type`（异常类名）。指标通过借用的官方 Span 作为上下文记录。服务端
  不记录耗时指标。

适配器不读取消息正文、artifact 内容、推送通知 URL/token 或认证请求头。事件和
错误子 Span 使用 OpenAN SDK 的 `a2at.observability` scope；与官方主 Span 的 scope
不同是预期结果。

`asyncio.CancelledError` 不算失败。其他异常会写入 `error.type` 并标记错误状态；
官方插件随后也会处理同一异常，因此最终官方 Span 上的 `error.type` 可能被官方值
覆盖，而指标使用异常类名。

### 可选回调

```python
from openan_observability_sdk_a2a import A2AEnrichmentOptions, create_a2a_plugin

def attributes(operation, request, side):
    # operation 如 "SendMessage"；side 为 "client" 或 "server"。
    # request 是 A2A 协议请求载荷。
    if operation == "SendMessage":
        return {"extension.name": "task-t", "task.type": "diagnosis"}
    return None

options = A2AEnrichmentOptions(attribute_provider=attributes)
plugins.set_global(create_a2a_plugin(sdk, options=options))
```

- `attribute_provider(operation, request, side)` 接收规范操作名、协议请求载荷
  （`ClientRequest.payload` 或 `ServerRequest.payload`）以及 `"client"` 或
  `"server"`。返回的映射会合并到协议属性之上；`operation.name` 始终保留规范值。
  返回非法映射、非法属性值或抛出异常时会记录 warning，并回退为仅使用协议属性。
- `response_observer(operation, request, response, span)` 同步执行，接收协议载荷。
  客户端 unary 成功时接收借用的官方 Span；流事件时接收 `-event` 子 Span；流结束时
  接收 `-end` 子 Span 和最后一个流事件。unary 失败时不调用。回调异常会被记录并
  忽略。不要结束借用的官方 Span；关闭该句柄是 no-op。

### 禁用行为

- 在构造插件前设置 `A2A_OTEL_PLUGIN_ENABLED=false` 会让官方插件变为 no-op：不会
  创建主 Span，增强逻辑也安全地不做任何事，不会自行创建替代 Span。
- OpenAN SDK 被禁用（`Observability.enabled` 为 false）时增强逻辑为 no-op；主 Span
  仍由官方插件控制。
- 未知或未来新增的 A2A SDK 方法名不会被增强；官方插件仍正常处理调用。

## 高级用法：手动组合

可以直接构造 `OpenanEnrichmentPlugin`，但必须保证官方插件注册在它**之前**：

```python
from a2a.plugins.manager import sequential
from a2a.plugins.otel import OpenTelemetryPlugin
from openan_observability_sdk_a2a import OpenanEnrichmentPlugin

manager = sequential(
    OpenTelemetryPlugin(tracer_provider=observe.get_tracer_provider()),
    OpenanEnrichmentPlugin(observe),
)
```

如果顺序相反或缺少官方插件，增强插件看不到官方 Span，会安全地不做任何事。

## 测试

在仓库虚拟环境中：

```powershell
$env:PYTHONPATH='a2a/src'
.\.venv\Scripts\python.exe -m unittest discover -s a2a/tests
```

POSIX shell：

```bash
PYTHONPATH=a2a/src .venv/bin/python -m unittest discover -s a2a/tests
```

本分支的 52 个测试在进程内使用真实安装的 `a2a-sdk` 插件与 proto 类型、内存 OpenTelemetry exporter 以及假客户端传输。测试不启动网络服务器，也不调用外部 A2A 对端。完整测试边界见[集成覆盖](../doc/zh/集成覆盖.md)。
