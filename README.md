# AtomGit 成长中心每日签到自动化

AtomGit（atomgit.com，原 GitCode）开发者成长中心是「登录即签到」：每天签到得积分，
连续签到有额外奖励。本仓库自动完成每日可刷新的任务：**每日签到**、**每日 Star 一个项目**、**每日更新项目1次**、
**领取已完成任务奖励**。

> 只自动化签到与领奖。Star 鸿蒙案例 / 发文章 / 发布作品等「真实社区行为」任务
> **不自动化**——需真实交互与创作，自动化等于刷分，易触发风控封号。

## 机制（2026-12-24 实测）

基址 `https://web-api.gitcode.com`，凭据为 cookie 中的 `GITCODE_ACCESS_TOKEN` /
`GITCODE_REFRESH_TOKEN`（JWT）。所有请求带 `Referer: https://atomgit.com/`。

| 用途 | 方法 | 路径 |
| --- | --- | --- |
| 查签到状态 | GET | `/uc/api/v1/task/sign_status` |
| 签到 | POST | `/uc/api/v1/task/sign-in` |
| 未完成任务 | GET | `/uc/api/v1/task/v2/uncompleted?limit=N` |
| 未领取奖励 | GET | `/uc/api/v1/task/unclaimed` |
| 登录态续期 | POST | `/uc/api/v1/user/token/refresh?refresh_token=X` + `Authorization: Bearer <access>` |
| 每日 Star | POST | `/api/v2/projects/{id}/star` |
| 每日更新项目 | POST | `/api/v2/projects/{id}/repository/files`（提交 `daily-update.md`） |

> 所有成长中心请求需带 `X-Platform: web` 等头，缺了签到会 400。

### 前端点击类任务（ui_tasks.py）
每日分享、每日查看推荐、每日访问 CANN 社区都是前端点击/浏览事件，纯接口不计分。
`ui_tasks.py` 走双通道：

1. **B（优先）**：Playwright 无头 Chromium 注入 cookie，真实点击「Copy invite link」、
   点击推荐页首个卡片标题、打开 `/cann`；
2. **A（兜底）**：浏览器不可用或点击失败时，重放对应埋点
   `POST https://web-api.atomgit.com/api/v1/report?event_id=page_click`
   `{"button_name":"常规邀请_复制邀请链接_PC"}` /
   `POST .../api/v2/report?event_id=PC_PageClick`（携带 repo_id）。

> 重放埋点属于伪造前端点击事件，风控风险高于真实点击；默认 B 失败才降级。
> 本地实测：headless 三项均按 B 通道通过（`method: browser`）。

### CANN 课程学习（cann_study.py）
`cann-study-part`（每节 200 分，日上限 8 次，1 小时内结算）由 `cann_study.py` 完成：

1. 通过仓库树接口枚举 `quick_start / reference_practice / standard_course / tutorials / skills`
   下的全部 `.ipynb`（当前 26 节），按日期轮换挑一节（或用 `CANN_SECTION` 指定）；
2. 打开 `ai.atomgit.com/.../notebookcann?...&scanFilePath=<该节>.ipynb`，等 CANNLab 的 JupyterLab iframe 就绪；
3. 命令面板执行 **Run All Cells**，轮询 `.jp-OutputArea-output` 与 busy 状态，连续 3 次稳定且无 busy 即判定执行结束（默认上限 45 分钟）；
4. 平台按 scanFilePath 的 `.ipynb` 执行状态扫描结算，1 小时内到账。

> 注意：重复打开已完成的同一节不奖励，脚本按日期轮换；单节时长不定，workflow 给这一步单独 60 分钟超时、job 120 分钟。

### 仍无法自动化的两项
- 无（CANN 课程学习已由 `cann_study.py` 自动执行，见上节）
- 发布文章 / 发布课程：需审核通过并达到阅读/学习人数，无法自动化。

## 凭据

| 变量 | 说明 |
| --- | --- |
| `ATOMGIT_COOKIE` | 完整 cookie 串；登录相关只需 `GITCODE_ACCESS_TOKEN` + `GITCODE_REFRESH_TOKEN`，其余可删 |
| `ATOMGIT_COOKIE_FILE` | 本地文件路径；未设置时尝试 `~/.atomgit-cookie` |

cookie 获取：浏览器登录 atomgit.com 后，从 DevTools → Network → 任意请求头复制整行
Cookie（或 Cookie-Editor 导出）。

## 凭据自动续期

token 是 access(24h) + refresh(60天) 双令牌。脚本每次运行后调 refresh 接口滑动续期，
workflow 的「Write back refreshed cookie」步骤用 `gh secret set` 把轮换后的新 cookie
写回仓库 secret（依赖 `GH_PAT_WRITE` secret，存含 `repo` 权限的本人令牌）。
续期失败只警告、不判 job 失败。

## 本地运行

```bash
pip install -r requirements.txt
export ATOMGIT_COOKIE_FILE=~/.atomgit-cookie   # 或 ATOMGIT_COOKIE=...
python atomgit_grow.py    # 签到 + 登录态续期
python daily_tasks.py     # 每日 Star / 更新项目 / 领奖
```

`daily_tasks.py` 也接受 Netscape 格式的 cookie 文件（Cookie-Editor 导出的那种），
`atomgit_grow.py` 要求 `ATOMGIT_COOKIE` 是 `name=value; ...` 串。

退出码：`0` 正常 · `1` 接口/签到失败 · `2` 配置错误或登录态失效。

## GitHub Actions

`.github/workflows/atomgit-grow.yml` 每 4 小时六档 cron 错峰运行（脚本幂等，重复跑
只返回已签到）。仓库 Secrets 配置 `ATOMGIT_COOKIE`（+ 可选 `GH_PAT_WRITE` 供自动续期
回写）即可。登录态失效时 job 失败并提示更新 Cookie。

## 免责声明

仅供个人学习交流，遵守平台服务条款，使用本项目产生的一切后果由使用者自行承担。