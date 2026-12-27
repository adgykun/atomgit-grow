# AtomGit 成长中心任务自动化

AtomGit（atomgit.com，原 GitCode）开发者成长中心的每日/周期任务，可以在 GitHub Actions 上按 cron 自动跑。
本仓库覆盖**所有可刷新的、能脚本执行的任务**，一次性任务（发布文章、发布课程等）不做：

| 任务 | 脚本 | 频率 |
| --- | --- | --- |
| 每日签到 + 登录态续期 | `atomgit_grow.py` | 每天 |
| 每日 Star 一个项目、每日更新项目 1 次、自动领奖 | `daily_tasks.py` | 每天 |
| 每日分享、每日查看推荐、每日访问 CANN 社区、AtomCode 月度访问、WebIDE 浏览 | `ui_tasks.py` | 每天 |
| CANN 课程学习（Run All Cells，1 节/天） | `cann_study.py` | 每天 |
| AtomCode 下载/登录/领取 + 一次对话 | `atomcode_daily.py` | 每天尝试 |

> 不自动化的部分：**发布文章 / 发布课程**（要审核通过并达到阅读/学习人数），以及各种一次性成就任务。
> 其余任务均按平台真实接口与前端行为完成，脚本幂等，重复触发只跳过。
> 自动化本身仍有风控风险，使用后果自负。

## 快速开始（GitHub Actions）

1. 在仓库 Settings → Secrets and variables → Actions 里配置下列 secret（见「凭据」一节，最少只要 `ATOMGIT_COOKIE`）；
2. 到 Actions 页选 `atomgit-grow` → Run workflow 手动跑一次，确认为绿；
3. 之后每 2 小时自动触发一次，异常会推飞书（见「异常告警」一节）。

本仓库是**公开仓库（public）**：公开仓库的 Actions 分钟数不计入账号额度，私有仓库才扣额度，**请保持 public**。

## 机制（2026-12-24 实测）

基址 `https://web-api.gitcode.com`，凭据为 cookie 中的 `GITCODE_ACCESS_TOKEN` /
`GITCODE_REFRESH_TOKEN`（JWT）。所有请求带 `Referer: https://atomgit.com/`。

| 用途 | 方法 | 路径 |
| --- | --- | --- |
| 查签到状态 | GET | `/uc/api/v1/task/sign_status` |
| 签到 | POST | `/uc/api/v1/task/sign-in` |
| 未完成任务 | GET | `/uc/api/v1/task/v2/uncompleted?limit=N` |
| 未领取奖励 | GET | `/uc/api/v1/task/unclaimed` |
| 一键领取（与页面按钮一致） | POST | `/uc/api/v1/task/claim-all` |
| 登录态续期 | POST | `/uc/api/v1/user/token/refresh?refresh_token=X` + `Authorization: Bearer <access>` |
| 每日 Star | POST | `/api/v2/projects/{id}/star` |
| 每日更新项目 | POST / PUT | `/api/v2/projects/{id}/repository/files`（新建 `daily-update.md`；已存在则 PUT 更新，避免重复运行 400） |

> 所有成长中心请求需带 `X-Platform: web` 等头，缺了签到会 400。

### 前端点击类任务（ui_tasks.py）
每日分享、每日查看推荐、每日访问 CANN 社区都是前端点击/浏览事件，纯接口不计分。
`ui_tasks.py` 走双通道：

1. **B（优先）**：Playwright 无头 Chromium 以 `zh-CN` 注入 cookie，真实点击「复制邀请链接」、
   点击推荐页首个卡片标题、打开 `/cann`（推荐页必须用中文界面：任务 59 只认
   `/api/v1/report?event_id=PC_PageClick` + `module_name="推荐_今日热门"`，
   英文界面发的是 `/api/v2/report` + `推荐_Trending today`，不会结算）；
2. **A（兜底）**：浏览器不可用或点击失败时，重放对应埋点
   `POST https://web-api.atomgit.com/api/v1/report?event_id=page_click`
   `{"button_name":"常规邀请_复制邀请链接_PC"}` /
   `POST .../api/v1/report?event_id=PC_PageClick`（携带 repo_id 与 `推荐_今日热门`）。

> 重放埋点属于伪造前端点击事件，风控风险高于真实点击；默认 B 失败才降级。
> 本地实测：headless 三项均按 B 通道通过（`method: browser`）。
> 推荐模块需等「TOP 1」渲染完成后再点，并校验 `/api/v1/report?event_id=PC_PageClick`
> 且 `module_name="推荐_今日热门"` 确实发出；任务结算有数十秒延迟，脚本会等待结算后
> 立刻调用 `POST /uc/api/v1/task/claim-all`（页面「一键领取」），未结算则重放兜底，
> `daily_tasks.py` 与 workflow 末尾也各兜底一次，杜绝任务停在「待领取」或「去完成」。

### CANN 课程学习（cann_study.py）
`cann-study-part`（每节 200 分，日上限 8 次，1 小时内结算）由 `cann_study.py` 完成：

