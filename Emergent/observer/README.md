# 观摩账号分析模块

前端入口为 /observer，API 位于 /api/observer/。网站现有内容管理服务与观摩进程分别运行，浏览器通过主站同源代理访问观摩 API。访客直接浏览公开账号。新增个人观摩账号需要登录。注册使用手机号、昵称与密码，邮箱、微信和 QQ 可选。注册后自动登录，头像可在个人资料窗口更换。初版不校验短信验证码。

## 部署观摩进程

从 Emergent/observer 运行下列命令。使用 Python 3.10+ 和支持 RETURNING 的 SQLite。

    python -m pip install -r requirements.txt
    python -m uvicorn site_server:app --host 127.0.0.1 --port 8787 --workers 1

通过进程服务配置以下变量。统计可以在无模型配置的情况下运行。

- OBSERVER_SITE_DATA 指向专用、持久化的数据目录。为每个网站用户创建独立 SQLite 文件。发布时保留此目录并安排备份。管理员本地工作台数据库留在原有环境。
- OBSERVER_SITE_ORIGIN 为网站 HTTPS 地址。可用逗号登记多个合法来源，第一项是探针的首选来源。探针默认上传到 https://www.cg-fintech.com/api/observer/ingest。
- OBSERVER_SEED_API_KEY 启用火山方舟评估。OBSERVER_SEED_MODEL 默认为 doubao-seed-2-0-lite-260428。未配置方舟时，可通过 OPENAI_API_KEY 和 OBSERVER_OPENAI_MODEL 启用 OpenAI 评估。评估仅由用户点击触发。
- OBSERVER_DAILY_REVIEWS_PER_USER 和 OBSERVER_DAILY_REVIEWS_TOTAL 默认分别为 5 和 100。
- OBSERVER_QUOTE_PROFILE 是可选的 JSON 路径，指向已校准的报价库映射。报价库放在 OBSERVER_SITE_DATA 目录内，与 owner-N.sqlite3 文件同目录，探针上传端无历史 Tick 入口。映射每项需要 platform、server、symbol、dataset、quote_account、quote_symbol、offset_ms。offset_ms 需用订单服务器时间对照行情实测，不能跨券商套用。服务每分钟检查已配置行情库的版本，变化后自动重算相关账号。没有覆盖时，数据库保存缺失状态并继续发布其余统计。

官网把火山方舟 API Key 保存为 GitHub Actions Secret `OBSERVER_SEED_API_KEY`，然后启动观摩后端部署。服务器保留现有非空密钥和模型。OpenAI 部署仍识别 `OBSERVER_OPENAI_API_KEY` 或 `OPENAI_API_KEY` Secret。服务器上的已有密钥可通过管理员直接配置 `/opt/emergent/observer-api.env` 并重启 `observer-api`。

主站 HTTPS 代理对 /api/observer/ 使用下列独立路由。保留后端完整 URI，下载和上传使用同一个模块入口。服务端口 8787 仅绑定回环地址。

    location ^~ /api/observer/ {
        client_max_body_size 80m;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_read_timeout 120s;
        proxy_pass http://127.0.0.1:8787;
    }

主站构建后 /observer 使用现有 SPA 路由回退。健康检查使用 /api/observer/health。发布前用实盘观摩或模拟账号验证域名白名单、首包和后续增量。


## 公开账号清单

访客通过只读接口查看公开摘要、分期统计及已有策略评估。发布文件不包含账户登录号、服务器、持仓和资金流水明细。客户导入的账号默认仅本人可见。本人可选择公开统计和评估快照、更新公开版本或设为私有。客户公开的策略显示在观摩账号列表，EA 策略区只展示管理员指定的条目。

从已有本地数据库导出经批准的账号。下面的清单对应当前首批 13 个已评估账号，使用工作台内部 ID。

    python site_public.py --database <本地数据库路径> --output <输出目录>/public-catalog.json --accounts 1 2 3 4 5 6 7 8 9 10 11 12 13 --strategies 2 3 4 5 6 7 8 9 10 11 12 13

上线时将这个公开文件放在 OBSERVER_SITE_DATA 目录下。也可用 OBSERVER_PUBLIC_CATALOG 指定明确路径。更新公开版本时重新导出指定清单并替换公开文件，访客列表会读取更新后的快照。

官网详情的「交易统计」沿用本地工作台全局统计，包括账号、资金、盈亏风险、交易手数及点差。新的公开快照包含这些汇总字段。服务器仍使用随站初始清单时，部署脚本会按 SHA-256 校验并备份后升级该文件。自行维护的公开清单按上述方法重新导出。客户之前公开的数据是发布时的快照，可由客户点击「更新公开版本」补入新版汇总字段。

