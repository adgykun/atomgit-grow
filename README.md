# AtomGit 成长中心每日签到自动化

AtomGit（atomgit.com，原 GitCode）开发者成长中心是「登录即签到」：每天签到得积分，
连续签到有额外奖励。本仓库自动完成两件安全的事：**每日签到** + **领取已完成任务奖励**。

> 只自动化签到与领奖。Star 鸿蒙案例 / 发文章 / 发布作品等「真实社区行为」任务
> **不自动化**——需真实交互与创作，自动化等于刷分，易触发风控封号。

## 机制（2026-12-23 实测）

基址 `https://web-api.gitcode.com`，凭据为 cookie 中的 `GITCODE_ACCESS_TOKEN` /
`GITCODE_REFRESH_TOKEN`（JWT）。所有请求带 `Referer: https://atomgit.com/`。

| 用途 | 方法 | 路径 |
| --- | --- | --- |
| 查签到状态 | GET | `/uc/api/v1/task/sign_status` |
| 签到 | POST | `/uc/api/v1/task/sign-in` |
| 未完成任务 | GET | `/uc/api/v1/task/v2/uncompleted?limit=N` |
| 未领取奖励 | GET | `/uc/api/v1/task/unclaimed` |
| 登录态续期 | POST | `/uc/api/v1/user/token/refresh?refresh_token=X` + `Authorization: Bearer <access>` |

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
python atomgit_grow.py
```

退出码：`0` 正常 · `1` 接口/签到失败 · `2` 配置错误或登录态失效。

## GitHub Actions

`.github/workflows/atomgit-grow.yml` 每 4 小时六档 cron 错峰运行（脚本幂等，重复跑
只返回已签到）。仓库 Secrets 配置 `ATOMGIT_COOKIE`（+ 可选 `GH_PAT_WRITE` 供自动续期
回写）即可。登录态失效时 job 失败并提示更新 Cookie。

## 免责声明

仅供个人学习交流，遵守平台服务条款，使用本项目产生的一切后果由使用者自行承担。