1. 通过仓库树接口枚举 `quick_start / reference_practice / standard_course / tutorials / skills`
   下的全部 `.ipynb`（当前 26 节），按日期轮换挑一节（或用 `CANN_SECTION` 指定）；
2. 打开 `ai.atomgit.com/.../notebookcann?...&scanFilePath=<该节>.ipynb`，等 CANNLab 的 JupyterLab iframe 就绪；
3. 命令面板执行 **Run All Cells**，轮询 `.jp-OutputArea-output` 与 busy 状态，连续 3 次稳定且无 busy 即判定执行结束（默认上限 45 分钟）；
4. 平台按 scanFilePath 的 `.ipynb` 执行状态扫描结算，1 小时内到账。

> 注意：重复打开已完成的同一节不奖励，脚本按日期轮换；单节时长不定，workflow 给这一步单独 60 分钟超时、job 120 分钟。

### AtomCode（atomcode_daily.py）
成长中心 `month-use-atomcode` 要求：装 CLI → `login` → 任意一次对话。脚本：

1. 先查任务状态：待完成就走流程；已领则**每天仍尝试一次**（同日成功才跳过，失败允许当天重试，状态记在 `.atomcode-state.json` 并回写仓库）；
2. 没装或版本不符就 `curl install.sh | sh` 安装固定版本 `v5.3.1`（v5.3.0 已登录对话会报 `relative URL without a base`；钉定版本无官方清单，由脚本用 `PINNED_SHA256` 自校验，`ATOMCODE_PREFIX` 免 sudo；Actions 用 `actions/cache` 缓存二进制，避免依赖常 429 的 release API）；
3. `atomcode login` 打印 `https://acs.atomgit.com/s/<id>`，Playwright 带 cookie 点 **Authorize**；**等 login 进程自行退出并确认 `codingplan_status=available`** 后才继续——过早 kill 会导致 CodingPlan 模型配置（base_url）未落盘，对话报 `relative URL without a base`；
4. `atomcode -p "..."` 跑一次 headless 对话（失败退避重试 3 次；若仍报缺 base URL 则重新登录自愈；stderr 与 `status` 均写入报告便于排查）。

> CodingPlan 是 **7 天一轮**：有效期内重复 `atomcode login` 不会延长，过期后第一次 login 会自动领取新 7 天。
> 30 天的 Lite / Pro 档位是**积分兑换**（Lite 2,990 分、Pro 4,990 分），不是免费；`Limited Time Free` 只是文案。

### CodingPlan 到期续接（codingplan.py + codingplan_watch.py）

`GET https://web-api.atomgit.com/widget/api/v1/token_usage/codingplan_token_usage` 直接返回**秒级**
`claimed_at` / `expires_at` / `status`，以及 5 小时限流窗口 `reset_at` / `calls_used` / `call_limit`（300 次/5h）。

* 5 小时窗口只是用量限流，本仓库每 2 小时最多 1 次对话、实测用量 0%，**不需要卡窗口**；
* 真正要对齐的是 **7 天到期点**。GitHub cron 免费版是 best-effort（随机延迟甚至丢档），
  且 runner 冷启动 + Playwright/CLI 需要几十秒，无法保证零空窗；尽最大可能用三层把空窗压到最小：
  1. `atomcode_daily.py` 每档先查秒级 `expires_at`：若距到期 ≤ 15 分钟，在 runner 内守候到
     `expires_at + 5s` 再 login 续领；login 后轮询确认 `claimed_at` 刷新，结果写入报告；
  2. `codingplan-watch.yml` 每 30 分钟轻查一次 API（约 15 秒，不装浏览器/CLI）：
     距到期 ≤ 10 分钟时守候到到期点、已过期时立刻用 `workflow_dispatch`（不受 schedule 延迟影响）
     触发主 workflow 补领；同一轮过期 30 分钟内不重复触发；
  3. 过期超过 90 分钟仍未续上，按北京时间自然日推一条飞书，状态记在 `.codingplan-watch.json`。

## 定时任务

workflow `atomgit-grow` 用 `cron: '0 */2 * * *'`（每 2 小时一档，共 **12 档/天**）对抗 GitHub 免费版 schedule 3~7 小时的随机延迟；
每一步都先查状态，已完成/已跑过就跳过，全完成时整档空跑。

- 另配 `codingplan-watch`（`*/30 * * * *`）轻量盯 CodingPlan 到期点，到期窗口内用 `workflow_dispatch` 补触发；
- 并发组固定、不取消：cron 与手动触发不会双跑；
- 超时：job 120 分钟，CANN 步骤 60 分钟，AtomCode 步骤 20 分钟；
- 绝大多数步骤带 `continue-on-error`，单步失败不会中断后续任务，但**会被飞书告警捕获**。

## 异常告警（飞书）

告警在 workflow 的最后一步 `Feishu alert on anomaly`（`if: always()`）里发，触发条件：

- job 失败（例如签到 400、cookie 过期）；或
- `Run AtomGit grow` / `Run UI tasks` / `Run daily tasks` / `Run CANN study` / `Run AtomCode` 任一步骤执行失败（这类步骤是 `continue-on-error`，job 仍显示成功，所以必须单独判断）。

