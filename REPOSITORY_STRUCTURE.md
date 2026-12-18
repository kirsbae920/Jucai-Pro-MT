# 聚财MAX-MT 代码导航

- phoenix_v2/main.py 为桌面入口，根目录 main.py 兼容旧启动方式。tasks.py、sources.py、browser.py 分别负责任务、来源和窗口操作。
- core/stream_importer.py、scale_engine.py、contact_store.py 处理输入、检查点和数据库。result_view.py 负责筛选、分页与导出。
- core/ports.py、data_engine.py、third_party_provider.py 处理配置、缓存和适配器。
- cloud 为保留的可选服务，桌面本地功能独立运行。
- tests 为离线回归测试。scripts/benchmark_10m.py 生成合成数据。
- verify_logo.py 与 logo_protection_manifest.json 校验三份图标。.github/workflows 包含检查与构建任务。
