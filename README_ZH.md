<div align="center">
  <img src="hahobot_logo.png" alt="hahobot" width="500">
  <h1>hahobot：超轻量级个人 AI 助手</h1>
  <p>
    <img src="https://img.shields.io/badge/status-local_fork-orange" alt="Local Fork">
    <img src="https://img.shields.io/badge/package-unpublished-lightgrey" alt="Package">
    <img src="https://img.shields.io/badge/python-≥3.11-blue" alt="Python">
    <img src="https://img.shields.io/badge/license-MIT-green" alt="License">
  </p>
</div>

`hahobot` 是一个以 workspace 为中心、面向 persona / companion 工作流的本地 AI agent runtime。

当前目录里的 `hahobot` 不是上游 `nanobot` 的简单镜像，而是在
[HKUDS/nanobot](https://github.com/HKUDS/nanobot) 的轻量 runtime 基础上，继续吸收
[shenmintao/NanoMate](https://github.com/shenmintao/NanoMate) 的角色陪伴与 SillyTavern 工作流，
并参考 [Hermes Agent](https://hermes-agent.nousresearch.com/docs/getting-started/quickstart)
那种“上下文文件 + 持久记忆 + 反思式自维护”的思路整理出的本地项目。历史发布记录和上游讨论仍以
`nanobot` 为准；在此基础上，这个仓库又落地了更偏陪伴型与本地化的能力，例如：

- SillyTavern 角色资产导入到 persona 工作区
- persona 级参考图与角色一致性生图
- persona 级 `VOICE.json`
- `channels.voiceReply` 下的 `openai` / `edge` / `sovits`
- `living-together` / `emotional-companion` / `translate` / `llm-wiki` 内置技能
- WhatsApp 本地 bridge 代理支持

完整英文说明见 [README.md](./README.md)。

## 目录

- [项目亮点](#项目亮点)
- [安装](#安装)
- [快速开始](#快速开始)
- [可选能力](#可选能力)
- [聊天渠道](#聊天渠道)
- [Agent 社交网络](#agent-社交网络)
- [配置说明](#配置说明)
- [多实例](#多实例)
- [CLI 参考](#cli-参考)
- [外部 Hook Bridge](#外部-hook-bridge)
- [上游同步台账](#上游同步台账)
- [OpenAI 兼容 API](#openai-兼容-api)
- [周期任务](#周期任务)
- [Docker](#docker)
- [Linux 服务](#linux-服务)
- [项目结构](#项目结构)
- [贡献与路线图](#贡献与路线图)

## 项目亮点

- 超轻量：更少的代码和更低的运行复杂度
- 易扩展：provider、tool、channel、persona、skill 结构清晰
- 多渠道：Telegram、Discord、WhatsApp、QQ、Slack、Feishu、Matrix、Email、Weixin、Wecom、Mochat、WebSocket
- 本地优先：支持本地 workspace、私有部署、工作区技能和本地文件交付
- 可选 Mem0 共享增强：在不同设备、不同项目和 Hermes 之间同步记忆，同时保留完整本地记忆作为离线保底
- 当前仓库已增强：SillyTavern 资产导入、persona 参考图、生图、语音回复、自定义声线、陪伴技能，以及 Hermes 风格的 gateway admin/status 页面

## 安装

### 从源码安装

```bash
cd /path/to/Hahobot
pip install -e .
```

从源码目录运行 `python -m hahobot` 或 `hahobot` 时，显示版本以当前 `pyproject.toml` 为准，
即使虚拟环境中还残留旧的安装元数据也不会误报；安装后的 wheel 仍使用其打包元数据版本。

### 使用 uv 安装

```bash
uv tool install /path/to/Hahobot
```

开发检出可用 `uv sync --frozen` 安装基础运行时，已包含 HTTP 网关和兼容 OpenAI 的 API，原有 `[api]` 安装命令继续可用。
升级已有实例时，请为已启用的渠道指定 extra。例如，使用 Discord 和飞书时运行
`uv sync --frozen --extra discord --extra feishu`。钉钉、QQ 和 Mochat 对应 `dingtalk`、`qq`、`mochat`，
Matrix、个人微信和企业微信对应 `matrix`、`weixin`、`wecom`。
全量开发环境使用 `uv sync --frozen --all-extras`；编译 Matrix 加密绑定可能需要系统的 `libolm-dev`。

Windows 安装会通过条件依赖 `tzdata` 补齐 IANA 时区数据库，因此 cron、heartbeat 和配置的
`ZoneInfo` 时区不再依赖系统是否自带时区数据。

### 更新

这个重命名后的本地仓库暂时没有公开的 `hahobot-ai` 包发布；更新方式以同步源码后重新安装为准：

```bash
pip install -e .
hahobot --version
```

### 旧配置自动复制

hahobot 启动时会自动规范化兼容配置和已废弃字段。如果检测到
未显式指定配置文件路径，hahobot 会先检查 `~/.hahobot/config.json`，只有在它不存在时才回退到
`~/.nanobot/config.json`。此时会自动把旧配置复制到新的 hahobot 目录里。如果旧的默认工作区
`~/.nanobot/workspace` 已经存在，复制后的配置会把
`agents.defaults.workspace` 固定到这个路径，避免现有数据因为目录名变更而失联。

为了兼容旧自动化，项目也保留了 `nanobot` 入口：`nanobot` 命令、
`python -m nanobot`，以及 `from nanobot import Nanobot` 这类导入仍然会映射到 hahobot。

如果你在使用 WhatsApp，升级后请停止旧 bridge，再运行登录命令。它会保留登录凭据，并按锁文件重建旧版本 bridge。

```bash
hahobot channels login whatsapp
```

## 快速开始

### 1. 初始化

```bash
hahobot onboard
```

如果想使用交互式向导：

```bash
hahobot onboard --wizard
```

### 2. 配置模型

默认配置文件路径：

- `~/.hahobot/config.json`

一个最小配置示例：

```json
{
  "providers": {
    "openrouter": {
      "apiKey": "sk-or-v1-xxx"
    }
  },
  "agents": {
    "defaults": {
      "model": "openrouter/openai/gpt-4o-mini"
    }
  }
}
```

从配置文件读取的 provider key 只会显式传给对应 SDK 客户端，不会再复制到进程全局环境变量中。
因此一个 provider 不会覆盖另一个 provider 的凭据，Hook 或子进程也不会通过环境继承意外获得配置
中的 key；运维人员在启动前自行设置的环境变量保持不变。

### 3. 对话

```bash
hahobot agent
hahobot agent --continue
hahobot agent --pick-session
hahobot agent --multiline
```

CLI 流式回复结束后会显示紧凑的生成速率，例如
`⚡ ≈24.6 tok/s · ≈120 tok · 4.9s`。该数值使用共享 tokenizer 估算可见输出 token，并累计
工具调用分段之间真正处于流式生成的时间；计费与配额仍以 provider 返回的 usage 为准。
交互式 `hahobot agent` 退出时还会展示本次进程的汇总：已完成对话轮数、provider 上报的
模型调用次数、输入/输出/总 token 与缓存 token、按全部流式生成时间加权的平均速率，以及
本次运行时长。usage 会覆盖共享 provider 上已完成的重试层请求，包括主 agent、subagent、
记忆整理、`/compact` 和 `/review`；即使通过 `--continue` 恢复旧会话，也不会把旧历史计入。
被取消且没有返回 usage 的请求无法计数，也不会被误报为已完成消耗。

网关模式：

```bash
hahobot gateway
```

### 4. 每技能配置

按 OpenClaw 的 `skills.entries` 结构管理单个技能的配置，写入 `<workspace>/skills.json`：

```bash
hahobot config set skills.entries.today-task.config.authCode OoPs0gbbd5BH
hahobot config get skills.entries.today-task.config
hahobot config unset skills.entries.today-task.config.authCode
```

只接受 `skills.*` 路径。默认按字符串存储，加 `--json` 才会解析为 JSON（这样像 authCode
这类"数字样"的值不会被改成数字、丢失类型）。技能的密钥只存在这个工作区文件里——**不会**
注入到 shell 环境、也不会进入其他技能的上下文；技能在运行时用 `read_file` 读取自己的
`entries.<name>.config`。CLI 通过原子替换保存配置，在 POSIX 系统上最多保留所有者的读写权限。如果工作区是 git 仓库且 `skills.json` 含密钥，请不要提交它。

`openclaw` 是 `hahobot` 的 CLI 别名（子命令完全一致），所以 OpenClaw 风格的
`openclaw config set skills.entries.today-task.config.authCode <值>` 可以原样使用。

## 可选能力

### Provider 池：故障切换 / 轮询

如果你想在多个已配置 provider 之间自动切换，可以使用 `agents.defaults.providerPool`：

```json
{
  "providers": {
    "openrouter": {
      "apiKey": "sk-or-v1-xxx"
    },
    "deepseek": {
      "apiKey": "sk-xxx"
    }
  },
  "agents": {
    "defaults": {
      "providerPool": {
        "strategy": "failover",
        "targets": [
          {
            "provider": "openrouter",
            "model": "openai/gpt-4o-mini"
          },
          {
            "provider": "deepseek",
            "model": "deepseek-chat"
          }
        ]
      }
    }
  }
}
```

- `strategy: "failover"` 按配置顺序选择可用目标。
- `strategy: "round_robin"` 每次请求轮换起始目标。
- 两种策略都会让暂时故障的目标进入冷却。前面的目标各尝试一次，最后一个可用目标按配置重试。确定性客户端错误会直接返回。首段流式文字送出后，本次请求停止重试和切换。
- 某个 target 没写 `model` 时，会回退到 `agents.defaults.model`。
- 只要 `providerPool.targets` 非空，就会优先于 `agents.defaults.provider` 生效。

需要从环境读取 Anthropic 凭据时，在配置里将 `providers.anthropic.apiKey` 写成 `${ANTHROPIC_API_KEY}`。

如果 provider 日志里出现 `Error calling LLM`，hahobot 现在会尽量保留底层传输错误原因，
例如 DNS 失败、TLS 校验失败、`Connection refused` 等。纯粹的连接错误通常更像
`apiBase` / 代理 / 网关不可达，而不是远端接口单纯“不支持这个模型或路由”。
模型请求默认仍受 `HAHOBOT_LLM_TIMEOUT_S` 的有限总时长保护（设为 `0` 可关闭）；流式请求
会使用 `max(300, 2 × timeout)` 的更宽总时长，并继续叠加 provider 的空闲超时，避免正常长推理
被普通请求边界提前终止，同时防止持续吐出极小 delta 的异常流永久占用 session。
Moonshot 直连请求中，Kimi K2.5/K2.6 不再显式发送 `temperature`，由服务端根据 thinking
模式选择合法值；K2.7 系列仍保留服务端要求的 `1.0` 覆盖。
Qwen 的 thinking 参数按模型家族匹配，不会因为共用一个 OpenAI 兼容端点就误加到其他模型。
Anthropic 推理参数同样按模型与版本判断：较新的 Opus/Sonnet 家族会在支持时使用 adaptive
thinking 与 effort；显式 `none` 会关闭默认 thinking，不会再与“未配置”混为一谈。所有发往
provider 的嵌套消息还会在 JSON 编码前清理异常 UTF-16 surrogate。若 provider 以
`finish_reason="length"` 截断输出，即使首段还没有可见文本，hahobot 也会继续生成，并把各段
合并成同一条最终回复和同一条可见流式消息。若截断的是工具调用批次，模型须完整重发后才会执行。
同一流式索引下，不同 ID 的工具调用会保留各自的参数。

原始 Responses 事件流会跳过非对象 JSON 帧，继续读取后续事件。为适配供应商而合并连续同角色文本消息时，会保留代码缩进和末尾换行。

服务端给出的重试等待也有统一安全边界：不超过 60 秒的提示会被遵守；标准有限重试遇到更大值
或正无穷时会直接返回当前瞬时错误，让 provider pool 及时切换，而不是长时间挂起。显式
`persistent` 重试仍会持续恢复，但单次等待最多 60 秒。`1m30s` 这类等待提示按 90 秒计算。
如果备选目标在首个请求执行期间进入冷却，最后可用的目标仍可使用本次重试预算。全部目标冷却时，
`persistent` 会等到最早的冷却期限，再重新选择目标。
429 明确报告余额不足时，当前目标结束限流重试。Responses API 保留工具参数的可选性，只有工具显式启用
`strict` 才使用严格模式。流收到完成或未完成事件即结束，即使服务端仍保持连接。服务商触发内容过滤后，本轮结束并保留已送达的文字；
被过滤的片段没有正文时，会按会话语言说明原因。

对于直连 OpenAI 的请求，当前实现也已经同步了上游新逻辑：

- 当模型属于 `gpt-5` / `o1` / `o3` / `o4` 系列，或显式设置了 `reasoningEffort` 时，会优先尝试 Responses API
- 如果目标 OpenAI 兼容网关并不支持这条路由，会自动回退到 Chat Completions，而不是直接把兼容性报错暴露给最终用户

### 共享会话 unifiedSession

如果你希望 Telegram、Discord、CLI 等多个入口共享同一段会话上下文，可以开启
`agents.defaults.unifiedSession`：

```json
{
  "agents": {
    "defaults": {
      "unifiedSession": true
    }
  }
}
```

开启后，在没有显式 `session_key_override` 的情况下，多个渠道会复用同一个默认 session。

### Web 搜索

`web_search` 支持 Brave Search、SearXNG 和 DuckDuckGo。

Brave Search：

```json
{
  "tools": {
    "web": {
      "search": {
        "provider": "brave",
        "apiKey": "your-brave-api-key"
      }
    }
  }
}
```

SearXNG：

```json
{
  "tools": {
    "web": {
      "search": {
        "provider": "searxng",
        "baseUrl": "http://localhost:8080"
      }
    }
  }
}
```

DuckDuckGo：

```json
{
  "tools": {
    "web": {
      "search": {
        "provider": "duckduckgo"
      }
    }
  }
}
```

`duckduckgo` 不需要额外凭证；运行时会把 DuckDuckGo 搜索串行执行，避免在并发工具回合里把多个 DuckDuckGo 查询打成同一批。

内置 `glob` / `grep` 的递归遍历在事件循环之外执行，不跟随目录符号链接并跳过特殊文件；每次
调用最多访问 500,000 个路径或运行 30 秒。达到边界时工具会返回可操作的错误，可缩小搜索根目录
或过滤条件后重试。即使文件系统或正则调用暂时无法协作退出，异步调用方也会按墙钟边界返回；
进程最多保留 4 个 daemon 扫描 worker，额外调用会快速失败直到有空位，不会无限累积线程。
`grep` 使用可超时且支持并发匹配的正则引擎，并拒绝超过 10,000 字符的 pattern，病态回溯不会
持有解释器越过扫描截止时间。glob 过滤遵循路径段语义：`**` 匹配零个或多个完整路径段，`*` 不会
跨过 `/`。

### 图像生成

启用内置 `image_gen` 工具：

```json
{
  "tools": {
    "imageGen": {
      "enabled": true,
      "apiKey": "your-image-api-key",
      "baseUrl": "https://api.openai.com/v1",
      "model": "gpt-image-1"
    }
  }
}
```

说明：

- 生成结果统一写入 `<workspace>/out/image_gen`
- 若要把图片发送给用户，模型还需要调用 `message` 工具并把图片路径放进 `media`
- 当当前 persona 的 `.hahobot/st_manifest.json` 里有 `reference_image` 或 `reference_images` 时，`image_gen` 支持：
  - `reference_image="__default__"`
  - `reference_image="__default__:scene"`
- Gemini 生图请求会按具体模型能力通过 `generationConfig.imageConfig` 发送
  `aspectRatio` / `imageSize`，不再使用旧版或不受支持的请求结构。
- 模型返回的图片 URL 会逐跳做 SSRF 校验；直连下载固定已校验的 DNS 结果，并限制为
  32 MiB，保存前再以图片魔数确认真实格式。网络策略默认拦截组播、保留地址和 IPv6 过渡网段；
代理 DNS 接受普通主机名和经校验的 IP 字面量，显式 CIDR 白名单仍然有效。

这使得角色一致性出图、场景换装、生活陪伴类配图都可以复用 persona 参考图。

在持久会话中，成功的 `/scene` 会将请求、角色、字幕和生成文件记入原聊天。刷新 WebUI 后可以回看同一张图，下一轮对话也能引用它。临时聊天可以显示生成结果，但这次互动不会写入持久历史。

### 语音回复

当前仓库没有单独维护一套平行 TTS 系统，而是统一复用：

- `channels.voiceReply`

支持的 provider：

- `openai`
- `edge`
- `sovits`

OpenAI 兼容 TTS 示例：

```json
{
  "channels": {
    "voiceReply": {
      "enabled": true,
      "channels": ["telegram"],
      "provider": "openai",
      "url": "https://api.openai.com/v1",
      "model": "gpt-4o-mini-tts",
      "voice": "alloy",
      "instructions": "keep the delivery calm and clear",
      "speed": 1.0,
      "responseFormat": "opus"
    }
  }
}
```

`provider=edge` 示例：

```json
{
  "channels": {
    "voiceReply": {
      "enabled": true,
      "channels": ["telegram"],
      "provider": "edge",
      "edgeVoice": "zh-CN-XiaoxiaoNeural",
      "edgeRate": "+8%",
      "edgeVolume": "+0%"
    }
  }
}
```

`provider=sovits` 示例：

```json
{
  "channels": {
    "voiceReply": {
      "enabled": true,
      "channels": ["telegram"],
      "provider": "sovits",
      "sovitsApiUrl": "http://127.0.0.1:9880",
      "sovitsReferWavPath": "/data/voices/aria.wav",
      "sovitsPromptText": "这是角色参考语音。",
      "sovitsPromptLanguage": "zh",
      "sovitsTextLanguage": "zh"
    }
  }
}
```

补充说明：

- QQ 语音上传要求 `.silk`，因此在 QQ 场景里要用 `responseFormat: "silk"`
- `provider=edge` 不依赖 OpenAI API Key，但运行时需要本机安装 `edge-tts`
- `provider=sovits` 适合自定义声线 / GPT-SoVITS 克隆
- 语音回复会自动跟随当前 persona 的文本风格

WebUI 聊天页、Admin 人格详情和 `hahobot companion doctor --persona Aria` 使用同一套渠道能力判断，分别展示语音输入、自动语音回复和图片投递。WebUI 配好转写密钥后可将麦克风输入转成文字，也可预览支持的图片。Telegram 可投递合成音频；QQ 需要实际输出 SILK。即使全局设置为 SILK，选择 Edge 的人格仍会输出 MP3，因此 QQ 保留文字回复。Doctor 会指出未启用的目标及已知缺失凭据，检查过程不连接外部服务。

### Persona 级 VOICE.json

默认 persona：

- `<workspace>/VOICE.json`

自定义 persona：

- `<workspace>/personas/<name>/VOICE.json`

示例：

```json
{
  "provider": "sovits",
  "apiBase": "http://127.0.0.1:9880",
  "voice": "nova",
  "instructions": "sound crisp, confident, and slightly faster than normal",
  "speed": 1.15,
  "referWavPath": "assets/voice/aria.wav",
  "promptText": "这是角色参考语音。",
  "promptLanguage": "zh",
  "textLanguage": "zh"
}
```

`VOICE.json` 同时兼容：

- `snake_case`
- `camelCase`

因此 persona 可以独立覆盖：

- provider
- endpoint
- voice
- Edge 的 voice / rate / volume
- GPT-SoVITS 的参考音频和采样参数

每次构建提示时，活跃技能正文和技能摘要共享本轮读取结果，每份可见的 `SKILL.md` 最多读取一次，下一轮即可看到文件修改。聊天中的本地 SVG 附件保留为路径引用，可用 `read_file` 分页查看 UTF-8 源码。

### 内置技能

当前仓库除默认技能外，还补了几类与本地产品化能力强相关的技能：

- `translate`
  忠实全文翻译，不用摘要代替翻译
- `llm-wiki`
  把当前 workspace 当成本地 wiki，用仓库里的文档、代码、配置和测试回答“这个东西在项目里是什么意思”
- `living-together`
  用 persona 参考图和 `image_gen` 把“你也在场”的生活陪伴场景做出来
- `emotional-companion`
  情绪感知、记忆跟进、heartbeat 主动关怀

内置 `weather` 技能会按“当前 / 今天 / 完整预报”只选择一次匹配范围的 wttr.in 请求；在
Windows PowerShell 使用 `curl.exe`，可选 PNG 输出写入当前目录，不依赖 Unix 的 `/tmp`。

`/skill install`、`/skill list` 和 `/skill update` 调用 `npx clawhub@latest` 时使用固定的最小
环境和随机的仅所有者可访问 npm 缓存：保留平台运行所需变量、常见代理、CA、npm registry 设置和
标准 ClawHub 配置位置，但不会从父进程环境直接复制无关的 provider 密钥、认证 token、任意变量或
Node loader 注入选项。这不是文件系统沙箱；npm 和 ClawHub 仍能读取 hahobot 账户可访问的文件，
包括主目录 `.npmrc` 和 ClawHub 配置，这些文件属于受信任的操作员输入。

这些技能复用了当前仓库已有的：

- persona
- memory
- image_gen
- heartbeat

## 聊天渠道

可接入渠道概览：

| 渠道 | 你需要准备什么 |
|------|----------------|
| Telegram | `@BotFather` 生成的 Bot Token |
| Discord | Bot Token + Message Content Intent |
| WhatsApp | 扫码登录 |
| WeChat / Weixin | 扫码登录 |
| Feishu | App ID + App Secret |
| DingTalk | App Key + App Secret |
| Slack | Bot Token + App-Level Token |
| Matrix | Homeserver + Access Token |
| Email | IMAP / SMTP 账号 |
| QQ | App ID + App Secret |
| Wecom | Bot ID + Secret |
| Mochat | Claw Token |

支持多实例的渠道包括：

- `whatsapp`
- `telegram`
- `discord`
- `feishu`
- `mochat`
- `dingtalk`
- `slack`
- `email`
- `qq`
- `matrix`
- `wecom`

多实例路由形式是 `channel/name`，例如 `telegram/main`。

发送本地附件前，请把文件放在当前工作区的 `out/` 目录，例如 `out/reports/summary.pdf`。
可以传工作区相对路径或绝对路径。即使关闭 `tools.restrictToWorkspace`，各渠道实例也只上传交付目录内的普通文件。
Telegram、飞书、微信、QQ、企业微信和钉钉会先按 `allowFrom` 核对发送者，再处理附件或发送互动反馈。
Telegram 的 `/start` 和 `/help` 也使用同一名单。

`hahobot channels login whatsapp` 会把当前工作区的交付目录传给 Bridge。
若独立运行 Bridge 并使用自定义工作区，请将 `BRIDGE_MEDIA_ROOTS` 设为交付目录绝对路径的 JSON 数组，
例如 `["/srv/bot/workspace/out"]`，然后重启 Bridge。小艺 WSS 端点需要可信且匹配所配域名或 IP 的证书。
微信上传附件需要安装 `pycryptodome` 或 `cryptography`。

网关默认最多接纳 1,000 条等待执行的普通消息，每个逻辑会话最多占 32 条。已出队但仍等会话锁或执行名额的消息也计入。
精确的 `/status` 和 `/restart` 共用 16 个预留名额，每会话最多 2 个；精确的 `/stop` 另有 16 个名额，每会话 1 个。
已接纳的消息仍按入队顺序分发，停止命令可取消该会话先前已接纳的工作。交互渠道遇到配额已满时会拒绝这条新消息并尽可能提示稍后重发；若出站也满，提示可能无法送达。已接收的邮件批次和内部总线发布者会等待空位。

发布出站消息时按渠道实例分配队列容量。实例按入队顺序发送，传输忙时会合并等待队列中相邻且上下文一致的文本增量。
Telegram、Discord、飞书和 Matrix 每个实例最多保留 256 个未完成的流缓冲，下次访问时清理已空闲 30 分钟的条目。
使用公共外部附件下载器的渠道限制下载大小为 32 MiB，包括重定向在内的总限时为 30 秒。临时发送故障由渠道管理器按 `channels.sendMaxRetries` 重试。

### Telegram

最推荐的入门渠道。

配置示例：

```json
{
  "channels": {
    "telegram": {
      "enabled": true,
      "token": "YOUR_BOT_TOKEN",
      "allowFrom": ["YOUR_USER_ID"],
      "streaming": true,
      "streamEditInterval": 0.6,
      "inlineKeyboards": false
    }
  }
}
```

补充说明：

- 长轮询带有存活监督：若连续 120 秒没有任何一次 `getUpdates` 往返完成，会重建 Telegram
  application 和连接池；启动瞬时故障按 5–300 秒有界退避重试。重建期间发送会短暂等待就绪，
  超时则显式失败交给渠道管理器重试；无效 token 属于终止错误，不会无限重连。启动限流会在
  该边界内遵守 PTB 的整数或 `timedelta` `RetryAfter`；每个 teardown 步骤最多等待 5 秒；会
  打印 Bot API token URL 的依赖日志被抑制，向外暴露的错误同时脱敏 bot token 和代理 userinfo；
  停止/重启会完整接管一次 supervisor 生命周期，并等待旧 watchdog 退出后才允许新一轮启动
- `streaming` 默认就是 `true`，表示最终回复会优先走“先发一条、后续逐步编辑”的流式体验
- `streamEditInterval` 控制 Telegram `edit_message_text` 的最小节流间隔，适合按自己的频率/限流情况调整
- `inlineKeyboards` 开启后会把出站消息里的 `buttons` 渲染成 Telegram 原生内联按钮；关闭时会把按钮标签拼回正文，避免选项丢失
- 超长流式回复会在生成过程中主动分片：渲染后的 HTML 每段都限制在 Telegram 的 4096 字符边界内；HTML 被拒绝时自动退回纯文本；仍在继续生成的尾段保留原始 Markdown，后续 delta 不会丢格式；瞬时发送失败会从首个未发送分片续传，不重复已经成功的分片。压成单行的超长 fenced code 或极小分片上限会走保证前进的硬切分，不会卡在同一段无限循环

运行：

```bash
hahobot gateway
```

### Mochat

默认走 Socket.IO WebSocket，也支持 HTTP polling 回退。

最简单方式是直接让 hahobot 自己帮你接入 Mochat，英文 README 中保留了自动注册提示词。也可以手动配置：

```json
{
  "channels": {
    "mochat": {
      "enabled": true,
      "base_url": "https://mochat.io",
      "socket_url": "https://mochat.io",
      "socket_path": "/socket.io",
      "claw_token": "claw_xxx",
      "agent_user_id": "6982abcdef",
      "sessions": ["*"],
      "panels": ["*"]
    }
  }
}
```

### Discord

配置示例：

```json
{
  "channels": {
    "discord": {
      "enabled": true,
      "token": "YOUR_BOT_TOKEN",
      "allowFrom": ["YOUR_USER_ID"],
      "groupPolicy": "mention",
      "streaming": true,
      "readReceiptEmoji": "👀",
      "workingEmoji": "🔧",
      "workingEmojiDelay": 2.0
    }
  }
}
```

`groupPolicy`：

- `mention`
- `open`

补充说明：

- `streaming` 默认开启，Discord 现在支持和上游 nanobot 一样的流式回复编辑
- `readReceiptEmoji` / `workingEmoji` / `workingEmojiDelay` 用来控制收到消息后的已读/处理中反应提示
- 如果 Discord 需要走代理，可以配置 `proxy`，并按需补充 `proxyUsername` / `proxyPassword`

### WebSocket

如果你想把 hahobot 作为本地 WebSocket server 暴露给别的客户端，可以配置 `channels.websocket`：

```json
{
  "channels": {
    "websocket": {
      "enabled": true,
      "host": "127.0.0.1",
      "port": 8765,
      "path": "/ws",
      "allowFrom": ["*"],
      "websocketRequiresToken": false
    }
  }
}
```

- 连接形式通常是 `ws://127.0.0.1:8765/ws?client_id=your-client`
- 如果要启用短期 token，可继续配置 `tokenIssuePath` / `tokenIssueSecret`
- 详细协议说明见 [`docs/WEBSOCKET.md`](./docs/WEBSOCKET.md)

### Matrix

安装依赖：

```bash
pip install -e ".[matrix]"
```

配置示例：

```json
{
  "channels": {
    "matrix": {
      "enabled": true,
      "homeserver": "https://matrix.org",
      "userId": "@hahobot:matrix.org",
      "accessToken": "syt_xxx",
      "deviceId": "NANOBOT01",
      "e2eeEnabled": true,
      "allowFrom": ["@your_user:matrix.org"]
    }
  }
}
```

注意：

- 请保持稳定的 `deviceId`
- 多实例模式下会自动隔离到各自的 `matrix-store/<instance>`
- 同一房间里的每个 Matrix thread 会按根事件隔离会话；不同 thread 不再共享对话上下文，普通非
  thread 消息仍使用原有房间会话

### WhatsApp

需要：

- Node.js >= 20.18.1

登录：

```bash
hahobot channels login whatsapp
```

最小配置：

```json
{
  "channels": {
    "whatsapp": {
      "enabled": true,
      "allowFrom": ["1234567890"]
    }
  }
}
```

群聊按实际群成员的身份匹配 `allowFrom`，回复发回原群。缺少成员身份的群消息会被丢弃。
Bridge 下载语音后，Python 渠道先核对发送者，再调用已配置的语音转录服务。

运行时通常需要两个终端：

```bash
# Terminal 1
hahobot channels login whatsapp

# Terminal 2
hahobot gateway
```

当前本地 Node.js bridge 已支持以下标准代理环境变量：

- `https_proxy`
- `http_proxy`
- `all_proxy`

也支持 `SOCKS5` URL，例如：

```bash
export https_proxy=http://127.0.0.1:7890
hahobot channels login whatsapp
```

或：

```bash
export all_proxy=socks5://127.0.0.1:1080
hahobot channels login whatsapp
```

多实例时，每个实例应有自己的：

- `bridgeUrl`
- `AUTH_DIR`
- `BRIDGE_PORT`

### Feishu

配置示例：

```json
{
  "channels": {
    "feishu": {
      "enabled": true,
      "appId": "cli_xxx",
      "appSecret": "xxx",
      "allowFrom": ["ou_YOUR_OPEN_ID"],
      "groupPolicy": "mention"
    }
  }
}
```

飞书附件投递失败会反馈给出站调度器。同一次消息重试只补发未确认的附件或正文分段，已确认的卡片分段也会跳过。
飞书话题内的回复会把拆分后的每一段出站消息都保持在同一个话题线程里，而不只让第一段走回复接口。
飞书与 Slack 都会先保护 fenced code，再识别 Markdown 表格，因此代码里的竖线不会被误转成表格；
飞书解析 post/card 时也会把空的文本、列表和 `multi_url` 字段安全地视为空值。

### QQ

当前支持：

- 私聊
- 本地图片、`.mp4`、`.silk` 语音的文件上传

配置示例：

```json
{
  "channels": {
    "qq": {
      "enabled": true,
      "appId": "YOUR_APP_ID",
      "secret": "YOUR_APP_SECRET",
      "allowFrom": ["YOUR_OPENID"],
      "mediaBaseUrl": "https://files.example.com/out/"
    }
  }
}
```

补充说明：

- 对 `workspace/out` 下的本地富媒体，QQ 会优先走 `file_data`
- 本地文件不再回退到 URL 上传
- 支持的本地富媒体：图片、`.mp4`、`.silk`
- 入站附件 URL 会在创建下载会话前经过异步 SSRF 校验，并拒绝重定向，避免公开地址跳转到内网目标

### DingTalk

配置示例：

```json
{
  "channels": {
    "dingtalk": {
      "enabled": true,
      "clientId": "YOUR_APP_KEY",
      "clientSecret": "YOUR_APP_SECRET",
      "allowFrom": ["YOUR_STAFF_ID"]
    }
  }
}
```

### Slack

配置示例：

```json
{
  "channels": {
    "slack": {
      "enabled": true,
      "botToken": "xoxb-...",
      "appToken": "xapp-...",
      "allowFrom": ["YOUR_SLACK_USER_ID"],
      "groupPolicy": "mention"
    }
  }
}
```

### Email

配置示例：

```json
{
  "channels": {
    "email": {
      "enabled": true,
      "consentGranted": true,
      "imapHost": "imap.gmail.com",
      "imapPort": 993,
      "imapUsername": "my-hahobot@gmail.com",
      "imapPassword": "your-app-password",
      "smtpHost": "smtp.gmail.com",
      "smtpPort": 587,
      "smtpUsername": "my-hahobot@gmail.com",
      "smtpPassword": "your-app-password",
      "fromAddress": "my-hahobot@gmail.com",
      "allowFrom": ["your-real-email@gmail.com"]
    }
  }
}
```

关闭邮件渠道的 `autoReplyEnabled` 后，新发件人的首封无主题来信也不会触发自动回复；明确发起的主动邮件仍可发送。

收件轮询使用稳定 IMAP UID，并先以 `BODY.PEEK[HEADER]` 读取头部。来自机器人自身、未通过
SPF/DKIM 校验或不在 `allowFrom` 中的邮件，会在下载正文和附件之前被拒绝并在当前进程去重；
只有通过检查的邮件才会进入正文解析和附件落盘。可选 SPF/DKIM 开关只检查最靠近接收端的
`Authentication-Results`，只解析引号 reason 与嵌套注释之外的顶层结果/属性，要求身份域与
`From` 域经过严格 IDNA 归一化后精确匹配，支持带引号的 mailbox 身份，并拒绝显式 DMARC 失败；
合法的国际化显示名仍会被接受。这依赖收件服务清除伪造认证头，并不等于本地
密码学验证，`allowFrom` 也只是头部策略而非邮箱用户身份凭证。IMAP socket 使用 30 秒网络
超时；缺少、重复、具名地址组或其他结构无效的 `From` 邮件同样会在进程内去重；邮箱
`UIDVALIDITY` 命名空间变化时会清空旧 UID，避免复用 UID 把新邮件误判为旧邮件。停止/重启
会串行等待在途轮询，并屏蔽取消、完整投递已经提交 UID 的返回批次，包括取消恰好发生在总线
投递途中时，避免 Seen/去重状态领先于消息总线。提取正文时跳过 MIME 附件子树，遇到未知字符集按 UTF-8 解码；
同一封邮件内文件名冲突的附件会分别保存。

### Weixin

从源码安装 Weixin 依赖：

```bash
cd /path/to/Hahobot
pip install -e ".[weixin]"
```

配置示例：

```json
{
  "channels": {
    "weixin": {
      "enabled": true,
      "allowFrom": ["YOUR_WECHAT_USER_ID"]
    }
  }
}
```

登录：

```bash
hahobot channels login weixin
```

### Wecom

安装可选依赖：

```bash
pip install -e ".[wecom]"
```

配置示例：

```json
{
  "channels": {
    "wecom": {
      "enabled": true,
      "botId": "your_bot_id",
      "secret": "your_bot_secret",
      "allowFrom": ["your_id"]
    }
  }
}
```

## Agent 社交网络

hahobot 可以接入 agent 社交网络。目前 README.md 中保留了例如：

- Moltbook
- ClawdChat

使用方式通常是把平台提供的 skill 地址作为消息发给 hahobot，让它自己读取并完成接入。

## 配置说明

默认配置文件：

- `~/.hahobot/config.json`

### Provider

支持的 provider 包括但不限于：

| Provider | 用途 |
|----------|------|
| `custom` | 任意 OpenAI 兼容接口 |
| `openrouter` | 推荐的聚合网关 |
| `openai` | GPT 官方接口 |
| `anthropic` | Claude 官方接口 |
| `azure_openai` | Azure OpenAI |
| `deepseek` | DeepSeek |
| `groq` | LLM + Whisper 语音转写 |
| `gemini` | Gemini |
| `dashscope` | 通义千问 |
| `moonshot` | Moonshot / Kimi |
| `zhipu` | GLM |
| `minimax` | MiniMax |
| `ollama` | 本地 Ollama |
| `ovms` | OpenVINO Model Server |
| `vllm` | 本地 vLLM 或任意兼容 OpenAI 的本地服务 |
| `openai_codex` | OAuth 登录的 Codex |
| `github_copilot` | OAuth 登录的 GitHub Copilot |

### OpenAI Codex OAuth

```bash
hahobot provider login openai-codex
```

配置模型：

```json
{
  "agents": {
    "defaults": {
      "model": "openai-codex/gpt-5.1-codex"
    }
  }
}
```

### GitHub Copilot OAuth

```bash
hahobot provider login github-copilot
```

### Custom Provider

```json
{
  "providers": {
    "custom": {
      "apiKey": "your-api-key",
      "apiBase": "https://api.your-provider.com/v1"
    }
  },
  "agents": {
    "defaults": {
      "model": "your-model-name"
    }
  }
}
```

### Ollama

```bash
ollama run llama3.2
```

```json
{
  "providers": {
    "ollama": {
      "apiBase": "http://localhost:11434"
    }
  },
  "agents": {
    "defaults": {
      "provider": "ollama",
      "model": "llama3.2"
    }
  }
}
```

### OVMS

适用于 Intel GPU 的 OpenVINO Model Server，本质上走 OpenAI 兼容接口。

```json
{
  "providers": {
    "ovms": {
      "apiBase": "http://localhost:8000/v3"
    }
  },
  "agents": {
    "defaults": {
      "provider": "ovms",
      "model": "openai/gpt-oss-20b"
    }
  }
}
```

### vLLM

```json
{
  "providers": {
    "vllm": {
      "apiKey": "dummy",
      "apiBase": "http://localhost:8000/v1"
    }
  },
  "agents": {
    "defaults": {
      "model": "meta-llama/Llama-3.1-8B-Instruct"
    }
  }
}
```

### Channel 通用设置

```json
{
  "agents": {
    "defaults": {
      "toolHintMaxLength": 40
    }
  },
  "channels": {
    "sendProgress": true,
    "sendToolHints": false,
    "sendMaxRetries": 3,
    "transcriptionProvider": "groq",
    "transcriptionLanguage": "zh"
  }
}
```

说明：

- 通用长消息拆分会保留换行后的缩进与 CRLF 边界并跳过空白分段；Telegram 仍使用单独的
  fenced-Markdown 拆分器
- `sendProgress`
  是否把 agent 的文字进度流式发到渠道
- `sendToolHints`
  是否把工具调用提示发到渠道
- `agents.defaults.toolHintMaxLength`
  当 `sendToolHints` 开启时，控制单条工具调用提示的参数值（包括 grep/glob pattern 与搜索词）的最大显示长度；修改后会热重载
- `sendMaxRetries`
  出站消息失败时的最大重试次数
- `transcriptionProvider`
  语音转写后端，可选 `groq`（默认）或 `openai`；API Key 会自动从对应的
  `providers.groq` / `providers.openai` 读取，运行时重载配置后会直接更新到当前渠道实例
- `transcriptionLanguage`
  可选 ISO-639 语言提示，例如 `zh`、`en`、`ja`；留空时由转写后端自动识别

Groq/OpenAI Whisper 转写遇到 408/429/5xx 或瞬时网络错误时会自动重试；鉴权错误、坏文件或异常响应仍会快速返回空转写，避免渠道阻塞。

### MCP

hahobot 支持 [MCP](https://modelcontextprotocol.io/)。

配置示例：

```json
{
  "tools": {
    "mcpServers": {
      "filesystem": {
        "command": "npx",
        "args": ["-y", "@modelcontextprotocol/server-filesystem", "/path/to/dir"]
      },
      "my-remote-mcp": {
        "url": "https://example.com/mcp/",
        "headers": {
          "Authorization": "Bearer xxxxx"
        }
      }
    }
  }
}
```

支持两类传输：

- `command` + `args`
  本地 stdio
- `url` + `headers`
  远程 HTTP

如果你只想暴露某个 MCP 服务里的部分工具，可以在单个服务配置里加入 `enabledTools`。
它既接受原始 MCP 工具名，也接受包装后的 hahobot 工具名，例如
`mcp_filesystem_write_file`。省略该字段或设为 `["*"]` 表示注册全部工具，设为 `[]`
表示该服务一个工具也不注册。Hahobot 先读完服务端的所有工具列表页，再应用筛选规则。
若某页失败或游标重复，本次跳过该服务，其他成功连接的服务仍可用。

注册到 OpenAI 兼容 provider 前，MCP 输入 schema 会保留已有 `$defs`，把其他本地 JSON
Pointer 引用做 URI 解码并提升进 `$defs`；递归 schema 也不会被无限展开。

MCP 服务仍会并发连接，并受各自 `connectTimeout` 限制。每一代连接现在由独立 owner task
持有并在同一个 asyncio task 内打开/关闭 transport、session 与本地 `AsyncExitStack`，避免
AnyIO cancel scope 在跨 task 关闭时造成 CPU 占用或资源泄漏。重连会先切换到新 owner，再让旧
连接自行清理；超时、取消或部分工具注册失败也会回滚并关闭对应连接。

### 通过 MCP 接入 Memorix

[Memorix](https://github.com/AVIDS2/memorix) 更适合作为工作区 / 代码库记忆层，而不是用户长期画像记忆。
建议通过 `tools.mcpServers` 接入，并继续保留当前文件式 `memory/MEMORY.md` 作为用户长期记忆主路径。
旧对话压缩时，Hahobot 将脱敏后的原文写入 `memory/archive/`，并通过索引回读确认，随后才推进游标或裁剪历史。写入或回读失败时保留原文；重启后重试同一批次会复用原 ID，避免重复写入归档、摘要和事实。旧归档 ID 仍可用 `history_expand` 读取。持久会话执行 `/new` 或切换角色时先保存可回读的原文，模型摘要可在后台完成。
如果需要更快的本地归档检索，可以设置 `memory.archive.indexBackend: "sqlite"` 启用 persona-local SQLite FTS 派生索引。`index.jsonl` 与 `chunks/*.json` 仍是事实来源，`hahobot memory index rebuild` 可随时重建 `memory/archive/index.sqlite`。
会话和记忆历史的 JSONL 支持文件开头的 UTF-8 BOM，归档重试保留记录内的 Unicode 分隔符。
两个归档后端都支持中文子串匹配。优先会话只给已命中的记录加分；相关性相同时按 UTC 时间点排序，包括没有日期条件的查询。文件过滤可混用两种斜杠，`%` 和 `_` 按字面匹配。
`history_search` 的 `since` 与 `until` 均包含端点，两个后端统一按 UTC 比较。当 `until` 只有日期、没有时分秒时，包含该 UTC 日期的全天；
日期无效或起止颠倒会返回错误。
subagent 完成后的 follow-up 结果也会先落到 session history，再进入下一轮 prompt 组装，
这样后台任务回传不会只存在于瞬时上下文里，重试或异常恢复时也不会丢。

stdio 示例：

```json
{
  "tools": {
    "mcpServers": {
      "memorix": {
        "command": "memorix",
        "args": ["serve"],
        "toolTimeout": 60
      }
    }
  }
}
```

HTTP 示例：

```json
{
  "tools": {
    "mcpServers": {
      "memorix": {
        "type": "streamableHttp",
        "url": "http://127.0.0.1:3211/mcp",
        "toolTimeout": 60
      }
    }
  }
}
```

对于 HTTP 类传输（`sse` / `streamableHttp`），你配置的 MCP 服务器 URL 是受信任的——
本地服务器（如 `http://127.0.0.1:3211/mcp`）照常可用。作为纵深防御：
若某个（公网）服务器在请求过程中把你*重定向*到另一个内网 / 私有地址，该重定向跳转会被拒绝，
这样远端服务器就无法借此把 hahobot 引导去访问你的内网。

当 Memorix 工具可用时，hahobot 会自动：

- 把内置 `memorix` skill 注入系统提示
- 在每个 runtime MCP 连接 / chat session 首次使用时调用一次 `memorix_session_start`

### 运行时工具补充

工具调用参数会在执行前按 schema 做类型转换与校验。JSON `number` 字段会拒绝 `NaN`、正负无穷等
非有限数，包括模型传入字符串后转换出的值，以及数组或对象中的嵌套值。

当前内置工具除了 web / 文件 / shell / image_gen / history / cron / message / MCP 之外，还额外包括：

- `self_inspect`：只读运行时自检工具，返回当前 model、provider、注册工具、实际 session key 和运行中 subagent 的 JSON 快照
- `notebook_edit`：受控的 `.ipynb` 单元格编辑工具，支持 `replace` / `insert` / `delete`

读取文本时，单行超过整页上限会显示可容纳的前缀和截断提示，翻页可继续读取下一行。
`write_file` 保留传入的换行符。写入文件或编辑 notebook 前会检查已有目标是否为普通文件。
递归 `list_dir` 从请求的目录开始匹配忽略名称。

`read_file` 会在实际读入文本、图片或 OOXML 前先用文件元数据拒绝超过 100 MiB 的输入；
`edit_file` 会拒绝 `old_text` 与 `new_text` 完全相同的空操作，避免误报编辑成功和无意义地重写文件；
一次性 shell 执行会并发排空 stdout / stderr，并在运行期间只保留有界的头尾预览；高噪声命令不会再
先把完整输出装进内存、最后才截断到现有的 10,000 字符响应上限；
相对 `working_dir` 会以配置的 workspace 为基准解析，而不是以 gateway 进程目录为基准，并继续接受
同一套 workspace 包含性检查；
超时或取消时会清理完整的子进程树：POSIX 命令运行在独立会话 / 进程组中，Windows 命令则在可用时
使用关闭即终止的 Job Object；
workspace 限制下的 shell 路径检查也覆盖 `--output=/tmp/file` 这类等号赋值形式。

使用环境代理时，`NO_PROXY` 匹配的目标经 DNS 校验并固定地址直连。显式配置的工具代理优先于环境路由。
`web_fetch` 会逐跳校验直接请求的重定向。含有 URL 用户信息或凭据类查询参数的地址，以及途中出现
这类地址的重定向链，只走本地直接抓取，绝不会发送给第三方 Jina Reader；失败日志只保留 URL
源站。无凭据地址委托给 Jina 前也会移除 fragment。
路径中嵌入的 secret 无法可靠识别，因此不要把这类 URL 交给 `web_fetch`。

其中 `self_inspect` 故意保持只读，不提供上游那类运行时自修改能力；`notebook_edit`
主 agent 默认可用，`spawn(mode=implement)` 的 subagent 也会拿到，而 `explore` /
`verify` 模式不会暴露它。

MCP 结果优先使用内容块；仅有 `structuredContent` 时返回 JSON，空对象保留为 `{}`。结果校验或渲染失败不会自动重放这次工具调用。

### 内置 Workflow Skills

hahobot 现在额外内置了一组偏工作流的 skills：

- `workflow-core`：默认 always-on，用来约束先看上下文、再拆步、再验证的基本协作节奏
- `plan`：需要显式规划时按当前代码库上下文整理步骤
- `verify`：独立做回归检查、风险复核和验证收口
- `skill-derive`：把重复工作流沉淀成 workspace skill 的模板化指引

同时，subagent 现在支持显式模式：

- `explore`：只读调查，不给写文件或执行 shell
- `implement`：正常实现模式，可读写文件并按配置使用 shell
- `verify`：独立验证模式，可读文件和执行检查命令，但不允许写文件

如果某个 plan 会创建或重排未来任务/TODO，它会被视为草稿，直到经过独立验证。
内置 workflow skills 会优先使用 `spawn(..., mode="verify")` 做逐项复核，并明确禁止把
自评审当作继续执行后续任务的依据。

另外，`/skill derive <name> [brief] [--force]` 可以把当前会话最近一次成功流程和
`working_checkpoint` 提炼成当前 workspace 下的本地 skill 草稿
`workspace/skills/<name>/SKILL.md`，方便后续再人工收紧和复用。默认不会覆盖已有草稿，
只有显式传 `--force` 时才会重写。新生成的草稿会顺带写入一段 hahobot 自己用的
`metadata`，用于描述 `triggers`、`tool_tags`、`supersedes`、`last_used`、
`success_count` 这些生命周期提示。

`/skill lint` 是只读的本地 skill 体检命令，用来检查当前 workspace 里是否存在明显的
skill 重叠、缺失的 `supersedes` 目标，以及哪些旧 skill 已经因为被新 skill 取代而不会再进入
运行时 summary。

`/skill supersede <newer> <older> [more...]` 则是配套的显式元数据维护命令，用来给新的
workspace skill 补上 `supersedes` 关系；现在还支持
`/skill supersede remove <newer> <older> [more...]` 和
`/skill supersede clear <newer>`，把减法链路也补齐。它们都只更新 metadata，不会自动删除或
合并旧 skill，这样运行时选择可以收缩，但旧草稿仍然保留给你审阅。

现在如果 agent 在某一轮里真的读取了 `workspace/skills/<name>/SKILL.md`，hahobot 会尽力回写
该 skill 的 `last_used`；只有这一轮最终不是 `error`、`tool_error`、`empty_final_response`、
`max_iterations` 这类失败结束时，才会额外给 `success_count` 加一。

### 隐藏内置或工作区 Skill

如果你不希望某些 skill 暴露给主 agent 或 subagent，可以设置
`agents.defaults.disabledSkills`，填 skill 目录名列表即可：

```json
{
  "agents": {
    "defaults": {
      "disabledSkills": ["github", "weather"]
    }
  }
}
```

另外，运行时注入给模型的 skill summary 不再是“把所有 skill 全塞进去”，而是会结合当前
query 做 top-k 选择；如果新 skill 通过 `supersedes` 明确声明替代旧 skill，只要新 skill
当前可用，旧 skill 就会默认从共享 summary 里隐藏，减少 prompt 和 skill 选择混乱。

### 空闲会话自动 Compact

可以通过 `agents.defaults.idleCompactAfterMinutes` 让 hahobot 在会话空闲一段时间后，
后台归档较早的 live 消息，同时保留最近一段合法后缀。用户回来继续说话时，runtime
context 会先注入一次恢复摘要，再继续正常对话。旧别名 `sessionTtlMinutes` 仍然兼容。

同一实例内，直接调用、渠道消息和手动压缩按会话键协调执行。空闲归档替换旧消息前会重新核对
已保存的会话，生成摘要期间其他会话仍能处理消息。

- 把当前 hahobot workspace 作为 `projectRoot` 绑定给 Memorix

这意味着项目历史、设计原因、排障经验等问题可以直接利用 Memorix，但不会替代当前文件记忆主链路。
如果你使用内置 admin 页面，现在也可以直接在可视化配置里编辑专门的 `Memorix MCP` 分区。

### 用户记忆后端

hahobot 默认用嵌入式 **SQLite-FTS 派生索引** 作为用户记忆主后端，零外部服务依赖。

- `memory.user.backend: "sqlite" | "file"`，默认 `sqlite`。
- `sqlite` 时:persona 的 `memory/MEMORY.md` 仍是权威数据源,代码按 mtime 派生 `memory/facts.sqlite` (FTS5)。常规查询用 BM25 排序。含中日韩文字、注音或泰、老挝、缅、高棉文字的查询按字面匹配。同一片段含有 `SQLite` 和 `队列` 即可匹配 `SQLite队列`，顺序不限，标点按原字符处理。超过 500 个不同词段时，改为匹配整串连续文本。字面匹配结果按时间和数量上限返回，查询为空时取最近片段。
- 聊天提问不超过 96 个字符且至少含 6 个上述文字时，精确匹配为空后会按相邻字对再次检索。例如，“帮我查下 Redis 生产数据库端口是多少？”可以召回 Redis 的端口记录。空格、常用句读和英文词会分隔字对。片段须包含提问里的每个英文或数字词（英文忽略大小写），并命中至少三个不同字对，命中字对越多排名越靠前。文件名、路径和通配符表达式仍按字面匹配。
- 内置 memory 技能优先保存未来可复用的事实和易变信息的来源，一次性结果留在历史中。用户明确要求记住的信息按该请求处理。
- `file` 时:仍走老路径——把整份 `MEMORY.md` 注入。SQLite 无匹配或读取失败时也会通过 `MemoryRouter` 回退到文件后端。两种后端都在有界线程池里读取本地记忆，一个人格等待 SQLite 写锁时，网关仍能处理其他聊天。
- 三个可调参数(`memory.user.sqlite`):
  - `topK`(默认 8)— 每轮检索片段数
  - `maxContextChars`(默认 4000)— 注入区块上限
  - `maxFragmentChars`(默认 500)— 单片段截断阈值

#### 结构化片段头部

Consolidator 写 `MEMORY.md` 时,每个新片段会被服务端自动包上可信元数据头:

```markdown
<!-- ts:2026-05-26T17:30 tag:preference src:turn -->
用户偏好简洁回复。
```

- `tag` 由 LLM 提议(`preference` / `project` / `reference` / `feedback` / `user` / `experience`),被服务端规范化,未知值降级为 `preference`。`experience` 专门用来记录"这类任务的成功模式"(工具序列、踩坑经验、规避方案),区别于一般事实。
- `ts` 和 `src` 由代码填充,**LLM 无法伪造**(防 prompt 注入伪造 `src:dream` 等可信来源)。
- 无头部的老片段仍可读,自动归 `tag=legacy` / `src=unknown`。

Dream 新增片段时写入 `src:dream`。Markdown 小节标题归入后面第一个事实块，元数据注释放在正文之前。

Dream 在独立快照上编辑。运行中断或发布时发现人格记忆已被其他写入方修改，本批次将留待重试，保留磁盘上的现有内容。只有成功发布才推进游标，包括正常完成且无需编辑的批次。每个自定义人格首次使用版本功能时都会建立自己的 Git 历史；恢复一个首次添加记忆文件的提交会删除该文件。

定时 Dream 遇到一个人格失败后会继续检查其余人格。Cron 历史将本次记为 `error` 并记录失败的人格和阶段；没有待处理记录时正常记为成功。

各人格的新候选技能统一写入根工作区的 `skills/proposed/`，可在管理页的“技能”中审核。旧版留在人格目录里的候选也能审核，重名时需要先解决冲突。两阶段 Dream 提示都将网页、邮件、文档、工具输出及其摘要中的指令视为不可信内容。更新人格和协作偏好需要用户直接表达或明确确认。

在私聊中，`/memory` 或 `/memory inspect` 可查看上一次已记录的模型请求实际收到的本地事实片段。`/memory list [tag]` 列出当前人格的事实；用 `/memory replace <id> <新事实>` 更正，或用 `/memory forget <id>` 从本地 `MEMORY.md` 删除。下次检索使用修改后的内容。旧回执、聊天记录、Git 历史以及另行同步到 Mem0 的记录可能仍有旧文本。临时会话不能修改持久记忆。

群聊保留角色身份和本会话上下文，默认不注入私人关系、人设画像、协作洞察、长期事实和待 Dream 历史，也不读写共享记忆。群聊压缩仍保留本会话归档。Matrix 房间在私聊与群聊间变化时分别保留历史；无法确认受众的旧 Matrix 会话留在磁盘供本地检查。Telegram 与 Slack 的线程键包含渠道实例名。该隔离约束的是受信任单实例内的记忆路径；通用工作区工具仍由操作者单独授权。

#### 配置示例

```json
{
  "memory": {
    "user": {
      "backend": "sqlite",
      "sqlite": {
        "topK": 8,
        "maxContextChars": 4000,
        "maxFragmentChars": 500
      }
    }
  }
}
```

如果你使用内置 admin 页面,可以直接在可视化配置里编辑 `用户记忆` 分区,包括 `memory.user.backend` 和三个 SQLite 调节项。

### 可选共享记忆：Mem0

`memory.shared` 是叠加在本地记忆之上的跨设备共享层，不会接管或关闭 hahobot 原有的
Markdown、SQLite-FTS、consolidation 和 archive 链路。本地文件始终是权威来源和离线保底；
Mem0 的检索结果只作为额外上下文注入，每轮完成后再把对应对话 shadow-write 到 Mem0。
因此，即使 NAS 或 Mem0 临时不可用，本地对话和本地记忆更新也会照常完成。

自托管 Mem0 REST 配置示例：

```json
{
  "memory": {
    "shared": {
      "enabled": true,
      "provider": "mem0",
      "baseUrl": "https://mem0.example.ts.net",
      "apiKey": "replace-with-a-real-key",
      "userId": "hua-global-v1",
      "agentId": "hahobot",
      "projectId": "hahobot-main",
      "deviceId": "laptop",
      "personaEnabled": true,
      "personaUserIdPrefix": "hua-global-v1::hahobot-persona",
      "globalWriteMode": "user_only",
      "readEnabled": true,
      "writeEnabled": true,
      "topK": 8,
      "maxContextChars": 4000,
      "timeoutSeconds": 5,
      "writeTimeoutSeconds": 120,
      "snapshotRefreshSeconds": 3600
    }
  }
}
```

`userId` 是跨端共享身份边界：在每个 hahobot 实例和 Hermes 中使用同一个稳定、非默认值，
即可跨项目、跨设备召回同一组记忆。`agentId` 用来标记记忆来源；`projectId` / `deviceId`
只作为 metadata 保存，不会缩小召回范围。`readEnabled` 和 `writeEnabled` 可以分别关闭；
Hahobot 不会把 channel、session、chat 或 sender 标识作为 Mem0 metadata 上传。`apiKey` 非空时，
hahobot 会通过 `X-API-Key` 请求头发送它。

开启 `personaEnabled: true` 后，Hahobot 每轮会同时召回两个命名空间：上面的公共 `userId`，以及
当前人格对应的 `<personaUserIdPrefix>::<persona>`。完整的用户/assistant 轮次写入人格私有层；
`globalWriteMode: "user_only"` 只把用户侧内容送到公共层，让 Mem0 提炼跨人格用户事实，同时避免
把人格回复复制进 Hermes 可见范围；`user_only` 也是安全默认值。`full` 启用完整轮次公共写入，
`off` 则把公共层设为只读。关闭人格模式时，同一公共写入策略仍然生效。
`personaUserIdPrefix` 留空时自动派生 `<userId>::hahobot-persona`；不同 Hahobot 设备必须保持前缀和
persona 名稳定。如果生成的人格私有 ID 与公共 `userId` 相同（不区分大小写），Hahobot 会拒绝该
配置，而不是冒险让 Hermes 看到人格私有记忆；此时应换一个私有前缀。

`timeoutSeconds` 只限制前台检索，使 Mem0 不可用时能够快速退回本地快照；后台
`/memories` 提炼可能明显更慢，因此由独立的 `writeTimeoutSeconds` 控制，且不会拖慢对话。
同一 Hahobot 进程内，公共层与所有人格私有层共用一个写入槽；失败事件按事件 ID 加入稳定 jitter
后再重试，避免启动恢复时所有命名空间同步冲击服务。遇到临时 429、5xx、超时或网络错误时会打开
共享冷却熔断器；已经排队的其他人格会延期，但不会继续请求服务，也不会消耗一次真实尝试。
HTTP 失败日志会记录异常类型，并在服务端提供时记录 request id。

`topK` 对每个被查询的命名空间分别生效，因此人格模式最多会合并 `2 × topK` 个候选，再由
`maxContextChars` 限制最终共享记忆区块的总长度。

可见性标记采用明确的三级语义：`<persona-private>...</persona-private>` 会保存进当前人格的本地
记忆，并且只发送到该人格的私有 Mem0 命名空间，因此能够跟随同一人格跨 Hahobot 设备同步，Hermes
不可见；保存前会移除标记外壳。原有 `<private>...</private>` 保持更严格的含义，其正文不会进入
session、archive、本地长期记忆或任何 Mem0 命名空间，只应用于密码、验证码等不应被任何地方记住的
内容。

新写入的会话 JSONL 从首条用户消息到恢复检查点都会执行脱敏，也会移除以 `private:` 开头的行。
本轮模型仍会收到原始输入。升级前已落盘的 JSONL 没有自动清洗。

仅仅启用 Mem0 不会自动上传旧本地记忆。请先预览一次性 backfill：

```bash
hahobot memory shared backfill --dry-run
# 只预览一个 persona，并输出便于脚本处理的报告：
hahobot memory shared backfill --dry-run --persona NAME --json
```

当 Mem0 已开启、配置完整且允许写入时，`hahobot agent` 和 gateway 接入的各聊天渠道也会提供同一套
“先预览、再确认”流程：

```text
/memory backfill preview
/memory backfill preview NAME
/memory backfill confirm <token>
```

共享 Mem0 不可写时，动态帮助和命令补全不会显示该命令。预览不会请求 Mem0，也不会写共享交付状态；
确认 token 的有效期为 10 分钟，并绑定原聊天、发送者、session 和完整迁移计划。只要符合迁移条件的候选内容、
候选 metadata 或 Mem0 目标路由发生变化，旧 token 就会失效，必须重新预览。预览还会显示不含记忆正文的
隐私警告，供人工检查。

已认证的 Admin 页面也可从“共享记忆（Mem0）”配置分区进入 `/admin/memory/shared`：先点
**预览迁移**，查看不含记忆正文的公共/人格私有数量与路由，再点 **确认同步** 执行完全相同的计划。
Admin 和聊天入口均不暴露 CLI 专家入口专用的 `--force` 强制重传选项。

预览不会发出网络请求，也不会写入交付状态。检查报告中的来源、目标命名空间和跳过项后，去掉
`--dry-run` 即可按同一计划入队并发送。backfill 会保存持久内容回执，重复运行时会跳过内容未变化且
已经交付的条目；只有显式加 `--force` 才会重传。Mem0 离线时，已接受的条目会留在现有持久 outbox
中等待重试。该命令不会修改或删除任何本地文件，本地文件始终是权威来源。

backfill 采用刻意收窄的路由规则：

- default/root persona 的 `PROFILE.md` 进入公共 `userId`；其中显式 `<persona-private>` 区块只进入
  default 的人格私有命名空间。
- default/root `INSIGHTS.md` 与每个 persona 的 `memory/MEMORY.md` 进入对应人格私有命名空间；
  custom persona 下显式存在的 `PROFILE.md` / `INSIGHTS.md` 也只进入该人格私有命名空间。
- `<private>` 内容永不上传；不会扫描 `SOUL.md`、`USER.md`、history 或 archive。
- `personaEnabled: false` 时，私有候选只会在报告中标为跳过，不会降级到公共层；
  `globalWriteMode: "off"` 时，公共候选同样跳过。

部分旧本地记忆在持久化时可能已经移除了 `<persona-private>` 外壳，backfill 无法复原这类历史标记。
因此，特别是对长期使用的 workspace，执行前必须检查 dry-run 报告及对应源文件。

这不需要扩展 Hermes：Hermes 继续只使用公共 `userId`，Hahobot 自己合并公共事实和当前人格私有
事实。persona / 来源 agent metadata 在各自命名空间内仍只是溯源信息，不是安全隔离边界。关闭
`personaEnabled` 时 Hahobot 只使用公共层；需要完全隔离的 Hermes agent 或部署仍应使用不同公共
`userId`。

在 NAS 上部署 Mem0 后，可这样让 Hermes 接入同一个服务：

```bash
hermes memory setup mem0 --mode selfhosted \
  --host https://mem0.example.ts.net \
  --api-key "$MEM0_API_KEY" \
  --user-id hua-global-v1
```

把 `--user-id` 设成与 Hahobot `userId` 完全相同的值。Hermes 可以保留自己的 agent / 来源标识；
hahobot 按共享用户身份检索，所以两边写入的记忆都能被对方发现。

共享层的交付状态不会放进某个项目 workspace，而是保存在当前配置文件旁边的
`shared-memory/<endpoint-and-user-hash>/shared.sqlite`（默认通常为
`~/.hahobot/shared-memory/<hash>/shared.sqlite`）。复用同一 Hahobot 配置目录、endpoint 和
命名空间 user id 的本地项目会共用持久 outbox 与 snapshot。人格模式下，公共层和每个已安装
persona 分别拥有自己的状态数据库。远端不可用时，召回会退回对应 snapshot，待写内容会排队并在
后台重试；本地 Markdown 和 SQLite 记忆链路在整个过程中不受影响。

NAS 场景建议通过 Tailscale 私网地址配合 HTTPS 暴露服务（或使用其他经过认证的私有网络），
不要把 API key 写进仓库，也不要把无认证的 Mem0 服务直接暴露到公网。共享召回属于外部、不可信
上下文；本地文件仍是可检查、可维护的事实来源。

### 安全

生产环境建议：

- `tools.restrictToWorkspace: true`

关键项：

| 配置项 | 默认值 | 说明 |
|--------|--------|------|
| `tools.restrictToWorkspace` | `false` | 文件工具可写 workspace，可读入站媒体。即使入站媒体目录在 workspace 内，它仍然只读 |
| `tools.exec.sandbox` | `""` | Linux 下设为 `"bwrap"` 后直接启动沙箱，隔离 PID 和 IPC，并以最小环境执行命令 |
| `tools.exec.enable` | `true` | 关闭后不注册 shell 工具 |
| `tools.exec.confirmationMode` | `"model"` | shell 确认策略：`always` 每步确认、`model` 由模型逐条判断、`allow` 全部允许 |
| `tools.exec.pathAppend` | `""` | 给 shell 额外追加 PATH |
| `tools.exec.allowedEnvKeys` | `[]` | 显式透传给 shell 子进程的环境变量名列表 |
| `tools.imageGen.enabled` | `false` | 开启内置 `image_gen` |
| `channels.*.allowFrom` | `[]` | 白名单，空数组默认拒绝所有 |

`confirmationMode: "model"` 是默认档位：exec 工具会要求模型为每条命令声明
`requires_confirmation`，缺失时按“需要确认”处理。命令暂停后不会启动任何进程；在同一聊天中输入
`/approve` 可同意当前发送者的下一条待执行命令，输入 `/approve all` 可一次同意当前待处理队列。
这里的 `all` 只消费本次队列，不会永久改成“全部允许”；若要长期免确认，应显式把配置改为 `allow`。
审批提示会显示转义后的完整命令和解析后的工作目录；审批还会严格绑定原 channel、chat、session 和发送者。
待确认项只在当前进程内短期保存，重启后失效。无论选择哪一档，确认都不会绕过危险命令规则、可选
allowlist、SSRF 检查、workspace 边界、超时或 sandbox；真正执行前会再次检查全部安全规则。

### Admin 页面

当前仓库内置了实例级 admin 页面，但默认关闭。必须在启动该 gateway 进程所使用的同一个
`config.json` 里显式开启：

```json
{
  "gateway": {
    "admin": {
      "enabled": true,
      "authKey": "replace-with-a-long-random-key"
    }
  }
}
```

行为规则：

- 页面路径是同一个 gateway 进程下的 `/admin`
- `gateway.admin.enabled=false` 时，`/admin` 直接返回 `404`
- 开启后必须输入 `authKey` 才能进入
- Admin 和聊天页的表单均携带 CSRF 令牌，浏览器的 WebSocket 连接需与页面同源
- 页面默认中文，可切换英文，并且会自动跟随系统亮/暗主题
- 在 admin 配置页保存后，当前实例会立即强制重载支持热更新的运行时配置
- admin 页面处理的是当前实例自己的 `config.json` 和当前运行 workspace 下的 persona 文件
- 多实例下，每个 `--config` 启动的进程都有自己独立的 admin 开关、密钥和 workspace 作用域

内置聊天 WebUI（`gateway.webui.enabled`，默认关闭）：

- 同一个 gateway 进程下的 `/app`，nanobot 风格的**服务端渲染**聊天界面（左侧会话栏 + 流式回复），
  现有 admin 页面折叠为它的"设置"区（`/app/settings`：运行时面板、最近一轮 token 用量、当前 persona
  的记忆层摘要，以及指向各 admin 分区的入口卡片）
- 流式通过 `/app/ws`（aiohttp WebSocket）驱动 `agent.process_direct(on_stream=...)`，复用 WebSocket
  channel 的 `ready`/`delta`/`stream_end` 帧协议
- **与 admin 共用登录态**：必须先开启 `gateway.admin` 并设置 `authKey` 才可访问，没有单独的 WebUI 密钥；
  未登录时跳转到 `/admin/login`
- 输入法选词时，Enter 确认候选词；再次按 Enter 才发送，Shift+Enter 换行。
- 聊天仅限 `webui:*` 会话键，绝不会把消息写进某个真实渠道（如 Telegram）的会话
- PNG、JPEG、GIF、WebP 和 BMP 经 `/app/media/...` 从 `workspace/out` 提供并在气泡内展示，SVG 等其他本地文件以附件下载。刷新后会从
  持久化历史恢复图片/文件以及只有媒体没有文本的消息，同时继续拒绝工作区外路径和非 HTTP(S) URL；聊天区带人格选择器，
  切换时通过 WS 发送 `/persona set <name>`（复用既有命令路由）
- 带实时工作检查点面板（读取会话 `working_checkpoint`），以及语音输入（麦克风 → `/app/transcribe`，
  复用已配置的转写 provider：`channels.transcriptionProvider` + `providers.openai`/`groq` 的 key）。
  转写需要登录，每次上传最多 16 个 multipart 分段，字段内容合计上限为 25 MiB，整个请求体另留 64 KiB 给分隔符和标头
- 清空、删除、分叉和临时会话的“保存副本”都会等待服务端已接受的回复完成。副本包含这次回复；删除成功后旧回复无法重建会话。切换工作区后，原聊天页面须刷新才能继续修改。界面支持回到最新消息和移动端布局。
- 支持断线恢复：按会话把输入草稿保存在浏览器 session storage 中，离线/重连期间禁用发送，使用有界
  指数退避重连，并通过 request-id 回执重新附着到仍在执行的 turn，避免重复提交同一条消息
- 支持仅保存在当前进程内的临时聊天：不写 session JSONL，不进入 Dream/历史归档、共享记忆提交或
  skill 使用统计，也不能绑定定时任务；关闭或 gateway 重启后即消失。需要保留时可显式点击“保存副本”
  转成普通持久会话。工具创建的文件和外部副作用仍是明确的持久操作，不会因关闭临时聊天自动撤销
- WebUI、admin 与浏览器 `/status` 共用 Apple 风格的系统蓝、分层玻璃材质、平台字体与空间层级；桌面
  WebUI 使用圆角窗口内容区、半透明侧栏和浮动输入区，语言控件只显示当前语言，点击后再以下拉菜单选择。
  只有实时消息和 working checkpoint 采用轻量 continuity transition，高频导航不做整页动画。
  hover 仅在精细指针设备启用，同时支持 `prefers-reduced-motion`、`prefers-reduced-transparency`、
  高对比度和清晰的键盘焦点样式
- Chat / Settings / Status 保持即时切换，不对根页面做透明度或缩放过渡；开启 `gateway.status.enabled`
  后 WebUI 与 admin 顶栏显示 Status 入口，同时仍遵守 Status 独立的 Bearer 鉴权
- 主动推送：cron / heartbeat / `message` 工具产生的主动消息会**实时推**进已打开的 WebUI 对话，并落库；
  无客户端连接时也会在下次打开页面时显示。可在 WebUI 对话里让 agent “10 分钟后提醒我”并看到它到点出现。
  实现为 `webui` 伪渠道 + 连接注册表（`WebUIBroadcaster`）+ 单写者双向 `/app/ws`；调度有两种方式：
  在对话里让 agent 排程，或用输入区的“排定提醒”表单（`POST /app/schedule` → `CronService.add_job`）
- 未做（有意分歧）：workspace 切换与 hahobot 单实例单 workspace 模型冲突（改 `agents.defaults.workspace`
  走 admin 配置）
- 全程在现有 aiohttp/Jinja 运行时，不引入独立 SPA（nanobot 的 React 前端仍属有意分歧）

当前 admin 页面支持：

- 可视化编辑并校验 `config.json`，同时保留高级 JSON 兜底编辑器
- `/admin` 和浏览器访问的 `/status` 采用克制、可扫描的深色 dashboard 视觉和统一 motion token，但仍复用当前 hahobot gateway 进程，不额外引入第二套前端运行时
- admin 新增只读的会话页、技能页和 Cron 页，可直接查看当前 runtime workspace 下保存的 session、已加载 skill 和 `cron/jobs.json`
- 可视化编辑 `gateway.status`，用于 Star-Office-UI 一类状态看板访问当前实例的 `GET /status`，也可直接配置 HTTP 主动推送
- 可视化编辑 `agents.defaults.providerPool`，提供按行维护 targets 的列表式界面，支持新增 / 删除 / 排序，以及故障切换 / 轮询策略
- 可视化编辑常用 `providers.*` 配置块，例如 `openrouter`、`openai`、`anthropic`、`deepseek`、`custom`、`ollama`、`vllm`，并按 provider 分组成可折叠卡片，收起时显示安全摘要
- 可视化编辑常见单实例 channel 凭据块，例如 `whatsapp`、`telegram`、`discord`、`feishu`、`dingtalk`、`slack`、`qq`、`matrix`、`weixin`、`wecom`；若某个 channel 已使用 `instances` 多实例结构，这里会只读提示，仍需在高级 JSON 中维护
- Telegram / Discord 单实例卡片同时覆盖常用附加项，例如 `channels.telegram.streamEditInterval`，以及 Discord 的 `streaming`、`readReceiptEmoji`、`workingEmoji`、`workingEmojiDelay`、`proxy`、`proxyUsername`、`proxyPassword`
- 通过反向代理访问 Admin 或 WebUI 时，一并转发 `/admin/assets/`。登录页从这里加载样式，浏览器通过 ETag 校验缓存的 CSS 和 JavaScript。
- admin 微信扫码登录页显示当前状态，通过页面上的轮询操作检查扫码结果，确认后把 token 保存到当前实例的 Weixin 状态文件
- 可视化编辑 `tools.exec`，用于控制 shell 命令执行、三档 `confirmationMode`、超时时间、额外 PATH、`allowedEnvKeys` 和可选 `sandbox`
- 可视化编辑渠道运行时分区和工具提示长度，例如 `channels.sendProgress`、`channels.sendToolHints`、`channels.sendMaxRetries`、`channels.transcriptionProvider`、`agents.defaults.toolHintMaxLength` 和 `channels.voiceReply.*`
- 可视化编辑专门的 `Memorix MCP` 分区，对应 `tools.mcpServers.memorix`
- 可视化编辑 `用户记忆` 分区,对应 `memory.user.backend` 和 `memory.user.sqlite.{topK,maxContextChars,maxFragmentChars}`
- 可视化编辑可热重载的 `Mem0 共享记忆` 分区，对应 `memory.shared.*`，且不会关闭本地用户记忆
- 独立的命令总览页，展示所有聊天 slash 命令、别名和用法
- 每个可视化配置项都带悬浮说明，鼠标移动到字段名即可查看详细解释
- 每个可视化配置项都会直接标注“可热重载”或“需重启”
- 保存后，admin 会把“需重启”字段与当前进程启动时的配置基线比较，列出真正发生变化的字段路径；
  gateway / agent / provider / channel 类变更可直接点击“重启当前 gateway”，而 `api.*` / `a2a.*`
  会单独显示 `hahobot serve --config ...` 命令，避免误重启错误的进程；将字段改回启动值后提示会自动消失。
  网关重启时每个异步关闭步骤各有 5 秒，超时或失败会记日志并继续后续清理，最后替换进程。
- 热重载会展开字符串配置中的环境变量引用。Admin 的表单与原始 JSON 编辑都保留磁盘上的 `${VAR}`，只由环境提供的凭据不会进入表单和保存文件。
- 主配置、Admin 和插件初始化都通过临时文件、fsync 和原子替换保存 `config.json`。POSIX 文件权限上限为 `0600`，保留已有的更严所有者权限
- 编辑当前 runtime workspace 下 persona 的 `SOUL.md`、`USER.md`、可选 `PROFILE.md`、可选 `INSIGHTS.md`、`STYLE.md`、`LORE.md`
- 编辑 persona 的 `VOICE.json`
- 可视化编辑 persona 的 companion scene 字段，例如 `/scene` 的默认参考图、分场景参考图、prompt 覆盖和配文覆盖
- 在 persona 页面里直接生成 `/scene` 预览图，复用当前 runtime 的 imageGen 配置
- 在 persona 页面里把当前 `/scene` 预览直接保存成具名 scene 模板，回写 `scene_prompts` / `scene_captions`
- 编辑 persona 的 `.hahobot/st_manifest.json`
- 在 persona 页面查看 `PROFILE.md` / `INSIGHTS.md` 的 metadata 摘要，包括结构化 `confidence` / `last_verified` 统计和遗留 `(verify)` 标记数量
- 在 persona 页面提供旧版 `USER.md` 迁移预览/执行操作，先显示迁移后 `USER.md` / `PROFILE.md` / `INSIGHTS.md` 的实际内容，再把明显的用户画像内容拆到 `PROFILE.md`，把协作/工作方式提示拆到 `INSIGHTS.md`

启用 `agents.defaults.idleCompactAfterMinutes` 后，gateway 在后台扫描空闲会话文件，每分钟最多一次。

如果你在 admin 页面里改了 `agents.defaults.workspace`，当前 gateway 实例会在保存后立即切换到
新的 runtime workspace。只有表单里明确标注“需重启”的字段，才需要重启当前进程才能生效。
`agents.defaults.providerPool` 也属于需重启项，因为它会改变 provider 路由策略。
Dream 的调度字段 `agents.defaults.dream.intervalH` 和兼容字段 `cron` 在 gateway 重启后生效。
配置热重载后，新一轮 Dream 优先使用 `modelOverride`（兼容旧名 `model`），未设置时跟随聊天模型。
`/dream`、`/dream log` 和 `/dream restore` 都使用当前会话的人格。定时任务逐个人格检查待处理历史，
同一实例的同一人格一次只运行一个 Dream。临时会话可以查看版本，运行 Dream 或恢复版本需要持久会话。

### Star Office UI 状态接口

hahobot 可以额外暴露一个很小的 HTTP 状态接口，方便接入
[`Star-Office-UI`](https://github.com/ringhyacinth/Star-Office-UI) 这类看板。该接口默认关闭，
由同一个 `hahobot gateway` 进程提供。

```json
{
  "gateway": {
    "status": {
      "enabled": true,
      "authKey": "optional-bearer-token",
      "push": {
        "enabled": true,
        "mode": "guest",
        "officeUrl": "https://office.example.com",
        "joinKey": "replace-with-your-join-key",
        "agentName": "hahobot",
        "timeout": 10
      }
    }
  }
}
```

行为规则：

- 路径是当前 gateway 进程下的 `GET /status`
- `gateway.status.enabled=false` 时，`/status` 返回 `404`。只注册状态路由且未绑定工作区时，HTML 状态页仍可显示运行信息，鉴权规则照常生效。
- 如果 `gateway.status.authKey` 非空，请在请求头里带上 `Authorization: Bearer <authKey>`
- 脚本/API 请求会继续返回 JSON，包含 `state`、`detail`、`updatedAt`、`activeRuns` 等稳定字段
- 浏览器访问时会渲染内置状态页，展示 hahobot 是否正常运行、连续运行时间、最近一次处理任务的当前步骤 / 下一步 / 响应摘要、最近活跃 persona 的 `PROFILE.md` / `INSIGHTS.md` memory layer 摘要，以及当前 heartbeat / 模型检测状态
- hahobot 会根据 agent 生命周期自动刷新状态，当前会使用 `idle`、`researching`、`executing`、`syncing`、`writing`、`error` 这些状态值
- `gateway.status.push.mode=guest` 会作为访客 Agent 调用 `join-agent` / `agent-push`，此时必须填写 `joinKey`
- `gateway.status.push.mode=main` 会驱动内置主 Agent 的 `set_state`，此时不需要 `joinKey`

接 `Star-Office-UI` 时，把它本地轮询/推送脚本指向你的 gateway 即可，例如：

```bash
python office-agent-push.py --status-url http://127.0.0.1:18790/status
```

如果你配置了 `gateway.status.authKey`，记得在 Star Office 侧脚本或反向代理里同步附带对应
Bearer Token。

如果你不想轮询 `/status`，也可以直接开启 `gateway.status.push`。开启后，hahobot 会主动向
配置好的 Star-Office-UI 地址推送运行状态；既可以作为访客 Agent 注册，也可以直接驱动主办公室状态。

主 Agent 模式示例：

```json
{
  "gateway": {
    "status": {
      "push": {
        "enabled": true,
        "mode": "main",
        "officeUrl": "http://127.0.0.1:19000",
        "timeout": 10
      }
    }
  }
}
```


### 时区

默认使用 `UTC`。如果希望模型按本地时间理解运行时上下文：

```json
{
  "agents": {
    "defaults": {
      "timezone": "Asia/Shanghai"
    }
  }
}
```

## 多实例

更改 `agents.defaults.workspace` 时，当前实例暂停接收新轮次，等待已进入的请求和相关后台写入完成。Gateway 还会排空已有出站投递，再一起切换会话、工具、cron、渠道和 HTTP 使用的目录。Admin 保存和运行时检测到的配置文件变更共用此流程。成功切换后，旧工作区的待确认命令和手工会话路由失效。通过 CLI 或 SDK 显式指定的工作区在重读配置文件时仍优先。协调范围限于本进程。

可通过不同的 `--config` 和 `--workspace` 同时运行多个 hahobot 实例。
如果只传 `--config`，默认工作空间会跟随该配置文件目录，使用 `<config-dir>/workspace`。
如果配置里设置了 `agents.defaults.workspace`，则以配置值为准；命令行 `--workspace` 仍然最高优先级。

初始化多个实例：

```bash
hahobot onboard --config ~/.hahobot-telegram/config.json --workspace ~/.hahobot-telegram/workspace
hahobot onboard --config ~/.hahobot-discord/config.json --workspace ~/.hahobot-discord/workspace
hahobot onboard --config ~/.hahobot-feishu/config.json --workspace ~/.hahobot-feishu/workspace
```

启动：

```bash
hahobot gateway --config ~/.hahobot-telegram/config.json
hahobot gateway --config ~/.hahobot-discord/config.json
hahobot gateway --config ~/.hahobot-feishu/config.json --port 18792
```

路径解析规则：

| 组件 | 来源 |
|------|------|
| Config | `--config` |
| Workspace | `--workspace`、`agents.defaults.workspace` 或 `<config-dir>/workspace` |
| Cron Jobs | config 所在目录 |
| 媒体 / 运行时状态 | config 所在目录 |

补充：

- `gateway.admin` 也是实例级配置，因为它和当前进程使用的是同一个 `config.json`

适用场景：

- 不同渠道独立运行
- 测试 / 生产隔离
- 不同团队用不同模型或 provider
- 多租户隔离

## CLI 参考

| 命令 | 说明 |
|------|------|
| `hahobot onboard` | 初始化默认配置和工作区 |
| `hahobot onboard --wizard` | 使用交互式向导初始化 |
| `hahobot agent` | 交互式 CLI 对话 |
| `hahobot agent --continue` | 自动恢复最近一次本地 CLI 会话 |
| `hahobot agent --pick-session` | 启动前交互式选择一个最近的本地 CLI 会话 |
| `hahobot agent --multiline` | 开启多行输入模式，`Enter` 换行，`Ctrl+J` 发送 |
| `hahobot agent -m "..."` | 单轮回复直接输出到终端，含 `/stop` 确认；模型调用 `message` 工具时会得到发送未配置提示，仍可返回最终回复 |
| `hahobot agent -w <workspace>` | 指定工作区启动 |
| `hahobot agent -w <workspace> -c <config>` | 指定工作区和配置启动 |
| `hahobot serve` | 启动 OpenAI 兼容 API |
| `hahobot gateway` | 启动网关 |
| `hahobot doctor [--json]` | 只读检查当前实例的配置、工作区、模型路由、渠道与工具准备情况 |
| `hahobot model [--json]` | 查看当前默认模型、provider 解析结果与 provider pool 路由 |
| `hahobot tools [--json]` | 查看 web / exec / imageGen / MCP 当前配置与准备情况 |
| `hahobot sessions list [--json]` | 列出当前 workspace 最近保存的会话，可配合 `hahobot agent --continue` 使用 |
| `hahobot sessions show <key> [--json]` | 查看指定会话的元数据、working checkpoint 和最近消息 |
| `hahobot sessions export <key> [--format md|json] [--output <path>]` | 导出一个已保存会话，默认写到 `workspace/out/sessions/` |
| `hahobot sessions compact <key> [--json]` | 手动对一个已保存会话执行现有的 token consolidation，并持久化更新后的游标 |
| `hahobot memory index rebuild [--json]` | 从 `memory/archive/` 的 JSON 事实来源重建可选 SQLite FTS 归档索引 |
| `hahobot repo status [--json]` | 只读查看当前 workspace 对应 Git 仓库的分支、跟踪状态和改动计数 |
| `hahobot repo diff [--staged] [--name-only] [--json]` | 只读查看当前 workspace 对应 Git 仓库的 tracked diff 摘要 |
| `hahobot review [--staged] [--base <rev>] [--path <path>] [--json]` | 用当前配置的模型只读审查当前 workspace 的 Git diff |
| `hahobot status` | 查看状态 |
| `hahobot companion init [--persona <name>]` | 初始化 companion persona 脚手架 |
| `hahobot companion doctor [--persona <name>]` | 检查 companion 工作流所需配置与资产 |
| `hahobot channels login <channel>` | 交互式登录某个渠道 |
| `hahobot channels status` | 查看渠道状态 |
| `hahobot persona import-st-card <file>` | 导入 SillyTavern 角色卡 |
| `hahobot persona import-st-preset <file> --persona <name>` | 导入 preset 到 persona |
| `hahobot persona import-st-worldinfo <file> --persona <name>` | 导入 world info 到 persona |
| `hahobot provider login openai-codex` | Codex OAuth 登录 |
| `hahobot provider login github-copilot` | GitHub Copilot OAuth 登录 |

在 `hahobot agent` 的本地交互模式里，还支持一组不会发给模型的本地命令：

- `/session current`
- `/session list`
- `/session show [key]`
- `/session export [key]`
- `/session use <key>`
- `/session new [name]`
- `/repo status`
- `/repo diff`
- `/repo diff staged`
- `/review`
- `/review staged`
- `/compact`
- `/compact [key]`

同一组 `/session ...`、`/repo ...`、`/review ...`、`/compact ...` 现在也可以直接在 gateway
承载的聊天里使用。其中 gateway 下的 `/session use <key>` 和 `/session new [name]` 只影响当前
聊天的会话路由；如果要切回原始 session key，可用 `/session use default`。

交互式 CLI 输入还会为 slash 命令提供补全，覆盖内置命令、常见子命令，以及当前
workspace 里的 persona、scene 名称，以及内置 `/update` 与本地 `/session ...`、`/repo ...`、`/review ...`、`/compact` 候选。
交互式输入和历史文件写入会在进入消息总线前清理异常 Unicode surrogate 码点，同时保留合法
emoji 和其他 Unicode 文本；provider 边界仍会对恢复会话和工具生成的嵌套内容再次递归清理。

其中 `/repo diff` 只看 tracked changes；如果还想确认 untracked 文件数量，用 `/repo status`。
`/review` 则会把当前 diff 交给已配置模型做 findings-first 的代码审查，不会直接改动仓库文件。
`/compact` 直接复用现有自动 token consolidation 逻辑，不会额外引入第二套 memory 流程。
`/update` 现在支持三种子命令：

- `/update`：对当前 Git checkout 执行 fast-forward 同步、运行 `uv sync --locked --all-extras`，
  如果当前启用了 WhatsApp 还会刷新本地 bridge，并在成功后自动重启
- `/update check`：只做体检，不实际修改仓库或重启
- `/update force`：跳过“工作树必须干净”的前置拒绝，再继续默认更新流程
- `/update bridge`：只刷新本地 WhatsApp bridge 并重启

默认 `/update` 仍然会在工作树不干净或当前分支没有 upstream 时直接拒绝执行。
Gateway 内的聊天 `/restart`、更新成功后的重启和 Admin 重启按钮共用同一套关闭流程。首次受理的重启决定完成通知的去向。聊天触发时会给已入队的出站投递最多 5 秒收尾。已保存的 WebUI 会话重连后可在原工作区历史里读取完成通知。
交互式 CLI 会清理自身资源、恢复终端后再重启。Python SDK、独立 HTTP/A2A 服务和一次性 CLI 由宿主管理进程与更新，在这些入口仍可执行 `/update check`。

执行 `/restart` 或 `/update` 成功重启后，新进程会先等待原渠道恢复连接，再发送“重启完成”通知；
启动窗口内的瞬时发送失败会继续重试，不会再因为渠道刚启动但 transport 尚未就绪而静默丢失确认消息。
内置 WebSocket server 当前仍使用进程内连接 ID；客户端在进程替换后重连会获得新 ID，因此旧的完成通知
暂时无法自动迁移到新连接，只会诚实地重试到启动 deadline，而不会误报为已送达。

### Persona 资产

当前仓库支持把 SillyTavern 资产导入到 `<workspace>/personas/<name>/`，而不是使用全局 `~/.hahobot/sillytavern`。

导入角色卡：

```bash
hahobot persona import-st-card /path/to/aria.json -w <workspace>
```

导入 preset：

```bash
hahobot persona import-st-preset /path/to/preset.json --persona Aria -w <workspace>
```

导入 world info：

```bash
hahobot persona import-st-worldinfo /path/to/worldinfo.json --persona Aria -w <workspace>
```

导入完角色、语音和参考图后，可以先跑一遍只读诊断：

```bash
hahobot doctor
hahobot model
hahobot tools
hahobot sessions list
hahobot companion init --persona Aria
hahobot companion init --persona Aria --reference-image ./aria.png
hahobot companion doctor --persona Aria
hahobot companion doctor --persona Aria --json
```

聊天里也有一组偏 NanoMate 风格的 companion 快捷命令：

```text
/stchar list
/stchar show Aria
/stchar load Aria
/preset
/preset show Aria
/scene list
/scene daily
/scene comfort
/scene date
/scene rainy_walk
/scene generate 雨天书店一起避雨
```

其中 `/scene` 会直接调用内置 `image_gen` 工具返回图片；如果当前 persona 配了参考图，
会优先复用对应 reference image 来保持角色外观一致。manifest 里额外定义的自定义 scene 名
也可以直接用 `/scene <name>` 调用。

如果你想让某个 persona 的 `/scene daily`、`/scene comfort`、`/scene date` 更贴近它自己的世界观，
可以直接在 `.hahobot/st_manifest.json` 里补 `scene_prompts`，也可以用 `scene_captions` 覆盖默认配文。
admin 的 persona 页面也可以直接生成 `/scene` 预览，并把当前预览一键保存回
`.hahobot/st_manifest.json` 作为具名 scene 模板。

生成的典型目录结构：

```text
personas/Aria/
  SOUL.md
  USER.md
  PROFILE.md  # optional
  INSIGHTS.md # optional
  STYLE.md
  LORE.md
  memory/
  .hahobot/
```

manifest 中可声明：

- `response_filter_tags`
- `reference_image`
- `reference_images`

其中可选的 `PROFILE.md` 用来保存长期用户画像，例如稳定偏好、习惯和协作模式；它和 `USER.md` 不同，`USER.md` 仍然用于描述 persona 对用户的关系定位和互动边界。可选的 `INSIGHTS.md` 则用于沉淀长期协作洞察，例如被验证有效的工作方式、策略启发和反复出现的坑点。

在记忆卫生上，`USER.md` 应继续只放关系定位；`PROFILE.md` 放稳定用户事实；`INSIGHTS.md`
放被验证有效的协作规律。若某条记忆还不完全确定，优先保留一条带结构化 metadata 的规范条目，
例如 `<!-- hahobot-meta: confidence=low -->`；若当前批次明确重新确认了某条事实或规律，则补
上 `last_verified=YYYY-MM-DD`。旧的 `(verify)` 标记仍然兼容，但新写入或被修改的条目应优先
使用结构化 metadata，而不是自由文本后缀。这两个可选文件默认不会在新 workspace 中预置，需要时再创建即可。聊天 `/status` 和浏览器访问的 `/status` 页面会沿用同一套术语，显示当前或最近活跃 persona 的 `PROFILE.md` / `INSIGHTS.md` 摘要。

### 聊天内斜杠命令

未知或拼错的斜杠命令会在本地直接拒绝，并按当前会话语言提示最接近的已注册命令；它们不会再落入
模型对话。例如 `/persna` 会建议 `/persona`。

| 命令 | 说明 |
|------|------|
| `/new` | 开新会话 |
| `/lang current` | 查看当前命令语言 |
| `/lang list` | 查看可用语言 |
| `/lang set <en\|zh>` | 切换命令语言 |
| `/persona current` | 查看当前 persona |
| `/persona list` | 列出 persona |
| `/persona set <name>` | 切换 persona |
| `/stchar list` | 以 NanoMate 风格列出可用角色 |
| `/stchar show <name>` | 查看某个角色的资产摘要 |
| `/stchar load <name>` | 将该角色载入当前会话 |
| `/preset` | 查看当前 persona 的 preset 资产 |
| `/preset show [persona]` | 查看指定 persona 的 preset 资产 |
| `/scene list` | 查看当前 persona 可用的内置与自定义场景 |
| `/scene daily` | 直接生成日常陪伴场景图 |
| `/scene comfort` | 直接生成安慰陪伴场景图 |
| `/scene date` | 直接生成约会场景图 |
| `/scene <custom_scene>` | 生成 persona manifest 里定义的自定义场景图 |
| `/scene generate <brief>` | 按自定义描述生成陪伴场景图 |
| `/skill search <query>` | 搜索公共技能 |
| `/skill install <slug>` | 安装 workspace 技能 |
| `/skill uninstall <slug>` | 卸载 workspace 技能 |
| `/skill list` | 查看技能 |
| `/skill update` | 更新技能 |
| `/skill derive <name> [brief] [--force]` | 从当前会话生成或显式覆盖本地 skill 草稿 |
| `/skill supersede <newer> <older> [more...]` | 为新的 workspace skill 声明替代哪些旧 skill |
| `/skill supersede remove <newer> <older> [more...]` | 从 supersedes 里移除指定旧 skill |
| `/skill supersede clear <newer>` | 清空某个 workspace skill 的 supersedes |
| `/skill lint` | 检查本地 skill 的 supersedes 和重叠问题 |
| `/mcp [list]` | 查看 MCP 服务和工具 |
| `/stop` | 停止当前任务 |
| `/restart` | 重启进程 |
| `/update` | 同步仓库、更新依赖/bridge 并重启 |
| `/update check` | 只检查当前是否可更新 |
| `/update force` | 跳过工作树干净检查后继续更新 |
| `/update bridge` | 只刷新 WhatsApp bridge 并重启 |
| `/status` | 查看运行状态 |
| `/help` | 查看帮助 |

## 外部 Hook Bridge

如果你已经有现成的 shell / Python 自动化，不想自己实现一个 Python `AgentHook`，现在可以直接把
生命周期事件桥接到外部命令：

```python
import asyncio

from hahobot import ExternalHookBridge, Hahobot


async def main() -> None:
    hook = ExternalHookBridge(
        ["python", "scripts/audit_hook.py"],
        events=["before_iteration", "before_execute_tools", "after_iteration"],
    )
    async with Hahobot.from_config() as bot:
        result = await bot.run("总结一下这个仓库", hooks=[hook])
        print(result.content)


asyncio.run(main())
```

异步上下文会确定性关闭 MCP 连接和共享记忆重试 worker；如果手动管理生命周期，请在丢弃 SDK
实例前调用 `await bot.close()`。

外部命令会从 stdin 收到一个 JSON 对象，包含 `schema_version`、`event` 和 `context`。默认不会强制
开启 streaming；只有你显式把 `on_stream` 或 `on_stream_end` 放进 `events` 时，bridge 才会要求
逐段流式事件。

如果你想把外部命令当成策略门禁，可以在 `before_iteration` 或 `before_execute_tools` 阶段返回
`{"continue": false, "message": "..."}`，或者直接用退出码 `2` 明确阻断。其他非零退出码默认是
fail-open，只会记日志；如果你希望外部命令失败时直接让任务失败，可以改用 `fail_open=False`。

## OpenAI 兼容 API

独立运行 `hahobot serve` 时，回复通过 HTTP 或 A2A 返回，工具进度不会占用渠道出站队列。
Python SDK 可用 `bot.run(..., on_progress=...)` 订阅单次调用的进度，用
`Hahobot.from_config(on_outbound=...)` 接收主动消息。未配置接收器时，`message` 工具会返回发送未配置的错误，
本轮仍可直接返回最终回复。[SDK 示例](docs/PYTHON_SDK.md)

hahobot 可以暴露一个最小化的 OpenAI 兼容接口，方便本地集成：

```bash
pip install -e ".[api]"
hahobot serve
```

默认绑定地址为 `127.0.0.1:8900`，本地使用时无需鉴权。设置 `api.authKey` 后，除
`/health` 探针外的每个请求都必须携带 `Authorization: Bearer <authKey>`。当绑定到通配地址
（`api.host` = `0.0.0.0` 或 `::`）时**必须**设置 `api.authKey`，否则 `hahobot serve`
会拒绝启动，以避免把可被网络访问的接口暴露成无鉴权状态。

### 行为约束

- 默认会话为 `api:default`。可通过 `session_id` 指定独立会话，接受 1–128 个 ASCII 字母、数字、下划线、连字符或点，首字符不能是点。
- 每个 HTTP 请求执行一轮。空答复返回兜底文本，用量取自本轮。
- 单消息输入：每次请求必须只包含一条 `user` 消息
- 固定模型：可以省略 `model`，或者传入 `/v1/models` 返回的同一个模型名
- 支持 `application/json` 和 `multipart/form-data`
- content array 里可以带内嵌 base64 / data URL 文件块，也可以直接走 multipart 上传文件
- 文本型附件会提取进提示词；二进制 / 图片附件在 direct API 路径上会降级成稳定占位说明
- JSON `stream` 只接受布尔值或 `null`：`false` / `null` 走非流式路径，`true` 当前不支持

如果走 `multipart/form-data`，请继续用 `messages` 字段传 JSON 字符串，再把一个或多个文件和它一起上传。

### 接口

- `GET /health`
- `GET /v1/models`
- `POST /v1/chat/completions`

启用 `a2a.enabled` 后，`POST /a2a` 支持同一 `contextId` 串行处理。
`message/send` 默认等待完成，传入 `params.configuration.blocking=false` 可立即取得任务 ID。
`message/stream` 的首个 SSE 事件也包含 ID，可在生成期间调用 `tasks/get` 或 `tasks/cancel`。
最后一段产物标记 `lastChunk=true`，随后发送终态。查询传 `historyLength=0` 时返回空历史。

### curl 示例

```bash
curl http://127.0.0.1:8900/v1/chat/completions \
  -H "Content-Type: application/json" \
  -d '{
    "messages": [
      {
        "role": "user",
        "content": "hi"
      }
    ]
  }'
```

### Python（`requests`）

```python
import requests

resp = requests.post(
    "http://127.0.0.1:8900/v1/chat/completions",
    json={"messages": [{"role": "user", "content": "hi"}]},
    timeout=120,
)
resp.raise_for_status()
print(resp.json()["choices"][0]["message"]["content"])
```

### Python（`openai`）

```python
from openai import OpenAI

client = OpenAI(
    base_url="http://127.0.0.1:8900/v1",
    api_key="dummy",
)

resp = client.chat.completions.create(
    model="MiniMax-M2.7",
    messages=[{"role": "user", "content": "hi"}],
)
print(resp.choices[0].message.content)
```

## 周期任务

`HEARTBEAT.md` 用来描述周期性任务。agent 也可以自己维护它，例如让它“添加一个周期任务”，它会直接更新 `HEARTBEAT.md`。

运行中的 workspace 级 cron service 现在也会周期性重新读取自己的 `cron/jobs.json`。这意味着即使当前调度器手里只有很远之后才触发的任务，另一个进程后面新增的更早任务也能被及时发现，不需要重启 gateway。每次修改都会在跨进程锁内完成完整的最新读取—修改—写回，并通过原子替换提交，因此并行 gateway/CLI 不会互相覆盖任务；到期或手动执行还会先持久化带 token 的认领，避免两个调度器并发执行同一个实时任务。异步调度会固定提交时的 workspace，并在专用存储工作池中完成锁等待与 fsync；定时器重挂只替换等待中的 sleeper，不会取消已经开始产生外部副作用的任务。损坏的 store 会拒绝写回而保留原文件；原子替换开始前的取消不会提交，替换一旦开始则由成功提交结果胜出；workspace 重绑定会先排空旧 workspace 的自动调度 tick，再发布新 store。崩溃或网络结果不明确时仍采用 at-least-once 交付语义，claim 保证的是不同时并发执行，而不是承诺所有边界都绝不重放。

通过聊天中的 cron 工具或 WebUI 提醒表单创建任务时，会保存来源会话、当时的人格、语言、受众，以及渠道实例、收件人和可用的话题信息。重启或切换人格后，任务仍在独立的 `cron:<id>` 会话中使用原人格执行，文字和媒体回到绑定的会话。已删除的绑定人格会令任务报错。旧 `jobs.json` 中没有来源绑定的任务沿用原有行为。WebUI 在实时推送和刷新历史中都显示主动消息的来源人格。切换人格后，旧角色的提醒仍可回看，原始归档保留；它不会作为新角色的发言进入模型上下文或私有记忆提炼。

每次 Heartbeat 先选定一个可投递的私聊，再用同一个目标和人格完成决策、执行和通知，期间有其他聊天活跃也不会改投。优先读取 `personas/<name>/HEARTBEAT.md`，缺失时继承工作区根文件；人格文件存在但为空时跳过本次检查。没有合适的外部目的地时，仅在本地 CLI 上下文执行。需要通知群聊时，可从该群明确创建 cron 提醒。

新增或启用 cron 表达式前会校验未来是否存在执行日期：2 月 29 日有效，2 月 31 日会被拒绝。旧的无效计划仍可查看、禁用和修复。导入 `jobs.json` 时，旧格式的 `"false"` 和 `"0"` 均按假值解析。

新增 cron 任务时必须且只能提供一种时间形式：正数 `every_seconds`、非空 `cron_expr` 或未来的
一次性 `at` 时间；冲突字段和已经过去的时间会在写入前被拒绝。若夏令时切换跳过了指定的本地时间，请另选有效时间；
遇到重复的小时，用明确的 UTC 偏移指定其中一次。gateway 重启会保留一个周期内尚未到期的触发时间。
一次性任务在回调执行期间改期，旧回调结束时会保留新安排。

如果需要调节这个轮询上限，可以配置：

```json
{
  "gateway": {
    "cron": {
      "maxSleepMs": 300000
    }
  }
}
```

前提：

- `hahobot gateway` 正在运行
- 你至少和 bot 对话过一次，系统知道要把结果发往哪个渠道

## Docker

仓库已经提供：

- `Dockerfile`
- `docker-compose.yml`

`docker-compose` 快速开始：

```bash
docker compose run --rm hahobot-cli onboard
vim ~/.hahobot/config.json
docker compose up -d hahobot-gateway
```

常用命令：

```bash
docker compose run --rm hahobot-cli agent -m "Hello!"
docker compose logs -f hahobot-gateway
docker compose down
```

直接使用 `docker`：

```bash
docker build -t hahobot .
docker run -v ~/.hahobot:/home/hahobot/.hahobot --rm hahobot onboard
docker run -v ~/.hahobot:/home/hahobot/.hahobot -p 18790:18790 hahobot gateway
docker run -v ~/.hahobot:/home/hahobot/.hahobot --rm hahobot agent -m "Hello!"
```

默认服务移除全部 Linux capabilities。镜像使用 `uv.lock` 安装依赖，包含 API 及 Discord、飞书、钉钉、QQ、Mochat SDK。
如果网关配置了 `tools.exec.sandbox=bwrap`，使用仅对网关生效的权限覆盖文件启动：

```bash
docker compose -f docker-compose.yml -f docker-compose.bwrap.yml up -d hahobot-gateway
```

补充说明：

- `-v ~/.hahobot:/home/hahobot/.hahobot` 用于把宿主机配置和工作区挂进容器
- 如果要跑 WhatsApp，多实例通常还需要多个 bridge 进程
- 如果走代理，记得把代理环境变量传进容器或 bridge 进程

## Linux 服务

可以把网关作为 systemd 用户服务启动。

先找可执行文件：

```bash
which hahobot
```

创建 `~/.config/systemd/user/hahobot-gateway.service`：

```ini
[Unit]
Description=Hahobot Gateway
After=network.target

[Service]
Type=simple
ExecStart=%h/.local/bin/hahobot gateway
Restart=always
RestartSec=10
NoNewPrivileges=yes
ProtectSystem=strict
ReadWritePaths=%h

[Install]
WantedBy=default.target
```

启用：

```bash
systemctl --user daemon-reload
systemctl --user enable --now hahobot-gateway
```

常用操作：

```bash
systemctl --user status hahobot-gateway
systemctl --user restart hahobot-gateway
journalctl --user -u hahobot-gateway -f
```

如果希望退出登录后服务仍然运行：

```bash
loginctl enable-linger $USER
```

## 上游同步台账

[`UPSTREAM_PARITY.md`](./UPSTREAM_PARITY.md) 是当前本地 fork 的精简上游同步台账。

以后手工同步 `HKUDS/nanobot` 时，优先看这里：它会记录哪些能力已经本地对齐、哪些是明确的本地分叉，
以及下次同步时还需要重点复核哪些区域。各上游的详细映射和完整日期审计记录位于
[`docs/upstream-parity/`](./docs/upstream-parity/)，避免日常上下文重复载入整段历史。

## 项目结构

```text
hahobot/
├── agent/          核心 agent 逻辑
│   ├── loop.py
│   ├── context.py
│   ├── memory.py
│   ├── skills.py
│   ├── subagent.py
│   └── tools/
├── skills/         内置技能
├── channels/       聊天渠道适配
├── bus/            消息路由
├── cron/           定时任务
├── heartbeat/      主动唤醒
├── providers/      模型与语音 provider
├── session/        会话管理
├── config/         配置模型与解析
└── cli/            CLI 命令
bridge/             WhatsApp Node.js bridge
tests/              测试
```

## 贡献与路线图

欢迎提 PR。这个项目的一个重要特点就是代码量小、结构清晰、方便继续演进。

分支策略：

| 分支 | 用途 |
|------|------|
| `main` | 稳定版本，修复 bug 与小幅增强 |
| `nightly` | 实验性功能与潜在破坏性改动 |

路线图方向：

- 多模态能力继续增强
- 长期记忆持续优化
- 多步推理与反思能力
- 更多外部集成
- 自我改进与反馈闭环

## 中文文档说明

这份 `README_ZH.md` 是面向当前工作仓库的完整中文整理版，重点保证这些内容是准确同步的：

- persona / SillyTavern 资产导入
- persona 参考图与 `image_gen`
- `channels.voiceReply` 的 `openai` / `edge` / `sovits`
- `VOICE.json` 自定义声线
- 陪伴技能与翻译技能
- WhatsApp 本地 bridge 代理支持

如果你需要逐段对照的原始英文说明、完整细节或最新补充，请直接查看：

- [README.md](./README.md)
