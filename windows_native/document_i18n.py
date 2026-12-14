"""用例文档连接引导的三语文案，简体中文同时作为翻译键。"""

_MESSAGES = (
    (
        "打开钉钉 MCP 市场 ↗",
        "開啟釘釘 MCP 市場 ↗",
        "Open DingTalk MCP Market ↗",
    ),
    (
        "登录并选择组织，分别打开「钉钉文档」和「钉钉表格」，选择「获取」或「查看 MCP Server 配置」。",
        "登入並選擇組織，分別開啟「釘釘文件」和「釘釘表格」，選擇「取得」或「查看 MCP Server 設定」。",
        "Sign in and select your organization. Open DingTalk Docs and DingTalk Sheets separately, then get or view each MCP Server configuration.",
    ),
    (
        "在对应栏粘贴完整的 Streamable HTTP 地址或 JSON 配置。地址含密钥，请勿分享。仅用本地文件时可留空。",
        "在對應欄位貼上完整的 Streamable HTTP 位址或 JSON 設定。位址含金鑰，請勿分享。僅使用本機檔案時可留空。",
        "Paste each full Streamable HTTP URL or JSON config below. Keep these credentials private. Leave blank for local files only.",
    ),
    ("检测 MCP（只读）", "檢測 MCP（唯讀）", "Check MCP (read-only)"),
    ("正在读取 MCP 工具列表…", "正在讀取 MCP 工具清單…", "Checking available MCP tools…"),
    ("已连接", "已連線", "Connected"),
    ("尚未保存", "尚未儲存", "Unsaved changes"),
    (
        "取消清除 MCP 后再测试完整配置。",
        "取消清除 MCP 後再測試完整設定。",
        "Uncheck the MCP removal options before running the full test.",
    ),
    (
        "缺少所需工具，请确认选择了对应的钉钉服务。",
        "缺少必要工具，請確認選取了對應的釘釘服務。",
        "Required tools are missing. Check the selected DingTalk service.",
    ),
    (
        "连接失败，请检查网络、授权和完整地址。",
        "連線失敗，請檢查網路、授權和完整位址。",
        "Connection failed. Check your network, access and full URL.",
    ),
    (
        "已从 JSON 填入两项 MCP 地址，保存后生效。",
        "已從 JSON 填入兩項 MCP 位址，儲存後生效。",
        "Both MCP URLs were filled from JSON. Save to apply.",
    ),
    (
        "另一栏已有修改，请先确认该栏内容或分别粘贴地址。",
        "另一欄已有修改，請先確認該欄內容或分別貼上位址。",
        "The other field has unsaved changes. Check it or paste each URL separately.",
    ),
    (
        "请粘贴对应服务的钉钉 JSON 配置或完整的 HTTPS 地址。",
        "請貼上對應服務的釘釘 JSON 設定或完整的 HTTPS 位址。",
        "Paste the matching DingTalk JSON config or the full HTTPS URL.",
    ),
    (
        "无法打开浏览器，请访问 aihub.dingtalk.com 的 MCP 市场。",
        "無法開啟瀏覽器，請前往 aihub.dingtalk.com 的 MCP 市場。",
        "Open the MCP Market at aihub.dingtalk.com in your browser.",
    ),
)

DOCUMENT_ZH_TW = {source: tw for source, tw, _ in _MESSAGES}
DOCUMENT_EN_US = {source: en for source, _, en in _MESSAGES}
