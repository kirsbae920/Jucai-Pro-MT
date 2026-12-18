# 聚财MAX-MT Windows 验收

1. 在 Windows 10 或 11 x64 安装 Python 3.12 与启动器。关闭旧版，备份用户目录中的 JuCaiV2，包括数据库和配置。
2. 将项目解压至可写目录，运行 install.bat、run.bat。启动失败时用 diagnose_windows.bat 查看 Python，检查 JuCaiV2/logs/crash.log。
3. 核对历史任务、旧配置、窗口图标与任务栏图标。创建测试任务，检查导入、暂停、取消、重启续传、筛选、翻页、简洁和详细导出。打开导出文件核对行数与号码。
4. 在设置里核对比特浏览器端口，启动本地服务，检查窗口数、打开来源和确认回写。外部服务用合法测试账户逐项核验。
5. 运行 build_windows_exe.bat，确认 dist\聚财MAX-MT\聚财MAX-MT.exe 及资源核验成功。复制整个目录到未安装 Python 的电脑，保留 _internal，复测离线启动、邮编同步和网页显示。
6. 升级时替换程序目录，保留用户数据。回退前关闭程序，使用与旧版配套的备份。
