# 贡献指南

感谢关注聚财MAX-MT。提交贡献前请先阅读 README.md、SECURITY.md 与数据源说明。

## 开发环境

- Windows 10/11 x64
- Python 3.12 x64
- `python -m pip install -r requirements.txt`

## 提交前检查

```powershell
python -X utf8 -m compileall -q .
python -X utf8 -m unittest discover -s tests -v
python -X utf8 verify_logo.py
```

请为修复或新增逻辑补充测试。不要提交运行数据、数据库、密钥、API 响应中的个人信息或构建目录。

## 数据与隐私要求

- 不添加绕过拒绝/退订状态的逻辑。
- 不把未知授权状态解释为已授权。
- 不以地址地理编码推断个人居住事实。
- 不添加对个人资料网站的大规模抓取。
- 第三方 API 必须保留明确配置、凭证管理、速率限制和错误状态。
- 对在线结果保留来源、查询时间和不确定性，不得将“未找到”包装成“确认不存在”。

## Pull Request

描述变更动机、影响范围、测试方式和可能的迁移影响。涉及外部服务时说明所需凭证、条款和费用，不要在 PR 中粘贴真实密钥。
