# OpenAN Python 可观测性 SDK

[English](README.md) | 简体中文

用于记录 A2A / A2A-T、Workflow 和 Agent 可观测性信号的 Python SDK。SDK 会校验信号名称和属性，将其转换为 OpenTelemetry 数据，并通过 OTLP 导出 Traces、Metrics 和 Logs。

```text
应用代码 ──> OpenAN SDK ──> OpenTelemetry SDK ──OTLP──> Collector
                       ├── A2A / A2A-T
                       ├── Workflow
                       └── Agent / Substep
```

## 信号范围

| 类别 | Traces | Metrics | Logs |
|---|---|---|---|
| A2A / A2A-T | A2A 消息、任务及流式/订阅调用；Task-T、Negotiation-T、Notification-T、Authorization-T | A2A 操作与流式耗时；七项 A2A-T 指标 | `message` 事件 |
| Workflow | Workflow 和 Step Span | Workflow 与 Step 的时长/计数 | `workflow` 和 `step` 事件 |
| Agent | Agent Substep Span | Substep 时长/计数与 Token 使用量 | `agent.lcm` 和 `substep` 事件 |

信号定义随包发布在 [`src/openan_observability_sdk/config/`](src/openan_observability_sdk/config/) 中。当前 A2A-T、Agent、Workflow 定义版本均为 `1.0.0`，与 Java 核心 SDK v1.0.0 对齐。本包移植 Java 核心行为及对应的公开能力；Java Log4j2 Appender 由标准库 [`OpenanLoggingHandler`](#标准库-logging-handler) 替代，不包含 Java 专用 A2A 适配模块（`observability-sdk-a2a-java`）。所有时长指标的单位均为**秒**（YAML 中为 `s`）。Tracer、Meter 和 Logger 使用 Instrumentation Scope `a2at.observability`（不设置 Scope 版本）。

全部文档见[文档索引](doc/zh/README.md)：[API 参考](doc/zh/API参考.md)、[配置指南](doc/zh/配置指南.md)、[信号目录](doc/zh/信号目录.md)、[OTel 映射说明](doc/zh/OTel映射说明.md)、[运维排障](doc/zh/运维排障.md)、[长周期任务与 Webhook](doc/zh/长周期任务与Webhook.md)、[A2A 集成指南](doc/zh/A2A集成指南.md)和[开发指南](doc/zh/开发指南.md)。

## 安装

需要 Python 3.10 或更高版本：

```powershell
python -m pip install .
```

支持 OTLP/gRPC 和 OTLP/HTTP protobuf。导出前请启动 Collector：gRPC 默认端口为 `4317`，HTTP/protobuf 默认端口为 `4318`。

## 快速开始

```python
from openan_observability_sdk import LogSeverity, ObservabilitySdk, SdkConfig, SignalKind

config = SdkConfig(
    service_name="diagnosis-agent",
    endpoint="http://localhost:4317",
    protocol="grpc",
)

with ObservabilitySdk.start(config) as sdk:
    observe = sdk.observe()
    task = {"extension.name": "task-t", "task.type": "diagnosis"}

    with observe.trace("SendMessage", SignalKind.CLIENT, task) as span:
        with span.make_current():
            observe.log(
                "message",
                LogSeverity.INFO,
                "诊断完成",
                task,
                span=span,
            )
            result = {"task.type": "diagnosis", "task.status": "completed"}
            observe.metric("task.duration", 42.0, result, span=span)  # 单位：秒
            observe.metric("task.count", 1, result, span=span)
            span.attributes({"task.status": "completed"})
            span.ok()

    if not sdk.flush(timeout=10):
        raise RuntimeError("OTLP flush failed or timed out")
```

`ObservationSpan` 支持上下文管理器，退出时会结束 Span。需要子任务继承当前 Span 时，用 `with span.make_current():` 建立 OpenTelemetry 上下文。`span.error()` 仅标记失败；`span.error(exception)` 添加名为 `exception` 的事件，仅包含 `exception.type` 和清理后的 `exception.message`（不导出堆栈），并标记失败；`span.error(None)` 会被拒绝。异常离开 Span 上下文管理器时也会自动标记失败。`capture_a2a_payloads=False` 会移除 A2A 的 `request`/`response` 属性，并把结构化 `message` 日志正文替换为字面量 `[REDACTED]`；其他日志和异常消息不受影响。`redact_sensitive_data` 默认为 `False`，开启后才会清理凭据与 URL。

## Workflow 与 Agent

```python
from openan_observability_sdk import LogSeverity, ObservabilitySdk, SignalKind

with ObservabilitySdk.start() as sdk:
    observe = sdk.observe()
    workflow = {
        "workflow.id": "wf-001",
        "workflow.type": "fault-diagnosis",
        "workflow.status": "running",
    }

    with observe.trace("workflow", SignalKind.INTERNAL, workflow) as span:
        observe.metric("workflow.duration", 42.0, {
            "workflow.type": "fault-diagnosis",
            "workflow.status": "completed",
            "workflow.automated": True,
        }, span=span)
        observe.metric("workflow.count", 1, {
            "workflow.type": "fault-diagnosis",
            "workflow.status": "completed",
        }, span=span)
        observe.log("workflow", LogSeverity.INFO, "workflow completed", {
            **workflow,
            "workflow.status": "completed",
        }, span=span)
        span.attributes({"workflow.status": "completed"})
        span.ok()

    agent = {
        "gen_ai.agent.name": "diagnosis-agent",
        "substep.name": "retrieve-alarms",
        "substep.status": "active",
    }
    with observe.trace("substep.retrieve-alarms", SignalKind.INTERNAL, agent) as span:
        observe.metric("substep.duration", 50.0, {
            "gen_ai.agent.name": "diagnosis-agent",
            "substep.status": "success",
        }, span=span)
        observe.metric("gen_ai.client.inference.usage.input_tokens", 120, {
            "gen_ai.operation.name": "chat",
            "gen_ai.provider.name": "openai",
            "gen_ai.agent.name": "diagnosis-agent",
            "gen_ai.request.model": "model-1",
            "gen_ai.token.modality": "text",
        }, span=span)
        observe.metric("gen_ai.client.inference.usage.output_tokens", 80, {
            "gen_ai.operation.name": "chat",
            "gen_ai.provider.name": "openai",
            "gen_ai.agent.name": "diagnosis-agent",
            "gen_ai.request.model": "model-1",
            "gen_ai.token.modality": "text",
        }, span=span)
        agent["substep.status"] = "success"
        span.attributes({"substep.status": "success"})
        observe.log("substep", LogSeverity.INFO, "substep completed", agent, span=span)
        span.ok()
```

## 低层 A2A 辅助接口

当官方 A2A 实现持有 Span 时，可用 `observe.enrich_a2a_span(span, name, attributes)` 补充属性。仅当 SDK 启用、Span 正在录制且名称是已配置的 A2A 名称时返回 `True`；不创建或结束 Span，也不要求必填属性。`observe.borrow_a2a_span(span, name, attributes)` 返回绑定同一录制中 Span 的 `ObservationSpan`（`owned=False`），关闭或结束该句柄不会结束底层 Span。两者与 `trace()` 使用相同的扩展与属性规则。

`A2AStreamCancellation` 注册在批处理器之前。在官方流订阅的 cancel 调用外使用 `with A2AStreamCancellation.make_current("task-t"):`，服务端 `SendStreamingMessage-end` Span 会写入 `gen_ai.agent.a2a.operation.name=SendStreamingMessage`、`a2a.stream.cancelled=True` 以及可选的扩展名。

## 可选 A2A 适配包

仓库内的可选包 `openan-observability-sdk-a2a` 基于官方实验性 `a2a.plugins.otel.OpenTelemetryPlugin` 构建，而不是替代它：它在官方主 Span 上补充经校验的 OpenAN A2A 属性，为流式调用创建 `-event`/`-end` 子 Span，并记录仅客户端的耗时指标。核心 SDK 不依赖 A2A。适配包要求 `a2a-sdk[telemetry]>=1.4.1,<1.5` 与核心 `openan-observability-sdk>=1.0.0,<2`，目前尚未单独发布到 PyPI。核心 1.0.0 已安装时，可在仓库内执行 `pip install -e a2a` 安装，并在创建客户端或 `DefaultRequestHandlerV2` 之前调用 `plugins.set_global(create_a2a_plugin(sdk))` 注册。完整配置、Scope 行为、属性映射与限制见 [A2A 集成指南](doc/zh/A2A集成指南.md)。适配包源码与测试位于仓库的 `a2a/` 目录。

## Trace Context 传播

`TraceContextPropagation` 可用于 HTTP Header 等调用方持有的映射载体，仅传播 W3C `traceparent`/`tracestate`，不传播 baggage。`inject(carrier, context=None, *, setter=None)` 支持显式上下文和自定义 setter。`extract(carrier, getter=None)` 从 root 上下文提取；`extract_to_current(carrier, getter=None)` 在当前上下文基础上提取并 attach。`capture()`、`run_with_extracted(carrier, callback, getter=None)` 和 `wrap(context, task)` 用于异步任务，并在结束后恢复工作线程原有上下文。`wrap_consumer(context, callback)` 和 `wrap_bi_consumer(context, callback)` 分别返回接受一个和两个参数的回调；`wrap_executor(executor)` 包装 `concurrent.futures.Executor`，在每次 `submit()` 或 `map()` 调用时捕获当前上下文。它们分别对应 Java 的 `wrapConsumer`、`wrapBiConsumer` 和 `wrap(Executor)`。Python 没有 Java `Executor` 接口：请把 `concurrent.futures.Executor` 传给 `wrap_executor()`，或在提交处包装 callable。自定义 getter 可以是 `(carrier, key)` 可调用对象，或带 `get(carrier, key)`（可选 `keys(carrier)`）的对象；自定义 setter 可以是 `(carrier, key, value)` 可调用对象，或带 `set(carrier, key, value)` 的对象。

```python
from openan_observability_sdk import ObservabilitySdk, SignalKind, TaskTraceContext, TraceContextPropagation

with ObservabilitySdk.start() as sdk:
    observe = sdk.observe()
    headers: dict[str, str] = {}

    with observe.trace("SendMessage", SignalKind.CLIENT, {"operation.name": "SendMessage"}) as span:
        with span.make_current():
            TraceContextPropagation.inject(headers)
            saved = TaskTraceContext.capture()

    with TraceContextPropagation.extract_to_current(headers):
        with observe.trace("SendMessage", SignalKind.SERVER, {"operation.name": "SendMessage"}) as server:
            server.ok()

    # 仅将冻结的 traceparent/tracestate 映射与持久化任务一起保存。
    if saved is not None:
        restored = saved.restore()  # 远程 Context，不继承当前工作线程的 Span
```

`TaskTraceContext.from_headers(mapping)` 只接受 `traceparent`/`tracestate`，忽略其他字段，校验 SpanContext；无有效上下文时返回 `None`。`saved.headers` 为只读映射。

可运行的传播示例：[`examples/trace_context.py`](examples/trace_context.py) 在 Client Span 上注入 W3C Header，再从提取的上下文创建 Server Span。真实 HTTP 请求中的传播见 [`examples/task_t_http.py`](examples/task_t_http.py)。

## 标准库 logging handler

`OpenanLoggingHandler` 是标准 `logging.Handler`，通过 SDK 导出 Python 日志记录；它不新增运行时依赖，语义对应 Java Log4j2 Appender。可将其挂在专用 logger 上；若希望所有日志都参与筛选，也可挂在 root logger 上。设置 `marker` 时，只有显式 opt-in 的记录会被导出：

```python
import logging

from openan_observability_sdk import (
    OPENAN_MARKER_ATTRIBUTE,
    ObservabilitySdk,
    OpenanLoggingHandler,
)

with ObservabilitySdk.start() as sdk:
    handler = OpenanLoggingHandler(
        sdk.observe(), event_name="app.audit", marker="audit", general=True
    )
    logger = logging.getLogger("diagnosis-agent")
    logger.addHandler(handler)
    try:
        logger.info(
            "task accepted: %s",
            "t-1",
            extra={OPENAN_MARKER_ATTRIBUTE: "audit", "task.object": "t-1"},
        )
    finally:
        logger.removeHandler(handler)
        handler.close()
        sdk.flush()
```

可运行示例见 [`examples/logging_handler.py`](examples/logging_handler.py)，演示结构化与通用模式、marker 过滤，以及通过 `traceId`/`spanId` 关联 trace。

框架接入示例：[`examples/dictconfig_logging.py`](examples/dictconfig_logging.py) 通过 `logging.config.dictConfig` 配置 handler，[`examples/uvicorn_logging.py`](examples/uvicorn_logging.py) 在启动服务器前配置 uvicorn 与应用 logger，并以 `log_config=None` 保留该配置（需要可选安装的 `uvicorn` 包）。两者都会在 flush SDK 前摘除并关闭 OpenAN handler。

- `event_name` 必填。`general=False`（默认）通过 `observe.log(event_name, ...)` 导出结构化 Log，属性必须满足该事件随包发布的定义（例如 `message` 需要 `extension.name` 与 `task.type`，消息属性会以 `gen_ai.agent.a2at.*` 名称导出）。`general=True` 通过 `observe.log_record(...)` 导出通用 Log，携带 `event_name`、以记录创建时间作为时间戳，并以 `exc_info[1]` 作为异常（因此只导出 `exception.type`/`exception.message`，不导出堆栈）。
- `marker=None` 时导出到达 handler 的每条记录，此时挂载 handler 本身即 opt-in。设置 marker 字符串后，仅当 `extra={"openan_marker": ...}`（`OPENAN_MARKER_ATTRIBUTE`）等于该 marker，或其值为包含该 marker 的 list/tuple/set/frozenset 时才导出。marker 本身不会进入 Log 属性。
- LogRecord 的自定义字段（`record.__dict__` 中非标准字段，包括 `task.object` 这类带点名称）作为属性；静态 `attributes` 先合并，记录字段覆盖同名键。标准字段（`msg`、`args`、`levelname`、`name`、`pathname`、`lineno`、`exc_info`、`exc_text`、`stack_info`、`created`、`message`、`asctime` 以及其他标准 `LogRecord` 属性）和 `openan_marker` 永不导出。
- 严重级别按 `levelno` 阈值映射：`>= CRITICAL` → `FATAL`，`>= ERROR` → `ERROR`，`>= WARNING` → `WARN`，`>= INFO` → `INFO`，`>= DEBUG` → `DEBUG`，更低 → `TRACE`。自定义级别遵循相同阈值；也可用 handler 自身的级别在导出前过滤记录。
- 属性中的 `traceId`/`spanId` 会被移除。若二者均为非零 W3C hex（32 位与 16 位），会构造 remote sampled 父上下文。通用模式在当前 Span 有效时使用当前上下文，否则回退到该 remote 上下文；结构化模式优先使用 remote 上下文，与 Java Appender 一致。
- 导出失败交由 `Handler.handleError` 处理并遵循 `logging.raiseExceptions`，不会向业务日志调用抛出异常。SDK 关闭后记录会被丢弃且不抛异常。
- `handler.close()` 只关闭 handler，不会 flush 或关闭 SDK。应用退出时请先从 logger 摘除并关闭 handler，再调用 `sdk.flush()`/`sdk.close()`，避免 SDK 关闭过程中的日志再被捕获。

## OTLP 配置

`SdkConfig` 中显式设置的值优先于 OpenTelemetry 环境变量。

| `SdkConfig` 字段 | 环境变量 | 默认值 |
|---|---|---|
| `endpoint` | `OTEL_EXPORTER_OTLP_ENDPOINT` | gRPC：`http://localhost:4317`；HTTP/protobuf：`http://localhost:4318` |
| `protocol` | `OTEL_EXPORTER_OTLP_PROTOCOL` | `grpc`，也支持 `http/protobuf` |
| `service_name` | `OTEL_SERVICE_NAME` | `unknown_service` |
| `metric_interval`（秒） | `OTEL_METRIC_EXPORT_INTERVAL`（毫秒） | 60 秒，最小 1 毫秒 |
| `headers` | `OTEL_EXPORTER_OTLP_HEADERS` | 无请求 Header |
| `trusted_certificate` | `OTEL_EXPORTER_OTLP_CERTIFICATE` | 系统信任库；支持 PEM bundle 或 DER X.509 CA；要求 `https`；空白环境变量视为未设置 |
| `export_timeout`（秒） | `OTEL_EXPORTER_OTLP_TIMEOUT`（毫秒） | 10 秒；`0` 映射为一年近似 Exporter 超时（见限制） |
| `histogram_aggregation` | `OTEL_EXPORTER_OTLP_METRICS_DEFAULT_HISTOGRAM_AGGREGATION` | `explicit_bucket_histogram`；也支持 `base2_exponential_bucket_histogram` |
| `capture_a2a_payloads` | — | `True` |
| `redact_sensitive_data` | — | `False` |
| `enabled` | — | `True` |
| `span_batch` / `log_batch` | — | 队列 `2048`、批次 `512`、延迟 `5s` / `1s`；延迟和超时均接受 `0`；零值批处理超时映射为 `30000 ms` |

HTTP/protobuf 请填写 Collector 基础 URL；SDK 会补上 `/v1/traces`、`/v1/metrics` 和 `/v1/logs`。`trusted_certificate` 支持 PEM 证书、PEM bundle 或单个 DER X.509 CA；空白 `OTEL_EXPORTER_OTLP_CERTIFICATE` 视为未设置，显式空白或非法路径会被拒绝。对于 DER CA，SDK 会转换为 PEM：gRPC 使用转换后的 PEM 字节作为根证书，HTTP/protobuf 使用系统临时目录中的临时 `.pem` 文件。该配置被成功的 `update_exporters()` 替换、失败或被拒绝的替换配置被丢弃，以及 `close()` 关闭当前配置时，SDK 会删除该临时文件；进程异常退出可能留下它。配置双向 TLS 时，需要同时设置 PEM 格式的 `client_certificate` 和 `client_private_key`，两者均必填。自定义 CA 或客户端证书要求使用 `https`。环境变量 Header 值会做百分号解码（`+` 解码为空格）；直接传给 `SdkConfig.headers` 的值保持原样，Header 名称归一化为小写。`service.instance.id` 与 Java 一致：`OTEL_RESOURCE_ATTRIBUTES` 中最后匹配项优先（trim、URL 解码、保留 `+`）；空白、非法或超过 200 字符时回退为 UUID。`ObservabilitySdk.instance_id(attributes=None)` 暴露同样的解析规则。三个 Provider 共用同一 Resource，`service.name` 始终使用配置值。

`histogram_aggregation=explicit_bucket_histogram` 对五个 A2A-T 时长直方图使用以秒为单位的固定边界；`base2_exponential_bucket_histogram` 对所有直方图使用指数直方图。MeterProvider 使用 `TraceBasedExemplarFilter`，因此 `observe.metric(..., span=span)` 可关联基于 Trace 的 exemplar；exemplar 是否可见还取决于采样、Collector 和后端。

当前 OpenTelemetry Python 批处理器可能因版本不同而忽略 `export_timeout_millis`，因此 `BatchConfig.export_timeout` 不是可靠的导出截止时间。`BatchConfig.export_timeout=0` 映射为处理器默认值（30000 毫秒）。`SdkConfig.export_timeout` 作为 OTLP Exporter 超时传入；`0` 映射为一年（365 天），作为 Java“无截止时间”的实际近似，因为 `None` 会回退到环境变量/默认值；它不是字面上的无限超时。周期 Metric reader 的 `export_timeout_millis` 由 `SdkConfig.export_timeout` 推导，零值使用 30000 毫秒。`flush(timeout)` 是独立的硬截止等待：它在 daemon 线程上执行 Provider flush，截止时间到达时返回 `False`，但超时的 Provider flush 可能在后台继续运行。详见[运维排障](doc/zh/运维排障.md)。

运行中调用 `sdk.set_enabled(False)` 可暂停 SDK 新建记录；`close()` 不会清除启用开关。`sdk.update_exporters(config)` 解析并构建替换 Exporter，用当前 Provider 的 `force_flush()` 排空，然后在保留 Provider 和 Instrument 的情况下替换 Exporter；只允许修改 endpoint、protocol、headers、export timeout 和 TLS。服务名、Metric 间隔、直方图聚合、payload/脱敏策略以及 Span/Log 批处理参数在 Provider 创建后固定；`enabled` 既不比较也不应用。更新不调用 `sdk.flush()`，不会因历史导出失败而拒绝，也不会推进 flush 的失败上报基线。被拒绝、失败、已关闭或正在重配置时返回 `False` 而不抛异常；Provider `force_flush()` 失败会拒绝更新并 shutdown 替换 Exporter；旧 Exporter shutdown 失败时返回 `False`，但不回滚已安装的替换。

运行诊断：`sdk.runtime_status()`（`enabled`、`closed`、`reconfiguring`）、`sdk.signal_definition_versions()`、`sdk.diagnostic_summary()`（包含 `sdkVersion` 与 Provider 固定来源字段）以及 `sdk.export_failure_counts()`（`trace`、`metric`、`log` 累计值，永不因 flush/update 清零）。`SdkConfig.diagnostic_summary(environ=None)` 返回非敏感设置及其 `builder`/`environment`/`default` 来源；不包含 Header、路径或 TLS 材料。`flush(timeout)` 在 Provider flush 失败、硬截止时间到期，或自上次 flush 后出现新导出失败时返回 `False`；超时的 Provider flush 可能在后台继续，`force_flush()` 为别名。低层 Provider 可通过 `sdk.get_tracer_provider()`、`get_meter_provider()`、`get_logger_provider()`、同名属性以及不可变的 `sdk.providers` 映射访问；由 SDK 创建的 `observe` 也提供相同 getter。Java 通过一个 `openTelemetry()` 对象暴露低层访问；Python 则提供这三个 Provider getter/属性以及 `providers` 映射。

## 开发

以可编辑模式安装：

```powershell
python -m pip install -e .
```

运行自包含测试和 Lint 检查（不依赖 Collector 或网络）：

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m ruff check src tests examples
git diff --check
```

完整代码分支的自包含 unittest 套件包含 99 个测试。本分支仅包含文档，不含源码或测试；请在与代码分支合并后运行上述命令。测试覆盖 YAML 加载与 Java parity、信号名称、Trace 与扩展规则、Metric 与维度、Log 与脱敏、配置解析与诊断、PEM/DER 证书及临时文件清理、真实 OTLP HTTP Exporter 路径与 Header、flush 硬超时、Exporter 更新与关闭竞态、实例标识、Trace 传播（包括 wrap 辅助方法）、流取消以及 `set_enabled` 运行时开关。

Commit 使用 Conventional Commits 格式，并包含 DCO sign-off。更新信号定义时，需要递增对应 YAML 版本，并同步更新中英文 API 参考、信号目录和开发指南。Python 包仅移植 Java 核心模块，Java 专用适配器不在范围内。

## 许可证

Apache License 2.0。详见 [LICENSE](LICENSE) 和 [NOTICE](NOTICE)。
