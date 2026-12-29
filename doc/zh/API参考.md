# OpenAN Python 可观测性 SDK：API 参考

[English](../en/api-reference.md) · [文档索引](README.md) · [配置指南](配置指南.md) · [信号目录](信号目录.md) · [OTel 映射说明](OTel映射说明.md) · [运维排障](运维排障.md) · [长周期任务与 Webhook](长周期任务与Webhook.md) · [A2A 集成指南](A2A集成指南.md) · [开发指南](开发指南.md)

本文介绍当前开发版本的公开 API，与 Java 核心 SDK v1.0.0 对齐。需要 Python 3.10 或更高版本。核心包覆盖 Java 核心模块；Java Log4j2 Appender 由标准库 `OpenanLoggingHandler` 替代，不移植 Java 专用 A2A 适配模块（`observability-sdk-a2a-java`）。可选的 `openan-observability-sdk-a2a` 包位于 `a2a/`，见 [A2A 适配包](#a2a-适配包可选)。所有时长指标单位为秒。核心 Tracer、Meter 和 Logger 使用 Instrumentation Scope `a2at.observability`（不设置 Scope 版本）；可选适配器保留官方插件对主 Span 的 Scope，其丰富数据使用 `a2at.observability`；独立的 transport/handler 包装器在 `a2at.observability` 下创建主 Span。[Java 到 Python API 映射](#java-到-python-api-映射)总结了常见习惯用法差异，但不是完整的 API 等价表。

## 包与入口

公开类从 `openan_observability_sdk` 导入。通常在应用启动时创建一个 `ObservabilitySdk`，并在应用停止时关闭。

```python
from openan_observability_sdk import ObservabilitySdk, SdkConfig

with ObservabilitySdk.start(SdkConfig(service_name="diagnosis-agent")) as sdk:
    observe = sdk.observe()
    # 使用 observe 记录 Trace、Metric 和 Log。
```

## `ObservabilitySdk`

### `start(config=None)`

将传入的配置（或 `SdkConfig()`）按受支持的环境变量解析、校验，并创建 Trace、Metric、Log 的 Exporter 及 OpenTelemetry Provider。非法配置会抛出 `ValueError`。未传入配置时使用 `SdkConfig()`，并读取支持的环境变量。三个 Provider 共用同一 Resource；`service.name` 为配置的 `service_name`，`service.instance.id` 遵循下述规则。

### `observe()`

返回此 SDK 实例关联的信号记录接口。

### `flush(timeout=10.0)`

最多等待 `timeout` 秒让待导出的 Trace、Metric 和 Log 完成。超时必须为有限非负秒数，默认 `10.0`。它为每个 Provider 启动一个 daemon 线程并调用该 Provider 的 `force_flush(timeout_millis=remaining)`，只等到截止时间。只有三个 Provider 线程均在截止时间内完成、全部返回成功，且自上次 `flush` 后（首次为启动后）未观测到新的 Exporter 失败时，才返回 `True`。Provider flush 返回 `False` 或抛异常、截止时间到达时仍有 Provider 线程运行，或出现新的导出失败时，返回 `False`。超时的 Provider flush 可能在 `flush()` 返回后继续在后台 daemon 线程运行；SDK 不会终止它。`force_flush(timeout)` 为别名。`True` 不证明 Collector 或后端已存储数据。

### `close()`

关闭 OpenTelemetry Provider 和 Exporter、释放资源，并删除当前配置的临时 PEM 文件（HTTP/protobuf 使用 DER CA 时创建）。重复调用安全。建议使用上下文管理器，确保代码块退出时完成关闭。`close()` 幂等且不会清除启用开关。需要 flush 结果时，请在 `close()` 前调用 `flush()`。

### 运行时控制与诊断

`enabled` / `is_enabled()` 表示 SDK 是否正在记录新观测数据；`set_enabled(bool)` 可在运行时修改，`close()` 后仍可调用（但不会重新打开已关闭的 SDK）。`close()` 幂等且不会清除启用开关。关闭开关前创建的 Span 仍可结束并导出；禁用不会清空已排队的观测数据。

`runtime_status()` 返回不可变快照，包含 `enabled`、`closed`、`reconfiguring`。`signal_definition_versions()` 返回随包 YAML 版本（`a2at`、`agent`、`workflow`，均为 `1.0.0`）。`diagnostic_summary()` 返回当前生效的非敏感导出配置，并附加 `sdkVersion`（来自 `importlib.metadata`，失败时为 `"unknown"`）和 Provider 固定来源字段；不包含 Header、路径或 TLS 材料。`export_failure_counts()` 返回按 `trace`、`metric`、`log` 统计的累计导出失败批次数；flush 或更新 Exporter 不会清零。上述返回值均为副本/只读映射。

`update_exporters(config)` 解析替换配置、构建替换 Exporter，用当前 Provider 的 `force_flush()` 排空，然后在保留当前 Provider 和 Instrument 的情况下替换 Exporter。被拒绝或失败时以 `bool` 返回而不抛异常。只允许修改 endpoint、protocol、headers、export timeout 和 TLS。服务名、Metric 间隔、直方图聚合、payload/脱敏策略以及 Span/Log 批处理参数在运行中的 Provider 上固定；`enabled` 既不比较也不会被应用。它不调用 `flush()`，不会因历史导出失败而拒绝，也不会推进 flush 的失败上报基线。被拒绝、已关闭、正在重配置、配置非法、构建失败或 Provider flush 失败时返回 `False`，并在 `openan_observability_sdk` Logger 上输出 `Observation exporter update failed reason=<REASON>`（`SDK_CLOSED`、`UPDATE_IN_PROGRESS`、`INVALID_CONFIG`、`PROVIDER_SETTINGS_CHANGED`、`EXPORTER_INIT_FAILED`、`FLUSH_FAILED` 或 `EXPORTER_SHUTDOWN_FAILED`）；更新过程中 SDK 被关闭时，替换 Exporter 会被 shutdown 且不会安装；旧 Exporter shutdown 失败返回 `False`，但不回滚已安装的替换。旧配置和已丢弃替换配置的临时证书文件按 `SdkConfig` 说明清理。

第三方埋点可通过 `get_tracer_provider()`、`get_meter_provider()`、`get_logger_provider()`、同名属性以及不可变的 `providers` 映射（`trace`、`metric`、`log`）访问低层 Provider；由 SDK 创建的 `observe()` 也提供相同 getter。Java 通过一个 `openTelemetry()` 对象暴露低层访问；Python 则分别暴露三个 Provider。

## `SdkConfig` 与 `BatchConfig`

显式设置优先于支持的 OpenTelemetry 环境变量。

| 字段 | 环境变量 | 默认值 | 说明 |
|---|---|---|---|
| `endpoint` | `OTEL_EXPORTER_OTLP_ENDPOINT` | gRPC：`http://localhost:4317`；HTTP/protobuf：`http://localhost:4318` | Collector 基础地址 |
| `protocol` | `OTEL_EXPORTER_OTLP_PROTOCOL` | `grpc` | `grpc` 或 `http/protobuf` |
| `service_name` | `OTEL_SERVICE_NAME` | `unknown_service` | OpenTelemetry `service.name` |
| `metric_interval` | `OTEL_METRIC_EXPORT_INTERVAL` | 60 秒 | 字段单位为秒，环境变量单位为毫秒；最小 1 毫秒 |
| `headers` | `OTEL_EXPORTER_OTLP_HEADERS` | 无 | 显式映射替代环境变量 Header，且不做百分号解码；名称归一化为小写 |
| `trusted_certificate` | `OTEL_EXPORTER_OTLP_CERTIFICATE` | 系统信任库 | PEM 证书、PEM bundle 或 DER X.509 CA；要求使用 `https`；空白环境变量视为未设置 |
| `client_certificate` + `client_private_key` | — | 无 | 双向 TLS 的 PEM 客户端证书和私钥；必须同时设置；要求使用 `https` |
| `export_timeout` | `OTEL_EXPORTER_OTLP_TIMEOUT` | 10 秒 | 字段单位为秒；允许 `0`（见超时说明） |
| `histogram_aggregation` | `OTEL_EXPORTER_OTLP_METRICS_DEFAULT_HISTOGRAM_AGGREGATION` | `explicit_bucket_histogram` | 也可为 `base2_exponential_bucket_histogram` |
| `capture_a2a_payloads` | — | `True` | `False` 时移除 A2A request/response 属性，结构化 `message` 正文替换为 `[REDACTED]` |
| `redact_sensitive_data` | — | `False` | 开启凭据/URL 清理及通用日志敏感键整值屏蔽 |
| `enabled` | — | `True` | 初始采集状态 |
| `span_batch` | — | 队列 2048、批次 512、延迟 5 秒、超时 30 秒 | Span 批处理参数；延迟和超时均接受 0 |
| `log_batch` | — | 队列 2048、批次 512、延迟 1 秒、超时 30 秒 | Log 批处理参数；延迟和超时均接受 0 |

`SdkConfig` 和 `BatchConfig` 都是 frozen dataclass。显式字段值优先于非空环境变量，每个选项独立解析。环境变量在 `start()` 或 `update_exporters()` 解析配置时读取。`BatchConfig` 校验正整数队列/批大小（批次不大于队列），以及有限非负的 `schedule_delay`/`export_timeout` 秒数。

HTTP/protobuf 请填写 Collector 基础 URL；SDK 会补上 `/v1/traces`、`/v1/metrics` 和 `/v1/logs`。环境变量 Header 值按 `%XX` 解码（`+` 解码为空格），名称归一化为小写；归一化后重名、控制字符或格式错误会被拒绝，错误信息不回显值。直接传给 `SdkConfig.headers` 的值保持原样，名称同样归一化为小写；重名、非法名称或控制字符会被拒绝。空白 `OTEL_EXPORTER_OTLP_CERTIFICATE` 视为未设置；显式空白或非法路径会被拒绝。`trusted_certificate` 要求 `https` endpoint，支持 PEM、PEM bundle 或 DER X.509 CA。DER CA 会转换为 PEM：gRPC 使用转换后的 PEM 字节作为根证书，HTTP/protobuf 使用系统临时目录中的临时 `.pem` 文件。该配置被成功的 `update_exporters()` 替换、失败或被拒绝的替换配置被丢弃，以及 `close()` 关闭当前配置时，SDK 会删除该临时文件；进程异常退出可能留下它。客户端证书和私钥仅支持 PEM，且必须同时配置；自定义 CA 或客户端证书要求 `https`。

OpenTelemetry Python 批处理器会忽略 `export_timeout_millis`，因此 SDK 将有效批处理超时应用到 OTLP 请求本身。Span 与 Log 的 Exporter 请求超时取有效 `SdkConfig.export_timeout` 与 `BatchConfig.export_timeout` 的较小值：`SdkConfig.export_timeout=0` 映射为一年（365 天），作为 Java“无截止时间”的实际近似（`None` 会回退到环境变量/默认值）；`BatchConfig.export_timeout=0` 映射为 30000 毫秒。Metric 直接使用 `SdkConfig.export_timeout`；周期 Metric reader 的 `export_timeout_millis` 仍由 `SdkConfig.export_timeout` 推导，零值使用 30000 毫秒。这些 Exporter 超时约束单次 OTLP 导出请求，不约束排队或整个批处理周期。`flush(timeout)` 是独立的硬截止等待，行为见上文；超时的 Provider flush 可能在后台继续。

`explicit_bucket_histogram` 对五个 A2A-T 时长直方图使用以秒为单位的固定边界（`0.001` 至 `3600`）；`base2_exponential_bucket_histogram` 对所有直方图使用指数直方图。MeterProvider 使用 `TraceBasedExemplarFilter`；`metric(..., span=span)` 可关联 Trace 以支持 exemplar 采样（仍需采样以及 Collector/后端支持才能看到 exemplar）。Tracer、Meter 和 Logger 使用 Instrumentation Scope `a2at.observability`。

`service.instance.id` 遵循 Java 规则：`OTEL_RESOURCE_ATTRIBUTES` 中最后匹配项优先，值会 trim 并 URL 解码（保留 `+`）；空白、非法或超过 200 字符时回退为 UUID。三个 Provider 共用同一 Resource，`service.name` 始终使用配置的 `service_name`。`ObservabilitySdk.instance_id(attributes=None)` 暴露同样的解析规则；传入字符串时将其作为 `OTEL_RESOURCE_ATTRIBUTES` 内容。

`SdkConfig` 实例上的 `config.diagnostic_summary(environ=None)` 返回不可变的字符串值映射，包含 `endpointOrigin`（仅 scheme 与 authority）、`protocol`、`serviceName`、ISO-8601 格式的 `metricInterval` 和 `exportTimeout`、`histogramAggregation`、`histogramAggregationSource`、`captureA2aPayloads`、`redactSensitiveData` 以及 `*Source` 键（`builder`、`environment` 或 `default`）。不包含 Header、路径或 TLS 材料。非法设置会使 `SdkConfig.resolve()` 抛出 `ValueError`，格式见[配置错误](配置指南.md#配置错误)。

## `Observability`

`sdk.observe()` 返回的对象用于记录 Trace、Metric 和 Log。属性名可使用 YAML 中的短名称或对应的 OpenTelemetry 名称；同一个属性不能同时传入两种形式。`enabled` / `is_enabled()` 暴露共享的启用开关。无效信号会被丢弃，诊断日志只输出固定 reason（`UNKNOWN_SIGNAL`、`INVALID_KIND`、`INVALID_ATTRIBUTE`、`INVALID_TYPE`、`INVALID_VALUE`、`MISSING_REQUIRED_ATTRIBUTE`、`INVALID_EXTENSION`、`INVALID_ARGUMENT` 或 `INTERNAL_ERROR`），不包含调用方提供的名称或值；记录失败不会抛给调用方。

### `trace(name, kind, attributes=None, parent=None)`

启动并返回 `ObservationSpan`。Workflow 和 Agent Span 使用 `SignalKind.INTERNAL`；A2A Span 使用 `CLIENT` 或 `SERVER`（仅 Client/仅 Server 的名称会被强制校验）。可选的 `parent` 或当前上下文设置父级。所有 A2A 流/订阅 `-event` 与 `-end` Span 都是普通父子 Span，使用该上下文，而不是 root+Link；无有效上下文时自然成为根 Span。Span 名称按原样导出。请在结束 Span 前通过 `span.attributes(...)` 或最终属性更新写入 `workflow.status`、`substep.status` 等终态；结束 Span 不会推断业务结果。

扩展规则与 Java 一致：`SendMessage`/`SendStreamingMessage` 合并所选扩展的 Span 属性；`SendStreamingMessage-event`/`-end` 和 `SendPushNotification` 只允许 `extension.name`（事件 Span 使用 stream-event 属性集）；`SubscribeToTask-event`/`-end` 及其他 A2A 名称拒绝扩展。未携带扩展时，`SendStreamingMessage-event` 和 `SubscribeToTask-event` 使用 stream-event 集合，其他 A2A Span 使用通用 Span 集合。

```python
from openan_observability_sdk import ObservabilitySdk, SignalKind

with ObservabilitySdk.start() as sdk:
    observe = sdk.observe()
    attrs = {"workflow.id": "wf-001", "workflow.type": "diagnosis", "workflow.status": "running"}
    with observe.trace("workflow", SignalKind.INTERNAL, attrs) as span:
        span.ok()
```

### `metric(id, value, attributes=None, *, span=None)`

记录 Metric 样本。值必须有限且非负；`NaN`、无穷大、负值（包括下溢的负浮点数）和布尔值会被拒绝。整数 Metric 要求 Python `int`；Histogram 可使用整数或浮点数。Metric 标识可使用 YAML 短名称、非 A2A Metric 的 A2A-T 前缀短名称或 OpenTelemetry 名称。A2A Metric 只接受无前缀名称并要求 `operation.name`；`gen_ai.system` 校验为小写 `a2a` 并由 SDK 写入。非 A2A Metric 要求配置的所有必填维度存在，字符串维度不能为空白。Instrument 名称和单位来自随包 YAML；时长 Metric 单位为秒。传入 `span` 后，会将其 OpenTelemetry 上下文关联到测量值，用于基于 Trace 的 exemplar 采样。

### `log(name, severity, body, attributes=None, *, span=None, context=None)`

记录结构化 Log。事件名称就是结构化信号名称（`message`、`workflow`、`step`、`substep` 或 `agent.lcm`），按原样导出。可将 Log 关联到 `ObservationSpan` 或 OpenTelemetry `Context`；两者都未传入时使用当前上下文。严重级别为 `TRACE`、`DEBUG`、`INFO`、`WARN`、`ERROR` 和 `FATAL`。消息 Log 需要已配置的 `extension.name`；命名日志包括 `workflow`、`step`、`substep`、`agent.lcm`。记录时间戳为当前时间。`capture_a2a_payloads=False` 时消息正文变为字面量 `[REDACTED]`，其他日志正文只做清理/截断。

### `log_record(severity, body, attributes=None, *, event_name=None, timestamp=None, exception=None, context=None)`

记录不使用预定义信号 Schema 的通用 OpenTelemetry Log。`timestamp` 接受带时区的 `datetime`（无时区按 UTC 处理）或从 Unix epoch 起算的非负纳秒整数；未提供时使用当前时间。属性支持字符串、布尔值、signed 64-bit 整数、有限浮点数和字符串数组；`None` 键/值、空白键、非有限数和不受支持的类型会被拒绝。`redact_sensitive_data=True` 时，匹配敏感键模式的键整值屏蔽，字符串和异常消息会被清理。异常只添加 `exception.type`（`module.qualname`）和 `exception.message`，不导出堆栈。`capture_a2a_payloads` 不影响通用日志或异常消息。

## `OpenanLoggingHandler`（标准库 logging）

`OpenanLoggingHandler(observe, *, event_name, marker=None, general=False, attributes=None)` 是 `logging.Handler`，通过传入的 `Observability` 门面导出 Python 日志记录；它对应 Java Log4j2 Appender，不新增运行时依赖。`observe` 必须是 `Observability`；`event_name` 必须为非空白字符串；`marker` 为 `None` 或非空白字符串；`attributes` 为 `None` 或映射。构造时非法参数抛出 `TypeError` 或 `ValueError`。`emit` 期间的导出失败交由 `Handler.handleError` 处理（遵循 `logging.raiseExceptions`），不会向日志调用抛出异常。模块导出常量 `OPENAN_MARKER_ATTRIBUTE`（值为 `"openan_marker"`）作为 marker 的 `extra` 键。可运行示例见 [`examples/logging_handler.py`](../../examples/logging_handler.py)，演示结构化与通用模式以及通过 `traceId`/`spanId` 关联 trace。

- **marker opt-in：** 设置 `marker` 时，仅当记录的 `extra` 中 `openan_marker` 等于该 marker，或其值为包含该 marker 的 list/tuple/set/frozenset 时才导出。`marker=None` 时导出到达 handler 的每条记录。marker 字段永不作为属性导出。
- **属性：** 先复制静态 `attributes` 映射；`LogRecord` 的非标准字段（`record.__dict__` 中非标准 `LogRecord` 属性、也非 Formatter 添加的 `message`/`asctime` 的条目）覆盖同名键。支持带点名称。标准字段（`msg`、`args`、`levelname`、`name`、`pathname`、`lineno`、`exc_info`、`exc_text`、`stack_info`、`created`、`message`、`asctime` 以及其他标准 `LogRecord` 属性）和 `openan_marker` 永不导出。属性值必须被 SDK 接受（字符串、布尔值、signed 64-bit 整数、有限浮点数或字符串数组）；SDK 拒绝的记录会被 handler 吞掉而不抛异常。
- **模式：** `general=False`（默认）调用 `observe.log(event_name, severity, message, attributes, context=...)`。事件必须是结构化 Log 名称，属性必须满足其随包发布的定义（`message` 需要 `extension.name` 和 `task.type`；导出的消息属性使用 `gen_ai.agent.a2at.*` 前缀）。时间戳由 SDK 指定，且不导出异常。`general=True` 调用 `observe.log_record(severity, message, attributes, event_name=event_name, timestamp=datetime.fromtimestamp(record.created, timezone.utc), exception=..., context=...)`；仅当 `record.exc_info[1]` 是有效异常时才传入，因此记录携带 `exception.type`/`exception.message`，不包含堆栈。
- **级别：** `levelno >= logging.CRITICAL` → `FATAL`，`>= logging.ERROR` → `ERROR`，`>= logging.WARNING` → `WARN`，`>= logging.INFO` → `INFO`，`>= logging.DEBUG` → `DEBUG`，否则 `TRACE`。自定义级别遵循相同阈值；也可用 handler 自身的级别在导出前过滤。`record.getMessage()` 会解析 `%` 参数。
- **Trace 上下文：** 属性中的 `traceId`/`spanId` 会被移除。若二者均为非零 W3C hex 字符串（32 位与 16 位），会在 root 上下文之上构造 remote sampled 父 `SpanContext`。通用模式在当前 Span 有效时使用当前上下文，否则回退到 remote 上下文（或当前上下文）；结构化模式在 remote 上下文有效时优先使用它，否则使用当前上下文。
- **生命周期与安全：** `close()` 只关闭 handler，不会 flush 或关闭 SDK；`close()` 之后的 `emit` 为 no-op。重入导出（handler 正在导出时又产生日志）会被抑制。SDK 关闭后记录会被丢弃且不抛异常。应用退出时请先从 logger 摘除并关闭 handler，再调用 `sdk.flush()`/`sdk.close()`，避免 SDK 关闭过程中的日志再被捕获。

### `enrich_a2a_span(span, name, attributes)` 与 `borrow_a2a_span(span, name, attributes)`

`enrich_a2a_span` 为已有录制中的 OpenTelemetry Span 补充属性；仅当 SDK 启用、Span 正在录制且名称是已配置 A2A 名称时返回 `True`。不创建或结束 Span，不要求必填属性，使用与 `trace()` 相同的扩展规则，并按策略移除 payload。`borrow_a2a_span` 返回 `ObservationSpan`（`owned=False`），其 `context` 将底层 Span 叠加到当前上下文；关闭/结束句柄不会结束底层 Span。无效输入分别返回 `False`/`None`。

A2A Trace 名称使用 JSON-RPC 方法名，例如 `SendMessage`、`SendStreamingMessage`、`SubscribeToTask`、`GetTask`、`CancelTask`、`ListTasks` 和推送通知配置方法。`GetExtendedAgentCard` 与 `SendPushNotification` 仅支持 Client。流/订阅 `-event` Span 可记录任务状态及 Artifact 属性。消息 Log 使用名称 `message`。`SignalNames` 暴露与 Java 类一致的 Trace、Metric、Log 和属性输入名常量。

## `ObservationSpan`

`ObservationSpan` 支持上下文管理器。退出代码块时会结束 Span；重复调用 `close()` 或 `end()` 安全。

| 方法或属性 | 说明 |
|---|---|
| `valid` | 信号是否通过校验并创建了 Span |
| `context` / `span_context` | OpenTelemetry 上下文和 Span 上下文 |
| `attributes(mapping)` | 添加该 Trace 定义允许的属性；无效更新为原子丢弃，并输出固定诊断 reason |
| `ok()` | 将 Span 状态设为 OK |
| `error()` / `error(exception)` | `error()` 仅将状态设为 ERROR。`error(exception)` 添加 `exception` 事件，仅包含 `exception.type`（`module.qualname`）和清理后的 `exception.message`（不导出堆栈），并设为 ERROR；`error(None)` 会报错 |
| `make_current()` | 使该 Span 成为当前上下文的上下文管理器 |
| `close()` / `end()` | 结束自有 Span；无操作/借用句柄安全，借用句柄不会结束底层 Span |

## `TraceContextPropagation` 与 `TaskTraceContext`

`inject(carrier, context=None, *, setter=None)` 从传入或当前上下文写入 W3C `traceparent`/`tracestate`。`extract(carrier, getter=None)` 从 root 上下文提取，避免继承无关的工作线程上下文；`extract_to_current(carrier, getter=None)` 是上下文管理器，以当前上下文为 base 提取并 attach，供 `with` 使用。`capture()` 返回当前上下文；`run_with_extracted(carrier, callback, getter=None)` 在 root 提取的上下文中运行回调；`wrap(context, task)` 返回在指定上下文运行的 callable，任务结束后（包括抛异常时）恢复工作线程原有上下文。`wrap_consumer(context, callback)` 返回接受一个参数的 callable，`wrap_bi_consumer(context, callback)` 返回接受两个参数的 callable；两者都在指定上下文运行回调并在结束后恢复原上下文。`wrap_executor(executor)` 返回 Executor 代理，要求被包装对象提供 `submit`、`map` 和 `shutdown`，在每次 `submit()` 或 `map()` 调用时捕获当前上下文，转发这些方法，并把其他属性委托给被包装的 Executor。这些辅助方法分别对应 Java 的 `wrapConsumer`、`wrapBiConsumer` 和 `wrap(Executor)`。Python 没有 Java `Executor` 接口；请将 `concurrent.futures.Executor` 传给 `wrap_executor()`，或在提交处包装 callable。载体可以是 Mapping；自定义 getter 可以是 `(carrier, key)` 可调用对象，或带 `get(carrier, key)`（可选 `keys(carrier)`）的对象；自定义 setter 可以是 `(carrier, key, value)` 可调用对象，或带 `set(carrier, key, value)` 的对象。不传播 baggage。

`TaskTraceContext.capture(context=None)` 从当前或传入上下文只捕获 W3C Trace Header，无有效 Span 时返回 `None`。`TaskTraceContext.from_headers(headers)` 要求传入映射，只读取小写 `traceparent`/`tracestate` 字符串值，忽略其他字段，校验提取的 SpanContext；缺失或非法时返回 `None`；传入 `None` 或非映射会抛出 `ValueError`。`headers` 是冻结的 `MappingProxyType`；`restore()` 从 root 上下文提取并返回远程 OpenTelemetry `Context`，独立于当前工作线程上下文。认证、任务查找与匹配、访问控制、持久化、过期和幂等均由宿主负责；不要信任未认证 Webhook 提供的载体。详见[长周期任务与 Webhook](长周期任务与Webhook.md)。

```python
headers: dict[str, str] = {}
with observe.trace("SendMessage", SignalKind.CLIENT, {"operation.name": "SendMessage"}) as client:
    with client.make_current():
        TraceContextPropagation.inject(headers)
        saved = TaskTraceContext.capture()

with TraceContextPropagation.extract_to_current(headers):
    with observe.trace("SendMessage", SignalKind.SERVER, {"operation.name": "SendMessage"}) as server:
        server.ok()
```

## `A2AStreamCancellation`

`A2AStreamCancellation` 是 OpenTelemetry `SpanProcessor`，注册在批 Span 处理器之前。`with A2AStreamCancellation.make_current(extension=None):` 标记同步流取消调用；服务端 `SendStreamingMessage-end` Span 会写入 `gen_ai.agent.a2a.operation.name=SendStreamingMessage`、`a2a.stream.cancelled=True`，并在扩展是已配置扩展名时写入 `gen_ai.agent.a2at.extension.name`。

## A2A 适配包（可选）

`openan-observability-sdk-a2a` 是可选的 Python 包，提供两种观测路径。对官方内置 `a2a-sdk` 客户端与请求处理器，它复用官方实验性 `a2a.plugins.otel.OpenTelemetryPlugin` 创建主 `CLIENT`/`SERVER` Span、传播 W3C 上下文并管理流生命周期。对不经过该插件的自定义 `ClientTransport` 与 `RequestHandler`，独立包装器创建并持有主 Span，输出相同的 OpenAN 遥测。核心 SDK 不依赖它，且它尚未单独发布到 PyPI。该包导出：

- `create_a2a_plugin(sdk_or_observe, *, options=None)`：返回 `SequentialPluginManager`，其中官方插件在前、`OpenanEnrichmentPlugin` 在后；`sdk_or_observe` 可以是 `ObservabilitySdk` 或 `Observability`。
- `A2AEnrichmentOptions(attribute_provider=None, response_observer=None)`：保存可选的同步回调。`attribute_provider(operation, request, side)` 返回要合并到协议映射之上的属性；`response_observer(operation, request, response, span)` 观察 unary 与流结果。
- `OpenanEnrichmentPlugin(observe, options=None)`：用于手动组合的增强插件；必须把官方插件注册在它之前。
- `observe_a2a_transport(transport, sdk_or_observe, *, options=None)` 与 `observe_a2a_request_handler(handler, sdk_or_observe, *, options=None)`：为自定义实现返回 `OpenanA2ATransport` 与 `OpenanA2ARequestHandler`；`sdk_or_observe` 可以是 `ObservabilitySdk` 或 `Observability`。
- `OpenanA2ATransport(transport, observe, options=None)` 实现 `ClientTransport`；`OpenanA2ARequestHandler(handler, observe, options=None)` 实现 `RequestHandler`。两者的构造函数只接受 `Observability`；`options` 必须是 `A2AEnrichmentOptions` 实例或 `None`。

请在创建客户端或 `DefaultRequestHandlerV2` 之前调用 `plugins.set_global(create_a2a_plugin(sdk))`。增强逻辑在官方主 Span 上写入经校验的 OpenAN 属性，为 `SendStreamingMessage` 与 `SubscribeToTask` 增加 `-event`/`-end` 子 Span，并在 `a2at.observability` Scope 下记录仅客户端的 `gen_ai.client.operation.duration` 与流式耗时；服务端不记录耗时指标。官方插件创建的 Span 使用 `a2a-python-sdk.otel` Scope；被复用的传输层服务端 Span 保留传输层 Scope。增强逻辑不创建、也不结束主 Span。安装方式、方法与属性表、回调、禁用行为及限制见 [A2A 集成指南](A2A集成指南.md)。

仅对不执行官方插件钩子的自定义 transport 或请求处理器使用包装器；同一次调用不要同时使用插件和包装器。包装器在 `a2at.observability` Scope 下创建主 Span、写入经校验的协议属性、注入或提取 W3C 上下文、增加 `-event`/`-end` 流子 Span，并记录仅客户端的耗时指标。除 `close` 外的所有 `ClientTransport` 方法都会产生 Span；除 `on_get_extended_agent_card` 外的所有 `RequestHandler` 方法都会产生 Span，该服务端方法直接透传且不创建 Span。SDK 禁用时，包装器透传调用，不产生 Span、指标、传播变更或回调。父级选择、错误与取消行为及回调时机见集成指南。

## Java 到 Python API 映射

Python API 在可行范围内镜像 Java 核心 SDK v1.0.0 的行为，但不是逐行移植。下表将常见 Java 习惯用法映射到 Python。Java 专用 A2A 适配模块（`observability-sdk-a2a-java`）和 Java `Executor` 接口不在移植范围内；Java Log4j2 Appender 对应 `OpenanLoggingHandler`。

| Java 习惯用法 | Python 对应写法 | 说明 |
|---|---|---|
| `SdkConfig.builder()...build()` 及嵌套批处理 Builder | `SdkConfig(...)` 和 `BatchConfig(...)` frozen dataclass | 字段为 snake_case 关键字参数；`start()` 负责解析和校验 |
| `Duration`、`TimeUnit` | 以 `float` 或 `int` 表示的秒：`metric_interval`、`export_timeout`、`BatchConfig.schedule_delay`、`BatchConfig.export_timeout`、`flush(timeout)` | OpenTelemetry 环境变量中的时长仍为毫秒 |
| `try (var sdk = ObservabilitySdk.start(...))` / `AutoCloseable` | `with ObservabilitySdk.start(...) as sdk:` 或 `sdk.close()` | `ObservationSpan`、`make_current()`、`A2AStreamCancellation.make_current()` 和 `TraceContextPropagation.extract_to_current()` 都是上下文管理器 |
| `makeCurrent()` 返回的 `Scope` | `with span.make_current():` 或 `with TraceContextPropagation.extract_to_current(...):` | 退出代码块时恢复之前的上下文 |
| `CompletableResultCode updateExporters(SdkConfig)` | `update_exporters(config) -> bool` | `False` 表示被拒绝或失败；旧 Exporter shutdown 失败返回 `False` 但不回滚；语义见上文 |
| `boolean flush(long timeout, TimeUnit unit)` | `flush(timeout_seconds) -> bool`；`force_flush()` 为别名 | 在 daemon 线程上执行硬截止等待；超时的 Provider flush 可能在后台继续 |
| `Optional<T>` 或 `null` 结果 | `None`（如 `TaskTraceContext.capture()`、`TaskTraceContext.from_headers()`、`borrow_a2a_span()`） | `saved.headers` 是只读映射，不是 `ObservationSpan` |
| `wrap(Context, Runnable)` / `wrap(Context, Callable)` | `wrap(context, task)` | 返回 callable，在任务成功或抛异常后都恢复工作线程原有上下文 |
| `wrapConsumer(Context, Consumer)` / `wrapBiConsumer(Context, BiConsumer)` | `wrap_consumer(context, callback)` / `wrap_bi_consumer(context, callback)` | 一个和两个参数的回调；成功或失败后都恢复上下文 |
| `wrap(Executor)` | 对 `concurrent.futures.Executor` 调用 `wrap_executor(executor)` | 在每次 `submit()` 或 `map()` 调用时捕获当前上下文；Python 没有 Java `Executor` 接口，请在提交处包装或使用该代理 |
| `observe().openTelemetry()` | `get_tracer_provider()`、`get_meter_provider()`、`get_logger_provider()`、同名属性和 `providers` | Python 分别暴露三个 Provider，没有合并为一个 `OpenTelemetry` 对象 |
| Builder `header(name, value)` / `headers(Map)` | `SdkConfig(headers={...})` | 显式 Header 整体替代环境变量集合；值保持原样，名称归一化为小写 |
| `isEnabled()` / `setEnabled(boolean)` | `enabled` 属性、`is_enabled()`、`set_enabled(bool)` | `close()` 不会清除启用开关 |
| `runtimeStatus()`、`signalDefinitionVersions()`、`diagnosticSummary()`、`exportFailureCounts()` | `runtime_status()`、`signal_definition_versions()`、`diagnostic_summary()`、`export_failure_counts()` | snake_case 方法返回不可变快照 |
| `span.error()` / `span.error(Throwable)` | `span.error()` / `span.error(exception)` | `error(exception)` 添加不带堆栈的 `exception` 事件；`error(None)` 会报错 |
| Log4j2 Appender（`OpenanObservabilityLog4j2Appender`） | `OpenanLoggingHandler` | 标准库 `logging.Handler`；`marker` opt-in，`general=True` 携带时间戳与异常，`traceId`/`spanId` extra 构造 remote 父上下文 |
| `TaskTraceContext.capture(Context)`、`fromHeaders(Map)`、`headers()`、`restore()` | `capture(context=None)`、`from_headers(mapping)`、`headers` 属性、`restore()` | 只保留 W3C `traceparent`/`tracestate`；认证、任务匹配、持久化、过期和幂等由宿主负责 |

## 信号名称速查

完整名称、属性、类型、单位和 Metric 维度由随包发布的 YAML 文件（版本 `1.0.0`）定义：共 17 个 Metric、19 个 Trace、5 个 Log。逐信号表格见[信号目录](信号目录.md)，导出细节见 [OTel 映射说明](OTel映射说明.md)。

| 类别 | Traces | Metrics | Logs |
|---|---|---|---|
| A2A / A2A-T | `SendMessage`、`SendStreamingMessage`、`SubscribeToTask`、流/订阅事件与结束 Span、`GetTask`、`CancelTask`、`ListTasks`、推送通知方法 | A2A 操作/流式耗时；七项 A2A-T 指标（Task、Negotiation、Notification、Authorization） | `message` |
| Workflow | Workflow 和 Step Span | Workflow 与 Step 的时长/计数 | `workflow` 和 `step` 事件 |
| Agent | Agent Substep Span | Substep 时长/计数与 Token 用量 | `agent.lcm` 和 `substep` 事件 |

信号校验和 YAML 维护方式见[开发指南](开发指南.md)，导出配置见[配置指南](配置指南.md)，排障见[运维排障](运维排障.md)。
