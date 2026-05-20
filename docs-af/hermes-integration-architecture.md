# Hermes 集成方案

## 背景

当前系统需要把 Java 侧的 Web 界面与 Hermes 打通，同时支持多 Hermes 实例管理、消息传递、控制命令下发和运行状态回传。

如果把控制逻辑直接放进 Java 服务，会遇到两个问题：
- 控制面过重，不利于宿主机侧安装与分发
- Hermes CLI 依赖本地进程和本地目录，不适合跨容器直接调用

因此更合适的结构是把控制面拆成一个轻量的宿主机侧 Adapter/Agent。

## 目标

- Java 侧保持统一入口、权限、审计和业务编排
- 宿主机侧提供轻量 Adapter，负责和 Hermes 本地交互
- 支持多 Hermes 实例、多 profile、独立网关、独立会话
- 消息链路和控制链路分离

## 推荐架构

### 1. Java 控制台

职责：
- 提供统一 Web API
- 维护实例、profile、会话、权限和审计
- 路由请求到对应 Hermes 实例
- 聚合前端事件流

Java 不直接执行 Hermes CLI，也不直接操作 Hermes 本地文件。

### 2. Hermes Adapter

职责：
- 部署在 Hermes 所在宿主机或同一容器环境
- 负责本地绑定、心跳、状态上报
- 执行本地 `hermes` CLI
- 转发 Hermes gateway 的运行时 API
- 暴露一组对 Java 可调用的 HTTP API

建议实现语言：
- Go，优先
- Python 仅适合内部工具场景，不优先用于生产 Agent

### 3. Hermes Gateway

职责：
- 处理实际的运行时消息
- 提供 `/v1/runs`、`/v1/runs/{id}/events` 等能力
- 由 Adapter 或 Java 通过 HTTP 访问

## 通讯分工

### 消息流

用户发消息后：
1. 前端请求 Java
2. Java 根据实例路由到对应 Adapter 或直接到 gateway
3. gateway 创建 run 并返回事件流
4. Adapter 或 Java 将事件流转给前端

### 控制流

profile 创建、切换、删除、导入导出、gateway 启停这类操作：
1. 前端请求 Java
2. Java 调用 Adapter
3. Adapter 在本机执行 `hermes profile ...` 或 `hermes gateway ...`

## 绑定流程

参考常见的宿主机绑定模式，建议采用临时配对码：

1. Java 生成临时配对码
2. 用户在宿主机执行一个安装命令
3. Adapter 启动后用配对码完成绑定
4. Java 记录 `instance_id` 与 `adapter_url`
5. 后续所有请求都通过该实例路由

## 多实例模型

每个 Hermes 实例建议维护一份独立元数据：
- `instance_id`
- `profile_name`
- `adapter_url`
- `gateway_url`
- `api_key`
- `status`
- `last_seen_at`

Java 侧通过这份注册信息选择目标实例，不做全局共享状态。

## 建议接口

### Adapter 对 Java

- `POST /bind`
- `GET /health`
- `GET /instances/{id}/profiles`
- `POST /instances/{id}/profiles`
- `POST /instances/{id}/profiles/{name}/switch`
- `POST /instances/{id}/gateways/start`
- `POST /instances/{id}/gateways/stop`
- `POST /instances/{id}/runs`
- `GET /instances/{id}/runs/{runId}/events`

### Adapter 对 Hermes

- 本地执行 `hermes profile create / delete / rename / use`
- 本地执行 `hermes gateway start / stop / run`
- HTTP 访问 gateway 的 `/v1/*`

## 技术选型建议

### 推荐方案

- Java：主控制台
- Go：宿主机侧 Adapter
- HTTP：控制面通讯
- WebSocket 或 SSE：事件流
- PostgreSQL / MySQL：实例、profile、绑定关系持久化
- Redis：短期状态、锁、配对码、心跳

### 不推荐

- Java 直接远程执行另一个容器里的 CLI
- Java 直接操作 Hermes 本地配置目录
- 前端同时直连 Java 和 Hermes

## 为什么是 Go

- 单二进制，分发简单
- 启动快，常驻开销小
- 适合做轻量 Agent
- 更适合宿主机安装和绑定场景

## 落地顺序

1. 先定义 Java 与 Adapter 的 API 协议
2. 再实现 Go Adapter 的最小闭环
3. 先打通绑定、心跳、profile 控制
4. 再接入聊天消息和事件流
5. 最后补多实例注册、告警和审计

## 结论

这套系统最稳的拆法是：
- Java 做中心控制台
- Go 做宿主机侧 Adapter
- Hermes gateway 负责运行时
- Hermes CLI 只留给本机控制面使用