## 本机验收

在本目录安装 httpx 后运行 python -m unittest site_checks。检查覆盖账号隔离、探针绑定、重复包、增量历史、资金自动方向分类、用户触发式评估、手机号注册、头像和公开只读权限。测试替换 GPT 服务，避免产生真实调用费用。

资金统计区分 MT4 Balance、MT5 DEAL_TYPE_BALANCE 和其他带明确类型的账务变动。正负 Balance 按方向进入资金表，实际交易费单独记账。探针源码和编译包同时随模块发布。MT4 探针放在 MQL4/Experts，MT5 探针放在 MQL5/Experts。HistoryFrom／HistoryTo 可按券商服务器时间配置历史订单导出的起止时间，留空使用终端可见范围。修改本地工作台的共享统计代码后，复核本目录同步的实现和验收测试。

## 账号列表和探针更新

网站账号列表沿用本地列表的交易方式、账号类型、策略标签、浮亏与回撤筛选，以及交易天数、收益率和评分排序。公开账号读取脱敏快照，个人账号按登录用户隔离。公开详情显示上传者昵称，联系方式只包含上传者在公开设置中明确选择的字段。

探针版本由 ObserverPublicHistory.mqh 的 PROBE_VERSION 定义，网页通过 /api/observer/probe/versions 读取版本。更新时重新编译 MT4 和 MT5 探针，和源文件一起发布。网站模式下探针定期检测版本，也可以手动点击「检查探针更新」。更新需重新下载、覆盖 Experts 目录中的文件并挂载。

## 网站管理后台

从网站原有管理后台登录后打开 /admin/observer。列表沿用观摩账号工作台的筛选、排序和统计字段，支持查看精选账号、各网站用户的上传账号及其上传者信息。精选账号可调整公开名称、展示状态及 EA 策略矩阵。客户账号可维护后台备注名称、下架或恢复、归档或恢复。归档保留统计与历史交易。恢复展示仍以用户已经公开的资料为前提；游客仅能看到用户主动选中的联系方式。

在观摩服务的进程环境设置与现有管理后台一致的 ADMIN_TOKEN。管理端 API 位于 /api/observer/admin/，复用原管理后台的 x-admin-token，缺少配置时管理接口返回 503。原有 /api/observer/ 代理可转发这些接口。

在 /admin/observer/probes 选择 MT4 的 EX4 或 MT5 的 EX5 编译包，填写编译时版本号，例如 1.11，上传后自动成为该平台的下载版本。后台版本和二进制写入 OBSERVER_SITE_DATA 中的 website.sqlite3，备份时一起保留。每个平台独立更新，重复提交相同版本和文件可以安全重试。终端版本检测接口读取最新发布版本，原下载地址继续提供该版本。


## 1.13 探针续传与管理员迁移

用户登录原网站账号，在已有账号详情点「重新绑定探针」。新账号点「添加观摩账号」。管理员进入 /admin/observer，在「我的观摩账号」中选原记录，点「绑定探针」。每个新账号单独授权，绑定码须在 20 分钟内首次同步。打开终端全部历史，在 WebRequest 允许 https://www.cg-fintech.com 后按 F7 填写 WebsiteBindingCode，HistoryTo 保持 0。

RememberDevice 默认打开。第一次成功后会换取仅限该交易账号上传的随机令牌。官网仅保存令牌摘要。终端在 Windows 用户的 MetaTrader 公共文件区保存令牌与成功进度，按官网地址、平台、服务器和登录号区分。同一用户下重新挂载或切回时自动续传，上次同步时间向前重叠一天以覆盖修订，按票号合并。若需补齐更早的漏单，请加载全部历史后手动点「初次调取」。不要复制设备授权文件。公用电脑请关闭 RememberDevice，在离开前从账号详情撤销授权并清除图表中的绑定码。换电脑、清空公共文件区或撤销授权后请重新绑定。

网站后台使用专属 owner-0.sqlite3，管理员凭据与普通会员登录分离。原公开目录在迁移前只读。一次性迁移只会安装通过完整性、原始订单数、原始公开内容和指定摘要校验的私有包，已有管理员库禁止覆盖。文件不进入仓库，服务迁移时需备份完整数据目录和网站用户库。迁移后后台的原账号绑定码限用在该条记录。管理端同步成功并生成完整五期报表后，自动替换对应脱敏展示，保留链接、上下架、矩阵设置和原评估日期。普通会员的公开版本仍需本人点击「更新公开版本」。重新部署不覆盖管理员库。
