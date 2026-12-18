# 聚财MAX-MT 云端任务服务（可选组件）

这是云端与本地协同架构的 API 起点，不是已经部署的云服务。
部署前必须配置 HTTPS、身份认证、数据库持久化、密钥管理、访问审计、任务队列和租户隔离。
启动：`pip install fastapi uvicorn` 后运行 `uvicorn service:app --host 127.0.0.1 --port 54346`。
任务只接受授权网站、官方 API 或用户自有数据；任务创建时必须明确确认处理权限。


## 授权数据集筛选接口
`POST /screening` 接收 `source_url`、`criteria` 和 `authorization_confirmed`。数据源必须是用户有权处理的 JSON/CSV 数据集。JSON 可直接为数组，或包含 `records` / `data` 数组。每条记录必须含 `consent: true` 才可能进入结果。支持字段：gender、age、country、state、city、asset_value、property_value。资产和房产字段应是本人申报或明确授权提供的数据。普通网页 HTML 个人资料不会被转换为个人画像。


## 人员搜索网站限制
FastPeopleSearch、Whitepages 和 TruePeopleSearch 可在客户端“网站/API管理”页面手动打开，但云端采集服务会拒绝这些域名，避免自动抓取或汇总个人档案。不要尝试绕过网站访问限制或使用自动化方式收集个人资料。

可选服务默认使用 54346 避免占用比特浏览器的 54345。旧部署可设置 JUCAI_CLOUD_PORT 指向原有空闲端口。启动前配置 JUCAI_API_TOKEN。
