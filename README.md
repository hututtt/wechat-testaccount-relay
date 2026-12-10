# 微信测试号访客中继（WeChat Test-Account Guest Relay）

把你的 Muse 个人助手开放给家人朋友：在微信里扫码关注你的**接口测试号**，发私信就能和助手聊天。所有访客都运行在严格的**访客模式**下——不读主人的记忆和私事、不执行后果性动作。

## 为什么需要这个项目

- 微信 ClawBot / iLink 是主人专属的私密通道，别人加不了、分享不了。
- 个人主体注册不了能用客服消息 API 的服务号；个人订阅号只有 5 秒被动回复窗口，不适合 AI 生成。
- **接口测试号**（微信公众平台测试账号）免费、个人可申请，拥有几乎全部高级接口权限，包括客服消息发送，足够小圈子试用。
- Muse 本身没有公网入站 webhook，所以需要一台有公网 HTTPS 的小服务器做中继：接收微信回调、排队，Muse 主动轮询取消息、生成回复、再经中继用客服接口发回。

## 架构

```
访客微信 ──私信──▶ 接口测试号 ──回调 POST /wx──▶ 中继服务器 (relay.py)
                                                    │  队列 (持久化去重)
Muse hook 每 10 秒轮询 GET /api/pending ◀──────────┘
        │
        ▼ 访客模式 worker 生成回复
Muse ──POST /api/reply──▶ 中继 ──客服消息 API──▶ 访客微信
Muse ──POST /api/ack────▶ 中继 (删除已处理消息)
```

中继只做四件事：验签收消息、排队、按配额发客服消息、确认删除。它不保存聊天内容之外的任何东西，队列存在本地 `data/` 目录。

## 限制（先看清楚再部署）

- 测试号只能扫码关注，不能被搜索；名字固定为 `wxid_xxx的接口测试号`。
- 关注者上限很小（后台显示最多约 20 人），只适合家人朋友小圈子。
- 测试号是开发调试用途，无 SLA，微信可能调整或回收。
- 客服消息规则：访客先发消息后，48 小时内最多回复 5 条；访客再发消息会重置窗口和配额。中继已按此规则限流，发送失败不扣配额。
- 单条回复上限 2000 字节，长回复需分段，每段占一条配额。
- 回复支持文本和图片（图片经临时素材接口上传，单张上限 8MB）。访客发的图片以 `pic_url` 形式出现在消息里，不自动下载。

## 你需要准备

