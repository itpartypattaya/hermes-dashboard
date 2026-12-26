# Hermes Agent Dashboard

[English](README.md) · [Русский](README.ru.md) · **简体中文**

[![Hermes Agent: Dashboard](https://img.shields.io/badge/Hermes%20Agent-Dashboard-purple)](https://github.com/NousResearch/hermes-agent)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue)](LICENSE)
[![Tests](https://github.com/itpartypattaya/hermes-agent-dashboard/actions/workflows/tests.yml/badge.svg?branch=main)](https://github.com/itpartypattaya/hermes-agent-dashboard/actions/workflows/tests.yml)
[![Release](https://img.shields.io/github/v/release/itpartypattaya/hermes-agent-dashboard)](https://github.com/itpartypattaya/hermes-agent-dashboard/releases/latest)

为 [Hermes Agent](https://github.com/NousResearch/hermes-agent) 打造的**静态系统仪表盘**：主机实时状态、安全看门狗、
模型路由、带有**真实成本**的 API 用量、记忆健康度、cron 开销以及能力地图。全部渲染成自包含的 HTML 页面，
可以在 Hermes 内查看，也可以放在你自己的 Web 服务器上。

所有数据都来自智能体自身的遥测：`state.db`、`memory_store.db`、`cron/jobs.json`、`config.yaml`、systemd、git。
**没有任何手工填写的内容：无法自动采集的数字，就不会出现在页面上。**

有两种安装方式：

* **[装进 Hermes](#作为-hermes-插件)**，作为插件：页面在 Hermes Desktop 和 Webapp 中打开，语言和主题跟随 Hermes。不需要自己的 Web 服务器、cron
  和密码。
* **[放在自己的 Web 服务器上](#在自己的-web-服务器上)**：由 cron 构建页面，任何浏览器（包括手机）都能打开，并带有设置页面。

页面支持九种语言：英语、俄语、简体中文、繁体中文、日语、德语、法语、西班牙语和阿拉伯语（从右到左）。[如何选择语言](#语言)。

`MIT` · `Python ≥ 3.9` · 仅用标准库 · 无需编译，页面不含框架 · 打开页面时只会请求网络字体（`views.web_fonts: false` 可将其一并去掉）

![总览：先是需要关注的事项，然后是服务器和智能体的状态](docs/screenshots/overview.zh.webp)

> 仪表盘有中文界面，本页的截图就取自中文界面。文中的界面名称先写英文，括号里是中文界面上的名称。

---

## 安装之前先看看

```bash
git clone https://github.com/itpartypattaya/hermes-agent-dashboard
cd hermes-agent-dashboard
python tools/make_demo.py /tmp/demo      # 虚构一个智能体：五个月的假遥测数据
xdg-open /tmp/demo/index.zh.html         # 或者：open /tmp/demo/index.zh.html
```

`make_demo.py` 会创建一个一次性的 `HERMES_HOME`（会话、聊天、cron 任务、记忆文件、账单导出），并在其上运行正常的构建，
所以演示走的代码与生产环境完全相同。其中没有任何真实内容，唯一的例外是主机卡片：磁盘、内存和负载取自执行构建的那台机器
（在非 Linux 系统上，大多显示 `—`）。

## 截图

所有图片展示的都是演示智能体；人名、聊天和金额均为虚构。

| Cost（成本）：可以改什么、主模型 | Memory map（记忆地图）：什么与什么相关联 |
|---|---|
| [![Cost 视图，深色主题](docs/screenshots/cost.zh.webp)](docs/screenshots/cost.zh.webp) | [![记忆地图，关联图](docs/screenshots/memory-map.zh.webp)](docs/screenshots/memory-map.zh.webp) |
| **Automation（自动化）：所有 cron 任务的一天** | **Capability map（能力地图）：智能体会做什么** |
| [![Automation 视图](docs/screenshots/automation.zh.webp)](docs/screenshots/automation.zh.webp) | [![能力地图，深色主题](docs/screenshots/capability-map.zh.webp)](docs/screenshots/capability-map.zh.webp) |

**同样的页面在 Hermes 内**，沿用 Hermes 的外观（图中为英文界面）：

| Overview（总览） | Cost（成本） |
|---|---|
| [![Hermes 内的总览](plugin/screenshots/overview.webp)](plugin/screenshots/overview.webp) | [![Hermes 内的成本页，深色主题](plugin/screenshots/cost.webp)](plugin/screenshots/cost.webp) |

每个标签页的截图：[plugin/README.md](plugin/README.md)。

<details>
<summary>手机上的样子</summary>

<img src="docs/screenshots/phone.zh.webp" width="320" alt="手机上的总览，深色主题">

</details>

## 工作原理

这里讲的是 Web 服务器上的安装。在 Hermes 内，打开页面时会运行同样的构建，由 Hermes 显示页面：不需要 cron、Web 服务器和设置页面。

```mermaid
flowchart LR
    settings["<b>设置页面</b><br>127.0.0.1:8648"]
    conf["<b>你的配置</b><br>dashboard.json<br>budgets.env"]
    agent[("<b>智能体目录</b><br>state.db, memory_store.db<br>cron/, config.yaml, 日志")]
    host["<b>主机</b><br>systemd, /proc<br>crontab, git"]
    bill["<b>服务商</b><br>Cost API 或 CSV<br>订阅配额"]
    cron(["cron"])
    build["<b>build</b><br>采集<br>计算<br>绘制"]
    pages["<b>静态 HTML</b><br>每种语言一套"]
    you(["你"])

    settings -- "保存" --> conf --> build
    agent -- "只读" --> build
    host --> build
    bill --> build
    cron -- "每 30 分钟" --> build
    build --> pages -- "TLS + 密码" --> you
```

1. **由 cron 启动构建。** 它是一个短小的程序，而不是常驻服务：通常几秒钟就运行完并退出。
2. **构建读取已有的数据。** 智能体的数据库以只读方式打开；不会向智能体发出任何请求，它也不知道仪表盘的存在。
   如果你配置了采集器，它们会获取账单和配额，并把最近一次的结果保存在 `cache/` 中。
3. **每张卡片独立计算。** 某一张出错时，页面照常生成，只是少了这张卡片，原因会写入日志。
4. **产物是普通的 HTML 文件。** 每个文件都是整体替换，所以没有人会看到半张页面。任何 Web 服务器都能提供这些文件；
   密码保护由它负责。
5. **唯一持续运行的部分是设置页面**，而且它是可选的：它能做的一切，都可以通过编辑服务器上的文件来完成。

仪表盘只写入自己的文件：页面、`cache/`、用于周环比的历史记录、配额历史、用量历史，以及自己的配置。

## 页面内容

| 视图 | 内容 |
|---|---|
| **Overview**（总览） | 最先是 **Needs attention**（需要关注）：最多五行，说明发生了什么、多久以前、去哪里查看，哪些已检查且正常、哪些内容未能检查，以及页面的新旧程度；然后是 Gateway、运行时长、负载、磁盘、内存，带周环比的会话数与回退指标，标出*当前*生效环节的路由链，精选事件流，安全卡片（扫描器故障放行（fail-open）次数、看门狗状态、规则文件日期、evals 数量） |
| **Cost**（成本） | 最先是 **What to change**（可以改什么）：按简单规则得出最多三条结论，每条都附数字和具体做法，直至设置名称；随后按你选择的 **7 天、30 天或全部时间**显示：主模型卡片（每周预算条、缓存命中率、推理占比、会话来源），实时订阅配额及其**预测**（按当前速度能否撑到重置），**密钥与余额**，每个**付费**服务商一张卡片，金额分三个可信层级，免费额度，OAuth 连接器，辅助服务商；**按模型统计的支出**，与各卡片总和一致；**后台任务**（聊天标题、图片、压缩等）：每项花费多少、由哪个设置决定所用模型；随后是分析：费用与节省、路由健康度、每日 token，时段较长时按周显示（不含缓存，带刻度）、活跃度、常用工具、各聊天的请求数。以下卡片有自己的时段：失败、触及上限或最昂贵的**回答**（30 天）；按天显示的**反复失败的工具**（14 天）；**全年每日活动**：模型每天回应了多少请求；**每次请求都带着什么**（在你说第一个字之前）：智能体的性格、项目规则、笔记、技能、工具说明；**一直没用到的技能**（60 天） |
| **Memory**（记忆） | 持久事实（存储了多少、智能体还能回忆起多少）及其增长，**等待你批准**的记忆和技能修改（只显示数量和等待时间，绝不显示文本），有上限的文件与其限额的对比，记忆工具调用，消息总数；**Holographic 运行情况**：7 天和 30 天内新增、修改、遗忘了什么，记忆被使用的频率；**Dreaming 运行情况**：最近几晚运行得如何，哪些问题等你回答；**智能体看得到自己的规则吗**：SOUL.md、AGENTS.md / CLAUDE.md 和笔记是完整送达模型，还是被截断或隐藏；以及该智能体实际拥有的记忆的流水线示意图 |
| **Memory map**（记忆地图） | *默认关闭*（`views.memory_map`）；在 Hermes 内它会[自动出现](#在-hermes-内)；风险见[记忆地图](#记忆地图)。展示智能体实际记住的内容，来自 holographic 插件的只读导出：按月份以普通句子列出事实本身，最近一条新事实的时间，以及搜索已经找不到的内容；关联图；每个名字和每条事实一张卡片（来源、用文字表述的可信度、版本）；需要你处理的事项，引用双方原文并给出回复方式；最近一周，以及已遗忘和已关闭的内容（被遗忘的事实只剩编号和日期） |
| **Automation**（自动化） | 所有 cron 任务（智能体 cron + 系统 crontab）的一日时间轴，空运行节省，按计费方式分组的任务，每个任务的 token 用量，**运行历史**：每个任务按天显示，以及失败、跳过和未送达的运行 |
| **Config**（配置） | 实时配置对照：引擎默认值 ↔ 生效的 `config.yaml` ↔ git 中的基准引用，带 **drift**（漂移）列和人工撰写的说明。在 Hermes 内：按主题列出 `config.yaml` 中的设置，可以搜索，不显示密钥、id 和文本 |
| **Capability map**（能力地图） | 独立页面：按 Hermes 自身的规则说明智能体会做什么。MCP 连接器、渠道、插件、模型、语音、记忆、网络访问和技能都有标记：**正常工作**（最近 30 天内用过）、**已开启**、**已关闭**（以及由哪项设置关闭）、**不完整**（以及缺少什么）、**未安装**，或在取决于密钥时标为**无法判断**，因为存放密钥的文件不会被打开 |
| **Settings**（设置） | 采用同一设计体系的独立页面：每项设置一个字段，逐项编辑预算文件，上传账单 CSV，立即重建，查看构建日志 |

支持深色/浅色主题切换、打印友好（`@media print` 会展开所有视图）、手机端标签栏，使用 Google Fonts（Unbounded / Onest /
JetBrains Mono）。浏览器标签页图标默认使用 `assets/favicon.ico` 中的 Hermes Agent 标志（MIT，© Nous Research，见
`assets/NOTICE`）；可将 `agent.favicon` 指向你自己的文件，或设为 `""` 以不显示图标。图标以 `data:` URI 内嵌，因此从不同路径提供的
静态页面和设置服务器会显示同一图标，且无需额外请求。

## 内置的诚实原则

这是本仪表盘的立场，决定了各项数字的含义。

* **会话指的是调用过模型的会话。** 群聊会为每个观察到的话题创建会话，但模型调用次数为零；这些会话单独列为 “no answer”
  （无回复），绝不算作活跃度。（在一个真实的安装中，它们占会话总数的四分之一。）
* **付费还是免费，由 `billing_provider` *加上*对模型的正向匹配决定。** 同一个服务商 id 可能既有付费通道又有免费密钥，而旧的
  cron 回退会把主模型名留在其他服务商名下。反向规则（“除免费模型以外的一切”）会凭空造出从未花过的钱。
* **被迫回退是指备用模型在聊天软件或定时任务中作答**，而没有人选择过这个模型。从 CLI、桌面应用或 API 发起的运行，以及自带模型的任务，是有意为之，
  不是事故。可以在 `providers.fallback_sources` 中自行列出来源；如果备用模型是在 `dashboard.json` 中手动列出的，则只计入付费的。
* **金额会标明其来源层级：** 优先使用账单导出或 Cost API 的真实美元金额，*但仅限于数据仍覆盖该时间窗口时*；否则使用核心的估算
  （`estimated_cost_usd`）；再否则使用单价 × token。数据的时效在构建页面时计算，而不是取自缓存，因此停止运行的采集器无法让旧金额看起来是新的。
* **钱算在实际作答的模型上，而不是聊天开始时的模型上。** token、成本和回退取自 `session_model_usage`，Hermes 在其中按服务商记录每次
  调用；仅看 `sessions` 会掩盖聊天中途的切换。辅助调用（标题、图片）同样计费，但不算回退。Hermes 对每个聊天和模型只保留一个累计值，
  不按天拆分：回退计入最近一次发生的日期，而 token 和金额计入该聊天首次使用该模型的日期。
* **“无法检查”不等于“一切正常”。** 缺失或损坏的文件会在区块中点名，且区块不会变绿。
* **没人收到的结果是问题；有人主动停止的运行不是。** `delivery_failed`、滞留的 `delivery_queued` 和未发出的提醒会计入；`cancelled`
  和仍在进行中的发送不计入。
* **运行历史覆盖 Hermes 保留的范围：** 所有任务最近 1000 次已结束的运行，因此页面显示的是该时段的真实起点，而不是“7 天”。
* **“正常”必须是最近的。** 落后于自身计划的 cron 任务或看门狗会显示为逾期；超过三小时的配额快照会被标为旧快照。
* **来自日志的指标显示日志的真实时间范围**，而不是笼统的“30 天”。
* **时段会写明数据从哪天开始。** 只运行了十二天的智能体显示“30 天 自 12-14 起”，而不是一个安静的月份。“全部时间”始终带有日期；
  只有设置了订阅开始日期，订阅才会计入其中。
* **没有检测手段，就没有指标。** 无人测量的东西不会出现，而不是永远显示为零。
* **没有手工填写的数字。** 手工填写的余额会在页面上悄悄过时，所以引擎根本不提供填写的地方。

## 安装

### 作为 Hermes 插件

需要 Hermes 1.1.0 或更高版本。在智能体所在机器的终端中运行：

```bash
repo=https://github.com/itpartypattaya/hermes-agent-dashboard
hermes plugins install $repo --ref "$(git ls-remote $repo catalog | cut -f1)" --enable
```

在 PowerShell 中：

```powershell
$repo = "https://github.com/itpartypattaya/hermes-agent-dashboard"
hermes plugins install $repo --ref (git ls-remote $repo catalog).Split("`t")[0] --enable
```

该插件尚未收录在 Hermes 的插件目录中。它位于 `catalog` 分支，而 Hermes 安装的是提交而不是分支：该命令会自动取最新的提交。

然后重启 Hermes Desktop，或在 **Hermes Market → Plugins** 的菜单中点击 **Rescan**（经典界面：**Capabilities → Plugins**），在那里开启 **Dashboard**，
并从侧边栏打开 **Dashboard**（仪表盘）。首次构建最多需要一分钟。

* **智能体与 Hermes Desktop 不在同一台机器上：** 在两台机器上都运行该命令，更新时也一样。页面由运行 Hermes Desktop 的机器绘制，数字来自智能体。
* **更新**：加上 `--force` 再运行一次该命令。如果智能体在另一台机器上，请在那里重启应用所连接的服务（`hermes dashboard`）：
  它会一直使用启动时加载的插件代码。**回退**：用同样的方法安装该分支上较早的提交。
* **卸载**：`hermes plugins remove hermes-agent-dashboard`。页面和历史记录位于智能体目录下的 `plugin-data/hermes-agent-dashboard/`：如果也不再需要，
  请一并删除该文件夹。

插件读取、运行和写入什么，以及它的设置，见 [plugin/README.md](plugin/README.md)（英文）。本页其余部分讲的是 Web 服务器上的安装；两种方式的数字
及其计算规则相同。

### 在自己的 Web 服务器上

```bash
git clone https://github.com/itpartypattaya/hermes-agent-dashboard ~/.hermes/hermes-agent-dashboard
mkdir -p ~/.hermes/dashboard ~/.hermes/logs
sudo install -d -o "$USER" /var/www/agent-dashboard
cat > ~/.hermes/dashboard/dashboard.json <<'EOF'
{
  "agent": {"name": "我的智能体"},
  "paths": {
    "out_dir": "/var/www/agent-dashboard",
    "venv_python": "~/.hermes/hermes-agent/venv/bin/python",
    "settings_url": ""
  }
}
EOF
~/.hermes/hermes-agent-dashboard/bin/hermes-agent-dashboard build --config ~/.hermes/dashboard/dashboard.json
```

这些设置就够了：主模型、备用模型、价格和时区都取自 Hermes。`dashboard.example.json` 列出了所有可以设置的内容。只取与你有关的部分：其中的服务商、任务、
文件和聊天都是示例，而写在这个文件里的服务商优先于 `config.yaml` 中的。

然后完成接入：

1. **Cron。** 用 `crontab -e` 加入 `examples/crontab` 中的那一行：页面每 30 分钟重建一次。
2. **Web 服务器和密码。** 创建密码文件（`sudo htpasswd -cB /etc/nginx/.htpasswd-dashboard 用户名`），把 `examples/nginx.conf` 中的配置块放进你启用了 TLS
   的站点的 `server` 块，然后运行 `sudo nginx -t && sudo systemctl reload nginx`。没有密码时，页面必须返回 `401`。
3. **设置页面**（可选）。把 `examples/systemd/hermes-agent-dashboard-settings.service` 复制到 `~/.config/systemd/user/`，运行
   `systemctl --user enable --now hermes-agent-dashboard-settings` 和 `loginctl enable-linger`（退出登录后仍继续运行），并把 `paths.settings_url` 设为
   `settings/`：菜单中就会出现链接。

`budgets.example.env` 用于自定义参考数值和提醒；需要时再复制到 `~/.hermes/dashboard/budgets.env`。

* **更新**：`git -C ~/.hermes/hermes-agent-dashboard pull`，构建一次；如果设置页面正在运行，请重启它
  （`systemctl --user restart hermes-agent-dashboard-settings`）。
* **回退**：`git -C ~/.hermes/hermes-agent-dashboard checkout v0.16.0`（任意[发布版本](https://github.com/itpartypattaya/hermes-agent-dashboard/releases)），
  之后步骤相同；下次更新前先 `checkout main`。设置页面会在原文件旁保留上一版 `dashboard.json` 和 `budgets.env`，后缀为 `.bak`。
* **卸载**：去掉 cron 行、服务和 nginx 配置块，然后删除 `~/.hermes/hermes-agent-dashboard`、`~/.hermes/dashboard`、页面所在的文件夹，以及
  `~/.hermes/cache/` 中的 `dashboard-*`、`config-map.*`、`provider-status.json` 和 `anthropic_cost.json`。

**环境要求。** 一台 Linux 主机（主机卡片读取 systemd、`/proc` 和 `crontab -l`；在其他系统上页面仍可构建，这些卡片显示 `—`），
以及 Python ≥ 3.9，仅需标准库（CI 在 3.9、3.11 和 3.13 上运行测试）。无需 `pip install` 任何东西。

**可选功能及其所需条件。** 以下功能在失败时都不影响整体：缺少前提条件时，该部分会被跳过或读取之前的缓存，页面其余部分照常构建，
原因写入 stderr。

| 功能 | 需要 |
|---|---|
| **Config** 视图（引擎默认值 ↔ 生效值 ↔ 基准引用） | `paths.venv_python` = 智能体的 venv（导入核心的 `DEFAULT_CONFIG` 以及 PyYAML 或 ruamel.yaml），位于 `$HERMES_HOME/hermes-agent` 的智能体代码，以及用于 `config_map.truth_ref` 的 `git`（与 `origin/main` 比较需要有远程仓库）。`paths.node` 可选，仅用于自检该视图的内联脚本。 |
| **能力地图**页面 | `paths.venv_python`，或构建页面所用的 Python 中装有 PyYAML 或 ruamel.yaml：两者都没有时，地图会如实说明，并且只显示最近 30 天内用过的内容。 |
| **订阅配额**和**密钥与余额**卡片 | `hermes` 命令，0.21.4 或更新版本：构建时会对主模型及其备用模型运行 `hermes auth list` 和 `hermes usage --provider X --json`。程序会依次在 `paths.venv_python` 旁、`$HERMES_HOME/hermes-agent/venv`、`~/.local/bin` 和 `PATH` 中查找；可在 `paths.hermes_cli` 中指定其他路径，填写 `off` 则不查询。供自有脚本使用的配额副本写入 `providers.primary.quota_cache`。 |
| **付费服务商卡片上的真实 $** | 在**构建环境**的 `HERMES_DASHBOARD_ANTHROPIC_ADMIN_KEY` / `ANTHROPIC_ADMIN_KEY` 中提供 Anthropic 管理员密钥（不读取 Hermes 的 `.env`），**或者**在 `cache/` 中放入 Cost Report CSV（可在设置页面上传）。其他服务商仍使用估算。 |
| **Memory map** 标签页 | holographic 记忆插件，其 `memory_map.py` 导出程序位于 `memory_map.plugin_dir`，并设置 `views.memory_map: true`。导出程序在独立进程中运行并有超时限制；可以展示什么由插件决定，标签页只负责绘制。导出失败时，标签页会如实说明，绝不显示数字。在 Hermes 内无需任何设置：只要有 Holographic 0.61.0 或更高版本即可（见[在 Hermes 内](#在-hermes-内)）。 |
| **配置说明**（Config 视图的文字列） | 每种语言一个手写 JSON，路径为 `paths.config_descriptions.<lang>`；格式见 `examples/config-descriptions.en.json`。 |
| **周环比** | 无需任何东西，但需要历史数据：构建每天向 `paths.history_csv` 追加一行，因此一周后才会出现对比。 |
| 成本页的**全部时间** | 无需任何东西：每次构建都会把会话的计数（模型、token、金额、聊天、工具名称、回答的时间；绝不包含任何文字内容）从 `state.db` 复制到 `cache/dashboard-usage.db`。Hermes 之后删除的内容（由 `sessions.auto_prune` 自动删除或手动删除）仍保留在合计中；首次构建之前已删除的则无法找回。该文件包含聊天名称，只有其所有者可读。若想在这里也忘掉已删除的聊天，删除该文件即可：下一次构建会从 Hermes 仍有的数据重新开始。 |
| **以前的备用模型** | 无需任何东西：每次构建都会在同一个文件中记下 `fallback_providers` 指定的模型，首次记录之前的日子则取自 Hermes 保存在 `backups/config/` 中的五份 `config.yaml` 副本。更早被替换的备用模型归入“其他模型”，卡片上会写明。 |
| **全部时间内的订阅费用** | 第一次付款的日期：`providers.primary.subscription_since`，在设置页面上是“订阅开始日期”。 |
| **配额预测** | 订阅配额卡片以及历史数据：每次新读数都会追加到 `cache/dashboard-quota-history.csv`。当前窗口的读数覆盖足够长的时间之前（短窗口至少一小时，每周窗口至少一天），不会给出预测。 |

## 数字从哪里来

| 页面上的内容 | 来源 |
|---|---|
| 按服务商统计的 token、成本、回退 | `state.db` → `session_model_usage`（其中没有记录的对话使用 `sessions`） |
| 会话、聊天 | `state.db` → `sessions` |
| 工具调用、记忆工具使用、OAuth 连接器 | `state.db` → `messages.tool_name` |
| 事实，以及 Holographic 运行情况 | 插件的存储（`memory_store.db` 或其 `db_path`）：只取数量和日期 |
| 夜间记忆审查（Dreaming） | `cache/dream*.json`、`memories/DREAMS.md`（日期）、`cron/executions.db` |
| 每次请求都带着什么、规则是否送达 | `state.db` → `system_prompts`，与指令文件对比；对外只输出大小和文件名 |
| 记忆地图（开启时） | holographic 插件对单个存储执行的 `memory_map.py --json`（以及夜间审查中关于该存储的文件）；在 Hermes 内，同一份文档由命令 `hermes holographic map --json` 提供 |
| 有上限的记忆文件占用 | `memories/*.md` 与 `config.yaml` 中的限额对比 |
| 跳过、未送达和失败的运行 | `cron/executions.db` → `executions`、`cron_incidents` |
| 批准队列 | `pending/memory`、`pending/skills`：仅文件数量和 `created_at` |
| 反复出现的工具失败 | `state.db` → `messages.content`，按 Hermes 自身的失败规则判断；对外只输出工具、类型和次数 |
| 后台任务的花费 | `state.db` → `session_model_usage.task`，计价规则与各卡片相同；是否为该任务单独设置了模型则取自 `config.yaml` |
| 失败的和最昂贵的回答 | `state.db` → `state_meta`（`gateway.admission.result.v1.*`）：回答如何结束、token 和金额。同一条记录中的回答文本不会被读取 |
| 一直没用到的技能 | `skills/.usage.json` 以及 `skills/**/SKILL.md` 的文件头 |
| 配额及其预测、余额 | `hermes usage --json`，保存在 `cache/provider-status.json`；以及仪表盘保存配额读数的 CSV |
| 密钥是否有效、暂停到何时 | `hermes auth list`：只取状态和时间，密钥名称会被丢弃 |
| 智能体能回忆起的事实 | 记忆地图的导出（标签页开启时） |
| cron 时间轴、任务状态、看门狗、空运行节省 | `cron/jobs.json` + `crontab -l` |
| 能力地图：模型、视觉/STT/TTS、MCP 服务器、插件、渠道、网络、技能 | `config.yaml`、`plugins/`、`skills/`；最近 30 天用过什么：`state.db` 中的调用和消息，以及 `skills/.usage.json`。从不打开 `.env` 和 `auth.json` |
| Gateway 状态、运行时长、负载、磁盘、内存 | systemd 和 `/proc` |
| 最近的同步和部署 | 自动同步日志和 `git log` |
| 真实 $ | 账单导出 CSV 或服务商的 Cost API，缓存在 `cache/` 下。服务商只提供三十天；对于“全部时间”，仪表盘会保存每个有账单的日子，没有账单的日子则估算 |
| 已删除会话的用量 | `cache/dashboard-usage.db`，由仪表盘自己维护 |
| 周环比 | 仪表盘自行追加的 CSV，每天一行 |

## 配置 — `dashboard.json`

引擎对你的智能体不作任何假设：服务商、价格、聊天和限额都没有写死。缺失的键会使用中性默认值，因此 `{}` 也是有效配置
（页面能够生成，只是没有标签）。请参考 `dashboard.example.json`，或直接在设置页面中编辑全部内容。

| 分组 | 控制内容 |
|---|---|
| `agent` | 名称、图形符号、主机说明、页脚、图标、各语言的标语/描述、人员标签 |
| `paths` | `hermes_home`、`out_dir`、`venv_python`、`hermes_cli`、`node`、`budgets_env`、各语言的 `config_descriptions`、`settings_url`、`gateway_unit`、`history_csv` |
| `i18n` | 默认语言和要构建的语言列表 |
| `timezone` | `name`，例如 `Asia/Bangkok`。未填写时使用 Hermes 的时区（`config.yaml` 中的 `timezone`），否则使用本机时区。`offset_hours` 和 `label` 可手动覆盖。在 Windows 上，Python 通过 `tzdata` 包查找时区名称（`pip install tzdata`）；没有它时请填写 `offset_hours` |
| `providers` | `primary`（计费类型、订阅价格及开始日期、每周参考预算、市场参考单价、配额缓存）、`paid[]`（id、标签、单价、`model_like`/`exclude_models`、`cost_cache`、顺位）、`free[]`、`prices[]`（用于 Hermes 没有价格的服务商：id 或主机名、货币、`per_month`、`in_per_m`、`out_per_m`；也用于免费密钥：`"free": true`，加上 `model` 则只针对该服务商的一个模型）；与它们并列的还有 `cny_per_usd`、`fallback_sources`、`cost_fresh_days`。这些都是可选的：主模型和备用链取自 `config.yaml`，价格取自 Hermes 自己的记录，Anthropic 的账单取自 `cache/`。`paid` 或 `free` 中的列表会整体取代备用链 |
| `chats`、`sources` | chat_id → 名称，`sessions.source` → 说明 |
| `usage` | OAuth 分组（SQL LIKE）、工具名称分组、STT 日志匹配模式 |
| `cron` | 夜间记忆整理任务的 id、看门狗卡片、要去除的所有者前缀、时间轴类别、要绘制的系统 crontab 行 |
| `security` | 规则文件、evals 文件、各语言的要点、扫描器正则及其搜索的日志（`log_files`）、告警渠道标签 |
| `memory` | 有上限的文件路径、备用限额、备份分支标签 |
| `connectors` | 能力地图中按键编写的说明和精选的附加卡片 |
| `views` | 是否构建配置对照和能力地图；`memory_map`（默认关闭）控制记忆地图标签页；`web_fonts`（默认开启）控制 Google Fonts 链接 |
| `memory_map` | `plugin_dir`（含 `memory_map.py` 的文件夹）、`store`、`python`、`timeout_s`、`dreaming`（读取夜间审查中关于该存储的问题） |
| `config_map` | `truth_ref`：Config 视图用来对比的 git 引用 |

## 设置页面

```bash
~/.hermes/hermes-agent-dashboard/bin/hermes-agent-dashboard settings --config ~/.hermes/dashboard/dashboard.json --port 8648
```

它绑定到 **127.0.0.1**，应与页面置于同一个 basic-auth 之后。它看起来就是仪表盘的一个普通页面，用法像手机的设置：每行显示当前的值以及
**它从哪里来**（来自 Hermes、由你设定、默认），点击即可展开。

* **最上方**只显示仪表盘自己查不到的内容：Hermes 没有价格的服务商、没有填写价格的订阅、本可以从 Hermes 读取却手动填写的备用模型列表。
* **金额；名称、语言、时间；显示内容**：日常使用的八行。聊天已按聊天软件中的名称列出，没有价格的服务商已备好一行，时区在你选择之前与 Hermes 相同。
* **高级设置**（默认折叠）：手动填写的备用模型、用于对比的价格、“概览”页的文字、cron 的监控卡片与分类、显示名称、安全区块、账单导出（CSV）、
  `budgets.env`、完整的 `dashboard.json`，以及上次更新的日志。没有人会在浏览器里修改的路径和匹配模式只保留在文件中。
* **一个按钮**完成保存和重建。改过的字段会有标记并显示原值；仪表盘更新完成或构建失败时，页面都会告诉你。

只写入你改动的内容。文件中的其他内容都会保留，包括页面不认识的键；与默认值相同的值不会写入，仪表盘会继续自己查明。

`budgets.env` 是由 `KEY=value` 行组成的普通 shell 文件：构建会将其加载到环境中（已导出的变量优先），因此仪表盘和任何 `source` 该文件的告警 cron
使用的是同一组数字。它们是**参考值，不是限额**。每周进度条和订阅价格以 `dashboard.json` 为准；仅当配置中的数字为 `0` 时，才使用
`CODEX_WEEKLY_INPUT_BUDGET` / `CODEX_SUB_USD_MO`；`HERMES_DASHBOARD_QUOTA_ALERT_PCT` 由配额采集器的 `--alert` 模式读取。保存时只改写值；
浏览器只能提交普通数字，且不能使用 shell 自身使用的名称（`PATH`、`HOME`…），因为任何 `source` 该文件的程序都会执行它。

安全性：每个 POST 都需要启动时生成的 CSRF 令牌和同主机的 Origin；**只会写入表单 schema 中声明的路径**，因此未知字段名无法注入键；
数字会经过校验（输入错误会被拒绝，而不是悄悄存成 `0`）；`dashboard.json` 和 `budgets.env` 在被替换前会先备份；“重建”只运行一条固定命令；
上传有大小限制，且内容必须像成本导出文件。**构建运行哪些程序、读取和写入哪些文件，不由浏览器决定**：`paths.hermes_home`、`out_dir`、
`venv_python`、`hermes_cli`、`node`、`budgets_env`、`history_csv`、`config_descriptions`、`memory_map.plugin_dir`、`python`、`store`、
`config_map.truth_ref` 和 `security.log_files` 只能在服务器上的 `dashboard.json` 中修改：页面上没有对应的字段，整文件编辑器也会拒绝修改它们。上传的导出文件始终
存入 `cache/`，图标必须是位于智能体目录或引擎内的图片。持有仪表盘密码的人仍可更改其他所有设置，包括构建哪些标签页。

## 环境变量

| 变量 | 作用 |
|---|---|
| `HERMES_HOME` | 智能体目录；覆盖 `paths.hermes_home` |
| `HERMES_DASHBOARD_CONFIG` | 未提供 `--config` 时 `dashboard.json` 的路径（再缺省则为 `$HERMES_HOME/dashboard/dashboard.json`） |
| `HERMES_DASHBOARD_PYTHON` | `bin/hermes-agent-dashboard` 使用的解释器（默认 `python3`） |
| `HERMES_DASHBOARD_TRUTH_REF` | 在单次构建中覆盖 `config_map.truth_ref` |
| `HERMES_DASHBOARD_ANTHROPIC_ADMIN_KEY` / `ANTHROPIC_ADMIN_KEY` | 用于获取真实 $ 的 Cost API 访问权限 |
| `HERMES_DASHBOARD_ANTHROPIC_COST_CSV` | 明确指定 Cost Report CSV 的路径，而不使用 `cache/` 中最新的文件 |
| `HERMES_DASHBOARD_HERMES_CLI` | 要查询的 `hermes` 命令；优先于 `paths.hermes_cli` |
| `HERMES_DASHBOARD_QUOTA_ALERT_PCT` | 配额采集器 `--alert` 模式的阈值（也可在 `budgets.env` 中设置） |
| `HERMES_DASHBOARD_PROVIDER`、`HERMES_DASHBOARD_QUOTA_CACHE`、`HERMES_DASHBOARD_TZ_OFFSET_H` | 用于手动启动的配额采集器：查询哪个服务商、结果保存在哪里、以哪个时区显示重置时间 |
| `MODEL_MAIN` | `config.yaml` 未声明 `model.default` 时的主模型名称 |
| `HERMES_DASHBOARD_SCAN_EXTRA` | 供泄漏检查测试使用的自定义字符串 |

## 语言

在 Hermes 内无需选择：页面跟随 Hermes 的语言，九种全部支持。在自己的 Web 服务器上，页面有英文、俄文和简体中文三种语言；侧边栏中的切换器会记住选择。如果你的 `dashboard.json` 里已经列出语言，就只会构建列出的那些：
要加上中文，请把它的代码加入列表（`"i18n": {"default": "en", "languages": ["en", "ru", "zh"]}`），然后重建。你自己的文字（标语、描述、
说明文字）可以在 `"en"` 旁边加上 `"zh"`；没有的话，页面显示英文，而引擎自带中文的地方（标语、描述、时间轴图例）则显示内置的中文。

Hermes 的另外六种语言可按需开启：德语（`de`）、法语（`fr`）、西班牙语（`es`）、日语（`ja`）、繁体中文（`zh-hant`，`zh-TW` 和 `zh-HK` 与之相同）和阿拉伯语（`ar`，从右到左）。
它们默认关闭：把代码加入列表即可。译文由语言模型翻译并校对，未经母语者审阅；欢迎指正。

键就是英文字符串；`hermes_dashboard/locales/<code>.json` 提供对应翻译，缺少的条目回退为英文。每种语言是单独的静态文件
（`index.html`、`index.ru.html`、`index.zh.html`，能力地图同理）。要添加语言：把 `locales/<code>.json` 放在 `ru.json` 旁边，
在 `i18n.languages` 中列出该代码，并补全 `python tools/extract_strings.py <code>` 报告的缺失或损坏条目（用 `all` 代替代码可概览所有语言）；翻译不完整时测试会失败。
各语言与英语不同的规则（日期、数字、复数形式、标点、书写方向）写在 `hermes_dashboard/i18n.py` 的表中。

本 README 还有其他语言版本：[English](README.md)、[Русский](README.ru.md)。英文版为原文；如有出入，请以英文版为准。
截图由 `python tools/make_screenshots.py` 根据演示数据重新生成（需要 `playwright`、`pillow`、`pyyaml` 和 Chrome；仓库的其他部分都不需要它们）。

## 部署说明

* 通过 cron 重新生成（`examples/crontab`）。构建只需几秒，并以原子方式写入，因此读者绝不会看到半张页面。
* 页面在设计上是私有的：`noindex`、无页面框架、无密钥，只有汇总数据；**但记忆地图标签页除外**，开启后它会显示智能体所记关于他人的事实文本。
  请通过 HTTPS（TLS）提供页面，并用 basic-auth 保护（`examples/nginx.conf`）；开启记忆地图时，这是必要条件，而不是锦上添花。
* **默认仍保留一个外部请求：** 字体来自 `fonts.googleapis.com`，因此每次浏览都会让 Google 得知 IP 和时间。如果不希望任何人知道你在看这个仪表盘，
  请设置 `views.web_fonts: false`：布局会改用系统字体，页面除你自己的服务器外不再访问任何地方。
  如果访问 Google 很慢或无法访问，也建议这样设置：否则浏览器会先等待字体，再显示页面。
* 不要把生成的 HTML 放进 git；但请把 `dashboard.json`、`budgets.env` 和配置说明文件纳入 git。
* stderr 很重要：抛出异常的部分会被捕获，记录为 `[section] <name> failed: …` 并从页面中省略，其余部分照常构建，因为少一张卡片的仪表盘
  总好过没有仪表盘。采集器的行为相同（`[collector] …`），并保留之前的缓存。这些都不会改变退出码，所以请把 cron 输出发送到你偶尔会看的地方。
* 两个构建同时运行时（你点击“重建”时 cron 正好触发），由输出目录中的锁文件串行处理；后到者写入日志后退出。无论如何，每个文件的写入都是原子的。

## 测试

```bash
bin/hermes-agent-dashboard check
```

测试在合成的 `HERMES_HOME` 上运行：配置校验、SQL 分类（包括确认 `{}` 配置绝不会把流量猜成付费）、翻译完整性、在空目录和伪造的 `state.db`
上的完整构建（div 标签成对闭合、英文页面上没有非英文文本）、数据源无法读取时的 “Needs attention” 区块、cron 状态、文字对比度与字号、设置表单的提交与回读
（忽略未知字段、去除空行、保留预算文件中的注释、页面在设计体系内渲染），以及针对各类泄漏标识符的检查。如需同时检查你自己安装中的字符串：

```bash
HERMES_DASHBOARD_SCAN_EXTRA="my-host,my-repo,@myhandle" bin/hermes-agent-dashboard check
```

CI 还会针对最新的 Hermes 版本运行 `contract/`，因为合成目录无法发现 Hermes 更改了自身格式：核心会写出一个真实目录（`hermes config set`、
由 `hermes cron` 创建并运行的 cron 任务、对 127.0.0.1 上模拟模型的一次性对话，因此不需要网络和密钥），而仪表盘必须显示其中的数字：会话、token、
cron 卡片、按任务统计的遥测、记忆工具调用。这需要在同一 Python 中安装 Hermes 核心：

```bash
python -m unittest discover -s contract -v
```

## 记忆地图

在独立安装中，除非 `views.memory_map` 为 `true`，否则 **Memory map** 标签页处于关闭状态；
在 Hermes 内它会[自动出现](#在-hermes-内)。请先阅读下文的风险。

### 它展示什么

* **Memory**（记忆）：智能体仍能找到的每条事实，以句子形式呈现，最新月份在前，标明涉及哪些名字、谁说的、被用到的频率。最近一年每月一根柱子；最近一条新事实的日期
  与页面构建时间并列（记忆安静不代表页面过时）；低于搜索阈值的事实单独列出：它们仍被存储，但智能体不会主动想起。
* **Connections**（关联）：名字是圆圈，事实是与相关名字相连的点；琥珀色的线连接两条互相矛盾或重复的事实。点击名字或点，图旁的列表会显示文本。
  由 `assets/memory-map.js` 在浏览器中绘制，不用任何库，也不发请求；禁用脚本时列表仍在。最多绘制 52 个名字、8 组无名字的事实和 400 条事实，
  如果只是一部分，页面会说明。
* **Needed from you**（需要你处理）：矛盾、重复项和夜间审查提出的问题，附双方原文以及应在聊天中写什么；其下是不紧急的内容，即智能体不太确定的记录。
* **What changed**（有何变化）：最近 7 天，然后是被遗忘、关闭、合并或隐藏的内容。
* **About the map**（关于地图）：其中包含什么，边界在哪里。

### 如何开启

以下步骤适用于由 cron 构建页面的独立安装。插件的情况见[在 Hermes 内](#在-hermes-内)。

1. 为智能体安装 holographic 记忆插件 0.24.0 或更高版本（其中包含 `memory_map.py`）：`hermes plugins install holographic`。
   仪表盘不会复制或导入该插件，而是运行其导出程序。
2. 在 `dashboard.json` 中启用该视图，并指明插件和存储的位置（路径相对于智能体目录）：

   ```json
   "views": { "memory_map": true },
   "memory_map": {
     "plugin_dir": "plugins/holographic",
     "store": "memory_store.db",
     "python": "",
     "timeout_s": 60,
     "dreaming": true
   }
   ```

   `store` 是单个文件：该配置档的 `memory_store.db`，或某个作用域的 `.db`，用于单个用户或聊天的地图（作用域绝不混合）。`python` 为空时使用
   `paths.venv_python`。`dreaming` 会加入夜间审查（[hermes-dreaming](https://github.com/itpartypattaya/hermes-dreaming)）针对该存储提出的问题。
3. 手动构建一次（`bin/hermes-agent-dashboard build --config <你的 dashboard.json>`），然后打开 **Memory map** 标签页。“Memory map unavailable”（记忆地图不可用）
   会说明原因（没有插件、没有存储、超时，或退出码：2 表示导出程序不支持 `--config`）；构建日志中会有 `[section] memory-map failed: …`。
4. 确认页面受密码保护：不带凭据的请求必须得到 `401`（`curl -s -o /dev/null -w "%{http_code}" https://your-host/`）。
   `examples/crontab` 中的 cron 条目会将它与其他页面一起重建。

想在没有智能体的情况下试用该标签页，可运行 `python tools/make_demo.py /tmp/demo`，它会构建已开启此功能的演示站点（一个虚构的家庭）。

### 在 Hermes 内

在 [Hermes 插件](plugin/README.md)中，地图是 **Memory** 旁边的独立标签页，无需开启。构建时通过记忆插件自己的命令 `hermes holographic map --json`
获取它，不会启动其他插件的任何文件。

* **出现的条件**：智能体的记忆是 Holographic（`memory.provider: holographic`）0.61.0 或更高版本，整个智能体共用一个存储（`scope: profile`，即默认值），
  并且其中至少有一条事实。否则不会有这个标签页。
* **想知道它为什么没有出现**，请自己运行该命令：`hermes holographic map --json --max-facts 5`。退出码 0 表示输出的就是地图（其中包含事实的文本），
  2 表示没有可提供的地图，原因写在 stderr 的那一行；更旧的 Holographic 没有这个命令。如果命令没有给出可用的地图，插件的 `build.log` 中会有
  `[section] memory-map: not shown (…)`。
* **它更小**：最多 400 条事实，事实较长时更少，因为页面必须能放进 Hermes 的内嵌窗口。页面会说明总共有多少条。
* **如果 `config.yaml` 中设置了 `plugins.isolation: host`**（不是默认值），Hermes 不提供记忆插件的命令，因此 Hermes 内不会有地图。
* **不想要它**：在智能体目录下的 `plugin-data/hermes-agent-dashboard/dashboard.json` 中写入 `{"views": {"memory_map": false}}`。

### 开启之前

* **它会显示个人数据。** 与仪表盘其余部分（汇总数据）不同，该标签页会把智能体所记内容的文本（姓名、家庭、计划、习惯）写入生成的 HTML。
  **只能通过 TLS 并在 basic-auth 保护下**提供（`examples/nginx.conf`）；绝不要放在公开 URL 上，绝不要放进仓库，绝不要转发。别人保存或转发的副本
  不会受到之后“忘记”操作的影响：只能由对方自行删除。
* **如果不限制目录的访问权限，服务器上的每个本地账户都能读取它。** basic-auth 只保护 Web 访问。页面以所有人可读的权限（0644）写入，因此在共享主机上
  （主机面板、其他网站的 PHP），只要从 `/` 到 `out_dir` 的每个目录都允许他人进入，任何本地用户都能访问。开启该标签页后，构建日志会提示这一点
  （`[section] memory-map: every local user can read the pages…`）。请限制目录权限：除所有者外，只允许 Web 服务器所在的组访问，并让新文件继承该组：
  `sudo chgrp www-data <out_dir> && sudo chmod 2750 <out_dir>`（执行构建的用户仍以所有者身份写入；如果你的 Web 服务器组不是 `www-data`，请替换）。
* **导出程序得不到任何凭据。** 它运行时使用智能体目录和仪表盘的环境，但去除了一切形似密钥的内容，以及用量采集器读取的 Anthropic 管理员密钥。
  构建日志中的失败行只写错误类型，绝不写错误消息（消息可能引用已存储的文本）。在 Linux 上，超时会终止导出程序的整个进程组，因此
  `memory_map.python` 中的包装脚本不会让它继续运行。
* **它是最近一次构建的快照。** 该标签页由 cron 与其他页面一起重新生成（`examples/crontab`：每 30 分钟），因此最多可能滞后这么久：
  一分钟前被遗忘的事实，在下次构建之前仍可能显示其文本。
* **独立安装需要带有 `memory_map.py` 及其 `--config` 选项的 holographic 插件**，即 holographic 0.24.0 或更高版本。只要文件存在，仪表盘就会传入
  `--config <home>/config.yaml`，不支持该选项的导出程序会报错退出：此时标签页显示 “Memory map unavailable”（记忆地图不可用），构建日志中出现
  `[section] memory-map failed`。
* **单个存储，只读。** 导出程序以只读方式打开一个存储，并自行应用所有隐私规则（被遗忘的事实只剩编号和日期，被更正的旧版本以及安全筛查隐藏的内容
  不带文本）；标签页只绘制它得到的内容。夜间审查的文件只读取与该存储有关的部分。这些文件中导出程序不认识的记录会被略去，其数量显示在
  “About the map” 中。
* **它的解读范围有限。** “人物”或“主题”来自名字旁边一份简短封闭的词表（大多数名字两者都没有，其卡片也不会提及）；“智能体依据哪条事实”只对与两条事实
  同样契合的问题成立，且在启用 reranker 时没有意义；矛盾判断是插件的启发式结果。目前还没有使用日志。全部限制见插件的 `docs/memory-map.md`。
* **整张地图都在 `index.html` 中。** 每次访问任何标签页都会下载它：40 条事实约有 50 KB 的导出数据，但在含 10,000 条事实和 1,000 个名字的测试存储上，
  页面增大到约 26 MB，每种语言的绘制耗时 8 秒。从 holographic 0.25.0 起，导出最多保留 1000 条事实和 300 个名字（优先保留夜间审查问题涉及的事实和本周的事实，然后是最新的），
  标签页会说明显示了多少；更旧的插件没有上限。
* **构建会等待导出完成**（`memory_map.timeout_s`，默认 60 秒）。对于 rollback-journal 模式的存储，智能体的写入会在其读取期间等待
  （在 3,000 条事实的测试存储上不到一秒）。

## 局限

* 它读取 Hermes Agent 安装的 SQLite 状态，不是通用的 LLM 用量工具。列名遵循核心的 `state.db` 表结构；如果核心版本重命名了它们，
  对应部分会显示 `unavailable`（不可用），而不是错误的数字。
* 真实 $ 采集器只支持一个服务商（Anthropic Cost API/CSV）。其他服务商只有估算，页面会如实说明。
* 配额和余额以 `hermes usage` 所知为准：Codex、Claude 订阅、OpenRouter、OpenCode Zen。Anthropic、OpenAI 和 Gemini 的 API 账户余额，服务商不向 Hermes 提供，页面会如实说明。
* 时区只有一个偏移量，即构建时的偏移：时钟调整之前的日期也按它计算。
* 在 Web 服务器上，Config 视图需要智能体 venv 的 python；没有时标签页会说明它不可用，设置 `views.config_map: false` 可以去掉该标签页。

## 由来

提取自一个家庭 Hermes 智能体的私有仪表盘；那个私有仓库现在使用本引擎，只保留自己的 `dashboard.json`。MIT。
