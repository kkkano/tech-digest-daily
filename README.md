<p align="center">
  <img src="ReadmeImages/logo.png" alt="Tech Digest Daily Logo" width="400">
</p>

<h1 align="center">Tech Digest Daily</h1>

<p align="center">
  <b>开源、可 Fork 的中文 AI 情报日报</b><br>
  <sub>每日北京时间 06:37 自动聚合多源资讯，经 AI 评分编辑与事实核验后推送极简报刊风 HTML 邮件</sub>
</p>

<p align="center">
  <img src="https://img.shields.io/badge/GitHub-Actions-2088FF?style=for-the-badge&logo=github-actions&logoColor=white" alt="GitHub Actions">
  <img src="https://img.shields.io/badge/Python-3.11+-3776AB?style=for-the-badge&logo=python&logoColor=white" alt="Python">
  <img src="https://img.shields.io/badge/License-MIT-green?style=for-the-badge" alt="License">
</p>

---

## 核心特性

- **多源聚合**：默认启用 GitHub Trending、Hacker News、HF Daily Papers、12 个 AI 官方/媒体 RSS（可在 `config/feeds.json` 增删）、V2EX、Reddit、linux.do 与 X；Product Hunt / Dev.to 默认关闭。
- **报刊式精选与事实核验**：按 5 维加权评分输出 `01 模型与产品发布`、`02 开源项目`、`03 论文研究`、`04 行业动态`、`05 社区热议` 五栏（12–20 条正文，单源 `<= 4`）+ 快讯；对 Top 4 抓原文核验并经确定性 URL 白名单门禁，真实 Star / 得分 / 评论数由代码直填，单期约 5–7 次 LLM 调用。
- **邮箱兼容与安全**：极简纸感报刊风 HTML（纯 `table` 单栏 + `<!--[if mso]>` 680px，零 Flex/Grid/JS/外链资源，95 KB 防 Gmail 裁剪门禁）；零密钥入库，默认 AI 不可用时严格失败不发空邮件。

---

## 效果预览

<p align="center">
  <img src="ReadmeImages/preview-desktop.png" alt="桌面端头版与今日看点预览" width="760">
</p>
<p align="center">
  <img src="ReadmeImages/preview-mobile-top.png" alt="手机端报头与头条预览" width="260">&nbsp;&nbsp;&nbsp;&nbsp;
  <img src="ReadmeImages/preview-mobile-footer.png" alt="手机端快讯与来源状态胶囊预览" width="260">
</p>

---

## 快速部署

1. **Fork** 本仓库，进入 **Settings → Secrets and variables → Actions**。
2. 配置必填 **Secrets**：
   - `TO_EMAIL`：收件邮箱
   - 邮件通道二选一：`RESEND_API_KEY`（推荐），或 `SMTP_SERVER` / `SMTP_PORT` / `SMTP_USER` / `SMTP_PASSWORD`
   - `LLM_API_KEY`：OpenAI 兼容接口 Key
3. 配置必填 **Variables**：
   - `LLM_API_URL`：接口 Base URL（如 `https://api.openai.com/v1`）
   - `LLM_MODEL`：主模型名（推荐非思考模型如 `glm-5.3`；思考模型耗尽配额时会自动回退 `LLM_FAST_MODEL`）
   - `LLM_FAST_MODEL`（可选）：快速模型名，未设时复用 `LLM_MODEL`
4. 到 **Actions → Tech Digest Daily → Run workflow**，先设 `dry_run=true` 下载 `tech-digest-preview` 预览，确认无误后等待每日定时投递。

---

## 常用可选配置

| 类型 | 名称 | 说明 |
| --- | --- | --- |
| Secret | `TAVILY_API_KEY` / `KEENABLE_API_KEY` / `TINYFISH_API_KEY` / `STEP_SEARCH_API_KEY` | 任配其一即开启盲区补搜与受限源检索兜底（支持逗号分隔或 `_2`..`_6` 多 Key） |
| Secret | `SOURCE_PROXY_URL` | 受限网络调试代理（默认仅代理 Reddit / linux.do / X / HF 等受限域，异常自动回退） |
| Secret | `GITHUB_TOKEN` / `REDDIT_CLIENT_ID` / `REDDIT_CLIENT_SECRET` / `V2EX_API_TOKEN` / `LINUXDO_COOKIE` / `X_BEARER_TOKEN` | 提升对应源配额或直连覆盖 |
| Variable | `DIGEST_TIMEZONE` / `STREAM_WINDOW_HOURS` / `MAX_LLM_CALLS` / `ALLOW_NO_AI_FALLBACK` | 默认 `Asia/Shanghai` / `36` / `30` / `false` |

> 完整开关（如 `ENABLE_PRODUCTHUNT`、`ENABLE_DEVTO`、`SEARCH_PROVIDER_ORDER`、`RESEND_FROM_EMAIL`）见 `src/config.py`。

---

## 本地运行

```bash
pip install -r requirements.txt

# 离线测试
PYTHONPATH=src python -m compileall src tests
PYTHONPATH=src python -m unittest discover -s tests -v

# 本地预览（不发件、不写 data/history.json，产物在 output/preview_digest.html）
DRY_RUN=true PYTHONPATH=src python src/main.py
```

---

## License

[MIT](LICENSE)
