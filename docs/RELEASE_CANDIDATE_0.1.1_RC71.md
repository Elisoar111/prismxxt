# prismxxt 0.1.1-rc.71（Windows）

- 学习通登录改为prismxxt自己的 WebView2 窗口。官方页面可扫码或输入手机号密码，不启动外部 Edge / Chrome，也不把密码交给prismxxt。
- 登录凭据由学习通页面处理，prismxxt仅在受控窗口完成登录且官方个人空间能核实当前 UID 后，保存加密会话。关闭窗口不改变现有登录。
- 保留手动导入 Cookie。课程与自动化仍沿用原有浏览器入口。
