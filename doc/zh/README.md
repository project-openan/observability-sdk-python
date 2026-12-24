# Python SDK 文档

[English](../en/README.md)

Python 包移植 Java 核心 SDK 的行为和对应公开能力，不包含 Java 专用适配模块。这些文档描述当前源码分支以及最终合并后的 Python SDK 行为。

1. [开发指南](开发指南.md)：包结构、启动、信号记录、上下文、测试与贡献流程。
2. [配置指南](配置指南.md)：代码与环境变量配置、优先级、TLS、批处理/超时限制、运行时更新与诊断。
3. [信号目录](信号目录.md)：随包 YAML 定义、信号数量、名称、属性、必填字段、类型和单位（版本 1.0.0）。
4. [API 参考](API参考.md)：公开类、方法、生命周期、上下文传播以及 Java 到 Python 的 API 映射。
5. [OTel 映射说明](OTel映射说明.md)：SDK 输入如何映射为 Span、Metric、Log、Resource、Instrumentation Scope 与 exemplar。
6. [长周期任务与 Webhook](长周期任务与Webhook.md)：`TaskTraceContext`、载体保存、回调恢复与宿主职责。
7. [运维排障](运维排障.md)：flush/close/update 行为、失败计数、超时、证书、Collector 检查与实例标识。
8. [A2A 集成指南](A2A集成指南.md)：基于官方实验性 A2A OpenTelemetry 插件的可选适配包；安装、注册、记录的遥测数据、属性映射、回调、禁用行为与限制。
9. [集成冒烟测试](集成冒烟测试.md)：面向 Docker 化 Collector（明文/TLS/mTLS，OTLP HTTP/protobuf 与 gRPC，经本地 TLS 网关的 Bearer token 与自定义 Header 认证，TLS/mTLS 负向检查，以及 flush 截止时间检查）与真实 A2A HTTP 服务端/客户端的可选端到端检查。

项目概览与快速开始见 [README](../../README.zh-CN.md)。
