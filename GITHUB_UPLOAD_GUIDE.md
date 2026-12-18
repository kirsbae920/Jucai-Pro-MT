# GitHub 仓库上传与正式发布

## 1. 创建仓库

1. 在 GitHub 创建空仓库，建议名称 `jucai-pro-mt`。
2. 选择公开或私有；若公开，先确认你有权公开源码、图标、商标和所有第三方组件。
3. 不要勾选自动生成 README、License 或 `.gitignore`，本资源包已包含这些文件。

## 2. 上传源码

将本目录内的全部文件和隐藏目录（`.github` 等）放入仓库根目录。不要上传外层 ZIP，不要复制其他项目的 `.git` 目录。

```bash
git init
git branch -M main
git add .
git status --short
git commit -m "Initial public release"
git remote add origin https://github.com/<你的用户名>/jucai-max-mt.git
git push -u origin main
```

推送前务必检查 `git status`，确认没有 `.env`、本机配置、数据库、客户资料、导出表格、日志或访问密钥。`.gitignore` 是辅助措施，不是安全审查的替代品。

## 3. 检查 Actions

进入仓库的 **Actions** 页面，等待 CI 完成。CI 会安装依赖、编译 Python 文件、运行单元测试并校验正式图标。当前测试需要 Windows runner 和 Python 3.12；本地非 Windows 环境的缺失依赖测试失败不等于 Windows CI 已通过。

## 4. 构建 Windows 版本

在 Actions 中手动运行 **Build Windows Release**，下载 `聚财MAX-MT-Windows-x64` ZIP。检查解压后的程序能在干净 Windows 10/11 x64 环境启动，并完成导入、筛选、导出和数据目录备份/恢复测试。

正式发布前，逐项处理 `RELEASE_READINESS.md` 中的未完成验收项。不要把尚未验证的接口、地区覆盖或精度写成已支持功能。

## 5. 创建版本发布

确认版本号、更新 CHANGELOG.md，并提交后创建标签：

```bash
git tag v1.0.0
git push origin v1.0.0
```

标签会触发 Windows 构建，并将 ZIP 附加到 GitHub Release。版本号应按实际变更调整，不要在没有验收的情况下标为稳定版。
