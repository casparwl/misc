# 1. 检查 Python 版本（需 >= 3.10）
python --version

# 2A. 推荐方式：使用 uv 安装（会自动隔离环境并匹配 Python 版本）
uv tool install "litellm[proxy]"

# 2B. 或使用 pip 安装（确保版本号 >= 1.83.0）
pip install "litellm[proxy]>=1.83.0"



第 6 步：接入 CC Switch（直连模式）
1、打开 CC Switch → 切换到 Claude Code → 选择 Direct（直连） 模式。
2、点击 + 添加供应商 → 自定义配置：
      API Endpoint：[http://127.0.0.1:4000](http://127.0.0.1:4000)（末尾不要加 /v1，Claude Code 会自动拼接 /v1/messages）
      API Key：随便填一个占位字符串（例如 sk-local-litellm）  
     API Format：选择 Anthropic Messages (Native)   
3、保存并切换启用该配置。
4、启动 Claude Code，执行 /status，确认 Base URL 已指向 [http://127.0.0.1:4000](http://127.0.0.1:4000)。

可以修改 ~/.claude/settings.json，配置claude code默认的上下文大小，避免上下文太大价格翻倍
{
  "env": {
    "ANTHROPIC_AUTH_TOKEN": "sk-local-litellm",
    "ANTHROPIC_BASE_URL": "http://127.0.0.1:4000",
    "CLAUDE_CODE_AUTO_MODE_SERVER": "0",
    "ANTHROPIC_DEFAULT_SONNET_MODEL": "x5m5x-005-deepseek-v4.1-flash-1214",
    "ANTHROPIC_DEFAULT_SONNET_MODEL_NAME": "x5m5x-005-deepseek-v4.1-flash-1214",
    "ANTHROPIC_DEFAULT_FABLE_MODEL": "yundu-gpt-6.3-astra",
    "ANTHROPIC_DEFAULT_FABLE_MODEL_NAME": "yundu-gpt-6.3-astra",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL": "x5m5x-005-deepseek-v4.1-flash-1214",
    "ANTHROPIC_DEFAULT_HAIKU_MODEL_NAME": "x5m5x-005-deepseek-v4.1-flash-1214",
    "ANTHROPIC_DEFAULT_OPUS_MODEL": "yundu-gpt-6.2-sol",
    "ANTHROPIC_DEFAULT_OPUS_MODEL_NAME": "yundu-gpt-6.2-sol",
    "CLAUDE_CODE_SUBAGENT_MODEL": "x5m5x-005-deepseek-v4.1-flash-1214",
    "ANTHROPIC_MODEL": "x5m5x-005-deepseek-v4.1-flash-1214",
    "CLAUDE_CODE_AUTO_COMPACT_WINDOW": "272000"
  },
  "modelSettings": {
    "claude-haiku-5-5": {
      "effortLevel": "medium"
    },
    "x5m5x-010-deepseek-v4.1-flash-1214": {
      "effortLevel": "medium"
    },
    "yundu-gpt-6.2-sol": {
      "effortLevel": "high"
    },
    "yundu-gpt-6.3-astra": {
      "effortLevel": "high"
    },
    "x5m5x-005-deepseek-v4.1-flash-1214": {
      "effortLevel": "medium"
    }
  },
  "autoUpdatesChannel": "latest",
  "autoCompactEnabled": true
}



在 CC Switch 中新增 DSH 供应商：
1、切换到 DeepSeek Harness 标签页，选择 自定义配置（直连模式）。
2、请求地址填入：[http://127.0.0.1:4000/v1](http://127.0.0.1:4000/v1)。
3、API Key 填入：sk-local-litellm。
4、上游格式选择：OpenAI Chat Completions（若界面无此下拉项，保持默认即可，DSH 默认走 OpenAI 协议）。
5、模型名称直接填入你 litellm_config.yaml 里暴露的任意名字，例如：
6、日常主力：x5m5x-005-deepseek-v4.1-flash-1214
7、规划/审查：yundu-gpt-6.2-sol
8、验证方法：如果界面有「获取模型列表」按钮，此时点击通常能直接拉取到你 litellm_config.yaml 里的全部 10 个模型名。

对于deepseek harness，在cc switch中选择模型时，可以对每个模型设置输入输出token，deepseek设置为300000，gpt设置为272000吧，输出可以设置为32000

