# Android Client Review

在审查 Android（Kotlin / Java / JNI）客户端改动或模块审计时按需核对：

- **主线程阻塞与 ANR 风险**：检查主线程上的磁盘 IO、数据库读写、大 JSON/图片解析、跨进程同步 Binder 调用与粗粒度锁竞争；核对 BroadcastReceiver/Service 启动与回调耗时。
- **生命周期与内存泄漏**：检查长生命周期对象（静态变量、单例、后台线程、Handler、匿名回调、未取消协程/Rx 流）是否误持 `Activity`/`Fragment`/`View` 上下文；核对 `Fragment` 视图生命周期与 `ViewModel` 作用域边界。
- **配置变更与进程重建**：核查屏幕旋转、系统低内存杀进程重建后，关键状态是否依赖易失内存单例或未做保存恢复，导致空指针或流程错乱。
- **权限、后台约束与组件安全**：检查导出的 `Activity`/`Service`/`Receiver`/`ContentProvider` 是否缺少权限保护或 Intent 参数校验；核查外部 URI/文件路径（防路径穿越）、WebView JS 接口暴露、敏感数据落盘与日志脱敏，以及前台服务/后台任务在目标 API 级别的合规性。
- **构建混淆与 Native 边界**：检查反射、序列化模型、JNI 回调方法是否配置 R8/ProGuard keep 规则；跨 JNI 时核查局部/全局引用释放与异常检查（`ExceptionCheck`），避免崩溃或引用表溢出。

## 边界

- 不强制要求迁移架构模式（如 MVC/MVP/MVVM/MVI 或 XML vs Compose），沿仓库现有体系评判真实风险。
- 权限、API 级别兼容性与后台策略以项目 `minSdk`/`targetSdk` 实际配置为准。
