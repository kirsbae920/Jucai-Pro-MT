# 聚财Pro MT 数据源与联网核对

点击「开始筛选」后，程序会在本地筛选完成后自动进行公开网页核对：对有明确企业/机构字段的记录检索企业公开网页；对每条匹配记录中明确提供的电话号码，单独使用该号码进行精确公开网页搜索。搜索来源目前为 DuckDuckGo HTML 与 Bing 网页搜索，程序会尝试读取搜索结果页面的公开标题、摘要和可访问网页的标题/描述。核对明细自动导出 Excel + CSV。统一导入入口不再要求用户把导入文件分为“已授权/未授权”两类；明确拒绝处理的记录仍会被排除，导入界面统一不代表取消数据处理的法律依据或网站访问限制。

**号码核对边界：** 公开网页命中只代表发现了号码相关网页线索，不证明号码当前分配、可接通、持有人身份或号码与导入记录的关系。无搜索结果不代表号码无效。要验证号码当前线路状态或持有人控制权，需使用合法授权的运营商/验证服务；本功能不发送短信、不反查个人身份，也不爬取人员搜索网站。

打开公开数据源页，选择来源，核对请求参数和地址，保存设置后测试或同步。公开来源默认开启，按需发起请求。界面提供缓存期限、入库量、同步时间、失败信息及离线检索。可在本地 JuCaiV2/config.json 配置 public_data.sources，勿用示例覆盖旧配置。.env.example 列出可用系统环境变量，程序不自动加载 .env。密钥优先取环境变量。

| 来源 | 参数和范围 |
| --- | --- |
| [SEC EDGAR](https://www.sec.gov/edgar/sec-api-documentation) | 用 CIK 分别读取申报和财务事实。设置包含真实联系邮箱的 User Agent |
| [Census ACS](https://www.census.gov/programs-surveys/acs/data/summary-file/getting-started.html) | 指定年份和州。无 Key 使用汇总文件，有 Key 可访问 API |
| [Data.gov](https://resources.data.gov/catalog-api/) | v4 目录以关键词检索。常规使用配置 DATA_GOV_API_KEY，测试额度有限 |
| [BLS](https://www.bls.gov/developers/api_faqs.htm) | 填写统计序列 ID 和起止年份，按服务额度使用 |
| [BEA](https://apps.bea.gov/) | 自配 Key 调用地区统计，无 Key 通过 FRED 读取 CAPCPI 加州人均收入序列 |
| [FRED](https://fred.stlouisfed.org/) | 按序列代码读取，默认 GDP |
| [纽约州企业登记](https://data.ny.gov/d/n9v6-gdp6) | 按企业名查登记数据。其他辖区可用 Data.gov 查目录，目录结果不代表企业已注册 |
| [zipcodes 3.0.1](https://pypi.org/project/zipcodes/) | 本地同步五位邮编或 *，含城市、州和区号。来源含 USPS ZIP Locale、UnitedStatesZipCodes.org、GeoNames，遵循上游许可及 CC BY 4.0 署名要求 |
| 已确认网页 | 从结果打开可用的来源网址，检查提取内容后确认入库。比特浏览器默认连接 http://127.0.0.1:54345，需本机已启动服务和有效窗口 |

外部数据按来源与归一化标识去重，保存 source_name、source_url、entity_key、raw_payload、updated_at、ttl_days、confidence。缓存未过期优先复用。遇限流按配置等待或重试，失败后检查日志与服务配额。应用内限速不能代替供应商账户的全局额度管理。

## 可选增强查询

Whitepages Pro 与通用插件默认关闭，独立于公开同步。确认有合法依据、服务合同与配额后再开启，配置 HTTPS 地址、X-Api-Key、超时、每分钟请求数、重试次数、批量上限及 TTL。手动确认后才查询。Whitepages 预设 https://api.whitepages.com 与 /v2/person、/v2/phone、/v2/property。接口按指定约定实现，实际字段及可用路径须先与账户文档核对。示例仅展示结构，使用时换为有权查询的参数。

~~~json
{"kind":"person","params":{"name":"Example Name"}}
~~~

通用插件使用相对 path 与 params 对象。外部返回的缺失值保持为空，冲突需人工复核。不要向不受信任的自定义地址提交密钥。

## 混合资料导入后的自动联网核对

导入批次提交时会自动触发在线核对，并生成 `mt_auto_verification` 记录。个人记录会执行电话格式检查、邮编参考数据比对；存在地址时，实时请求美国人口普查局 Census Geocoder，将输入地址与官方地理地址库比对城市、州和邮编。企业记录会实时请求纽约州公开企业登记数据集，按企业名称进行精确匹配。每条记录保存核对状态、逐字段结果、来源网址、在线返回摘要及 UTC 核对时间，不覆盖原始联系人字段。网络请求失败会记录为“在线查询失败”，不会伪装成通过。

在线来源的适用范围：Census Geocoder 只核对美国地址的地理编码及地区字段，不证明某个人真实居住、身份或与地址的关系；纽约州登记接口只覆盖纽约州公开企业数据，不代表全美企业注册核验。电话号码在任务筛选阶段会额外执行逐号码公开网页精确搜索；该搜索只提供网页线索，不验证号码运营商、线路状态、可接通性或持有人身份。若要查询运营商/线路类型，需要配置并获准使用相应服务的正式 API，不会爬取 Whitepages/TruePeopleSearch 个人档案或绕过访问控制、服务条款和配额。网络不可用、数据源无结果或州份不覆盖时，结果为待复核/查询失败。
