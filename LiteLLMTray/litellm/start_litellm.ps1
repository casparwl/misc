# ==========================================
# LiteLLM Proxy 一键启动脚本 (start_litellm.ps1)
# ==========================================

$ErrorActionPreference = "Stop"

# 0. Python UTF-8 模式：litellm 用系统默认编码(中文 Windows=GBK)读 YAML，
#    配置里含中文注释会导致 UnicodeDecodeError，必须强制 UTF-8。
$env:PYTHONUTF8 = "1"

# 1. API Keys（仅在当前进程内生效，关闭窗口自动销毁）
# master key：cc switch / 客户端访问 http://127.0.0.1:4000 时用它鉴权
$env:LITELLM_MASTER_KEY = "sk-local-litellm"
$env:X5M5X_010_API_KEY       = "替换为_X5M5X_010_分组的_Key"
$env:X5M5X_015_API_KEY       = "替换为_X5M5X_015_分组的_Key"
$env:X5M5X_OFFICIAL_API_KEY  = "替换为_X5M5X_官方分组的_Key"
$env:OPENROUTER_API_KEY      = "替换为_OpenRouter_的_Key"
$env:DS_OFFICIAL_API_KEY     = "替换为_DeepSeek_官方的_Key"
$env:YUNDU_API_KEY           = "替换为_Yundu_GPT中转的_Key"

# 2. 本地代理（如果你用 v2rayN 等工具，按需取消注释并核对端口）
# $env:HTTP_PROXY  = "http://127.0.0.1:10808"
# $env:HTTPS_PROXY = "http://127.0.0.1:10808"

# 3. 配置文件与端口校验
$ConfigPath = Join-Path $PSScriptRoot "litellm_config.yaml"
$Port = 4000

if (-not (Test-Path $ConfigPath)) {
    Write-Host "[错误] 未找到配置文件: $ConfigPath" -ForegroundColor Red
    exit 1
}

# 4. 启动 LiteLLM Proxy
Write-Host "[启动] 正在加载 $ConfigPath ，监听端口 $Port ..." -ForegroundColor Cyan
Write-Host "[提示] 按 Ctrl + C 可停止服务" -ForegroundColor Yellow

litellm --config $ConfigPath --port $Port
