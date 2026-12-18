# GitHub Actions

- `ci.yml`：Push、Pull Request 和手动触发时运行 Python 编译、单元测试及正式 Logo 哈希校验。
- `build-windows.yml`：手动触发或推送 `v*` Tag 时在 Windows Runner 构建 `--onedir` 程序；Tag 构建会创建 GitHub Release。
