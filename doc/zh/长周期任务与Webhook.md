# 长周期任务与 Webhook

[English](../en/durable-task-context.md) · [API 参考](API参考.md) · [运维排障](运维排障.md)

`TaskTraceContext` 只承载经过校验的 W3C `traceparent` / `tracestate`。认证、按可信任务 ID 查找、访问控制、持久化、过期、并发和幂等均由宿主负责。不要信任未认证回调提供的载体，也不要把一个任务的载体附加到另一个任务上。SDK 不提供持久化任务存储、Webhook 自动关联、重试或恰好一次处理。

## API

- `TaskTraceContext.capture(context=None)` 捕获当前上下文（或传入的 OpenTelemetry `Context`），返回 `TaskTraceContext`；没有有效 Span 上下文时返回 `None`。请在代表任务的 Span 成为当前上下文时捕获，例如在 `with span.make_current():` 内。
- `TaskTraceContext.from_headers(headers)` 要求传入映射。它只读取键名精确为小写 `traceparent` 和 `tracestate` 且值为字符串的项，忽略其他字段，校验提取出的 Span 上下文；载体缺失或非法时返回 `None`。传入 `None` 或非映射会抛出 `ValueError`。键名大小写不同的 Header 必须由宿主先归一化为小写再调用。
- `saved.headers` 是只读的 `MappingProxyType`，仅包含最小 W3C 载体。请按任务的访问控制和保留策略，将这些字段与已认证的任务 ID 一起保存。`tracestate` 可能包含厂商特定或敏感信息，不是认证凭据。载体不包含 baggage、业务数据和认证 Header。
- `saved.restore()` 从 root 上下文提取并返回远程 OpenTelemetry `Context`，独立于当前工作线程上下文。它不会自动 attach；请使用 `TraceContextPropagation.wrap(context, task)` 或其他 attach 方式。

```python
from openan_observability_sdk import SignalKind, TaskTraceContext, TraceContextPropagation

# 任务 Span 为当前上下文时：
with observe.trace("SendMessage", SignalKind.CLIENT, attrs) as span:
    with span.make_current():
        saved = TaskTraceContext.capture()
    if saved is not None:
        # 由宿主按已认证任务 ID 持久化。
        task_store.save(task_id, dict(saved.headers))

# 之后在同一进程内或重启后：
headers = task_store.load(task_id)  # 宿主负责的已认证存储
carrier = TaskTraceContext.from_headers(headers or {})
parent = carrier.restore() if carrier is not None else TraceContextPropagation.extract({})

def handle():
    with observe.trace("workflow", SignalKind.INTERNAL, workflow_attributes) as span:
        process_task()
        span.ok()

TraceContextPropagation.wrap(parent, handle)()
```

回退的 `TraceContextPropagation.extract({})` 从 root 上下文开始，因此缺失或非法载体不会继承无关的工作线程 Span。`TraceContextPropagation.extract_to_current()` 以当前上下文为起点，适用于有效的入站载体，不应作为重置到 root 的手段。

## 接收任务

在任务 Span 为当前上下文时捕获载体，然后与任务记录原子地持久化。只保存 `headers` 返回的 W3C 字段；不要序列化 `ObservationSpan` 对象或整个请求上下文。应根据应用的 Trace 约定决定任务共享调用方 Trace 还是新建 Trace。SDK 只记录父子 Span，不定义跨服务 Trace 关联策略。

## Webhook 或任务恢复

先认证请求并授权对应任务，然后按可信任务 ID 加载载体。缺失、非法或不匹配的载体不得继承其他任务的工作线程上下文。以下伪代码仅示意流程；认证、持久化和去重必须由宿主实现：

```python
task = task_store.authenticate_and_find(request)  # 宿主负责
if task is None or task.is_expired():
    return reject_request()
if not task_store.claim_notification(task.id, request.notification_id):
    return already_processed()

carrier = TaskTraceContext.from_headers(task.trace_headers)
parent = carrier.restore() if carrier is not None else TraceContextPropagation.extract({})

def handle():
    with observe.trace("workflow", SignalKind.INTERNAL, workflow_attributes(task)) as span:
        try:
            process_notification(task, request)
            span.ok()
        except Exception as error:
            span.error(error)
            raise

TraceContextPropagation.wrap(parent, handle)()
```

`claim_notification` 仅为示意：宿主幂等设计必须考虑业务更新、重试、锁和事务。SDK 不承诺恰好一次处理。Webhook 应使用父 Span 还是带 Link 的新 Trace，取决于实际因果关系和生命周期；本示例采用父子关系。使用已结束的 Span 作为远程父级也必须符合应用的 Trace 约定。

## 集成前检查

- 在 `make_current()` 内、任务 Span 为当前上下文时捕获；保存 `traceparent` 和可选的 `tracestate`，而不是 `ObservationSpan` 对象。
- 先认证回调并找到正确任务，再加载其 Header。没有有效载体时使用从 root 提取的上下文，避免继承其他请求的线程上下文。
- 进程内异步工作使用 `TraceContextPropagation.wrap()`、`wrap_consumer()`、`wrap_bi_consumer()` 或 `wrap_executor()`；恢复跨进程边界或重启时需要持久化存储。见 [API 参考](API参考.md#tracecontextpropagation-与-tasktracecontext)。
- 对比任务与回调的 Trace ID 和父 Span ID；分别测试缺失、非法、错误任务的载体以及重复回调。
- 认证、授权、过期和幂等检查必须留在宿主中，绝不能从 `traceparent` 或 `tracestate` 推导。

## 验证边界

Python 测试使用内存/伪 Exporter、线程和真实 Python 子进程，检查捕获、Header 过滤、校验以及跨线程与跨进程恢复。子进程测试在全新的 Python 进程中恢复持久化载体，并验证子 Span 使用保存的远程父级。它们不验证真实数据库、Webhook 认证、任务重放、过期或幂等。真实宿主应测试同一 Trace 中的多个任务、并发重复回调、错误身份、过期以及真实进程重启后的持久化恢复，然后在 Collector 检查父子关系。
