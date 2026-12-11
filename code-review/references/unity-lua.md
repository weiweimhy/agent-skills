# Unity & Lua Game Client Review

在审查 Unity C#、Lua 逻辑或跨语言桥接代码时按需核对；深入实现或资产细节时，配合对应专项技能（`unity-csharp` / `lua`）与项目本地约定执行：

- **热路径性能与 GC 压力**：检查 `Update`/`LateUpdate`/`FixedUpdate`、战斗循环、高频 UI 刷新中的隐式堆分配（装箱、闭包捕获、字符串拼接、临时集合/临时 Lua table、LINQ）与高频场景查找。
- **C# ↔ Lua 跨界边界**：检查高频循环内的跨语言往返调用、值类型封箱、未释放的委托/回调引用导致的跨语言内存泄漏；确认宿主对象销毁后，Lua 侧持有的引用是否安全失效而非访问野对象或抛出空引用。
- **生命周期与异步清理**：核对 `Awake`/`OnEnable`/`OnDisable`/`OnDestroy` 的对称性；确认事件监听、Timer、协程（C# Coroutine / Lua coroutine）、Tween 与异步任务在界面关闭、对象回池或场景切换时可靠取消与解绑。
- **序列化、资产与热更新兼容**：修改序列化字段、枚举值、Prefab/ScriptableObject 引用或配置表结构时，核查已有资产与线上旧版本存档/热更包的兼容性；检查对象池复用时是否彻底重置脏状态。
- **资源加载与主线程约束**：核查 AssetBundle/Addressables/纹理与音频的加载/卸载引用计数是否配对，防止常驻内存膨胀或过早卸载导致材质/资源丢失；确认非主线程回调回到主线程后再访问 Unity API。

## 边界

- 不假设特定热更框架、Lua 桥接库（xLua / ToLua / SLua）或渲染管线，以仓库实际实现为准。
- 非热路径（初始化、低频工具代码）不做脱离证据的微优化挑刺。
