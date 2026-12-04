# ForTest 原生 Windows 桌面端

ForTest 是独立于原网页版的纯原生 Windows x64 工程。界面使用 Qt Widgets，
业务逻辑直接调用项目既有 `backend`、`services` 与 `utils` 模块，不启动
FastAPI、Uvicorn、Streamlit、WebView，也不监听本地端口。

## 当前版本

- 版本号：`0.2.18.261204003`
- 版本格式：`major.minor.patch.yymmddxxx`，`yymmdd` 按 Asia/Shanghai 当天日期，`xxx` 为当日迭代 `001`–`999`；本次使用 `0.2.18.261204003`。
- 界面、产品文本版本、标签和安装包使用完整版本；Windows 数字资源每段限 16 位，因此本次兼容映射为 `0.2.18.3`，更新检查比较完整日期迭代。
- EIM 监听默认开放，无需启用变量；显式 `FORTEST_ENABLE_EIM=0` 可用于临时关闭。
- 外观模式：跟随系统、浅色、深色
- 任务模式：持久化任务列表与可配置的并行执行队列
- 本地需求：支持 Markdown、TXT、DOCX、PDF、XLSX，并与在线文档共用生成流程
- 默认模板：用户目录保存可查看副本，程序内置母版可经确认后安全恢复
- 快捷部署：支持分钟间隔或每日 `HH:mm` 定时触发；迭代任务串行，任务内子任务并行跟踪
- 启动响应：品牌启动页先显示并持续处理窗口消息；backend/Codex、Jenkins/Keyring、
  本地任务和首屏快照全部预热并注入完成后才显示主界面
- 控件体验：定时范围统一显示为 `yyyy-MM-dd HH:mm`，全局下拉框按文案自适应并使用
  统一的浅色/深色交互样式
- Codex 运行时：CLI 与 SDK app-server 共用同一版本；支持官方 ZIP 与完整 TAR.GZ 包的下载、校验和切换

## 架构

- `main.py`：原生进程入口、单实例和启动诊断。
- `lifecycle.py`：脱敏生命周期日志、30 秒心跳、上次未正常结束检测与退出原因记录。
- `ui/startup_splash.py`：品牌启动页、统一启动协调器、完整就绪快照与响应性门禁。
- `native_service.py`：把已有业务函数封装为 Qt 可调用门面。
- `task_manager.py`：任务持久化、排队、并行执行和回收站。
- `desktop_preferences.py`：原生端外观与任务调度偏好。
- `process_policy.py`：只在原生进程内隐藏 Codex SDK、CLI、Git 等子进程窗口。
- `ui/`：测试用例生成、集中配置、任务回收站、AI 配置与外观页面。

原生端统一使用 `%LOCALAPPDATA%\ForTest\UserData` 保存配置、任务、日志与输出。
首次启动会优先从 `%LOCALAPPDATA%\QAQ\UserData`，再依次从
`%LOCALAPPDATA%\ForTester\UserData` 和 `%LOCALAPPDATA%\PRDtoCASE`
安全迁移可复用数据；旧目录仍保留，
因此不会改变原网页版的数据或运行状态。

## 构建

在 64 位 Windows PowerShell 中执行：

```powershell
.\windows_native\build.ps1 -Clean
```

最终安装包位于：

```text
windows_native\dist\installer\ForTest-Windows-x64-Setup-0.2.18.261204003.exe
```

构建生成的诊断、隐私审计和安装日志保存在本机 `windows_native/.build/`。
日期化验收记录与 `DELIVERY*.md` 属开发过程材料，已由 Git 忽略，不作为产品源码交付。
