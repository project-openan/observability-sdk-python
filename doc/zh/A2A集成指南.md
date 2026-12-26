# A2A 集成指南

[English](../en/a2a-integration.md) · [文档索引](README.md) · [API 参考](API参考.md) · [OTel 映射说明](OTel映射说明.md) · [开发指南](开发指南.md)

`openan-observability-sdk-a2a` 是可选的 Python 包，提供两种观测 A2A 调用的方式。对官方内置 `a2a-sdk` 客户端与请求处理器，它在官方实验性 OpenTelemetry 插件之上增加 OpenAN A2A 属性、流子 Span 和客户端耗时指标。对不经过该插件的自定义 `ClientTransport` 与 `RequestHandler`，独立包装器创建主 Span 并输出相同的 OpenAN 遥测。核心 `openan-observability-sdk` 不依赖 A2A 或 `a2a-sdk`；只有安装这个可选适配包才会引入 `a2a-sdk`。

在插件路径上，适配包不复制、也不重新实现官方插件。主 `CLIENT`/`SERVER` Span 的创建、W3C Trace 上下文注入与提取、每个流事件和最终响应的处理以及错误状态，均由官方 `a2a.plugins.otel.OpenTelemetryPlugin` 负责。适配包的 `OpenanEnrichmentPlugin` 只在这份官方 Span 之上增加增强信息。包装器路径见[自定义传输与请求处理器](#自定义传输与请求处理器)。

## 各组件职责

| 组件 | 职责 |
|---|---|
| 官方 `OpenTelemetryPlugin` | 每次 A2A 调用创建一个主 `CLIENT`/`SERVER` Span；注入和提取 W3C `traceparent`/`tracestate`；处理每个流事件和最终响应；在官方 Span 上设置错误状态与官方属性；复用已有的 HTTP 或 gRPC 传输层 `SERVER` Span（`is_owned=False`，Span 生命周期仍由传输层持有）。 |
| `OpenanEnrichmentPlugin` | 通过 `observe.enrich_a2a_span()` 和 `observe.borrow_a2a_span()` 借用的 `ObservationSpan` 在官方 Span 上写入经校验的 OpenAN 协议属性；仅为两个流式操作创建 `${operation}-event` 与 `${operation}-end` 子 Span；记录仅客户端耗时指标。它不创建、也不结束主 Span，不读写官方插件的私有 `_SPAN_KEY` 状态。 |
| `OpenanA2ATransport` | 包装器路径：实现 `ClientTransport`；持有主 `CLIENT` Span、W3C 传播、流子 Span 和客户端耗时指标，并把所有传输方法委托给被包装实现。 |
| `OpenanA2ARequestHandler` | 包装器路径：实现 `RequestHandler`；持有主 `SERVER` Span，提取当前或传入的父级，记录流子 Span，并把所有处理器方法委托给被包装实现。 |

在官方 `wrap_client_call`、`wrap_server_call` 钩子执行期间，增强插件调用 `trace.get_current_span()`，仅当该 Span 正在录制、kind 与调用侧一致（`CLIENT` 或 `SERVER`），且公开属性 `a2a.method.name` 等于规范操作名时才附着。kind 或方法不匹配的录制中 Span 不会被修改，因此增强逻辑不会误改无关的应用 Span。

## 依赖与安装

| 依赖 | 版本与说明 |
|---|---|
| `a2a-sdk[telemetry]` | `>=1.4.1,<1.5`；使用 1.4.1 测试。官方 `OpenTelemetryPlugin` 标记为实验性，其 API 在该范围内仍可能演进。 |
| `openan-observability-sdk` | `>=1.0.0,<2` |
| Python | 3.10 或更高版本（适配包元数据要求） |

请先确保核心 SDK 1.0.0 已安装，然后在仓库根目录安装仓库内的可选包：

```bash
pip install -e a2a
```

也可以不安装，直接把仓库内源码加入模块搜索路径：

```powershell
$env:PYTHONPATH = 'a2a/src'
```

```bash
PYTHONPATH=a2a/src python your_app.py
```

适配包尚未作为独立包发布到 PyPI，因此本版本的安装方式不支持 `pip install openan-observability-sdk-a2a`。`a2a/` 源码和测试就在本仓库中。

## 注册组合插件

必须在创建 A2A 客户端或 `DefaultRequestHandlerV2` **之前**调用 `a2a.plugins.set_global(create_a2a_plugin(...))`。客户端、请求处理器和推送发送器在构造时捕获全局插件管理器，之后注册不会影响已经创建的实例。

下面是一个完整的客户端示例。它使用 `a2a-sdk` 1.4.1 发送一条流式消息，并在关闭前 flush SDK。

```python
import asyncio

from a2a import plugins
from a2a.client import ClientConfig, create_client
from a2a.types.a2a_pb2 import Message, Part, Role, SendMessageRequest
from openan_observability_sdk import ObservabilitySdk, SdkConfig
from openan_observability_sdk_a2a import A2AEnrichmentOptions, create_a2a_plugin


def add_attributes(operation, request, side):
    if operation == "SendMessage":
        return {"extension.name": "task-t", "task.type": "diagnosis"}
    return None


def observe_response(operation, request, response, span):
    # 同步回调；span 为借用句柄，不要结束官方主 Span。
    return None


async def main() -> None:
    sdk = ObservabilitySdk.start(SdkConfig(service_name="a2a-client"))
    try:
        # 必须在创建客户端或 DefaultRequestHandlerV2 之前执行。
        plugins.set_global(
            create_a2a_plugin(
                sdk,
                options=A2AEnrichmentOptions(
                    attribute_provider=add_attributes,
                    response_observer=observe_response,
                ),
            )
        )

        client = await create_client(
            "http://localhost:8000", ClientConfig(streaming=True)
        )
        request = SendMessageRequest(
            message=Message(
                message_id="message-1",
                context_id="context-1",
                role=Role.ROLE_USER,
                parts=[Part(text="diagnose the alarm")],
            )
        )

        async for event in client.send_message(request):
            payload = event.WhichOneof("payload")
            if payload is not None:
                print(payload)

        if not sdk.flush(timeout=10):
            raise RuntimeError("OTLP flush failed or timed out")
    finally:
        sdk.close()


if __name__ == "__main__":
    asyncio.run(main())
```

服务端在同一个 `plugins.set_global(...)` 调用之后创建 `DefaultRequestHandlerV2`，例如 `DefaultRequestHandlerV2(agent_executor=executor, task_store=task_store, agent_card=agent_card)`。

`create_a2a_plugin(sdk_or_observe, *, options=None)` 返回一个 `SequentialPluginManager`，其中插件顺序固定：

1. 官方 `OpenTelemetryPlugin(tracer_provider=observe.get_tracer_provider())`；
2. `OpenanEnrichmentPlugin(observe, options)`。

第一个参数可以是 `ObservabilitySdk`（工厂会调用 `sdk.observe()`）或 `Observability` 外观对象；传入其他值会抛出 `TypeError`，`OpenanEnrichmentPlugin` 只接受 `Observability`。`options` 必须是 `A2AEnrichmentOptions` 实例或 `None`。官方插件使用 OpenAN SDK 的 Tracer Provider，因此主 Span 与子 Span 共用 SDK 的 Resource 和导出管线。

手动组合插件时，必须把官方插件放在前面：

```python
from a2a.plugins.manager import sequential
from a2a.plugins.otel import OpenTelemetryPlugin
from openan_observability_sdk_a2a import OpenanEnrichmentPlugin

manager = sequential(
    OpenTelemetryPlugin(tracer_provider=observe.get_tracer_provider()),
    OpenanEnrichmentPlugin(observe),
)
```

如果顺序相反、缺少官方插件或官方插件被禁用，增强插件看不到官方 Span，会安全地不做任何事。不要重复注册官方插件，也不要同时启用 legacy A2A tracing；官方插件在构造时会关闭 legacy tracing。

## 记录的遥测数据

### 方法与 Span

适配包支持的全部 11 个 a2a-sdk 方法都会在客户端和服务端产生官方主 Span。只有两个流式操作会产生 `-event` 和 `-end` 子 Span。所有操作都记录客户端耗时指标；服务端不记录耗时指标。

| a2a-sdk 方法 | 规范操作名（Span 名称与 `operation.name`） | 主 Span | 两侧子 Span | 客户端耗时指标 |
|---|---|---|---|---|
| `send_message` | `SendMessage` | CLIENT 与 SERVER | 无 | `gen_ai.client.operation.duration` |
| `send_message_streaming` | `SendStreamingMessage` | CLIENT 与 SERVER | `SendStreamingMessage-event`、`SendStreamingMessage-end` | 两个耗时指标 |
| `subscribe` | `SubscribeToTask` | CLIENT 与 SERVER | `SubscribeToTask-event`、`SubscribeToTask-end` | 两个耗时指标 |
| `get_task` | `GetTask` | CLIENT 与 SERVER | 无 | `gen_ai.client.operation.duration` |
| `list_tasks` | `ListTasks` | CLIENT 与 SERVER | 无 | `gen_ai.client.operation.duration` |
| `cancel_task` | `CancelTask` | CLIENT 与 SERVER | 无 | `gen_ai.client.operation.duration` |
| `create_task_push_notification_config` | `CreateTaskPushNotificationConfig` | CLIENT 与 SERVER | 无 | `gen_ai.client.operation.duration` |
| `get_task_push_notification_config` | `GetTaskPushNotificationConfig` | CLIENT 与 SERVER | 无 | `gen_ai.client.operation.duration` |
| `list_task_push_notification_configs` | `ListTaskPushNotificationConfigs` | CLIENT 与 SERVER | 无 | `gen_ai.client.operation.duration` |
| `delete_task_push_notification_config` | `DeleteTaskPushNotificationConfig` | CLIENT 与 SERVER | 无 | `gen_ai.client.operation.duration` |
| `get_extended_agent_card` | `GetExtendedAgentCard` | CLIENT 与 SERVER | 无 | `gen_ai.client.operation.duration` |

上表的名称适用于官方插件自行创建的 Span。服务端调用运行在已有的 HTTP 或 gRPC 传输层 `SERVER` Span 内时，官方插件会复用该 Span：HTTP 传输 Span 的名称会被改为操作名，gRPC 传输 Span 保持原名，二者都保留传输层的 Instrumentation Scope。

### 主 Span、流子 Span 与生命周期

每次调用只有一个由官方插件持有的主 Span。只有 `SendStreamingMessage` 和 `SubscribeToTask` 会由增强插件创建子 Span：

- 钩子观察到的每个流事件创建一个 `${operation}-event` 子 Span，kind 与调用侧一致（`CLIENT` 或 `SERVER`），parent 为借用的官方主 Span，Scope 为 `a2at.observability`。
- 流到达最终响应时创建一个 `${operation}-end` 子 Span，无论流正常完成、失败、被取消还是消费者提前停止。它的 kind、parent 和 Scope 与事件子 Span 相同。如果一个事件都没有观察到，仍会创建该子 Span，此时 `response_observer` 的最后一个事件参数为 `None`。
- 从未被观察到的事件不会产生 `-event` Span。提前关闭异步流仍只会产生一个 `-end` Span 和一组客户端耗时样本。

unary 操作不会产生 `-event` 或 `-end` 子 Span。响应为最终响应时，官方插件结束主 Span；增强插件只通过借用句柄写入属性和状态。

### 客户端耗时指标

- 全部 11 个操作每次完成的客户端调用都会记录一次 `gen_ai.client.operation.duration`。
- `SendStreamingMessage` 和 `SubscribeToTask` 额外记录 `gen_ai.agent.a2a.streaming.duration`。两个流式指标使用同一耗时，从官方 wrap 钩子开始计时到最终响应。
- 两个直方图的单位均为秒，Meter Scope 为 `a2at.observability`。维度为 `operation.name`（导出为 `gen_ai.agent.a2a.operation.name`）、SDK 自动添加的 `gen_ai.system=a2a`，失败时还有取值为异常类名的 `error.type`。不会把其他属性用作指标维度。
- 记录样本时把借用的官方 Span 作为上下文传入，因此在采样和 Exporter 支持时，基于 Trace 的 exemplar 可以关联到主 Span。
- 服务端不记录耗时指标。

### 错误、取消与提前结束

- 除 `asyncio.CancelledError` 外的异常视为失败。增强插件会把异常类名（例如 `RuntimeError`）写入 `${operation}-end` 子 Span 和借用的官方主 Span 的 `error.type`，并设置错误状态；客户端指标也带上该 `error.type` 维度。已记录的流 `-event` Span 保持 OK。unary 失败不会调用 `response_observer`。
- 官方插件会在增强钩子之后，在自己的主 Span 上处理同一个错误，并可能用自己的值覆盖 `error.type`（例如 `builtins.RuntimeError`）。因此最终官方主 Span 上显示的是官方值，而增强的 `-end` Span 和客户端指标保留异常类名。unary 调用没有 `-end` Span，其指标仍使用异常类名。
- `asyncio.CancelledError` 不算失败：主 Span、子 Span 和指标都不写入 `error.type`，Span 走 OK 路径。流式调用被取消时，仍会生成 `-end` 子 Span 和客户端耗时样本。
- 提前停止流也不算失败。最终钩子仍会传入最终响应，因此增强插件会记录一个 `-end` 子 Span 和一组耗时样本。只有实际消费的事件才会产生 `-event` 子 Span。

### Instrumentation Scope

- 官方插件创建的主 Span 使用 Instrumentation Scope `a2a-python-sdk.otel`（官方插件还会把 `a2a-sdk` 版本设置为 Scope 版本）。
- OpenAN 的 `-event`/`-end` Span 和客户端指标使用 OpenAN SDK 的 Scope `a2at.observability`（不设置 Scope 版本）。
- 官方服务端插件复用传输层 `SERVER` Span 时，该 Span 保留传输层的 Instrumentation Scope。增强插件仍会向它写入 OpenAN 属性，并把 `a2at.observability` 子 Span 挂在它下面。

由于主 Span 由官方插件持有并被适配包复用，上述 Scope 差异是预期结果。不要只按单一 Scope 过滤预期的 A2A Trace 或指标。

## 属性映射

增强插件只读取协议标识和结构字段，不提取消息正文或分片内容、artifact 内容、推送通知 URL 或 token，也不读取认证请求头。官方插件会独立写入自己的属性。下面列出的是 OpenAN 增强写入的属性。

### 按操作记录的请求属性

空白字符串会被省略。`operation.name` 始终记录。`role` 记录为 proto 枚举名（如 `ROLE_USER`），未指定时省略。`parts.number` 在消息没有分片时也会记为 0；`extensions` 是以逗号连接的字符串，为空时省略。`task.status.state` 是去掉 `TASK_STATE_` 前缀并转为小写的 proto 枚举名（例如 `TASK_STATE_WORKING` 变为 `working`），未指定或无法识别时省略。

| 操作 | 读取的协议字段 | 记录的 OpenAN 属性 |
|---|---|---|
| `SendMessage`、`SendStreamingMessage` | 存在时的 `payload.message` | `task_id`（`message.task_id`）、`context_id`（`message.context_id`）、`message_id`（`message.message_id`）、`role`、`parts.number`（`len(message.parts)`）、`extensions` |
| `GetTask`、`CancelTask`、`SubscribeToTask` | `payload.id` | `task_id` |
| `ListTasks` | `payload.context_id` | `context_id` |
| `CreateTaskPushNotificationConfig` | `payload.task_id`、`payload.id` | `task_id`、`config_id` |
| `GetTaskPushNotificationConfig`、`DeleteTaskPushNotificationConfig` | `payload.task_id`、`payload.id` | `task_id`、`config_id` |
| `ListTaskPushNotificationConfigs` | `payload.task_id` | `task_id` |
| `GetExtendedAgentCard` | 无其他字段 | 只有 `operation.name` |

推送通知配置映射只读取 `task_id` 和配置 ID，不读取 `url`、`token` 或认证数据。`ListTasks` 读取请求的 `context_id`，而不是任务 ID。

### 导出的属性名

| OpenAN 短名称 | 导出的属性 | 类型与说明 |
|---|---|---|
| `operation.name` | `gen_ai.agent.a2a.operation.name` | 字符串；始终为规范操作名，事件 Span 和结束 Span 也写入 |
| `task_id` | `gen_ai.agent.a2a.task_id` | 字符串 |
| `context_id` | `gen_ai.agent.a2a.context_id` | 字符串 |
| `message_id` | `gen_ai.agent.a2a.message_id` | 字符串 |
| `role` | `gen_ai.agent.a2a.role` | 字符串，例如 `ROLE_USER` |
| `parts.number` | `gen_ai.agent.a2a.parts.number` | 整数 |
| `extensions` | `gen_ai.agent.a2a.extensions` | 字符串，以逗号分隔的扩展标识 |
| `config_id` | `gen_ai.agent.a2a.config_id` | 字符串 |
| `streaming-event` | `gen_ai.agent.a2a.streaming-event` | 字符串；仅事件 Span |
| `task.status.state` | `gen_ai.agent.a2a.task.status.state` | 字符串；仅事件 Span |
| `artifact.name` | `gen_ai.agent.a2at.artifact.name` | 字符串；仅事件 Span，且存在 artifact 且名称非空时记录 |
| `artifact.append` | `gen_ai.agent.a2at.artifact.append` | 布尔值；仅事件 Span |
| `artifact.last_chunk` | `gen_ai.agent.a2at.artifact.last_chunk` | 布尔值；仅事件 Span |
| `error.type` | `error.type` | 字符串；失败时写入增强的 `-end` Span；官方主 Span 上的值可能被官方插件覆盖 |

适配包不会把消息正文、artifact 文本/原始数据或 URL 复制到这些属性中。

### 流事件

客户端传输层传递的是 `StreamResponse` 包装，服务端处理器可能直接产出内部事件消息。映射同时接受两种形态：先通过 `payload` oneof 取出内部事件。

| 事件 proto 消息 | 除 `operation.name` 外的属性 |
|---|---|
| `TaskStatusUpdateEvent` | `streaming-event`、`task_id`、`context_id`、`task.status.state` |
| `TaskArtifactUpdateEvent` | `streaming-event`、`task_id`、`context_id`、`artifact.append`、`artifact.last_chunk`；存在 artifact 时还有 `artifact.name`（名称非空时）和 `parts.number`（`len(artifact.parts)`） |
| `Message` | `streaming-event`、`task_id`、`context_id`、`message_id`、`role`（未指定时省略）、`parts.number`、`extensions`（非空时） |
| `Task` | `streaming-event`、`task_id`（来自 `task.id`）、`context_id`、`task.status.state` |
| 其他或空事件 | `operation.name`；若载荷有 proto 消息名，还记录 `streaming-event` |

`streaming-event` 是 proto 消息名，例如 `TaskStatusUpdateEvent`、`TaskArtifactUpdateEvent`、`Message` 或 `Task`。即使 artifact 缺失，`artifact.append` 和 `artifact.last_chunk` 也会以布尔值记录。

## 回调选项

`A2AEnrichmentOptions` 是一个 dataclass，包含两个可选的同步回调，默认均为 `None`。它们在协议调用路径上运行，请保持快速且不抛异常。回调抛出的任何异常（包括 `asyncio.CancelledError`）都会被记录并忽略，不会影响 A2A 调用或流。

| 回调 | 签名 | 调用时机 | 约定 |
|---|---|---|---|
| `attribute_provider` | `(operation, request, side)`，返回映射或 `None` | 每次调用在官方主 Span 为当前 Span 时、调用继续之前调用一次；未知方法、OpenAN SDK 禁用或找不到官方 Span 时不调用。 | `operation` 为规范操作名；`request` 为协议请求载荷（`ClientRequest.payload` 或 `ServerRequest.payload`）；`side` 为 `"client"` 或 `"server"`。返回的 SDK 定义属性会合并到协议属性之上，但 `operation.name` 始终保留规范值。返回非映射、属性非法或抛出异常时会记录 warning，并回退为仅使用协议属性。 |
| `response_observer` | `(operation, request, response, span)`，返回 `None` | 成功的 unary 调用调用一次，传入借用的官方主 Span（服务端可能是复用的传输 Span）；流式调用在观察到每个事件时以 `-event` 子 Span 调用一次，流结束时再以 `-end` 子 Span 和最后一个已观察事件调用一次。失败的 unary 调用不调用；取消走成功路径。 | 接收钩子传入的原始协议载荷（客户端可能是响应包装，服务端流可能是原始事件）。回调异常会被记录并忽略。不要结束或关闭借用的官方 Span；关闭该句柄是 no-op。返回值被忽略。 |

`attribute_provider` 接收请求载荷，可返回核心信号定义允许的扩展属性，例如 `{"extension.name": "task-t", "task.type": "diagnosis"}`。`response_observer` 用于同步检查响应；借用的句柄仅在回调期间有效，不转移官方 Span 的所有权。

## 禁用与降级

| 条件 | 结果 |
|---|---|
| 在官方插件构造前设置 `A2A_OTEL_PLUGIN_ENABLED=false` | 官方插件变为 no-op：即使存在外层 Span，也不创建主 Span。增强插件找不到官方 Span，会安全地不执行任何操作：不创建替代主 Span、子 Span 或指标，也不调用回调。 |
| OpenAN SDK 被禁用（`SdkConfig(enabled=False)` 或 `sdk.set_enabled(False)`） | 之后的调用中增强逻辑为 no-op：不写 OpenAN 属性、不创建子 Span、不记录指标，也不调用回调。主 Span 与 W3C 传播仍由官方插件控制。 |
| 未知或未来新增的 a2a-sdk 方法 | 跳过增强；官方插件仍处理该调用并创建自己的 Span。 |
| 缺少官方插件、官方插件注册在增强插件之后，或官方 Span 不在录制 | 增强插件安全地不做任何事，不会退而使用无关的当前 Span。 |
| 官方插件的 `a2a.method.name` 属性改名或消失 | 增强插件无法识别官方 Span，会安全地不做任何事；A2A 调用不受影响。 |

环境变量在官方插件构造时读取，因此必须在调用 `create_a2a_plugin` 之前设置。不在录制中的官方 Span（例如被采样丢弃）同样不会被增强。

## 自定义传输与请求处理器

组合插件观测通过官方内置 `a2a-sdk` 客户端与 `DefaultRequestHandlerV2` 发起的调用。自定义 `ClientTransport` 或 `RequestHandler` 不会执行官方插件钩子，应显式包装：

```python
from openan_observability_sdk import ObservabilitySdk
from openan_observability_sdk_a2a import observe_a2a_request_handler, observe_a2a_transport

sdk = ObservabilitySdk.start()
transport = observe_a2a_transport(MyTransport(...), sdk)
handler = observe_a2a_request_handler(MyHandler(...), sdk)
```

`observe_a2a_transport(transport, sdk_or_observe, *, options=None)` 返回 `OpenanA2ATransport`；`observe_a2a_request_handler(handler, sdk_or_observe, *, options=None)` 返回 `OpenanA2ARequestHandler`。工厂函数接受 `ObservabilitySdk`（会调用 `sdk.observe()`）或 `Observability`。构造函数 `OpenanA2ATransport(transport, observe, options=None)` 与 `OpenanA2ARequestHandler(handler, observe, options=None)` 只接受 `Observability`。`options` 必须是 `A2AEnrichmentOptions` 实例或 `None`；参数类型非法时抛出 `TypeError`。

同一调用只能使用 `create_a2a_plugin` 或包装器之一，不能同时使用。若被包装实现已经执行官方插件钩子，再次包装会产生重复 Span 与指标。

| 包装器行为 | 说明 |
|---|---|
| 主 Span | 包装器为每个被观测调用创建并持有一个主 `CLIENT` 或 `SERVER` Span，使用规范操作名和 OpenAN Scope `a2at.observability`。它写入与插件路径相同的经校验协议属性，并应用相同的扩展规则。 |
| 覆盖的方法 | 除 `close` 外，所有 `ClientTransport` 方法都会产生 Span，包括 `get_extended_agent_card`。除 `on_get_extended_agent_card` 外，所有 `RequestHandler` 方法都会产生 Span。服务端 `on_get_extended_agent_card` 直接透传且不创建 Span，因为 A2A Trace 目录把 `GetExtendedAgentCard` 定义为仅客户端操作。 |
| 客户端传播 | 包装器把 W3C `traceparent`/`tracestate` 注入到 `ClientCallContext.service_parameters` 的副本中（调用方传入 `None` 时会创建上下文），不修改原上下文。 |
| 服务端父级 | 如果存在有效当前 Span，包装器以其为父级；否则从 `ServerCallContext.state["headers"]`（HTTP 请求头，键大小写不敏感）或 `state["grpc_context"].invocation_metadata()`（gRPC metadata，字符串键，字符串或 UTF-8 字节值）提取 W3C 上下文。两者都不存在时开始新的 Trace。Trace 请求头不会写入 Span 属性。 |
| 流 | 对 `SendStreamingMessage` 与 `SubscribeToTask`，包装器为每个事件创建一个 `${operation}-event` 子 Span，并在流结束、出错或提前关闭时创建一个 `${operation}-end` 子 Span。每个事件 Span 在事件被 `yield` 之前记录。消费者提前关闭时，包装器只关闭一次底层迭代器，记录结束子 Span 与客户端指标，主 Span 和结束 Span 保持成功状态。 |
| 错误与取消 | `asyncio.CancelledError` 不算失败。其他异常会把 `error.type` 设为异常类名并将主 Span 标记为错误。失败的流还会在 `-end` 子 Span 上写入 `error.type` 和错误状态。客户端耗时指标的失败维度同样包含 `error.type`。 |
| 客户端指标 | 客户端包装器为每个被观测操作记录 `gen_ai.client.operation.duration`，为流式操作额外记录 `gen_ai.agent.a2a.streaming.duration`，并以包装器主 Span 作为 exemplar 上下文。服务端包装器不记录耗时指标。 |
| 回调 | `attribute_provider` 在包装器主 Span 启动前调用（此时当前 Span 是环境上下文，不是新主 Span）。`response_observer` 在成功的 unary 调用后接收包装器主 Span，在每个流事件时接收 `-event` 子 Span，在流结束时接收 `-end` 子 Span 与最后一个事件；失败的 unary 调用不调用。回调异常会被记录并忽略；不要结束或关闭传给 observer 的 Span。 |
| SDK 禁用 | OpenAN SDK 禁用时，包装器透传调用与流，不创建 Span、指标或传播变更，也不调用回调。`A2A_OTEL_PLUGIN_ENABLED` 只控制官方插件路径，不会禁用包装器。 |

`OpenanA2ATransport.close()` 委托给底层传输。包装器实现 `a2a-sdk` 1.4.1 的 `ClientTransport` 与 `RequestHandler` 接口；未来 `a2a-sdk` 为这些接口新增的方法需要先更新包装器才能被观测。

## Java 对照

| Java SDK 组件 | Python A2A 适配包对应实现 |
|---|---|
| `ObservedClientTransport` | 插件路径中，官方 OTel 插件创建客户端 Span、注入和提取 W3C 上下文并持有其生命周期；增强插件补充 OpenAN 属性、流子 Span 和客户端耗时指标。对自定义传输，`OpenanA2ATransport` 持有主 Span 并输出相同的 OpenAN 遥测。 |
| `ObservedRequestHandler` / `ServerPublisher` | 插件路径中，官方 OTel 插件创建服务端 Span，增强插件补充 OpenAN 属性与流子 Span。已有 HTTP 或 gRPC 传输层 `SERVER` Span 时，官方插件以 `is_owned=False` 复用它，不创建重复 Span。对自定义请求处理器，`OpenanA2ARequestHandler` 持有服务端 Span，并以当前 Span 或提取的上下文作为父级。 |
| Java A2A 增强器 | 插件路径复用官方插件的基础 Span，补充 OpenAN 协议属性、`-event`/`-end` 子 Span 和客户端指标。包装器路径为官方插件无法看到的自定义实现创建自己的主 Span。 |
| `ObservedHttpHandler` | 不提供针对 JDK `HttpServer` 的单独 Python 包装。官方插件覆盖 `DefaultRequestHandlerV2`，`OpenanA2ARequestHandler` 覆盖自定义请求处理器，包括以 HTTP 或 gRPC 传输层服务端 Span 作为父级的情况。 |

本适配包不提供与 Java Log4j2 日志桥对应的 Python 能力；它只增加 Trace 与 Metric。

## 限制与验证

- 官方插件为实验性。请只在锁定范围内升级 `a2a-sdk`，并重新验证集成行为；未来版本可能改变插件 API 或其属性。
- 增强插件通过公开属性 `a2a.method.name` 和录制中 Span 的 kind 识别官方主 Span。如果官方插件改名或不再写入该属性，增强会安全地变为 no-op；协议调用仍由官方插件正常完成。
- 只有经过官方插件钩子路径的调用才会被自动增强。绕过官方已注册插件的自定义 transport 或 handler，只有使用 `observe_a2a_transport` 或 `observe_a2a_request_handler` 包装后才会被观测；适配包不会修改任意 A2A 代码。
- 适配包要求核心 `openan-observability-sdk>=1.0.0,<2`，并使用其 A2A Span 辅助接口和信号定义。
- 不要在组合管理器之外再注册第二个官方 `OpenTelemetryPlugin`，也不要同时启用 legacy A2A tracing。官方插件在构造时会关闭 legacy tracing。
- 映射有意忽略消息正文、artifact 内容、推送通知 URL 与 token 以及认证请求头。应用回调会接收原始协议请求和响应载荷，需自行妥善处理这些数据。

`a2a/tests` 下的适配包测试使用已安装的 `a2a-sdk` 1.4.1 插件与 proto 类型，以及内存 OpenTelemetry Exporter。可使用以下命令运行：

```powershell
$env:PYTHONPATH = 'a2a/src'
.\.venv\Scripts\python.exe -m unittest discover -s a2a/tests
```

```bash
PYTHONPATH=a2a/src .venv/bin/python -m unittest discover -s a2a/tests
```
