# Instapaper Helper 开发文档

更新于 2026-12-15。第一版已实现，本机和 Docker 离线测试通过。Instapaper 读取、模型调用及 Pages 首页发布已验证。

## 一期目标

用户继续通过 Instapaper 收藏文章。Helper 定期同步启用后新增的书签，直接从源站获取全文，生成中文摘要和必要的翻译，发布到公开静态站点 [Savings](https://savings.wogong.net)，再回写 Instapaper。

| 原书签状态 | Savings 页面 | Instapaper 操作 |
| --- | --- | --- |
| 中文，正文可读 | 中文摘要、要点、原文 | 更新原书签描述，保留原书签 |
| 非中文，正文可读 | 中文摘要、要点、双语全文 | 添加 `[双语] 中文标题`，校验通过后默认归档原书签 |
| 中文，正文缺失或为验证页 | 中文摘要、要点、修复后的全文 | 添加 `[全文] 原标题`，确认新书签正文可读后归档错误书签 |
| 非中文，正文缺失或为验证页 | 中文摘要、要点、双语全文 | 只新增一份 `[双语]`，校验通过后默认归档原书签 |
| Helper 获取、发布或回写失败 | 记录失败阶段 | 保留原书签，重试时从失败阶段继续 |

在 `.env` 中设置 `ARCHIVE_ORIGINAL_AFTER_BILINGUAL=false` 可保留双语版对应的原书签，包括正文缺失或为验证页的原书签。默认值为 `true`。

原书签是否可读与 Helper 能否获取源站全文分别判断。仅凭正文短或 API 超时无法确定原文损坏。微信公众号优先适配，知乎先走通用流程。

## 处理与恢复

1. 首次启用时记录同步起点，跳过历史收藏和 `savings.wogong.net` 的页面。分页读取新增书签，按原书签 ID 持久化任务后再推进同步进度。
2. 读取 Instapaper 的解析状态，用于判断原书签能否阅读。公开页面的正文独立取自源站。参见 [Bookmarks API](https://www.instapaper.com/developers/v2/reference/bookmarks) 和 [API 使用条款](https://www.instapaper.com/developers/overview/api-terms)。
3. 清洗源站 HTML，保留正文、标题层级、链接、列表、表格、图片说明及代码。移除脚本、事件属性和无关交互控件。下载全部正文图片并改写地址，微信图片优先检查 `data-src`。验证图片可读后再发布。
4. 通过 OpenAI Compatible 接口生成摘要及译文。将处理结果和完成阶段保存到 SQLite，避免因发布失败重复调用模型。
5. 生成静态首页和文章页，部署到 Cloudflare Pages。建议按原书签 ID 固定页面路径。检查线上正文和图片可访问后，按表中规则更新描述或提交新书签。
6. 新书签携带页面 URL、标题、短摘要及完整 HTML。回写时将摘要移到正文容器开头。保存返回的书签 ID，确认解析后的完整摘要在前 512 个非空白字符内开始，允许首尾和图片被过滤。若提交后响应丢失，先按页面 URL 查找已创建的书签，再决定是否重试。归档失败仅重试归档。

## 摘要与翻译

- 所有文章生成约 80～150 字的简体中文摘要和 3～5 条核心要点。短摘要用于列表描述，页面顶部展示两者。
- 总结与翻译模型可分别配置。建议用 `OPENAI_BASE_URL`、`OPENAI_API_KEY`、`SUMMARY_MODEL`、`TRANSLATION_MODEL` 提供配置。
- 非中文文章采用沉浸式双语对照，标题和每段正文均原文在上、译文在下。原文与译文直接写入 HTML，确保 Instapaper 清理样式后仍可阅读。
- 保留人名、产品名和常用技术术语，歧义术语首次出现时保留英文。跳过代码、命令、变量名和公式。长文按段落 ID 分批翻译，核对遗漏、重复和顺序，重试失败批次。

## 公开站点

首页的 Likes 入口指向 `/likes/`。首次同步读取 Instapaper 的历史点赞，之后通过增量同步更新。原书签和回写书签任一被点赞，已收录的文章就会显示一次，按收藏时间倒序排列。取消全部点赞后移出列表。

首页按收藏时间倒序排列。文章页公开展示全文、译文、原文标题、原作者、来源、原始发布时间和源站链接。缺失的元数据留空。公开转载需遵守来源许可。上线前填入站长联系方式。

> 本文收录自「来源」，作者为「原作者」。点击原文链接可访问源站。文章和图片版权归原权利人所有。本站用于个人阅读与学习存档，AI 生成的摘要及译文仅供参考。若您是权利人且不允许转载，请联系站长，我们会及时移除相关内容。

## 微信公众号访问实测

2026-12-15 使用同一篇用户提供的 `mp.weixin.qq.com/s/…` 图文链接。Instapaper 已保存书签，正文显示“当前环境异常，完成验证后即可继续访问”。复测使用原始链接，避免将样本标识写入仓库。

| 网络路径 | 请求方式 | 最终 HTTP 状态 | 页面结果 |
| --- | --- | --- | --- |
| 当前服务器直连 | curl、桌面 Chrome UA、Playwright 驱动 Chrome | 200 | 验证页 |
| 当前服务器已有代理 | curl、Playwright 驱动 Chrome | 200 | 验证页 |
| `ssh sh` 远端直连 | curl，禁用环境代理 | 200 | 重定向 1 次，18,165 字节，验证页 |
| 本机经 `sh` 临时 SOCKS5 隧道 | Playwright 驱动 Chrome，DOM 加载后等待 3 秒 | 200 | 验证页 |

Cloudflare Trace 对上述路径依次报告 US、HK、CN、CN，仅反映访问 Cloudflare 的出口。两次 `sh` 测试都出现“完成验证”，缺少 `#activity-name` 和 `#js_content`，正文图片数为 0。切换到这个国内出口仍无法获取该样本。单个样本无法判断其他文章的成功率或触发验证的原因。

### 复测与判定

在 `sh` 上可直接运行以下命令，将 `ARTICLE_URL` 设为待测原文链接。输出用于初筛，需结合实际 DOM 确认正文。

```sh
curl --noproxy '*' --location --silent --show-error --max-time 20 \
  --write-out '\nHTTP %{http_code} bytes=%{size_download} redirects=%{num_redirects}\n' \
  "$ARTICLE_URL" | grep -Eo '当前环境异常|完成验证|id="(activity-name|js_content)"|^HTTP .*'
```

- 页面显示验证提示且无有效正文时记录 `verification_required`，延迟重试。跳过 AI、发布、回写和归档。
- 网络故障、原文删除、解析失败分别记录。已删除的文章停止自动重试。
- 下一轮增加不同公众号的样本，分别记录正常图文、验证页和已删除文章的结果。

### GitHub 调研

| 项目 | 可参考的实现 |
| --- | --- |
| [wechat-article-reader](https://github.com/Rudy-114/wechat-article-reader/blob/490aa648b/src/wechat_article_reader/fetcher.py) | 区分验证页和文章页，必要时交给交互式浏览器处理 |
| [wechat-article-parser](https://github.com/huanjuedadehen/wechat-article-parser/blob/616b59c8a/src/wechat_article_parser/parser.py) | 提取富文本、`content_noencode` 和延迟加载的图片 |
| [wechat-article-exporter](https://github.com/wechat-article/wechat-article-exporter/blob/590710b3d/server/api/public/v1/download.get.ts) | 通过已知链接下载单篇文章，清洗 HTML 并转换格式 |

### 开源项目实测（2026-12-15）

当前服务器直连同一篇文章，各项目按上表链接固定提交。运行时未登录微信，也未手动完成验证。

| 项目 | 本地执行方式 | 同一链接的重复测试结果 |
| --- | --- | --- |
| wechat-article-parser `616b59c8a` | 用 uv 加载源码，调用 `parse(url)`，复测时设置 `include_raw_html=True` | 3 次成功，Markdown 长 10,618 字符，含标题元数据和 2 个图片地址 |
| wechat-article-reader `490aa648b` | `fetch(url, browser=mode, headless=True)`，分别使用 `never` 和 `always` | HTTP 和无头 Chrome 各 1 次，均为 `VERIFY_REQUIRED`，无正文。交互模式可等待用户完成验证 |
| wechat-article-exporter `590710b3d` | 用 Bun 调用 `download.get.ts` 的 HTML 分支，模拟 Nuxt 请求上下文、限流及无关评论依赖，保留实际网络请求和 `normalizeHtml` | 2 次成功。仅测试单篇下载处理函数，完整 Nuxt 服务未部署 |

两个成功项目返回相同标题。分别用 BeautifulSoup 对 `#js_content` 执行 `get_text(strip=True)`，得到逐字相同的 9,111 个字符，正文包含开头和结尾署名。两份 HTML 的图片地址一致。parser 单独返回的 `images` 列表与 DOM 地址列表有差异，两种来源均能下载并解码 JPEG（1000 × 857）和 PNG（953 × 433）。

建议首先接入 parser，保留原始 HTML 供清洗和图片本地化。两个成功项目都直接请求源站，客户端、请求头和访问时间存在差异，尚未确定触发验证的因素。重复测试来自同一篇文章，跨文章成功率待测。

## 运行与部署

从项目根目录运行。使用 `uv sync --frozen` 和 `npm ci` 安装锁定依赖。复制 `.env.example` 为 `.env` 并配置以下内容。

- `INSTAPAPER_ACCESS_TOKEN` 在 [注册应用](https://www.instapaper.com/developers/applications/create) 后进入 [应用列表](https://www.instapaper.com/developers/applications)，选择 Generate access token。参见 [个人账户认证](https://www.instapaper.com/developers/overview/authentication#accessing-your-own-account)。
- `OPENAI_BASE_URL` 填写兼容 Chat Completions 的服务地址（通常以 `/v1` 结尾）。设置 `OPENAI_API_KEY`、`SUMMARY_MODEL`、`TRANSLATION_MODEL`，两个模型可以相同，均需按提示返回 JSON。
- `CONTACT_EMAIL` 填写公开展示的站长邮箱。
- 同时配置 `TELEGRAM_BOT_TOKEN` 和 `TELEGRAM_CHANNEL_ID` 后，新增点赞在页面发布成功后推送标题、摘要和 Savings 链接。频道可填 @username 或 -100 开头的频道 ID，机器人需要频道发帖权限。历史点赞跳过推送，已成功发送的文章再次点赞也会跳过。推送失败在下轮同步重试。
- `CLOUDFLARE_ACCOUNT_ID` 和 `CLOUDFLARE_API_TOKEN` 对应目标帐号及有 Pages 编辑权限的令牌。使用生产分支为 `main` 的 Direct Upload 项目，项目名默认 `savings`，可用 `PAGES_PROJECT` 设置。首次使用时在 Pages 项目中绑定 `SITE_URL` 对应的域名 `savings.wogong.net`。参见 [Direct Upload](https://developers.cloudflare.com/pages/get-started/direct-upload/) 和 [自定义域名](https://developers.cloudflare.com/pages/configuration/custom-domains/)。

```sh
uv run instapaper-helper sync
```

首次成功请求会保存起点。从此时起新增的网页收藏进入队列，后续执行会实际公开发布并回写。`uv run instapaper-helper run` 每 60 秒独立轮询一次。文章逐篇生成、发布和回写，当前文章完成回写或记录失败后再处理下一篇。容器方式使用 `docker compose up -d --build`，Arcane GitOps 使用根目录的 `compose.yaml`，在部署端提供 `.env` 并持久化 `./data`。同一目录同时运行时通过文件锁防止重复处理。

`data/state.db` 保存同步起点、任务、错误和模型缓存，`data/site` 存放首页和按原书签 ID 分目录的正文与图片。每篇文章生成后立即调用 Wrangler 发布站点并校验回写。迁移时一起保留两者。任务失败从 5 分钟开始指数退避，最长 24 小时，可查看 `jobs.stage`、`error`、`retry_at` 和 `replacement`。部署失败会在下轮重新发布已生成的页面。

## 验收记录

- `uv run python -m unittest -v` 和 Docker 禁网环境下的测试通过。模拟接口覆盖增量筛选、中文与双语分流、验证页、解析不可用与限流、发布失败、提交后超时、正文校验及归档顺序。
- 最终 Docker 镜像通过本机直连抓取本文样本，生成本地 HTML 和两张本地图片，正文为 9,111 字符。此次摘要用测试数据替代。对其他公众号的适用性待测。
- 2026-12-15 已部署到 Cloudflare Pages，自定义域名 `savings.wogong.net` 的 HTTPS 首页返回 200。当前使用 Docker Compose 定时运行。实际调用 Magpie 已验证中英文摘要和双语翻译，所有模型请求携带 `agent: instapaper-helper`。更新 `.env` 后执行 `docker compose up -d --force-recreate` 重新加载。
- 已成功读取 Instapaper 并设置同步起点。真实新增收藏的文章发布、回写及客户端显示待验收。
