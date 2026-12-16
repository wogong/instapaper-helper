# ADR 0001 · 使用 Pagefind 为 Savings 提供静态全文搜索

2026-12-16 · 已采纳

## 背景

Savings 将收藏文章发布到 Cloudflare Pages。首页只展示标题、来源和摘要，读者还需要用原文或译文中的词句找回文章。把所有正文嵌入首页会让每次访问都下载整个文库。我们希望保留静态部署方式，并让已有文章直接参与搜索。

## 决策

使用 npm 锁定的 Pagefind 1.6.0 Extended。每次 `publish()` 写完首页和 RSS 后，先构建索引，再由 Wrangler 将文章、首页和索引一起发布。可在仓库根目录单独执行同一条构建命令。

```sh
node_modules/.bin/pagefind --site data/site --root-selector article --exclude-selectors footer
```

新旧文章页都用 `<article>` 包裹标题、作者、来源、AI 摘要、核心要点、原文和译文。选择这个根元素即可覆盖历史收藏，同时跳过首页和站点导航。排除 `footer` 可以避免版权声明干扰结果。

## 检索过程

1. 构建时，Pagefind 提取文章文本并分词，生成从词项到文章及命中位置的倒排索引。例如「人工智能」出现在文章 1 和 3，「软件开发」出现在文章 1 和 2，同时匹配两者的候选文章就是 1。
2. Pagefind 把压缩的索引分片、文章数据、JavaScript 和 WebAssembly 写入 `data/site/pagefind/`。Cloudflare Pages 只需提供这些静态文件。
3. 首次输入查询时，浏览器加载搜索模块和索引元数据，按需读取相关分片，在本地计算匹配结果和相关性。首页按相关性分页，每页最多对 20 条结果调用 `data()`，展示命中片段并高亮关键词。清空搜索后恢复按收藏时间倒序排列的第一页。

## 取舍

- 全站文章使用 `lang="zh-CN"`，共用中文索引。双语页面的原文和译文都参与检索。Extended 提供中文和日文分词能力，混排内容按页面语言处理。韩文可以按词或前缀检索。分词边界会影响召回，任意词中子串和语义相近的表达可能搜不到。
- 浏览器按需获取检索数据，首页仍包含全部文章的列表信息。JavaScript 禁用时，读者可以浏览完整列表。
- 每发布一篇文章都要重新扫描全站，构建时间和静态文件数量会随收藏量增长。索引构建失败时，任务停留在 `ready` 阶段，沿用现有重试机制，成功后再部署并回写 Instapaper。

## 参考

[Pagefind 工作原理](https://pagefind.app/) · [索引范围](https://pagefind.app/docs/indexing/) · [多语言支持](https://pagefind.app/docs/multilingual/) · [JavaScript API](https://pagefind.app/docs/api/)
