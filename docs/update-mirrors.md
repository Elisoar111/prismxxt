# prismxxt 更新加速：GitHub API 代理、下载代理与官方回退

## 零配置方案
不使用对象存储、自建 CDN 或需要注册的镜像服务。
- 官方权威：版本、更新日志和安装包 SHA-256 `digest` 以 GitHub Release 元数据为准。
- 检查更新：优先使用可转发 `api.github.com` 的加速线路（当前为 `gh-proxy.com`），失败后回退 GitHub 官方 API。
- 安装包下载：可在设置中选择 `gh-proxy.org`、`v4.gh-proxy.org`、`v6.gh-proxy.org`、`gh-proxy.com` 或 `ghfast.top`，失败时按顺序切换。
- 默认自动模式：所选加速线路 → 其余加速线路 → GitHub 官方资产地址。

## 地址映射
官方地址：
`https://github.com/Elisoar111/prismxxt/releases/download/<tag>/<asset>.exe`

代理地址：
`https://gh-proxy.org/https://github.com/Elisoar111/prismxxt/releases/download/<tag>/<asset>.exe`
`https://v4.gh-proxy.org/https://github.com/Elisoar111/prismxxt/releases/download/<tag>/<asset>.exe`
`https://v6.gh-proxy.org/https://github.com/Elisoar111/prismxxt/releases/download/<tag>/<asset>.exe`
`https://gh-proxy.com/https://github.com/Elisoar111/prismxxt/releases/download/<tag>/<asset>.exe`
`https://ghfast.top/https://github.com/Elisoar111/prismxxt/releases/download/<tag>/<asset>.exe`

API 检查地址：
`https://gh-proxy.com/https://api.github.com/repos/Elisoar111/prismxxt/releases/...`

地址必须匹配本仓库公开 Release 文件，拒绝外部任意 URL、查询参数、认证 Cookie 和 Token。只允许预设 HTTPS 代理域名及 GitHub 的已知文件 CDN 重定向域名。

## 下载安全与恢复
- 代理只转发公开元数据和安装包字节；仓库归属、Release 资产地址和 SHA-256 仍按 GitHub 发布信息校验。
- 任一来源下载失败后切换到下一来源；下载片段以 SHA-256 区分，使用 HTTP Range 续传。
- 服务器不支持 Range（返回 200）则覆写旧片段；返回有效 206 且 Content-Range 匹配才允许追加。
- 文件完整计算 SHA-256 以后才会重命名为正式 EXE；错误页面、损坏下载不会作为安装包展示，也不会自动执行。
- 从公共代理下载时，对方会看到请求中的文件 URL 及网络来源地址；禁止经公共代理传输登录会话、私人文件、API Token。
- 公共代理随时可能关闭、限速或变更行为，因此没有速度保证；GitHub 官方下载始终保留。

## 功能边界
- `gh-proxy.org`、`v4.gh-proxy.org`、`v6.gh-proxy.org` 和 `ghfast.top` 目前只适合代理 `github.com` 资产；检查更新会改用支持 API 的 `gh-proxy.com`，再回退官方 API。
- 无需国内 CDN 或 ICP 备案；这不是自有国内 CDN 服务。
- 新版暂不支持实时下载百分比或自动运行安装包，用户关闭 prismxxt 后手动安装。
- 发布前验收 Python、React 和 Windows 构建；真实国内网络上的下载速度与回退仍需真机验证。