1. **微信接口测试号**：到 [微信公众平台测试账号申请页](https://mp.weixin.qq.com/debug/cgi-bin/sandbox?t=sandbox/login) 扫码登录，记下 `appID` 和 `appsecret`。
2. **一台小服务器**：能跑 Docker 即可（1 核 1G 足够）。国内服务器注意：域名没有 ICP 备案会被拦截，见下文「国内服务器 + 未备案域名」一节，用 Cloudflare Tunnel 绕行。
3. **一个域名**（或子域名），解析到服务器，或托管在 Cloudflare。
4. **Muse**：用于轮询和回复。没有 Muse 也可以把 `muse/relay_client.py` 换成你自己的轮询程序，中继 API 是普通 HTTP + Bearer token。

## 部署中继服务器

### 方式一：一键安装（推荐）

把 `relay/` 目录上传到服务器，运行：

```bash
cd relay
bash install.sh
```

脚本会：检查/安装 Docker → 询问域名、appID、appsecret（隐藏输入）→ 随机生成 `WX_TOKEN` 和 `RELAY_TOKEN` 写入 `.env`（权限 600）→ `docker compose up -d` → 等待 `https://你的域名/healthz` 返回 `{"ok": true}`。

国内服务器拉 Docker / 镜像慢时，先装系统包并配镜像加速：

```bash
apt install -y docker.io docker-compose-v2
mkdir -p /etc/docker
echo '{"registry-mirrors": ["https://docker.m.daocloud.io"]}' > /etc/docker/daemon.json
systemctl enable --now docker
```

### 方式二：手动

```bash
cd relay
cp .env.example .env   # 填好五项，WX_TOKEN / RELAY_TOKEN 用 openssl rand -hex 24 生成
docker compose up -d
curl -s http://127.0.0.1:8787/healthz
```

`docker-compose.yml` 包含两个容器：`wx-relay`（中继本体，只监听 127.0.0.1:8787）和 `caddy`（自动 HTTPS 反代）。域名解析到服务器且 80/443 可达时，Caddy 会自动签证书。

### 国内服务器 + 未备案域名（Cloudflare Tunnel）

症状：域名访问返回 403「非法阻断」、Caddy 签证书失败，但 IP 直连正常。这是未备案域名被拦截。解决办法是让流量不走域名直连源站，改走 Cloudflare Tunnel（免费）：

1. 域名托管到 Cloudflare。
2. Cloudflare 控制台 → Zero Trust → 联网 → Tunnels → 创建隧道（Cloudflared 类型）。
3. 在服务器上运行它给的 Docker 命令，并加入中继的网络：

```bash
docker run -d --name cf-tunnel --restart unless-stopped \
  --network relay_default \
  cloudflare/cloudflared:latest tunnel --no-autoupdate run --token 你的隧道TOKEN
```

（网络名以 `docker network ls` 为准，一般是 `<目录名>_default`。）

4. 给隧道添加 Public Hostname：子域名填你的中继子域名，服务填 `http://wx-relay:8787`。
5. 如果 DNS 里已有同名 A 记录，先删掉；隧道没自动生成 CNAME 时，手动添加 CNAME 指向 `<隧道ID>.cfargotunnel.com` 并开启代理。
6. 验证：`curl -s https://你的域名/healthz` 返回 `{"ok": true}`。

走隧道时 Caddy 不再承担公网入口，可以保留也可以停掉。

### 配置测试号后台

在测试号管理页面「接口配置信息」填写：

- URL：`https://你的域名/wx`
- Token：服务器 `.env` 里的 `WX_TOKEN`（`grep WX_TOKEN relay/.env` 查看，只粘贴到后台，不要发到聊天里）

点提交。微信会发一条验证请求，中继验签后返回 echostr，提交成功即回调打通。

如果后台有 API IP 白名单设置，把中继服务器的公网 IP 加进去（保留已有 IP，不要顶掉你其他脚本在用的）。

### 与已有脚本共存

中继用微信的 `stable_token` 接口获取 access_token，它与普通 `access_token` 完全隔离。如果你已经有青龙等脚本在用这个测试号发模板消息（例如每日推送），中继不会把它的 token 顶掉，两边互不影响。

## 接入 Muse

1. **注册凭据**：在 Muse 里把 `RELAY_TOKEN` 注册为自定义连接器 `custom.wx-relay`（api_key、bearer_header、host 为你的中继域名）。让你的 Muse 按 custom-connector-setup 技能操作，token 通过安全入口填写，不要明文发聊天。
2. **安装客户端**：把 `muse/relay_client.py` 放到 `~/workspace/custom-connectors/custom.wx-relay/bin/`，并设置环境变量 `WX_RELAY_BASE=https://你的域名`（或改文件里的默认值）。
3. **安装轮询 hook**：把 `muse/wx-relay-watch.sh` 放到 `~/hooks/scripts/`（改好 `WX_RELAY_BASE`），创建一个每 10 秒轮询的 hook，worker instruction 使用 `muse/guest-worker-prompt.md` 里的提示词（替换称呼占位符）。
4. **验证**：自己在微信里给测试号发一条「你好」，几十秒内应收到访客模式的回复。

可选增强（已在访客提示词中启用）：访客对话记忆（每位访客最近 20 轮，存 Muse 本地 `guest-history/`，按 openid 哈希命名，不进主人长期记忆）、链接总结、访客提醒（一次性 cron，仍受 48 小时窗口限制）、新访客通知（worker 摘要标记 NEW GUEST + 昵称）、表情包工坊（访客发照片或一句话生成带字表情包）、访客发「功能」列出全部能力（列表内容由 `.env` 的 `FEATURE_TEXT` 配置，每个部署者改成自己的功能，用 `\n` 换行；不配置则显示示例文本）。

注意：Cloudflare 会拦截 Python 默认 User-Agent（403 / error 1010），客户端已自带自定义 UA，不要删。

## 中继 API

所有 `/api/*` 接口需要 `Authorization: Bearer <RELAY_TOKEN>`。

| 接口 | 说明 |
| --- | --- |
| `GET /healthz` | 健康检查，返回 `{"ok": true}`，无需鉴权 |
| `GET /wx` | 微信回调验证（signature/timestamp/nonce/echostr） |
| `POST /wx` | 微信消息回调，验签后入队并立即返回 `success`；MsgId 持久化去重 |
| `GET /api/pending` | 返回待处理消息列表，**不清空队列** |
| `POST /api/reply` | 发送客服文本消息，body：`{"openid", "content", "idempotency_key"}` |
| `POST /api/reply-image` | 发送客服图片消息，body：`{"openid", "image_base64", "filename", "idempotency_key"}`，中继负责上传临时素材 |
| `POST /api/reply-video` | 发送客服视频消息，body：`{"openid", "video_base64", "filename", "title", "description", "idempotency_key"}`，上限 10MB |
| `POST /api/ack` | 删除已处理消息，body：`{"ids": [...]}` |
| `GET /api/userinfo?openid=...` | 获取访客昵称/头像（欢迎语用） |
| `POST /api/menu` | 创建自定义菜单，body 为微信菜单 JSON |

设计要点：

- **不 ack 就重投**：轮询取走不删除，worker 回复成功后 ack；崩溃或失败的消息下次轮询还会出现。
- **幂等键**：`/api/reply` 用 `idempotency_key` 防重复发送，重投时用同一个键不会发第二遍。
- **配额保护**：48 小时 / 5 条在中继侧强制执行；发送失败回滚配额，不白扣。
- **长度限制**：单条 content 上限 2000 字节，超限返回 413，调用方负责分段。

消息对象字段：`id`、`openid`、`msgtype`、`event`、`content`、`pic_url`、`recognition`（语音转文字）、`location_x/location_y/label`（位置）、`event_key`（菜单点击）、`msgid` 及时间戳。关注/取关/菜单点击等事件也以消息形式入队（`msgtype=event`）。

自定义菜单：中继更新后运行一次 `relay_client.py menu` 即可创建默认菜单（画图 / 查天气 / 小游戏：笑话、运势、帮助），菜单点击以 `event=CLICK` + `event_key` 入队，worker 按 key 响应。微信侧菜单生效可能有几分钟延迟。

## 安全须知

- `appsecret`、`WX_TOKEN`、`RELAY_TOKEN`、隧道 token 都是凭据：不要发到聊天、不要截图外传、不要提交到 Git。`.env` 已在 `.gitignore` 中。
- 访客隔离是**提示词层面**的，不是代码沙箱。只把二维码发给可信的人。
- 访客模式 worker 不读主人记忆、不披露主人私事、不做后果性动作（见 `muse/guest-worker-prompt.md`）。改提示词时不要削弱这些限制。
- 如果某个凭据曾经暴露（发过聊天、出现在截图里），部署后轮换它：重置 appsecret 并同步所有使用方、刷新隧道 token、改服务器 root 密码。

## 故障排查

- **`/healthz` 外网不通、IP 直连正常**：未备案域名被拦截，走 Cloudflare Tunnel（见上文）。
- **Cloudflare 1016 错误**：域名归 CF 管但缺指向隧道的 CNAME，手动补上。
- **客户端 403 / error 1010**：User-Agent 被 Cloudflare 拦截，确认客户端带了自定义 UA。
- **客户端 401**：存入 Muse 的 token 与服务器 `.env` 的 `RELAY_TOKEN` 不一致，常见原因是填的时候带上了 `RELAY_TOKEN=` 前缀或空格。服务器上验证：
  ```bash
  curl -s -H "Authorization: Bearer $(grep '^RELAY_TOKEN=' relay/.env | cut -d= -f2)" https://你的域名/api/pending
  ```
- **后台接口配置提交失败**：先确认 `https://你的域名/healthz` 通，再核对 Token 是否与 `.env` 的 `WX_TOKEN` 一致。
- **访客发消息没回复**：依次查中继队列（`/api/pending` 是否有消息）、Muse hook 是否启用、worker 是否报错、是否超过 48 小时/5 条配额。

## 目录结构

```
relay/    中继服务器（部署到你的小服务器）
  relay.py            中继本体，仅用 Python 标准库
  docker-compose.yml  中继 + Caddy
  Caddyfile           自动 HTTPS 反代
  install.sh          一键安装
  .env.example        配置模板
muse/     Muse 侧（装到你的 Muse 里）
  relay_client.py         轮询/回复/ack 客户端
  wx-relay-watch.sh       hook 轮询脚本
  guest-worker-prompt.md  访客模式 worker 提示词
```

## 许可证

MIT
