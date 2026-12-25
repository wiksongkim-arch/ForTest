"""ForTest-Fast 轻量级国际化目录。

界面以稳定语义键取词，缺失翻译会安全回退到简体中文；未来新增语言时只需增加
语言元数据和对应译文，不需要改动业务层或持久化结构。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import lru_cache
from typing import Any

from windows_native.document_i18n import DOCUMENT_EN_US, DOCUMENT_ZH_TW


@dataclass(frozen=True)
class LanguageInfo:
    code: str
    label: str


LANGUAGES = (
    LanguageInfo("zh_CN", "简中"),
    LanguageInfo("zh_TW", "繁中"),
    LanguageInfo("en_US", "English"),
)

_CURRENT_LANGUAGE = "zh_CN"


def _split_catalogs(
    messages: dict[str, str | tuple[str, str]],
) -> tuple[dict[str, str], dict[str, str]]:
    """按源文统一维护译文，启动时一次拆分，避免运行中反复判断语言。"""

    english: dict[str, str] = {}
    traditional: dict[str, str] = {}
    for source, value in messages.items():
        if isinstance(value, tuple):
            english[source], traditional[source] = value
        else:
            english[source] = value
    return english, traditional


# 目录键同时充当简体中文原文，保证旧界面与测试无需维护两套文案。
# 元组依次为英文、繁体中文；只有英文的条目沿用繁中字形转换。
_EN_US, _ZH_TW = _split_catalogs({
    "快捷部署": ("Quick Deploy", "快速部署"),
    "测试用例生成": ("Test Case Generation", "測試案例生成"),
    "AI 配置": ("AI Settings", "AI 設定"),
    "外观设置": ("Appearance", "外觀設定"),
    "外观": ("Appearance", "外觀"),
    "正在读取 Jenkins 配置…": ("Loading Jenkins settings…", "正在讀取 Jenkins 設定…"),
    "请先配置 Jenkins API Token": ("Configure a Jenkins API Token first", "請先設定 Jenkins API Token"),
    "上次提交已中断，请先在 Jenkins 核对构建记录，再决定是否重试。": (
        "Submission was interrupted. Check the build history in Jenkins before retrying.",
        "上次提交已中斷，請先在 Jenkins 核對建置記錄，再決定是否重試。",
    ),
    "Jenkins 地址": ("Jenkins URL", "Jenkins 位址"),
    "例如：http://jenkins.example.com:8080/": (
        "Example: http://jenkins.example.com:8080/",
        "例如：http://jenkins.example.com:8080/",
    ),
    "Jenkins 用户名": ("Jenkins Username", "Jenkins 使用者名稱"),
    "用于 API Token 认证的账号": ("Account associated with the API Token", "用於 API Token 驗證的帳號"),
    "用户登陆账号": ("User login account", "使用者登入帳號"),
    "只保存在 Windows 凭据管理器": ("Stored only in Windows Credential Manager", "僅儲存在 Windows 認證管理員"),
    "获取路径：右上角用户名 → Security → API Token → Add new Token → Generate": (
        "Path: top-right username → Security → API Token → Add new Token → Generate",
        "取得路徑：右上角使用者名稱 → Security → API Token → Add new Token → Generate",
    ),
    "正在验证 Jenkins 连接…": ("Validating the Jenkins connection…", "正在驗證 Jenkins 連線…"),
    "连接失败：{message}": ("Connection failed: {message}", "連線失敗：{message}"),
    "项目尚未刷新": ("Projects have not been refreshed", "專案尚未重新整理"),
    "项目刷新中": ("Refreshing projects", "專案重新整理中"),
    "项目最后刷新时间：{time}": ("Project last refreshed: {time}", "專案最後重新整理時間：{time}"),
    "重新刷新项目": ("Restart Project Refresh", "重新整理專案"),
    "项目刷新中，是否重新刷新？": ("A project refresh is running. Restart it?", "專案正在重新整理，是否重新開始？"),
    "Jenkins项目刷新中，请稍候": ("Jenkins projects are refreshing. Please wait.", "Jenkins 專案正在重新整理，請稍候"),
    "部署概览": ("Deployment Overview", "部署概覽"),
    "可部署项目：{count}": ("Deployable projects: {count}", "可部署專案：{count}"),
    "最后刷新：{time}": ("Last refresh: {time}", "最後重新整理：{time}"),
    "快捷操作": ("Quick Actions", "快速操作"),
    "新建迭代部署": ("New Iteration Deployment", "新增迭代部署"),
    "单点部署": ("Single Deployment", "單點部署"),
    "隐藏单点部署": ("Hide Single Deployments", "隱藏單點部署"),
    "定时任务：{count}": ("Scheduled: {count}", "定時任務：{count}"),
    "迭代部署任务": ("Iteration Deployments", "迭代部署任務"),
    "迭代名称": ("Iteration Name", "迭代名稱"),
    "正在刷新项目信息": ("Refreshing projects", "正在重新整理專案資訊"),
    "项目信息刷新完成": ("Project refresh completed", "專案資訊重新整理完成"),
    "当前使用 HTTP，API Token 在网络中不会被 TLS 加密；生产环境请改用 HTTPS 或 VPN。": (
        "HTTP is in use, so the API Token is not protected by TLS in transit. Use HTTPS or a VPN in production.",
        "目前使用 HTTP，API Token 在網路中不會經 TLS 加密；正式環境請改用 HTTPS 或 VPN。",
    ),
    "Jenkins 配置": ("Jenkins Settings", "Jenkins 設定"),
    "留空表示保留已保存 Token": ("Leave blank to keep the saved Token", "留空表示保留已儲存 Token"),
    "Jenkins 配置已保存": ("Jenkins settings saved", "Jenkins 設定已儲存"),
    "当前 Jenkins 使用独立参数化任务，ForTest-Fast 会严格串行部署；为避免错误预期，不提供并发数量设置。": (
        "Jenkins currently uses separate parameterized jobs. ForTest-Fast deploys them strictly in sequence, so no misleading concurrency setting is offered.",
        "目前 Jenkins 使用獨立參數化任務，ForTest-Fast 會嚴格依序部署；為避免錯誤預期，不提供並行數量設定。",
    ),
    "迭代部署任务之间保持串行；同一任务内的部署子任务会并行提交到 Jenkins 队列。": (
        "Iteration tasks remain serial; deployment subtasks within one task are submitted to the Jenkins queue in parallel.",
        "迭代部署任務之間保持依序執行；同一任務內的部署子任務會並行提交到 Jenkins 佇列。",
    ),
    "ForTest-Fast 已在运行": ("ForTest-Fast is already running", "ForTest-Fast 已在執行"),
    "程序已经启动，请切换到现有窗口。关闭现有窗口后即可重新启动。": (
        "ForTest-Fast is already open. Switch to the existing window, or close it before starting again.",
        "程式已經啟動，請切換到現有視窗。關閉現有視窗後即可重新啟動。",
    ),
    "正在准备本地数据…": ("Preparing local data…", "正在準備本機資料…"),
    "正在加载业务服务…": ("Loading application services…", "正在載入業務服務…"),
    "正在读取本地配置…": ("Reading local settings…", "正在讀取本機設定…"),
    "正在加载部署服务…": ("Loading deployment services…", "正在載入部署服務…"),
    "正在检查运行环境…": ("Checking the runtime…", "正在檢查執行環境…"),
    "正在构建主界面…": ("Building the workspace…", "正在建立主介面…"),
    "正在恢复本地任务…": ("Restoring local tasks…", "正在復原本機任務…"),
    "正在加载界面组件…": ("Loading interface components…", "正在載入介面元件…"),
    "正在清理旧版运行环境…": ("Cleaning up the legacy runtime…", "正在清理舊版執行環境…"),
    "正在完成启动准备…": ("Finishing startup…", "正在完成啟動準備…"),
    "准备就绪": ("Ready", "準備就緒"),
    "在项目选择器中显示 prod 生产环境": ("Show the prod environment in the project selector", "在專案選擇器中顯示 prod 正式環境"),
    "生产环境默认隐藏。启用后仍需 Jenkins 账号具备对应任务的 Job/Build 权限。": (
        "Production is hidden by default. The Jenkins account still needs Job/Build permission after it is enabled.",
        "正式環境預設隱藏。啟用後仍需 Jenkins 帳號具備對應任務的 Job/Build 權限。",
    ),
    "新建迭代部署任务": ("New Iteration Deployment", "新增迭代部署任務"),
    "定时部署": ("Scheduled Deployment", "定時部署"),
    "选择定时部署日期范围": ("Select Scheduled Deployment Range", "選擇定時部署日期範圍"),
    "开始时间": ("Start Time", "開始時間"),
    "结束时间": ("End Time", "結束時間"),
    "开始和结束时间": ("Start and End Time", "開始和結束時間"),
    "开始至结束最长可选择 30 天": ("The start-to-end range can be up to 30 days", "開始至結束最長可選擇 30 天"),
    "结束时间必须晚于开始时间": ("The end time must be later than the start time", "結束時間必須晚於開始時間"),
    "定时部署结束时间必须晚于开始时间": ("The scheduled deployment end time must be later than the start time", "定時部署結束時間必須晚於開始時間"),
    "定时部署日期范围最长为 30 天": ("The scheduled deployment range can be up to 30 days", "定時部署日期範圍最長為 30 天"),
    "定时部署的开始或结束时间无效": ("The scheduled deployment start or end time is invalid", "定時部署的開始或結束時間無效"),
    "请选择有效的部署时间点": ("Select a valid deployment time", "請選擇有效的部署時間點"),
    "定时部署类型无效": ("The scheduled deployment type is invalid", "定時部署類型無效"),
    "请输入有效的部署间隔分钟数": ("Enter a valid deployment interval in minutes", "請輸入有效的部署間隔分鐘數"),
    "部署间隔必须为 1 到 1440 分钟": ("The deployment interval must be between 1 and 1440 minutes", "部署間隔必須為 1 到 1440 分鐘"),
    "所选日期范围内没有可执行的定时部署时间点": ("The selected range contains no scheduled deployment time", "所選日期範圍內沒有可執行的定時部署時間點"),
    "每": ("Every", "每"),
    "间隔": ("Interval", "間隔"),
    "时刻": ("Time", "時刻"),
    " 分钟": (" min", " 分鐘"),
    "分钟": ("Minutes", "分鐘"),
    "整点": ("Time", "整點"),
    "请输入迭代名称": ("Enter an iteration name", "請輸入迭代名稱"),
    "刷新项目 ⟳": ("Refresh Projects ⟳", "重新整理專案 ⟳"),
    "刷新项目 ◌": ("Refresh Projects ◌", "重新整理專案 ◌"),
    "选择环境迭代项目": ("Select Environments and Projects", "選擇環境迭代專案"),
    "选择环境": ("Select Environment", "選擇環境"),
    "选择项目": ("Select Project", "選擇專案"),
    "选择分支": ("Select Branch", "選擇分支"),
    "选择项目，可输入名称搜索": ("Select or search projects by name", "選擇專案，可輸入名稱搜尋"),
    "选择分支，可输入名称搜索": ("Select or search branches by name", "選擇分支，可輸入名稱搜尋"),
    "选择一个环境、项目和分支，任务名称将自动设为“单点部署”。": (
        "Select one environment, project, and branch. The task name is set to \"Single Deployment\" automatically.",
        "選擇一個環境、專案和分支，任務名稱將自動設為「單點部署」。",
    ),
    "环境": ("Environment", "環境"),
    "项目": ("Project", "專案"),
    "部署": ("Deploy", "部署"),
    "请选择环境、项目和分支": ("Select an environment, project, and branch", "請選擇環境、專案和分支"),
    "{project}（描述：{description}）": ("{project} (Description: {description})", "{project}（描述：{description}）"),
    "每一行都必须选择环境、项目和分支": ("Select an environment, project, and branch in every row", "每一列都必須選擇環境、專案和分支"),
    "同一环境下不能重复选择项目": ("A project cannot be selected twice in the same environment", "同一環境下不能重複選擇專案"),
    "迭代部署任务列表": ("Iteration Deployment List", "迭代部署任務清單"),
    "排队中": ("Queued", "排隊中"),
    "定时等待": ("Scheduled", "定時等待"),
    "已保存": ("Saved", "已儲存"),
    "进行中": ("Running", "進行中"),
    "停止中": ("Stopping", "停止中"),
    "重新部署": ("Redeploy", "重新部署"),
    "仅保存": ("Save Only", "僅儲存"),
    "创建并部署": ("Create & Deploy", "建立並部署"),
    "请先停止任务": ("Stop the task first", "請先停止任務"),
    "迭代部署详情 · {value}": ("Deployment Details · {value}", "迭代部署詳情 · {value}"),
    "部署进度：{current}/{total}": ("Deployment progress: {current}/{total}", "部署進度：{current}/{total}"),
    "查看部署执行日志": ("View deployment logs", "查看部署執行記錄"),
    "点击查看部署执行日志": ("Click to view deployment logs", "點擊查看部署執行記錄"),
    "定时部署任务：{name}": ("Scheduled deployment task: {name}", "定時部署任務：{name}"),
    "定时部署任务": ("Scheduled deployment task", "定時部署任務"),
    "部署执行日志 · {value}": ("Deployment Logs · {value}", "部署執行記錄 · {value}"),
    "部署执行日志": ("Deployment Logs", "部署執行記錄"),
    "任务开始后，部署日志会显示在这里。": ("Deployment logs will appear here after the task starts.", "任務開始後，部署記錄會顯示在這裡。"),
    "状态：{status} · 进度：{current}/{total}": (
        "Status: {status} · Progress: {current}/{total}",
        "狀態：{status} · 進度：{current}/{total}",
    ),
    "状态：{status} · 进度：{current}/{total} · 已执行 {count} 次": (
        "Status: {status} · Progress: {current}/{total} · {count} runs",
        "狀態：{status} · 進度：{current}/{total} · 已執行 {count} 次",
    ),
    "环境 / 项目": ("Environment / Project", "環境 / 專案"),
    "分支": ("Branch", "分支"),
    "打开 Jenkins 构建": ("Open Jenkins Build", "開啟 Jenkins 建置"),
    "删除只会移动部署任务记录；恢复后环境、项目、分支和构建关联保持不变。": (
        "Deleting only moves the task record. Environment, project, branch, and build links remain intact after restoration.",
        "刪除只會移動部署任務記錄；復原後環境、專案、分支和建置關聯保持不變。",
    ),
    "停止部署任务": ("Stop Deployment", "停止部署任務"),
    "确定停止当前迭代部署吗？正在运行的 Jenkins 构建将被终止。": (
        "Stop this iteration deployment? The running Jenkins build will be aborted.",
        "確定停止目前迭代部署嗎？正在執行的 Jenkins 建置將被終止。",
    ),
    "删除部署任务": ("Delete Deployment", "刪除部署任務"),
    "确定将这个迭代部署任务移入回收站吗？Jenkins 构建不会被删除。": (
        "Move this iteration deployment to the recycle bin? Jenkins builds will not be deleted.",
        "確定將這個迭代部署任務移入回收站嗎？Jenkins 建置不會被刪除。",
    ),
    "修改配置": ("Settings", "修改設定"),
    "文档配置": ("Document", "文件設定"),
    "提示词配置": ("Prompts", "提示詞設定"),
    "任务配置": ("Tasks", "任務設定"),
    "任务回收站": ("Task Recycle Bin", "任務回收站"),
    "钉钉输出目录": ("DingTalk Output", "釘釘輸出目錄"),
    "打开钉钉输出目录": ("Open DingTalk Output", "開啟釘釘輸出目錄"),
    "打开本地备份目录": ("Open Local Backup", "開啟本機備份目錄"),
    "任务概览": ("Task Overview", "任務概覽"),
    "进行中：{count}": ("Active: {count}", "進行中：{count}"),
    "排队中：{count}": ("Queued: {count}", "排隊中：{count}"),
    "新建生成任务": ("New Generation Task", "新增生成任務"),
    "生成任务": ("Generation Tasks", "生成任務"),
    "任务 ID": ("Task ID", "任務 ID"),
    "任务名称": ("Task Name", "任務名稱"),
    "进度": ("Progress", "進度"),
    "状态": ("Status", "狀態"),
    "操作": ("Actions", "操作"),
    "完成配置": ("Complete Setup", "完成設定"),
    "免费用户": ("Free User", "免費使用者"),
    "会员到期：永久": ("Membership: Permanent", "會員到期：永久"),
    "配置向导": ("Setup Guide", "設定精靈"),
    "取消": ("Cancel", "取消"),
    "确定": ("Confirm", "確定"),
    "不再提示": ("Don't remind me", "不再提示"),
    "已完成": ("Complete", "已完成"),
    "待配置": ("Required", "待設定"),
    "语言": ("Language", "語言"),
    "配置状态": ("Setup Status", "設定狀態"),
    "文档 MCP": ("Document MCP", "文件 MCP"),
    "表格 MCP": ("Spreadsheet MCP", "表格 MCP"),
    "模板与输出": ("Templates & Output", "範本與輸出"),
    "AI 模型": ("AI Model", "AI 模型"),
    "前往配置": ("Configure", "前往設定"),
    "返回": ("Back", "返回"),
    "回收站": ("Recycle Bin", "回收站"),
    "暂无任务": ("No tasks", "暫無任務"),
    "重新生成": ("Regenerate", "重新生成"),
    "停止": ("Stop", "停止"),
    "已停止": ("Stopped", "已停止"),
    "停止任务": ("Stop Task", "停止任務"),
    "确定强制停止当前任务吗？已生成到远端的部分内容可能保留。": (
        "Force-stop this task? Content already created remotely may remain.",
        "確定強制停止目前任務嗎？已生成到遠端的部分內容可能保留。",
    ),
    "检测恢复": ("Detect & Recover", "檢測復原"),
    "删除": ("Delete", "刪除"),
    "恢复": ("Restore", "復原"),
    "模型选择": ("Model Selection", "模型選擇"),
    "模型详细配置": ("Model Details", "模型詳細設定"),
    "保存与连接测试": ("Save & Connection Test", "儲存與連線測試"),
    "界面主题": ("Theme", "介面主題"),
    "提示词库": ("Prompt Library", "提示詞庫"),
    "钉钉与输出设置": ("DingTalk & Output", "釘釘與輸出設定"),
    "任务并行设置": ("Task Concurrency", "任務並行設定"),

    # 以下條目覆蓋所有動態狀態、表單標籤與占位提示，避免切換語言後
    # 只有頁面標題改變、內容仍殘留簡體中文的割裂體驗。
    "尚未配置钉钉输出文件夹": ("DingTalk output folder is not configured", "尚未設定釘釘輸出資料夾"),
    "正在读取配置…": ("Loading settings…", "正在讀取設定…"),
    "新建生成测试用例任务": ("New Test Case Generation Task", "新增測試案例生成任務"),
    "输入钉钉需求文档链接。任务创建后会按配置的并行数量自动执行。": (
        "Enter a DingTalk PRD link. The task will run automatically under the configured concurrency limit.",
        "輸入釘釘需求文件連結。任務建立後會依設定的並行數量自動執行。",
    ),
    "需求文档链接": ("PRD Link", "需求文件連結"),
    "创建": ("Create", "建立"),
    "关闭": ("Close", "關閉"),
    "打开钉钉结果": ("Open DingTalk Result", "開啟釘釘結果"),
    "打开本地备份": ("Open Local Backup", "開啟本機備份"),
    "查看执行日志": ("View Execution Log", "檢視執行日誌"),
    "查看任务 {task_id} 的执行日志，当前进度 {current}/{total}": (
        "View logs for task {task_id}, progress {current}/{total}",
        "檢視任務 {task_id} 的執行日誌，目前進度 {current}/{total}",
    ),
    "生成任务列表": ("Generation tasks", "生成任務清單"),
    "任务记录不存在": ("Task record not found", "任務記錄不存在"),
    "失败：{error}": ("Failed: {error}", "失敗：{error}"),
    "等待中": ("Queued", "等待中"),
    "正在启动": ("Starting", "正在啟動"),
    "准备中": ("Preparing", "準備中"),
    "生成中": ("Running", "生成中"),
    "部分完成": ("Partially Completed", "部分完成"),
    "失败": ("Failed", "失敗"),
    "已中断": ("Interrupted", "已中斷"),
    "任务丢失": ("Task Not Found", "任務遺失"),
    "未知": ("Unknown", "未知"),
    "正在读取需求文档名称…": ("Loading document title…", "正在讀取需求文件名稱…"),
    "任务开始后，执行日志会显示在这里。": ("Execution logs will appear here after the task starts.", "任務開始後，執行日誌會顯示在這裡。"),
    "区块图片下载失败，继续处理文本需求": (
        "Block images could not be downloaded. Continuing with the text requirements.",
        "區塊圖片下載失敗，繼續處理文字需求",
    ),
    "区块图片部分下载失败（成功 {downloaded}/{total}），继续处理可用图片与文本需求": (
        "Some block images could not be downloaded ({downloaded}/{total} succeeded). Continuing with the available images and text requirements.",
        "區塊圖片部分下載失敗（成功 {downloaded}/{total}），繼續處理可用圖片與文字需求",
    ),
    "正在执行": ("Running", "正在執行"),
    "耗时：{hours}小时{minutes}分钟{seconds}秒": (
        "Elapsed: {hours}h {minutes}m {seconds}s",
        "耗時：{hours}小時{minutes}分鐘{seconds}秒",
    ),
    "模型信息：{name} / {version}": (
        "Model info: {name} / {version}",
        "模型資訊：{name} / {version}",
    ),
    "模型信息：{value}": ("Model info: {value}", "模型資訊：{value}"),
    "模型名称：{value}": ("Model: {value}", "模型名稱：{value}"),
    "具体模型版本：{value}": ("Exact Model Version: {value}", "具體模型版本：{value}"),
    "推理强度：{value}": ("Reasoning Effort: {value}", "推理強度：{value}"),
    "推理速度：{value}": ("Inference Speed: {value}", "推理速度：{value}"),
    "运行方式：{value}": ("Runtime: {value}", "執行方式：{value}"),
    "不适用": ("Not applicable", "不適用"),
    "自定义模型链": ("Custom model chain", "自訂模型鏈"),
    "能力路由": ("Capability routing", "能力路由"),
    "任务 ID：{value}": ("Task ID: {value}", "任務 ID：{value}"),
    "状态：{value}": ("Status: {value}", "狀態：{value}"),
    "测试用例：{value} 条": ("Test Cases: {value}", "測試案例：{value} 筆"),
    "错误：{value}": ("Error: {value}", "錯誤：{value}"),
    "检测恢复 · {value}": ("Detect & Recover · {value}", "檢測復原 · {value}"),
    "任务详情 · {value}": ("Task Details · {value}", "任務詳情 · {value}"),
    "执行日志 · {value}": ("Execution Log · {value}", "執行日誌 · {value}"),
    "节点地址 / ID": ("Node URL / ID", "節點位址 / ID"),
    "预期用例数": ("Expected Case Count", "預期案例數"),
    "钉钉文档地址或 node_id": ("DingTalk document URL or node_id", "釘釘文件位址或 node_id"),
    "将对当前任务的远端结果重新读取、验收并恢复本地备份。": (
        "Re-read and validate this task's remote result, then restore its local backup.",
        "將重新讀取並驗收目前任務的遠端結果，再復原本機備份。",
    ),
    "任务正在执行，不能同时检测恢复": ("A running task cannot be recovered at the same time.", "任務正在執行，無法同時檢測復原"),
    "输出文件夹": ("Output Folder", "輸出資料夾"),
    "本地备份目录": ("Local Backup Directory", "本機備份目錄"),
    "用例模板表格": ("Test Case Template Sheet", "測試案例範本試算表"),
    "输出文档模板": ("Output Document Template", "輸出文件範本"),
    "清除已保存的文档 MCP": ("Clear saved Document MCP", "清除已儲存的文件 MCP"),
    "清除已保存的表格 MCP": ("Clear saved Spreadsheet MCP", "清除已儲存的試算表 MCP"),
    "留空表示保留已保存值": ("Leave blank to keep the saved value", "留空表示保留已儲存值"),
    "测试当前配置": ("Test Current Settings", "測試目前設定"),
    "保存配置": ("Save Settings", "儲存設定"),
    "配置已保存": ("Settings saved", "設定已儲存"),
    "尚未配置": ("Not configured", "尚未設定"),
    "提示词版本": ("Prompt Version", "提示詞版本"),
    "新建": ("New", "新增"),
    "名称": ("Name", "名稱"),
    "内容": ("Content", "內容"),
    "校验": ("Validate", "驗證"),
    "保存并启用": ("Save & Activate", "儲存並啟用"),
    "启用默认提示词": ("Activate Default Prompt", "啟用預設提示詞"),
    "创建并启用": ("Create & Activate", "建立並啟用"),
    "图片理解": ("Image Understanding", "圖片理解"),
    "组件匹配": ("Component Matching", "元件比對"),
    "用例生成 · 角色": ("Case Generation · Role", "案例生成 · 角色"),
    "用例生成 · 执行": ("Case Generation · Execution", "案例生成 · 執行"),
    "并行数量": ("Concurrency", "並行數量"),
    "保存任务配置": ("Save Task Settings", "儲存任務設定"),
    "主模型": ("Primary Model", "主要模型"),
    "备用模型": ("Fallback Model", "備用模型"),
    "主模型不可用时自动切换": ("Switch automatically when the primary model is unavailable", "主要模型無法使用時自動切換"),
    "正在编辑": ("Editing", "正在編輯"),
    "刷新当前模型列表": ("Refresh Current Model List", "重新整理目前模型清單"),
    "测试已保存配置": ("Test Saved Settings", "測試已儲存設定"),
    "保存全部 AI 配置": ("Save All AI Settings", "儲存全部 AI 設定"),
    "运行方式": ("Runtime", "執行方式"),
    "模型": ("Model", "模型"),
    "推理强度": ("Reasoning Effort", "推理強度"),
    "推理速度": ("Inference Speed", "推理速度"),
    "超时（秒）": ("Timeout (seconds)", "逾時（秒）"),
    "最大并发": ("Max Concurrency", "最大並行數"),
    "CLI 路径": ("CLI Path", "CLI 路徑"),
    "使用本软件专用 API Key": ("Use a dedicated API key for this app", "使用本軟體專用 API Key"),
    "清除已保存的 Codex API Key": ("Clear saved Codex API key", "清除已儲存的 Codex API Key"),
    "清除已保存的 MiniMax API Key": ("Clear saved MiniMax API key", "清除已儲存的 MiniMax API Key"),
    "清除已保存的兼容模型 API Key": ("Clear saved compatible API key", "清除已儲存的相容模型 API Key"),
    "留空自动发现 Codex CLI": ("Leave blank to auto-detect Codex CLI", "留空以自動偵測 Codex CLI"),
    "留空保留已保存值": ("Leave blank to keep the saved value", "留空以保留已儲存值"),
    "启用图片理解": ("Enable image understanding", "啟用圖片理解"),
    "预设": ("Preset", "預設"),
    "响应格式": ("Response Format", "回應格式"),
    "自动": ("Auto", "自動"),
    "标准": ("Standard", "標準"),
    "快速": ("Fast", "快速"),
    "无": ("None", "無"),
    "低": ("Low", "低"),
    "中": ("Medium", "中"),
    "高": ("High", "高"),
    "极高": ("Extra High", "極高"),
    "最大": ("Max", "最大"),
    "超强": ("Ultra", "超強"),
    "跟随系统": ("Follow System", "跟隨系統"),
    "浅色": ("Light", "淺色"),
    "深色": ("Dark", "深色"),
    "外观模式": ("Appearance Mode", "外觀模式"),
    "选择舒适的界面明暗模式；更改会立即生效。": ("Choose a comfortable theme. Changes apply immediately.", "選擇舒適的介面明暗模式；變更會立即生效。"),
    "删除只会移动任务记录；恢复后进度、日志和结果保持不变。": (
        "Deleting only moves the task record. Progress, logs, and results remain intact after restore.",
        "刪除只會移動任務記錄；復原後進度、日誌和結果保持不變。",
    ),
    "← 返回": ("← Back", "← 返回"),
    "操作失败": ("Operation Failed", "操作失敗"),
    "提示": ("Information", "提示"),
    "已跟随系统，当前实际使用{mode}模式。": ("Following the system; currently using {mode} mode.", "已跟隨系統，目前實際使用{mode}模式。"),
    "当前使用{mode}模式。": ("Currently using {mode} mode.", "目前使用{mode}模式。"),
    "默认": ("Default", "預設"),
    "OpenAI 兼容": ("OpenAI Compatible", "OpenAI 相容"),
    "正在加载 AI 配置…": ("Loading AI settings…", "正在載入 AI 設定…"),
    "最近连接：{detail}": ("Last connection: {detail}", "最近連線：{detail}"),
    "配置已加载": ("Settings loaded", "設定已載入"),
    "已保存：{value}": ("Saved: {value}", "已儲存：{value}"),
    "正在保存配置…": ("Saving settings…", "正在儲存設定…"),
    "AI 配置已保存": ("AI settings saved", "AI 設定已儲存"),
    "正在刷新 {provider} 模型列表…": ("Refreshing {provider} model catalog…", "正在重新整理 {provider} 模型清單…"),
    "已刷新 {count} 个模型": ("Refreshed {count} models", "已重新整理 {count} 個模型"),
    "模型列表刷新失败：{message}": ("Failed to refresh model catalog: {message}", "模型清單重新整理失敗：{message}"),
    "正在测试已保存的 {provider} 配置…": ("Testing saved {provider} settings…", "正在測試已儲存的 {provider} 設定…"),
    "连接成功": ("Connection succeeded", "連線成功"),
    "连接失败": ("Connection failed", "連線失敗"),
    "正在保存…": ("Saving…", "正在儲存…"),
    "正在创建并清理连接测试文件，请稍候…": ("Creating and cleaning up connection test files…", "正在建立並清理連線測試檔案，請稍候…"),
    "连接测试通过": ("Connection test passed", "連線測試通過"),
    "连接测试未通过": ("Connection test failed", "連線測試未通過"),
    "必需变量：{value}": ("Required variables: {value}", "必要變數：{value}"),
    "可选变量：{value}": ("Optional variables: {value}", "可選變數：{value}"),
    "新的提示词": ("New Prompt", "新的提示詞"),
    "正在创建新的自定义版本": ("Creating a custom version", "正在建立新的自訂版本"),
    "正在校验…": ("Validating…", "正在驗證…"),
    "校验通过": ("Validation passed", "驗證通過"),
    "已保存并启用": ("Saved and activated", "已儲存並啟用"),
    "任务配置已保存": ("Task settings saved", "任務設定已儲存"),
    "删除任务": ("Delete Task", "刪除任務"),
    "确定将这个任务移入回收站吗？任务记录和生成结果不会被物理删除。": (
        "Move this task to the recycle bin? Its record and generated results will not be physically deleted.",
        "確定要將這個任務移入回收站嗎？任務記錄與生成結果不會被實際刪除。",
    ),
    "删除提示词": ("Delete Prompt", "刪除提示詞"),
    "确定删除“{name}”吗？": ("Delete “{name}”?", "確定要刪除「{name}」嗎？"),
    "更新": ("Update", "更新"),
    "正在读取 Codex 运行时版本…": ("Loading Codex runtime versions…", "正在讀取 Codex 執行階段版本…"),
    "Codex 运行时不可用：{message}": ("Codex runtime unavailable: {message}", "Codex 執行階段無法使用：{message}"),
    "当前 CLI {cli} · SDK app-server {sdk}": (
        "Current CLI {cli} · SDK app-server {sdk}",
        "目前 CLI {cli} · SDK app-server {sdk}",
    ),
    "CLI：{cli_path}\nSDK：{sdk_path}": ("CLI: {cli_path}\nSDK: {sdk_path}", "CLI：{cli_path}\nSDK：{sdk_path}"),
    "当前 Codex CLI {version}（exec / app-server 共用）": (
        "Current Codex CLI {version} (shared by exec / app-server)",
        "目前 Codex CLI {version}（exec / app-server 共用）",
    ),
    "Codex 版本管理": ("Codex Version Manager", "Codex 版本管理"),
    "Codex CLI 版本管理": ("Codex CLI Version Manager", "Codex CLI 版本管理"),
    "Codex CLI / SDK 版本管理": ("Codex CLI / SDK Version Manager", "Codex CLI / SDK 版本管理"),
    "CLI exec 与 SDK app-server 共用同一个 Codex CLI；切换后续新任务统一生效。": (
        "CLI exec and SDK app-server share one Codex CLI; changes apply to all new tasks.",
        "CLI exec 與 SDK app-server 共用同一個 Codex CLI；切換後續新任務統一生效。",
    ),
    "CLI 与 SDK app-server 可独立选版；Python SDK 接口保持内置稳定版，切换对后续新任务生效。": (
        "CLI and SDK app-server versions are selected independently. The bundled Python SDK interface stays stable; changes apply to new tasks.",
        "CLI 與 SDK app-server 可獨立選版；Python SDK 介面保持內建穩定版，切換對後續新任務生效。",
    ),
    "运行通道": ("Runtime Channel", "執行通道"),
    "版本": ("Versions", "版本"),
    "切换版本": ("Switch Version", "切換版本"),
    "在线目录": ("Online Catalog", "線上目錄"),
    "刷新": ("Refresh", "重新整理"),
    "正在读取本地与在线版本…": ("Loading local and online versions…", "正在讀取本機與線上版本…"),
    "正在刷新 Codex 官方版本目录…": ("Refreshing the official Codex version catalog…", "正在重新整理 Codex 官方版本目錄…"),
    "内置": ("Bundled", "內建"),
    "已安装": ("Installed", "已安裝"),
    "在线": ("Online", "線上"),
    "完整路径：{path}": ("Full path: {path}", "完整路徑：{path}"),
    "不可用": ("Unavailable", "無法使用"),
    "路径不可用": ("Path unavailable", "路徑無法使用"),
    "{marker} 当前：{version}": ("{marker} Current: {version}", "{marker} 目前：{version}"),
    "本地其他版本：{versions}": ("Other local versions: {versions}", "本機其他版本：{versions}"),
    "本地其他版本：": ("Other local versions:", "本機其他版本："),
    "本地暂无其他版本": ("No other local versions", "本機暫無其他版本"),
    "版本目录已就绪 · Python SDK 接口版本 {version}": (
        "Version catalog ready · Python SDK interface {version}",
        "版本目錄已就緒 · Python SDK 介面版本 {version}",
    ),
    "在线目录不可用，已显示本地版本：{message}": (
        "Online catalog unavailable; showing local versions: {message}",
        "線上目錄無法使用，已顯示本機版本：{message}",
    ),
    "正在下载、校验并切换 {kind} {version}…": (
        "Downloading, verifying, and switching {kind} {version}…",
        "正在下載、驗證並切換 {kind} {version}…",
    ),
    "{kind} 已切换到 {version}，后续新任务将使用该版本": (
        "{kind} switched to {version}; new tasks will use it",
        "{kind} 已切換到 {version}，後續新任務將使用該版本",
    ),
    "正在下载、校验并切换 Codex CLI {version}…": (
        "Downloading, verifying, and switching Codex CLI {version}…",
        "正在下載、驗證並切換 Codex CLI {version}…",
    ),
    "Codex CLI 已切换到 {version}，后续新任务将统一使用该版本": (
        "Codex CLI switched to {version}; all new tasks will use it",
        "Codex CLI 已切換到 {version}，後續新任務將統一使用該版本",
    ),
    "Codex 版本操作失败：{message}": ("Codex version operation failed: {message}", "Codex 版本操作失敗：{message}"),
    " 个任务": (" tasks", " 個任務"),
    "（当前）": (" (Current)", "（目前）"),

    # 设置中心新增文案集中维护，避免表单实现中散落按语言分支。
    "设置": ("Settings", "設定"),
    "其他": ("Other", "其他"),
    "新增配置": ("Add Configuration", "新增設定"),
    "编辑 AI 配置": ("Edit AI Configuration", "編輯 AI 設定"),
    "新增 AI 配置": ("Add AI Configuration", "新增 AI 設定"),
    "配置名称": ("Configuration Name", "設定名稱"),
    "厂商": ("Provider", "廠商"),
    "API 地址": ("API Base URL", "API 位址"),
    "清除已保存的 API Key": ("Clear saved API key", "清除已儲存的 API Key"),
    " 秒": (" seconds", " 秒"),
    "支持图片理解": ("Supports image understanding", "支援圖片理解"),
    "内置 CLI": ("Built-in CLI", "內建 CLI"),
    "自定义路径": ("Custom Path", "自訂路徑"),
    "选择 codex.exe": ("Select codex.exe", "選擇 codex.exe"),
    "浏览": ("Browse", "瀏覽"),
    "CLI 来源": ("CLI Source", "CLI 來源"),
    "CLI 版本": ("CLI Version", "CLI 版本"),
    "保存": ("Save", "儲存"),
    "例如：日常用例主模型": ("Example: Primary daily test model", "例如：日常案例主要模型"),
    "填写厂商可执行的精确模型 ID": ("Enter the exact executable model ID", "填寫廠商可執行的精確模型 ID"),
    "刷新模型": ("Refresh Models", "重新整理模型"),
    "正在刷新 Codex 模型…": ("Refreshing Codex models…", "正在重新整理 Codex 模型…"),
    "模型刷新失败：{message}": ("Failed to refresh models: {message}", "模型重新整理失敗：{message}"),
    "已刷新 {count} 个模型。当前 ID 不在目录中，可下拉选择或保留手填值。": (
        "Loaded {count} models. This ID is not listed. Select a model or keep your entry.",
        "已重新整理 {count} 個模型。目前的 ID 不在目錄中，可從清單選取或保留手動輸入值。",
    ),
    "当前模型不在账号目录中，请编辑配置并刷新模型": (
        "This model is not listed for your account. Edit the configuration and refresh models.",
        "目前的模型不在帳號目錄中，請編輯設定並重新整理模型",
    ),
    "API Key 未配置": ("Enter an API key first.", "尚未設定 API Key"),
    "输入 API Key 后可刷新模型": ("Enter an API key to refresh models", "輸入 API Key 後可重新整理模型"),
    "请先填写有效的 API Key 并取消清除选项": (
        "Enter a valid API key and uncheck the option to clear it.",
        "請先填寫有效的 API Key 並取消清除選項",
    ),
    "请填写不含凭据、查询参数和片段的 HTTPS API 地址": (
        "Enter an HTTPS API URL without credentials, query parameters, or fragments.",
        "請填寫不含憑證、查詢參數和片段的 HTTPS API 位址",
    ),
    "连接检测失败（{reason}）": ("Connection failed ({reason})", "連線檢測失敗（{reason}）"),
    "模型目录拒绝跨域重定向": ("The model catalog request blocked a redirect.", "模型目錄拒絕跨網域重新導向"),
    "连接成功，但模型目录为空或格式异常": ("Connected, but the model list was empty or invalid.", "連線成功，但模型目錄為空或格式異常"),
    "模型目录分页异常": ("The model catalog returned invalid pagination.", "模型目錄分頁異常"),
    "AI 配置不存在": ("AI configuration not found.", "AI 設定不存在"),
    "AI 配置不存在或已进入回收站": ("This AI configuration is missing or in the recycle bin.", "AI 設定不存在或已移至資源回收筒"),
    "至少一条检测通过的配置": ("At least one tested and passing configuration", "至少一筆檢測通過的設定"),
    "已完成 {complete}/{total} 项": ("{complete}/{total} complete", "已完成 {complete}/{total} 項"),
    "缺少：{items}": ("Missing: {items}", "缺少：{items}"),
    "选择 Codex CLI": ("Select Codex CLI", "選擇 Codex CLI"),
    "配置名称不能为空": ("Configuration name is required", "設定名稱不能為空"),
    "模型不能为空": ("Model is required", "模型不能為空"),
    "API 地址不能为空": ("API base URL is required", "API 位址不能為空"),
    "修改 AI 提供商或接口地址时必须重新输入 API Key": (
        "Re-enter the API key after changing the AI provider or base URL.",
        "修改 AI 提供者或介面位址時必須重新輸入 API Key",
    ),
    "修改 Jenkins 地址或用户名时必须重新输入 API Token": (
        "Re-enter the API token after changing the Jenkins URL or username.",
        "修改 Jenkins 位址或使用者名稱時必須重新輸入 API Token",
    ),
    "本地输出路径不能覆盖需求文档": ("The local output path cannot overwrite the source requirements document.", "本機輸出路徑不能覆蓋需求文件"),
    "链接归档要求每个媒体都提供安全的 HTTPS 稳定链接": (
        "Link archiving requires a safe, stable HTTPS URL for every media item.",
        "連結封存要求每個媒體都提供安全的 HTTPS 穩定連結",
    ),
    "媒体缺少可校验大小，无法在任务限额内安全下载": (
        "Media without a verifiable size cannot be downloaded safely within the task limit.",
        "媒體缺少可驗證大小，無法在任務限額內安全下載",
    ),
    "媒体合计大小超过任务限制": ("The combined media size exceeds the task limit.", "媒體合計大小超過任務限制"),
    "DWS 事件群 ID 别名冲突": ("The DWS event contains conflicting conversation ID aliases.", "DWS 事件群組 ID 別名衝突"),
    "请选择 Codex CLI 路径": ("Select a Codex CLI path", "請選擇 Codex CLI 路徑"),
    "AI 配置回收站": ("AI Configuration Recycle Bin", "AI 設定回收站"),
    "删除只会移动配置；恢复后密钥与模型策略引用保持不变。": (
        "Deletion only moves the configuration. Its key and model-policy references remain restorable.",
        "刪除只會移動設定；復原後密鑰與模型策略引用保持不變。",
    ),
    "彻底删除": ("Delete Permanently", "徹底刪除"),
    "检测全部": ("Test All", "全部檢測"),
    "顺序": ("Order", "順序"),
    "未完成配置": ("Incomplete", "設定未完成"),
    "检测通过": ("Passed", "檢測通過"),
    "异常": ("Error", "異常"),
    "未检测": ("Not checked", "未檢測"),
    "检测": ("Test", "檢測"),
    "编辑": ("Edit", "編輯"),
    "AI 配置读取失败：{message}": ("Failed to load AI configurations: {message}", "AI 設定讀取失敗：{message}"),
    "共 {count} 条 AI 配置": ("{count} AI configurations", "共 {count} 筆 AI 設定"),
    "暂无 AI 配置，请点击“新增配置”": ("No AI configurations. Click Add Configuration.", "暫無 AI 設定，請點選「新增設定」"),
    "回收站（{count}）": ("Recycle Bin ({count})", "回收站（{count}）"),
    "版本目录刷新失败：{message}": ("Failed to refresh version catalog: {message}", "版本目錄重新整理失敗：{message}"),
    "正在保存 AI 配置…": ("Saving AI configuration…", "正在儲存 AI 設定…"),
    "正在检测 AI 配置…": ("Testing AI configuration…", "正在檢測 AI 設定…"),
    "检测异常": ("Test Failed", "檢測異常"),
    "正在按顺序检测全部配置…": ("Testing all configurations in order…", "正在依序檢測全部設定…"),
    "全部检测完成：{passed}/{total} 通过": ("Testing complete: {passed}/{total} passed", "全部檢測完成：{passed}/{total} 通過"),
    "删除 AI 配置": ("Delete AI Configuration", "刪除 AI 設定"),
    "确定将这条 AI 配置移入回收站吗？密钥不会被物理删除。": (
        "Move this AI configuration to the recycle bin? Its key will not be physically deleted.",
        "確定將這筆 AI 設定移入回收站嗎？密鑰不會被實際刪除。",
    ),
    "彻底删除 AI 配置": ("Permanently Delete AI Configuration", "徹底刪除 AI 設定"),
    "彻底删除后配置及已保存密钥无法恢复，是否继续？": (
        "The configuration and its saved key cannot be recovered. Continue?",
        "徹底刪除後設定及已儲存密鑰無法復原，是否繼續？",
    ),
    "其他设置": ("Other Settings", "其他設定"),
    "仅显示尚未在其它页面提供的系统设置。": ("Only system settings not already exposed elsewhere are shown here.", "僅顯示尚未在其他頁面提供的系統設定。"),
    "该厂商模型仅支持文本输入": (
        "This provider only supports text input",
        "此廠商模型僅支援文字輸入",
    ),
    "该厂商模型仅支持此响应格式": (
        "This provider only supports this response format",
        "此廠商模型僅支援此回應格式",
    ),
    "按配置顺序": ("Configuration Order", "按設定順序"),
    "自定义": ("Custom", "自訂"),
    "调用方式": ("Routing Mode", "呼叫方式"),
    "按 AI 配置列表顺序调用，失败时自动尝试下一项。": (
        "Use the AI configuration list order and automatically try the next configuration on failure.",
        "按 AI 設定清單順序呼叫，失敗時自動嘗試下一項。",
    ),
    "按下列顺序调用；可继续添加、上下调整或删除。": (
        "Use the order below; add, move, or remove configurations as needed.",
        "按下列順序呼叫；可繼續新增、上下調整或刪除。",
    ),
    "保存模型选择": ("Save Model Selection", "儲存模型選擇"),
    "已不可用：{id}": ("Unavailable: {id}", "已不可用：{id}"),
    "选择模型": ("Select a Model", "選擇模型"),
    "暂无已完成且适用于此步骤的 AI 配置": ("No complete AI configuration is available for this step.", "暫無已完成且適用於此步驟的 AI 設定"),
    "自定义模式至少选择一个模型": ("Select at least one model in Custom mode.", "自訂模式至少選擇一個模型"),
    "正在保存模型选择…": ("Saving model selection…", "正在儲存模型選擇…"),
    "模型选择已保存": ("Model selection saved", "模型選擇已儲存"),
    "服务 IP": ("Service IP", "服務 IP"),
    "后端端口": ("Backend Port", "後端連接埠"),
    "前端端口": ("Frontend Port", "前端連接埠"),
    "端口变更会在保存前检测占用，并在下次启动本地 Web 服务时生效。": (
        "Changed ports are checked before saving and take effect the next time the local web service starts.",
        "連接埠變更會在儲存前檢測占用，並在下次啟動本機 Web 服務時生效。",
    ),
    "保存其他设置": ("Save Other Settings", "儲存其他設定"),
    "正在检测端口并保存…": ("Checking ports and saving…", "正在檢測連接埠並儲存…"),
    "其他设置已保存": ("Other settings saved", "其他設定已儲存"),
    "自动更新": ("Automatic Updates", "自動更新"),
    "启用自动更新检查": ("Enable automatic update checks", "啟用自動更新檢查"),
    "稳定通道": ("Stable Channel", "穩定通道"),
    "测试通道": ("Beta Channel", "測試通道"),
    "更新通道": ("Update Channel", "更新通道"),
    "GitHub 更新链接": ("GitHub Update Link", "GitHub 更新連結"),
    "可配置 GitHub 仓库链接；检查更新不会自动安装。": (
        "Configure a GitHub repository link. Checking never installs automatically.",
        "可設定 GitHub 儲存庫連結；檢查更新不會自動安裝。",
    ),
    "检查更新": ("Check for Updates", "檢查更新"),
    "立即更新": ("Update Now", "立即更新"),
    "正在检查更新…": ("Checking for updates…", "正在檢查更新…"),
    "发现新版本 v{version}": ("ForTest-Fast v{version} is available", "發現新版本 v{version}"),
    "当前已是最新版本（v{version}）": ("ForTest-Fast is up to date (v{version})", "目前已是最新版本（v{version}）"),
    "检查更新失败：{message}": ("Update check failed: {message}", "檢查更新失敗：{message}"),
    "下载并安装 ForTest-Fast v{version}？安装程序启动后应用将退出。": (
        "Download and install ForTest-Fast v{version}? The app will exit after the installer starts.",
        "下載並安裝 ForTest-Fast v{version}？安裝程式啟動後應用程式將結束。",
    ),
    "正在下载并校验 ForTest-Fast v{version}…": (
        "Downloading and verifying ForTest-Fast v{version}…",
        "正在下載並驗證 ForTest-Fast v{version}…",
    ),
    "安装程序已启动，ForTest-Fast 即将退出。": (
        "The installer has started. ForTest-Fast will now exit.",
        "安裝程式已啟動，ForTest-Fast 即將結束。",
    ),
    "立即更新失败：{message}": ("Update failed: {message}", "立即更新失敗：{message}"),
    "更新清单地址": ("Update Manifest URL", "更新清單位址"),
    "更新设置在下次启动应用时生效；地址留空时不会联网检查。": (
        "Update settings take effect the next time the app starts; an empty URL disables network checks.",
        "更新設定會在下次啟動應用程式時生效；位址留空時不會連網檢查。",
    ),
    "保存更新设置": ("Save Update Settings", "儲存更新設定"),
    "正在保存更新设置…": ("Saving update settings…", "正在儲存更新設定…"),
    "更新设置已保存": ("Update settings saved", "更新設定已儲存"),
    "应用行为": ("Application Behavior", "應用程式行為"),
    "随 Windows 开机启动": ("Start with Windows", "隨 Windows 開機啟動"),
    "每次询问": ("Ask Every Time", "每次詢問"),
    "最小化到系统托盘": ("Minimize to System Tray", "最小化到系統匣"),
    "直接退出程序": ("Exit the Application", "直接結束程式"),
    "关闭主窗口时": ("When Closing the Main Window", "關閉主視窗時"),
    "开机启动仅为当前 Windows 用户启用，无需管理员权限。": (
        "Startup is enabled only for the current Windows user and does not require administrator privileges.",
        "開機啟動僅為目前 Windows 使用者啟用，不需要系統管理員權限。",
    ),
    "保存应用行为": ("Save Application Behavior", "儲存應用程式行為"),
    "正在保存应用行为…": ("Saving application behavior…", "正在儲存應用程式行為…"),
    "应用行为已保存": ("Application behavior saved", "應用程式行為已儲存"),
    "显示主窗口": ("Show Main Window", "顯示主視窗"),
    "退出程序": ("Exit", "結束程式"),
    "关闭程序": ("Close Application", "關閉程式"),
    "关闭主窗口后要执行什么操作？": ("What should happen when the main window closes?", "關閉主視窗後要執行什麼操作？"),
    "最小化到托盘": ("Minimize to Tray", "最小化到系統匣"),

    # 本地需求文档与默认模板迭代文案，显式维护英文语义，避免仅做字面替换。
    "链接模式每行输入一个需求文档地址；任务会按行序创建并开始。": (
        "Enter one requirements document address per line. Tasks are created and started in line order.",
        "連結模式每行輸入一個需求文件位址；任務會依行序建立並開始。",
    ),
    "每行输入一个需求文档链接，例如：https://alidocs.dingtalk.com/...": (
        "One requirements document link per line, e.g. https://alidocs.dingtalk.com/...",
        "每行輸入一個需求文件連結，例如：https://alidocs.dingtalk.com/...",
    ),
    "输入需求文档地址或选择文件。任务创建后会按配置的并行数量自动执行。": (
        "Enter a requirements document address or select a file. The task will run automatically under the configured concurrency limit.",
        "輸入需求文件位址或選擇檔案。任務建立後會依設定的並行數量自動執行。",
    ),
    "需求文档": ("Requirements Document", "需求文件"),
    "链接": ("URL", "連結"),
    "文件": ("File", "檔案"),
    "选择文件": ("Select File", "選擇檔案"),
    "尚未选择文件": ("No file selected", "尚未選擇檔案"),
    "选择本地需求文档": ("Select Local Requirements Document", "選擇本機需求文件"),
    "支持的需求文档 (*.md *.txt *.docx *.pdf *.xlsx);;所有文件 (*)": (
        "Supported requirements documents (*.md *.txt *.docx *.pdf *.xlsx);;All files (*)",
        "支援的需求文件 (*.md *.txt *.docx *.pdf *.xlsx);;所有檔案 (*)",
    ),
    "查看默认模板文档": ("Show Default Template", "查看預設範本文件"),
    "恢复默认": ("Restore Default", "恢復預設"),
    "恢复默认模板": ("Restore Default Template", "恢復預設範本"),
    "确定使用程序内置模板覆盖当前本地默认模板文档吗？此操作无法撤销。": (
        "Replace the current local default template with the built-in template? This cannot be undone.",
        "確定使用程式內建範本覆蓋目前的本機預設範本文件嗎？此操作無法復原。",
    ),
    "正在恢复默认模板…": ("Restoring default template…", "正在恢復預設範本…"),
    "默认模板已恢复": ("Default template restored", "預設範本已恢復"),
    "选择环境、项目和分支后，任务名称会自动附加对应组合。": (
        "Select an environment, project, and branch. The task name will include that combination automatically.",
        "選擇環境、專案和分支後，任務名稱會自動附加對應組合。",
    ),
    "输出未完成": ("Output incomplete", "輸出未完成"),

    # EIM 的安全边界和授权状态使用人工校对繁中，其余词条由下方字形表转换。
    "EIM 监听": "EIM Monitoring",
    "把钉钉群事件可靠归档到文档、电子表格或 AI 表格。": "Reliably archive DingTalk group events to documents, spreadsheets, or AI Tables.",
    "正在读取 EIM 连接状态…": "Loading EIM connection status…",
    "钉钉连接可用": "DingTalk connection available",
    "尚未连接钉钉": "DingTalk is not connected",
    "当前授权账号本人发送的消息不会进入监听；其他成员和机器人消息正常监听。": (
        "Messages sent by the authorized account itself are excluded; messages from other members and bots are monitored normally.",
        "目前授權帳號本人傳送的訊息不會進入監聽；其他成員與機器人訊息會正常監聽。",
    ),
    "当前授权账号本人发送的消息受钉钉 self-loop 过滤，不会进入监听。": (
        "Messages sent by the authorized account itself are filtered by DingTalk self-loop behavior and do not enter monitoring.",
        "目前授權帳號本人傳送的訊息受釘釘 self-loop 過濾，不會進入監聽。",
    ),
    "运行中": "Running",
    "异常 / 降级": "Issues / Degraded",
    "需要授权": "Authorization Required",
    "今日接收": "Received Today",
    "今日归档": "Archived Today",
    "今日失败": "Failed Today",
    "创建监听任务": "Create Monitoring Task",
    "连接与运行设置": "Connection and Runtime Settings",
    "导入配置": "Import Configuration",
    "运行日志": "Runtime Logs",
    "监听任务": "Monitoring Tasks",
    "来源": "Source",
    "最近活动": "Recent Activity",
    "钉钉": "DingTalk",
    "工作台": "Workbench",
    "日志": "Logs",
    "更多": "More",
    "启动": "Start",
    "复制": "Copy",
    "创建草稿": "Create Draft",
    "输入可区分的任务名称": "Enter a distinct task name",
    "平台": "Platform",
    "来源群": "Source Group",
    "归档目标链接": "Archive Target URL",
    "任务名称不能为空": "Task name is required",
    "请选择来源群": "Select a source group",
    "归档目标链接不能为空": "Archive target URL is required",
    "导入 EIM 配置": "Import EIM Configuration",
    "重新绑定来源群": "Rebind Source Group",
    "重新绑定归档目标": "Rebind Archive Target",
    "导入不会携带凭证、日志、消息正文或运行状态；任务保持已停止。": (
        "The import contains no credentials, logs, message bodies, or runtime state; the task remains stopped.",
        "匯入內容不包含憑證、日誌、訊息正文或執行狀態；任務會保持停止。",
    ),
    "请选择来源群并填写归档目标链接": "Select a source group and enter an archive target URL",
    "EIM 配置包 (*.eim.zip *.zip)": "EIM packages (*.eim.zip *.zip)",
    "EIM 配置包 (*.eim.zip)": "EIM packages (*.eim.zip)",
    "平台连接": "Platform Connection",
    "正在读取连接…": "Loading connection…",
    "连接钉钉": "Connect DingTalk",
    "刷新连接状态": "Refresh Connection",
    "飞书 · 规划中": "Lark · Planned",
    "企业微信 · 规划中": "WeCom · Planned",
    "连接后将验证登录、群可见性和目标读写能力。": "After connecting, sign-in, group visibility, and target read/write capabilities will be verified.",
    "每个 EIM 连接使用独立 DWS 配置目录，不读取全局登录状态。": "Each EIM connection uses an isolated DWS configuration directory and never reads global sign-in state.",
    "重新授权": "Reauthorize",
    "运行设置": "Runtime Settings",
    "启动 ForTest-Fast 时恢复此前处于运行意图的 EIM 任务": "Restore EIM tasks previously intended to run when ForTest-Fast starts",
    "日志保留天数": "Log Retention",
    " 天": " days",
    "保存运行设置": "Save Runtime Settings",
    "立即执行保留清理": "Run Retention Cleanup Now",
    "运行设置已保存": "Runtime settings saved",
    "清理完成：{value}": "Cleanup complete: {value}",
    "EIM 任务工作台": "EIM Task Workbench",
    "修改、测试、发布并启动一个可审计的不可变任务版本。": "Edit, test, publish, and start an auditable immutable task version.",
    "任务摘要": "Task Summary",
    "完整日志": "Full Logs",
    "导出配置": "Export Configuration",
    "删除监听任务": "Delete Monitoring Task",
    "确定将此监听任务移入回收站吗？": "Move this monitoring task to the recycle bin?",
    "目标绑定": "Target Binding",
    "应用目标绑定": ("Apply Target Binding", "套用目標綁定"),
    "刷新目标结构": "Refresh Target Schema",
    "请选择专用 EIM 事件 ID 文本字段": "Select a dedicated EIM Event ID text field",
    "普通文档无需额外绑定": "No additional binding is needed for a document",
    "查看{section}填写说明": "View {section} instructions",
    "查看填写说明": "View instructions",
    "钉钉文档": "DingTalk Document",
    "钉钉电子表格": "DingTalk Spreadsheet",
    "钉钉 AI 表格": "DingTalk AI Table",
    "{destination} · 已识别归档目标": "{destination} · Archive target recognized",
    "已读取 {count} 个首行表头；目标绑定选择实际写入的工作表。": "Read {count} header(s) from the first row; Target Binding selects the worksheet to write to.",
    "检测到 {total} 个字段，其中 {writable} 个可写；目标绑定仅显示 {text} 个文本字段，全部可写字段在下方字段映射中选择。": (
        "Detected {total} fields, {writable} writable; Target Binding shows only {text} text fields, while all writable fields are available under Field Mapping.",
        "偵測到 {total} 個欄位，其中 {writable} 個可寫。目標綁定僅顯示 {text} 個文字欄位，下方的欄位對應可選擇所有可寫欄位。",
    ),
    "普通文档使用标题、正文、元数据和媒体四个 EIM 模板字段。": "Documents use four EIM template fields: title, body, metadata, and media.",
    "可映射目标字段：{count} 个。请选择目标字段和带中文语义的字段引用后添加映射。": "Mappable target fields: {count}. Select a target field and a semantically labeled field reference, then add the mapping.",
    "触发与上下文": "Triggers & Context",
    "新消息": "New Messages",
    "Reaction 事件": "Reaction Events",
    "包含引用消息": "Include Quoted Messages",
    "过滤规则": "Filter Rules",
    "过滤规则 JSON 数组，例如 []": "Filter-rule JSON array, for example []",
    "字段映射": "Field Mapping",
    "字段引用": "Field Reference",
    "event.id · 事件唯一 ID": "event.id · Unique event ID",
    "event.type · 事件类型": "event.type · Event type",
    "message.id · 消息唯一 ID": "message.id · Unique message ID",
    "message.text · 消息正文": "message.text · Message body",
    "message.kind · 消息类型": "message.kind · Message type",
    "sender.id · 发送者 ID": "sender.id · Sender ID",
    "sender.name · 发送者名称": "sender.name · Sender name",
    "conversation.id · 会话 ID": "conversation.id · Conversation ID",
    "occurred_at · 发生时间": "occurred_at · Occurred at",
    "quoted_message · 引用消息": "quoted_message · Quoted message",
    "reaction.name · Reaction 名称": "reaction.name · Reaction name",
    "reaction.text · Reaction 文本": "reaction.text · Reaction text",
    "reaction.operation · Reaction 操作": "reaction.operation · Reaction operation",
    "media · 媒体与附件": "media · Media and attachments",
    "title · 标题": "title · Title",
    "body · 正文": "body · Body",
    "metadata · 元数据": "metadata · Metadata",
    "文本": "Text",
    "附件": "Attachment",
    "人员": "Person",
    "日期": "Date",
    "单选": "Single select",
    "多选": "Multiple select",
    "富文本": "Rich text",
    "关联记录": "Linked record",
    "自动编号": "Auto number",
    "未知类型": "Unknown type",
    "添加映射": "Add Mapping",
    "删除选中映射": "Remove Selected Mapping",
    "插入构建说明": "Insert into Build Instructions",
    "插入规则节点": "Insert Rule Node",
    "目标字段": "Target Field",
    "来源字段": "Source Field",
    "保存规则与映射": "Save Rules and Mapping",
    "规则与映射": "Rules and Mapping",
    "添加脱敏样例": "Add Redacted Sample",
    "运行样例测试": "Run Sample Tests",
    "部署前至少需要一个脱敏样例。": "At least one redacted sample is required before deployment.",
    "样例与测试": "Samples and Tests",
    "事件 ID": "Event ID",
    "消息类型": "Message Type",
    "期望输出": "Expected Output",
    "打开完整日志": "Open Full Logs",
    "高级 DSL": "Advanced DSL",
    "高级模式只接受 EIM DSL JSON；不执行 Python、JavaScript、Shell 或任意网络请求。": "Advanced mode accepts only EIM DSL JSON; it cannot run Python, JavaScript, Shell, or arbitrary network requests.",
    "格式化": "Format",
    "校验并保存 DSL": "Validate & Save DSL",
    "成功构建后发布不可变版本；失败不会替换当前活动版本。": "Successful builds publish immutable versions; failures never replace the active version.",
    "版本 ID": "Version ID",
    "内容哈希": "Content Hash",
    "构建模型": "Build Model",
    "创建时间": "Created",
    "AI 构建助手": "AI Build Assistant",
    "AI 只能调用已登记的 EIM DSL 动作；连接器和目标器不可修改。": "AI can call only registered EIM DSL actions; connectors and target adapters cannot be modified.",
    "构建配置": "Build Configuration",
    "构建配置只列出已完成且通过 EIM 兼容性检测的 AI 配置。": "Build Configuration lists only complete AI configurations that passed the EIM compatibility check.",
    "兼容性检测配置": "Compatibility Test Configuration",
    "暂无可检测的完整 AI 配置": "No complete AI configuration is available to test",
    "先选择完整 AI 配置并检测；失败时会在这里显示可排查原因。": "Select a complete AI configuration and run the check. Actionable failure details appear here.",
    "尚未检测；点击上方按钮后，通过的配置会出现在“构建配置”中。": "Not checked yet. After you run the check, passing configurations appear under Build Configuration.",
    "最近检测通过：{detail}": "Last check passed: {detail}",
    "最近检测失败：{detail}": "Last check failed: {detail}",
    "正在检测 EIM 构建兼容性…": "Checking EIM build compatibility…",
    "兼容性检测失败：{message}": "Compatibility check failed: {message}",
    "没有完整 AI 配置；请先到“设置 → AI 配置”补全模型和凭证。": "No complete AI configuration is available. Complete the model and credential under Settings → AI Configuration.",
    "已有完整 AI 配置，但尚无检测通过项；请在下方检测并根据失败原因排查。": "Complete AI configurations are available, but none has passed yet. Run the check below and use the failure detail to troubleshoot.",
    "已有 {count} 条 AI 配置通过检测，可用于受控构建。": "{count} AI configuration(s) passed and can be used for controlled builds.",
    "已兼容": "Compatible",
    "检测失败": "Check failed",
    "确定性构建（不调用 AI）": "Deterministic Build (No AI)",
    "检测 EIM 构建兼容性": "Check EIM Build Compatibility",
    "构建说明": "Build Instructions",
    "当前为确定性构建：直接校验并发布现有 DSL 与样例，不调用 AI，构建说明会被忽略。": "Deterministic build is selected: the current DSL and samples are validated and published without AI; Build Instructions are ignored.",
    "确定性构建无需填写；选择已兼容的 AI 配置后可输入自然语言修改要求。": "Nothing is required for a deterministic build. Select a compatible AI configuration to enter natural-language changes.",
    "选择 AI 构建时，本说明会作为修改目标交给 AI；留空表示只检查并补全当前配置。": "For an AI build, these instructions become the requested change. Leave blank to inspect and complete the current configuration.",
    "例如：只归档正文包含“故障”的消息；标题写发送者名称，正文写消息内容，并保留引用消息与附件。": "For example: archive only messages containing “incident”; use the sender name as the title, the message as the body, and keep quoted messages and attachments.",
    "构建并部署": "Build & Deploy",
    "构建、部署并启动": "Build, Deploy & Start",
    "取消构建": "Cancel Build",
    "确定性": "Deterministic",
    "至少选择一种触发事件": "Select at least one trigger event",
    "过滤规则必须是 JSON 数组": "Filter rules must be a JSON array",
    "映射的目标字段和来源字段不能为空": "Target and source fields cannot be empty",
    "至少配置一个字段映射": "Configure at least one field mapping",
    "请选择目标字段和字段引用": "Select a target field and field reference",
    "该目标字段已存在映射": "This target field already has a mapping",
    "EIM 事件 ID 必须使用未参与字段映射的专用文本字段": "The EIM Event ID must use a dedicated text field that is not part of Field Mapping",
    "任务必须停止后才能刷新目标结构": "Stop the task before refreshing the target schema",
    "目标绑定填写说明": "Target Binding Instructions",
    "触发与上下文填写说明": "Triggers & Context Instructions",
    "字段映射填写说明": "Field Mapping Instructions",
    "目标绑定用于固定实际写入位置和幂等键，不是选择归档内容字段。": "Target Binding fixes the physical write location and idempotency key; it does not select archive content fields.",
    "AI 表格必须绑定一个专用可写文本字段保存 EIM 事件 ID，系统用它防止同一事件重复写入。": "An AI Table must bind a dedicated writable text field for the EIM Event ID, which prevents duplicate writes for the same event.",
    "当前检测到 {total} 个字段、{writable} 个可写字段，其中 {text} 个文本字段可作为 EIM 事件 ID。其他字段会在“字段映射”中完整显示。": "The current target has {total} fields, {writable} writable, and {text} text fields eligible for the EIM Event ID. All other fields are shown under Field Mapping.",
    "真实范例：在 AI 表格中新建文本字段“EIM 事件 ID”，点击“刷新目标结构”，再回到这里选择它。不要选择“消息内容”“站点”等业务字段。": "Realistic example: create a text field named “EIM Event ID” in the AI Table, click “Refresh Target Schema,” then select it here. Do not use business fields such as “Message Content” or “Site.”",
    "真实范例：选择“问题归档”工作表；首行准备“_eim_event_id、消息内容、发送人”三列表头，_eim_event_id 用于防重复。": "Realistic example: select the “Issue Archive” worksheet and create first-row headers “_eim_event_id, Message Content, Sender”; _eim_event_id prevents duplicates.",
    "普通文档无需额外绑定。系统固定提供 title（标题）、body（正文）、metadata（元数据）和 media（媒体）四个写入槽位。": "Documents need no additional binding. The system provides four fixed write slots: title, body, metadata, and media.",
    "选择任务接收的新消息或 Reaction 事件；“包含引用消息”会把被回复消息一并放入上下文。": "Choose whether the task receives new messages or Reaction events; Include Quoted Messages adds the replied-to message to context.",
    "过滤规则填写 JSON 数组，多个条件需要全部满足。支持 equals、contains、regex、in、exists。留空请填写 []。": "Filter rules use a JSON array and all conditions must match. Supported operators are equals, contains, regex, in, and exists. Use [] for no filters.",
    "真实范例：只归档正文包含“故障”且能识别发送者名称的消息：": "Realistic example: archive only messages whose body contains “incident” and whose sender name is available:",
    "故障": "incident",
    "目标字段是归档目标中的列或字段；字段引用是钉钉事件中要写入的值。选择两项后点击“添加映射”。": "A target field is a column or field in the archive target; a field reference is the DingTalk event value to write. Select both, then click Add Mapping.",
    "字段引用保留稳定英文路径，并在右侧补充中文语义；保存时只写入英文路径。": "Field references keep stable English paths with human-readable semantics; only the English path is saved.",
    "目标绑定中的 EIM 事件 ID 由系统自动写入，不要再添加到字段映射。": "The EIM Event ID selected in Target Binding is written automatically; do not map it again.",
    "消息内容": "Message Content",
    "当前目标的真实填写范例：": "Realistic examples for the current target:",
    "EIM DSL 必须是 JSON 对象": "EIM DSL must be a JSON object",
    "事件 JSON": "Event JSON",
    "期望输出 JSON": "Expected Output JSON",
    "禁止在样例中粘贴 Token、API Key、手机号或未脱敏业务数据。": "Do not paste tokens, API keys, phone numbers, or unredacted business data into samples.",
    "样例和期望输出必须是 JSON 对象": "The sample and expected output must be JSON objects",
    "添加": "Add",
    "已配置 {count} 个脱敏样例": "{count} redacted sample(s) configured",
    "正在运行样例测试…": "Running sample tests…",
    "样例测试通过：{passed}；总数 {total}，失败 {failed}": "Sample tests passed: {passed}; total {total}, failed {failed}",
    "是": "Yes",
    "否": "No",
    "确定性构建不需要 AI 兼容性检测": "Deterministic builds do not need an AI compatibility check",
    "兼容性：{value}": "Compatibility: {value}",
    "正在构建、测试并发布…": "Building, testing, and publishing…",
    "构建发布成功 · {value}": "Build published · {value}",
    "构建失败：{message}": "Build failed: {message}",
    "正在取消构建…": "Cancelling build…",
    "导出 EIM 配置": "Export EIM Configuration",
    "配置已导出：{value}": "Configuration exported: {value}",
    "EIM 运行日志": "EIM Runtime Logs",
    "正文只显示截断且脱敏的预览，导出同样不包含凭证。": "Message bodies are truncated and redacted; exports also contain no credentials.",
    "筛选与导出": "Filters & Export",
    "全部任务": "All Tasks",
    "全部时间": "All Time",
    "最近 24 小时": "Last 24 Hours",
    "最近 7 天": "Last 7 Days",
    "最近 30 天": "Last 30 Days",
    "全部事件": "All Events",
    "全部阶段": "All Stages",
    "全部结果": "All Results",
    "事件类型": "Event Type",
    "阶段": "Stage",
    "结果": "Result",
    "导出 CSV": "Export CSV",
    "导出 JSON": "Export JSON",
    "日志链路": "Log Trace",
    "时间": "Time",
    "消息 ID": "Message ID",
    "外部引用": "External Reference",
    "预览": "Preview",
    "死信重试": "Dead-letter Retry",
    "投递 ID": "Delivery ID",
    "尝试次数": "Attempts",
    "最后错误": "Last Error",
    "接收": "Receive",
    "过滤": "Filter",
    "映射": "Mapping",
    "写入": "Delivery",
    "重试": "Retry",
    "完成": "Completed",
    "跳过": "Skipped",
    "已接收": "Received",
    "重复事件": "Duplicate Event",
    "已排队": "Queued",
    "警告": "Warning",
    "归档原文": "Archive Raw Content",
    "死信": "Dead Letter",
    "降级": "Degraded",
    "导出 EIM 日志": "Export EIM Logs",
    "CSV 文件 (*.csv)": "CSV files (*.csv)",
    "JSON 文件 (*.json)": "JSON files (*.json)",
    "日志已导出：{value}": "Logs exported: {value}",
    "该死信已被处理或不存在": "This dead letter was already handled or no longer exists",
    "EIM 回收站": "EIM Recycle Bin",
    "恢复后任务保持已停止；永久删除会同时清理本地版本和媒体。": "Restored tasks remain stopped; permanent deletion also removes local versions and media.",
    "删除时间": "Deleted",
    "永久删除": "Delete Permanently",
    "永久删除 EIM 任务": "Permanently Delete EIM Task",
    "永久删除后无法恢复，确定继续吗？": "Permanent deletion cannot be undone. Continue?",
    "草稿": "Draft",
    "构建中": "Building",
    "验证中": "Validating",
    "就绪": "Ready",
    "已替换": "Superseded",
    "未连接": "Disconnected",
    "连接中": "Connecting",
    "已连接": "Connected",
    "冷却中": "Cooling Down",
    "应用退出后停止": "Stopped After App Exit",
    "启动中": "Starting",
    "重连中": "Reconnecting",
    "EIM：运行 {running}，异常 {abnormal}": "EIM: {running} running, {abnormal} abnormal",
    "EIM 新增异常任务，请打开主窗口查看。": "A new EIM task issue was detected. Open the main window for details.",
    "授权中": ("Authorizing", "授權中"),
    "授权已过期": ("Authorization Expired", "授權已過期"),
    "权限不足": ("Permission Missing", "權限不足"),
    "尚未完成能力检测": ("Capability check has not completed", "尚未完成能力檢測"),
    "授权": "Authorization",
    "凭证有效": ("Credential Valid", "憑證有效"),
    "群发现": ("Group Discovery", "群組探索"),
    "消息事件": ("Message Events", "訊息事件"),
    "未通过": ("Failed", "未通過"),
    "通过": ("Passed", "通過"),
    "导入": ("Import", "匯入"),
    "收起任务摘要": ("Collapse Task Summary", "收合任務摘要"),
    "展开任务摘要": ("Expand Task Summary", "展開任務摘要"),
    "切换任务摘要显示": ("Toggle Task Summary", "切換任務摘要顯示"),
    "没有可用的文本事件 ID 字段": ("No text Event ID field is available", "沒有可用的文字事件 ID 欄位"),

    # Codex 官方完整包的安全校验错误与界面使用同一语言。
    "Codex 官方发布包大小异常": ("Invalid official Codex package size", "Codex 官方發布套件大小異常"),
    "Codex 发布包下载失败，请检查网络后重试": (
        "Codex package download failed. Check your connection and try again.",
        "Codex 發布套件下載失敗，請檢查網路後重試",
    ),
    "Codex 可执行文件大小异常": ("Invalid Codex executable size", "Codex 可執行檔案大小異常"),
    "Codex 发布包解压不完整": ("Codex package extraction is incomplete", "Codex 發布套件解壓縮不完整"),
    "Codex 发布包包含不安全的文件路径": ("Codex package contains an unsafe file path", "Codex 發布套件包含不安全的檔案路徑"),
    "Codex 发布包包含重复文件路径": ("Codex package contains duplicate file paths", "Codex 發布套件包含重複檔案路徑"),
    "Codex 发布包包含不支持的链接或文件类型": ("Codex package contains an unsupported link or file type", "Codex 發布套件包含不支援的連結或檔案類型"),
    "Codex 发布包解压总量异常": ("Codex package exceeds extraction limits", "Codex 發布套件解壓縮總量異常"),

    # 刷新结果需区分在线更新与本地回退，避免把旧缓存描述为最新在线结果。
    "Codex 安装目录校验失败": ("Codex installation folder verification failed", "Codex 安裝目錄驗證失敗"),
    "另一个进程正在安装此 Codex 版本，请稍后重试": (
        "Another process is installing this Codex version. Please try again later.",
        "另一個處理程序正在安裝此 Codex 版本，請稍後重試",
    ),
    "Codex 安装目录暂时被占用或无法写入，请稍后重试": (
        "The Codex installation folder is busy or not writable. Please try again later.",
        "Codex 安裝目錄暫時被占用或無法寫入，請稍後重試",
    ),
    "Codex 安装目录无法恢复，已保留备份，请稍后重试": (
        "The Codex installation folder could not be restored. A backup was kept. Please try again later.",
        "Codex 安裝目錄無法還原，已保留備份，請稍後重試",
    ),
    "官方版本服务暂时受限，请稍后重试": (
        "The official version service is temporarily limited. Please try again later.",
        "官方版本服務暫時受限，請稍後重試",
    ),
    "暂时无法读取官方版本信息，请稍后重试": (
        "Official version information is temporarily unavailable. Please try again later.",
        "暫時無法讀取官方版本資訊，請稍後重試",
    ),
    "官方版本信息来源校验失败": ("Official version information source verification failed", "官方版本資訊來源驗證失敗"),
    "官方版本信息格式异常": ("Invalid official version information format", "官方版本資訊格式異常"),
    "官方版本信息超过允许的大小": ("Official version information exceeds the size limit", "官方版本資訊超過允許的大小"),
    "官方发布包摘要校验信息缺失或不一致": ("Official package checksum information is missing or inconsistent", "官方發布套件摘要驗證資訊缺失或不一致"),
    "官方发布页中没有可用的 Windows x64 安装包": (
        "No Windows x64 package is available on the official release page",
        "官方發布頁中沒有可用的 Windows x64 安裝套件",
    ),
    "正在刷新 Codex 版本目录…": ("Refreshing the Codex version catalog…", "正在重新整理 Codex 版本目錄…"),
    "已更新 Codex 版本目录（{count} 个版本）": ("Codex version catalog updated ({count} versions)", "已更新 Codex 版本目錄（{count} 個版本）"),
    "版本目录刚刚更新，已使用最新缓存": ("The version catalog was just updated. Using the latest cache.", "版本目錄剛剛更新，已使用最新快取"),
    "暂时无法连接官方目录，已保留缓存和本地版本，请稍后重试": (
        "Official catalog unavailable. Cached and local versions are retained. Please try again later.",
        "暫時無法連線官方目錄，已保留快取和本機版本，請稍後重試",
    ),
    "暂时无法连接官方目录，已显示内置和已安装版本，请稍后重试": (
        "Official catalog unavailable. Showing bundled and installed versions. Please try again later.",
        "暫時無法連線官方目錄，已顯示內建和已安裝版本，請稍後重試",
    ),
    "尚未绑定事件 ID。请选择专用文本字段，再点击“应用目标绑定”。": (
        "No event ID is bound. Select a dedicated text field, then click “Apply Target Binding”.",
        "尚未綁定事件 ID。請選擇專用文字欄位，再按一下「套用目標綁定」。",
    ),
})

# 在构建反向翻译索引前合并独立页面词条，以支持窗口内连续切换语言。
_ZH_TW.update(DOCUMENT_ZH_TW)
_EN_US.update(DOCUMENT_EN_US)

_CATALOGS = {"zh_TW": _ZH_TW, "en_US": _EN_US}

_TRADITIONAL_TABLE = str.maketrans(
    {
        "监": "監", "听": "聽", "权": "權", "账": "賬", "号": "號",
        "会": "會", "将": "將", "证": "證", "标": "標", "链": "鏈",
        "仅": "僅", "绑": "綁", "储": "儲", "拟": "擬", "构": "構",
        "筛": "篩", "断": "斷", "这": "這", "径": "徑", "现": "現",
        "间": "間", "无": "無", "别": "別", "应": "應", "对": "對",
        "导": "導", "凭": "憑", "据": "據", "体": "體", "台": "臺",
        "单": "單", "击": "擊", "终": "終", "级": "級", "异": "異",
        "则": "則", "变": "變", "换": "換", "扩": "擴", "并": "並",
        "万": "萬", "后": "後", "机": "機",
        "测": "測", "试": "試", "设": "設", "观": "觀", "档": "檔",
        "词": "詞", "务": "務", "钉": "釘", "输": "輸", "录": "錄",
        "开": "開", "备": "備", "夹": "夾", "览": "覽", "进": "進",
        "队": "隊", "创": "創", "删": "刪", "复": "復", "检": "檢",
        "节": "節", "预": "預", "发": "發", "运": "運", "动": "動",
        "浅": "淺", "随": "隨", "统": "統", "错": "錯", "误": "誤",
        "关": "關", "执": "執", "组": "組", "选": "選", "当": "當",
        "类": "類", "义": "義", "状": "狀", "态": "態", "远": "遠",
        "连": "連", "线": "線", "数": "數", "费": "費", "员": "員",
        "户": "戶", "为": "為", "个": "個", "条": "條", "显": "顯",
        "读": "讀", "写": "寫", "载": "載", "启": "啟", "过": "過",
        "验": "驗", "继": "繼", "与": "與", "图": "圖", "页": "頁",
    }
)


def set_language(language: str) -> str:
    """切换当前进程语言；持久化由桌面偏好组件负责。"""

    global _CURRENT_LANGUAGE
    valid = {item.code for item in LANGUAGES}
    _CURRENT_LANGUAGE = language if language in valid else "zh_CN"
    return _CURRENT_LANGUAGE


def current_language() -> str:
    return _CURRENT_LANGUAGE


def tr(source: str, **values: Any) -> str:
    """翻译一个界面语义键，并安全替换命名占位符。"""

    translated = _CATALOGS.get(_CURRENT_LANGUAGE, {}).get(source)
    if translated is None:
        translated = source.translate(_TRADITIONAL_TABLE) if _CURRENT_LANGUAGE == "zh_TW" else source
    try:
        return translated.format(**values)
    except (KeyError, ValueError):
        return translated


_TEMPLATE_FIELD = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


@lru_cache(maxsize=None)
def _compiled_template(
    template: str,
) -> tuple[re.Pattern[str], tuple[str, ...]] | None:
    """每个动态文案模板只编译一次，避免首屏翻译反复创建正则表达式。"""

    fields = tuple(_TEMPLATE_FIELD.findall(template))
    if not fields or len(fields) != len(set(fields)):
        return None
    pattern = re.escape(template)
    for field in fields:
        pattern = pattern.replace(r"\{" + field + r"\}", rf"(?P<{field}>.*?)", 1)
    return re.compile(pattern, flags=re.DOTALL), fields


def _match_template(text: str, template: str) -> dict[str, str] | None:
    """从已格式化文案中恢复命名参数，支持动态状态即时切换语言。"""

    compiled = _compiled_template(template)
    if compiled is None:
        return None
    match = compiled[0].fullmatch(text)
    return match.groupdict() if match is not None else None


@lru_cache(maxsize=1)
def _translation_indexes() -> tuple[
    dict[str, str],
    dict[str, tuple[tuple[str, re.Pattern[str]], ...]],
]:
    """预建静态反向索引和少量动态模板索引，保证控件数量线性扩展。"""

    exact_sources: dict[str, str] = {}
    # 保留旧实现先检查显式翻译的优先级，避免同文案键值冲突时行为变化。
    for catalog in _CATALOGS.values():
        for source, translated in catalog.items():
            exact_sources.setdefault(translated, source)
    sources = tuple(dict.fromkeys((*_ZH_TW, *_EN_US)))
    dynamic_templates: list[tuple[str, re.Pattern[str], str]] = []
    seen_dynamic: set[tuple[str, str]] = set()
    for source in sources:
        candidates = [source]
        # 繁中缺少显式条目时使用字形转换；这里也必须能反向识别，才能连续切换语言。
        candidates.append(source.translate(_TRADITIONAL_TABLE))
        candidates.extend(
            catalog[source]
            for catalog in _CATALOGS.values()
            if source in catalog
        )
        for template in candidates:
            exact_sources.setdefault(template, source)
            compiled = _compiled_template(template)
            dynamic_key = (source, template)
            if compiled is not None and dynamic_key not in seen_dynamic:
                seen_dynamic.add(dynamic_key)
                initial = "" if template.startswith("{") else template[0]
                dynamic_templates.append((source, compiled[0], initial))
    # 先按首字筛除不可能命中的模板。参数开头的模板仍按原顺序参与各组匹配。
    return exact_sources, {
        first: tuple(
            (source, pattern) for source, pattern, initial in dynamic_templates
            if not initial or initial == first
        )
        for first in {""} | {entry[2] for entry in dynamic_templates}
    }


@lru_cache(maxsize=2048)
def _cached_source_text_and_values(
    text: str,
) -> tuple[str, tuple[tuple[str, str], ...]]:
    """缓存已识别控件文案；同一文案在二次翻译时可直接复用结果。"""

    exact_sources, dynamic_templates = _translation_indexes()
    source = exact_sources.get(text)
    if source is not None:
        return source, ()
    for source, pattern in dynamic_templates.get(text[:1], dynamic_templates[""]):
        match = pattern.fullmatch(text)
        if match is not None:
            return source, tuple(match.groupdict().items())
    return text, ()


def _source_text_and_values(text: str) -> tuple[str, dict[str, str]]:
    """把任意已翻译文本还原为目录键及动态参数。"""

    source, values = _cached_source_text_and_values(text)
    return source, dict(values)


def _source_text(text: str) -> str:
    """兼容静态控件的目录键还原。"""

    return _source_text_and_values(text)[0]


def translate_widget_tree(root: Any) -> None:
    """即时翻译现有 Qt 控件；动态业务内容不会被误改。"""

    try:
        from PySide6.QtCore import Qt
        from PySide6.QtWidgets import (
            QAbstractButton,
            QComboBox,
            QGroupBox,
            QLabel,
            QLineEdit,
            QPlainTextEdit,
            QTabWidget,
            QTableWidget,
            QWidget,
        )
    except ImportError:
        return
    if not isinstance(root, QWidget):
        return
    widgets = [root, *root.findChildren(QWidget)]
    for widget in widgets:
        if isinstance(widget, (QLabel, QAbstractButton, QGroupBox)):
            text_value = widget.text() if hasattr(widget, "text") else widget.title()
            # 每次都从当前文本重新识别键，避免状态标签更新后沿用旧键。
            source, values = _source_text_and_values(str(text_value))
            stored_source = widget.property("i18n_source_text")
            if source not in _ZH_TW and source not in _EN_US and stored_source:
                source = str(stored_source)
            if source in _ZH_TW or source in _EN_US:
                if stored_source != source:
                    widget.setProperty("i18n_source_text", source)
                translated = tr(source, **values)
                if text_value != translated:
                    if isinstance(widget, QGroupBox):
                        widget.setTitle(translated)
                    else:
                        widget.setText(translated)
        if isinstance(widget, (QLineEdit, QPlainTextEdit)):
            placeholder = widget.placeholderText()
            source = widget.property("i18n_placeholder") or _source_text(placeholder)
            if source in _ZH_TW or source in _EN_US:
                widget.setProperty("i18n_placeholder", source)
                widget.setPlaceholderText(tr(source))
        if isinstance(widget, QTabWidget):
            for index in range(widget.count()):
                property_name = f"i18n_tab_source_{index}"
                source = widget.property(property_name) or _source_text(
                    widget.tabText(index)
                )
                if source in _ZH_TW or source in _EN_US:
                    widget.setProperty(property_name, source)
                    widget.setTabText(index, tr(source))
        if isinstance(widget, QTableWidget):
            for index in range(widget.columnCount()):
                item = widget.horizontalHeaderItem(index)
                if item is None:
                    continue
                source = item.data(Qt.UserRole + 99) or _source_text(item.text())
                if source in _ZH_TW or source in _EN_US:
                    item.setData(Qt.UserRole + 99, source)
                    item.setText(tr(source))
        if isinstance(widget, QComboBox):
            # 长列表中的模型、项目等业务名称通常没有译文。仅当控件能可靠地
            # 报告内容变化时才跳过重复遍历，普通 Qt 下拉框仍逐项检查。
            revision = getattr(widget, "_items_revision", None)
            stamp = (_CURRENT_LANGUAGE, revision)
            if revision is not None and getattr(widget, "_translated_items", None) == stamp:
                continue
            for index in range(widget.count()):
                text = widget.itemText(index)
                source, values = _cached_source_text_and_values(text)
                if source in _ZH_TW or source in _EN_US:
                    # 不同词条可能共用英文译文，如“时间”和“时刻”。仅当当前
                    # 显示值仍是原词条的译文时复用它，手工改名后重新识别。
                    role = Qt.UserRole + 99
                    stored = widget.itemData(index, role)
                    if isinstance(stored, str) and (
                        text == stored or any(cat.get(stored) == text for cat in _CATALOGS.values())
                    ):
                        source = stored
                    elif not values and stored != source:
                        widget.setItemData(index, source, role)
                    translated = tr(source, **dict(values))
                    if translated != text:
                        widget.setItemText(index, translated)
            if revision is not None:
                widget._translated_items = stamp