消息内容：失败项、job 状态、时间（Asia/Shanghai）、Actions 运行链接。正常跑完不发消息。

**配置**：

1. 飞书群里 → 群设置 → 群机器人 → 添加自定义机器人 → 复制 webhook 地址；
2. 仓库 Settings → Secrets → New repository secret，名字固定为 **`FEISHU_WEBHOOK`**，值是上一步的地址；
3. 想验证通道：手动 Run workflow，或故意填错 `ATOMGIT_COOKIE` 跑一次（会失败并告警），验证完记得改回来。

**换地址 / 关掉告警**：只改 secret 即可，代码不用动；把 secret 删掉则这一步只输出 warning，不推送。

**去重**：同一条异常（失败项组合）**8 小时内只提醒一次**，状态存在仓库根目录的 `.alert-state.json`（由 workflow 自动提交，只有指纹和时间戳）。cookie 真过期时不会每 2 小时轰炸。

**收不到告警时查**：secret 名字是否写错、机器人是否还在群里、Actions 日志里 `Feishu alert on anomaly` 步骤的输出（会打印 `feishu: {...}` 返回码，`code:0` 才是发送成功）。

## 凭据

仓库 Secrets（Settings → Secrets and variables → Actions）：

| Secret | 必填 | 说明 |
| --- | --- | --- |
| `ATOMGIT_COOKIE` | 是 | 完整 cookie 串；登录相关只需 `GITCODE_ACCESS_TOKEN` + `GITCODE_REFRESH_TOKEN`，其余可删 |
| `ATOMGIT_USERNAME` | 建议 | 账号名（如 `adgykun`），每日 Star/提交跳过自身项目时用 |
| `GH_PAT_WRITE` | 建议 | 含 `repo` 权限的 GitHub 令牌，用于续期后回写 `ATOMGIT_COOKIE`、以及提交 `.cann-state.json` 等状态 |
| `FEISHU_WEBHOOK` | 可选 | 飞书群机器人 webhook，配了才推异常告警 |
| `ATOMGIT_COOKIE_FILE` | 可选 | 本地用：cookie 文件路径；Actions 里一般不用填 |

cookie 获取：浏览器登录 atomgit.com 后，从 DevTools → Network → 任意请求头复制整行
Cookie（或 Cookie-Editor 导出）。

## 凭据自动续期

token 是 access(24h) + refresh(60天) 双令牌。脚本每次运行后调 refresh 接口滑动续期，
workflow 的「Write back refreshed cookie」步骤用 `gh secret set` 把轮换后的新 cookie
写回仓库 secret（依赖 `GH_PAT_WRITE`）。
续期失败只警告、不判 job 失败。

## 本地运行

```bash
pip install -r requirements.txt
export ATOMGIT_COOKIE_FILE=~/.atomgit-cookie   # 或 ATOMGIT_COOKIE=...
python atomgit_grow.py    # 签到 + 登录态续期
python daily_tasks.py     # 每日 Star / 更新项目 / 领奖
python ui_tasks.py        # 分享 / 看推荐 / CANN 访问（需 playwright install chromium）
python cann_study.py      # CANN 课程一节
python atomcode_daily.py  # AtomCode 下载/登录/对话
```

`daily_tasks.py` 也接受 Netscape 格式的 cookie 文件（Cookie-Editor 导出的那种），
`atomgit_grow.py` 要求 `ATOMGIT_COOKIE` 是 `name=value; ...` 串。

退出码：`0` 正常 · `1` 接口/任务失败 · `2` 配置错误或登录态失效。

## 常见问题

| 现象 | 原因与处理 |
| --- | --- |
| `sign-in failed: HTTP 400` | cookie 失效或请求头缺 `X-Platform: web`；重新登录导出 cookie 更新 `ATOMGIT_COOKIE` |
| 脚本退出码 2 | 登录态失效，同上 |
| AtomCode 步骤报 `'str' object is not callable` | 2026-12-24 的旧 bug（`page.url()` 当方法调用），已在 commit `b1caccc` 修复 |
| 每天都能收到告警 | 同一条异常 8 小时去重，若每天都来说明是真故障，看 Actions 日志对应步骤 |
| Actions 显示成功但任务没做 | 检查该步骤是不是 `continue-on-error`，看日志与飞书告警；正常跑完告警步骤会打印 `no anomaly` |

## 目录结构

```
atomgit_grow.py      签到 + 登录态续期（入口）
daily_tasks.py       Star / 更新项目 / 领奖 / 任务查询
ui_tasks.py          前端点击类任务（浏览器优先、埋点兜底）
cann_study.py        CANN 课程一节（Run All Cells）
atomcode_daily.py    AtomCode 下载/登录/对话
tests/               单元测试（workflow 里会跑）
.github/workflows/   cron 定时 workflow（含飞书告警）
```

## 免责声明

仅供个人学习交流，遵守平台服务条款，使用本项目产生的一切后果由使用者自行承担。