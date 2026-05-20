# Hermes 集成技术选型权衡

## 背景

团队正在建设 Hermes 集成平台，需要决定中心控制面和宿主机侧 Adapter 的技术栈。

最初的技术讨论中，Java、Go、Python 都是可选项。由于公司已经有十多年 Java 积累，并且权限体系、组织内组件、运维规范和审计链路相对成熟，技术选择不能只看语言本身的轻重，还要考虑组织已有资产。

## 结论

推荐方案：

```text
Java Center + Go Adapter
```

具体含义：

- Java 负责中心控制面
- Go 负责宿主机侧 Hermes Adapter
- Hermes gateway 负责实际 run 执行
- Hermes CLI 只由宿主机侧 Adapter 本地调用

这个选择不是因为 Java 是最轻的实现方式，而是因为中心控制面需要复用公司已有的 Java 权限、审计、治理和后台体系。Go 则更适合宿主机侧轻量 Agent 的安装、分发和常驻运行。

## 系统分层

### Java Center

职责：

- 用户身份
- 权限控制
- 组织和租户隔离
- 实例注册
- agent 管理
- room、message、run 持久化
- 审计日志
- 成本和用量统计
- 前端 WebSocket / SSE 事件推送
- 调用 Go Adapter API

Java Center 不负责：

- 执行 Hermes CLI
- 操作 Hermes 本地目录
- 管理本地 pid 文件
- 直接 SSH、docker exec 或 kubectl exec 到 Hermes 宿主机

### Go Adapter

职责：

- 部署在 Hermes 所在宿主机或同一容器环境
- 用配对码完成实例绑定
- 向 Java Center 上报心跳
- 执行本地 `hermes profile ...`
- 执行本地 `hermes gateway ...`
- 转发 Hermes gateway 的 `/v1/runs`
- 转发 Hermes gateway 的 `/v1/runs/{runId}/events`
- 上报本地 Hermes 状态

### Hermes Runtime

职责：

- profile 承载 agent 运行时配置
- gateway 执行模型调用和工具调用
- gateway 返回 run 事件流

## 候选方案评估

### 方案一：Java Center + Go Adapter

优点：

- 复用公司已有 Java 权限体系
- 复用成熟的审计、日志、配置、监控和发布规范
- 中心控制面更容易接入既有企业后台
- Go Adapter 单二进制分发，适合宿主机安装
- Java 和 Hermes 本地环境解耦
- 控制面和执行面边界清楚

缺点：

- 同时维护 Java 和 Go 两套后端技术
- Java Center 和 Go Adapter 之间必须定义稳定 API
- 需要维护 Adapter 版本和兼容性

适用判断：

- 公司 Java 基础成熟
- 中心平台需要权限、审计、租户和后台治理
- Adapter 需要轻量安装和本机执行能力

结论：

这是当前最合适的主方案。

### 方案二：Go Center + Go Adapter

优点：

- 技术栈统一
- 服务轻量
- 部署简单
- 长连接、代理、心跳、事件流实现自然
- 中心控制面和 Adapter 可以复用部分协议和代码习惯

缺点：

- 需要重建或迁移公司已有 Java 权限和治理能力
- 企业后台生态和组织内标准组件可能不如 Java 完整
- 复杂业务权限、审计和数据治理需要额外投入

适用判断：

- 如果 Java 层没有历史资产，这会是强竞争方案
- 如果系统更像纯基础设施控制面，也值得考虑

结论：

在公司已有成熟 Java 资产的前提下，不作为首选。

### 方案三：Python Center + Go Adapter

优点：

- 中心服务开发速度快
- 适合快速 PoC
- 与 LLM 周边生态结合方便
- Adapter 仍然用 Go，避免宿主机依赖问题

缺点：

- 中心平台长期治理弱于 Java
- 类型和接口约束更依赖团队纪律
- 权限、审计、运维规范需要重新建设或重新接入
- 如果业务复杂度增长，容易形成后期重构压力

适用判断：

- 适合早期验证
- 适合内部小范围工具
- 不适合作为当前企业级中心平台首选

结论：

可用于 PoC，不建议作为最终主栈。

### 方案四：全 Python

优点：

- 原型最快
- 调 CLI 简单
- 开发体验直接

缺点：

- 宿主机 Agent 分发和依赖管理较麻烦
- 常驻进程、版本兼容和多平台安装成本更高
- 中心治理能力需要大量补齐
- 长期维护风险高于 Java Center + Go Adapter

结论：

不推荐作为生产架构。

### 方案五：Java Center + Java Adapter

优点：

- 技术栈统一在 Java
- 可复用 Java 工程规范

缺点：

- 宿主机侧太重
- 不适合单文件分发
- 不适合轻量绑定和常驻
- 执行本地 CLI、探测本地环境、做边缘 Agent 都不如 Go 自然

结论：

不推荐。

## 为什么中心控制面保留 Java

中心控制面不是简单的 Hermes API 转发器。它会很快长出：

- 用户体系
- 组织权限
- 角色授权
- 项目空间
- agent 可见性
- 实例授权
- 操作审计
- 配额和成本
- 任务状态机
- 管理后台
- 与企业内部系统集成

这些能力如果公司 Java 体系已经成熟，重写到 Go 或 Python 里并不等于技术栈收敛，而是在重建组织基础设施。

因此，Java 的价值主要来自已有生态和组织资产，而不是它比 Go 或 Python 更适合做轻量控制程序。

## 为什么 Adapter 使用 Go

Adapter 的角色不同于中心控制面。它更像宿主机侧 Agent：

- 需要安装简单
- 需要启动快
- 需要常驻运行
- 需要执行本地命令
- 需要访问本地 Hermes 配置
- 需要转发 gateway 请求
- 需要跨容器或跨宿主机稳定运行

Go 的优势正好匹配这些要求：

- 单二进制分发
- 无解释器和依赖环境问题
- 资源占用低
- HTTP、SSE、WebSocket、反向代理实现成熟
- 适合做配对、心跳和本机探测

因此 Adapter 不应使用 Java。Python 可以用于原型，但生产分发不如 Go。

## 决策边界

选择 Java Center + Go Adapter 后，需要守住以下边界：

- Java 只通过 Adapter API 管理 Hermes
- Java 不直接执行 Hermes CLI
- Java 不直接操作 Hermes 本地文件
- Java 不感知宿主机内部进程细节
- Go Adapter 不承载业务权限和业务编排
- Hermes profile 不直接暴露成前端业务对象

Java 管业务，Go 管本机，Hermes 管执行。

## 后续验证点

建议用一个垂直切片验证该技术选择：

1. Java 创建实例绑定码
2. Go Adapter 使用绑定码注册实例
3. Java 接收 Adapter 心跳
4. Java 查询 Adapter 的 Hermes profile 列表
5. Java 创建 room 和 agent
6. 用户 `@agent` 触发一次 run
7. Go Adapter 调用 Hermes gateway
8. Java 接收并转发 run 事件
9. Java 保存 message 和 AgentRun

这条链路跑通后，再扩展权限、审计、多实例、取消任务和成本统计。

## 最终选择

当前推荐：

```text
Vue / Web UI
  -> Java Center
    -> Go Hermes Adapter
      -> Hermes Gateway
      -> Hermes CLI
```

这是在公司已有 Java 基础、同时需要轻量宿主机 Adapter 的前提下，风险最低、边界最清楚、长期维护成本最可控的方案。

