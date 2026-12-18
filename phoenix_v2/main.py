# -*- coding: utf-8 -*-
"""
聚财MAX-MT - Windows 10/11 中文版
本地授权联系人管理与多网页资料整理工具。
仅处理用户有权访问且已获得适当授权/同意的数据；不提供社交平台批量抓取、
绕过登录/验证码/访问限制或自动群发功能。
"""

import os, sys, csv, json, sqlite3, webbrowser, xml.etree.ElementTree as ET, subprocess, shutil, time, re, hashlib, requests, websocket, logging, traceback, faulthandler
from pathlib import Path
from datetime import datetime
from urllib.parse import urlparse

from PySide6.QtCore import (
    Qt,
    QUrl,
    QTimer,
    QTime,
    QThread,
    Signal,
    qInstallMessageHandler,
)
from PySide6.QtWidgets import (
    QApplication,
    QMainWindow,
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QLineEdit,
    QComboBox,
    QSpinBox,
    QCheckBox,
    QTableWidget,
    QTableWidgetItem,
    QFileDialog,
    QMessageBox,
    QGroupBox,
    QFormLayout,
    QDialog,
    QDialogButtonBox,
    QTextEdit,
    QHeaderView,
    QPlainTextEdit,
    QGridLayout,
    QProgressDialog,
    QSplitter,
    QStackedWidget,
    QTabWidget,
    QTabBar,
    QButtonGroup,
    QDoubleSpinBox,
    QInputDialog,
    QTimeEdit,
    QColorDialog,
    QScrollArea,
    QFrame,
)
from PySide6.QtGui import QFont, QIcon, QPixmap, QIntValidator, QDoubleValidator
from PySide6.QtWebEngineWidgets import QWebEngineView

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from core.ports import load_config, atomic_json
from core.contact_store import ensure_contacts, meta, connect, rebuild
from core.data_engine import initialize
from phoenix_v2.tasks import Tasks, button
from phoenix_v2.browser import Browser
from phoenix_v2.sources import SourcePage
from contextlib import closing

APP_DIR = Path.home() / "JuCaiV2"  # 保留既有目录，避免升级时丢失用户数据库
APP_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH = APP_DIR / "phoenix_v2.db"
LOCAL_API_DEFAULT = "http://127.0.0.1:54345"


class OptionalNumberEdit(QLineEdit):
    """Numeric filter editor; an empty value means no lower/upper bound."""

    def __init__(self, integer=False, parent=None):
        super().__init__(parent)
        self.integer = bool(integer)
        self.setPlaceholderText("留空不限")
        self.setMinimumHeight(34)
        if self.integer:
            self.setValidator(QIntValidator(0, 2147483647, self))
        else:
            validator = QDoubleValidator(0.0, 1.0e100, 8, self)
            validator.setNotation(QDoubleValidator.StandardNotation)
            self.setValidator(validator)

    def value(self):
        text = self.text().strip().replace(",", "")
        if not text:
            return None
        try:
            return int(text) if self.integer else float(text)
        except (TypeError, ValueError, OverflowError):
            return None

    def setValue(self, value):
        if value is None or str(value).strip() == "":
            self.clear()
        else:
            self.setText(str(int(value) if self.integer else value))

    def set_unlimited(self):
        self.clear()


def resource_path(relative_name):
    """Resolve bundled assets in PyInstaller builds and source-folder layouts."""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    candidate = base / relative_name
    if candidate.exists():
        return candidate
    parent_candidate = base.parent / relative_name
    if parent_candidate.exists():
        return parent_candidate
    return candidate


SCHEMA = """
CREATE TABLE IF NOT EXISTS websites (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 name TEXT NOT NULL,
 url TEXT NOT NULL,
 api_url TEXT DEFAULT '',
 category TEXT DEFAULT '其他网页',
 access_method TEXT DEFAULT '手动/授权数据导入',
 status TEXT DEFAULT '未验证',
 notes TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS companies (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 company_name TEXT NOT NULL,
 website TEXT DEFAULT '',
 country TEXT DEFAULT '',
 state TEXT DEFAULT '',
 city TEXT DEFAULT '',
 industry TEXT DEFAULT '',
 registration_id TEXT DEFAULT '',
 source_url TEXT DEFAULT '',
 notes TEXT DEFAULT '',
 consent_or_basis TEXT DEFAULT '',
 created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS task_logs (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 task_id INTEGER,
 task_name TEXT DEFAULT '',
 event TEXT NOT NULL,
 detail TEXT DEFAULT '',
 created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS collection_tasks (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 task_name TEXT NOT NULL,
 source_url TEXT NOT NULL,
 schedule_note TEXT DEFAULT '',
 run_time TEXT DEFAULT '09:00',
 status TEXT NOT NULL DEFAULT '待执行',
 last_run TEXT DEFAULT '',
 created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS filter_presets (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 preset_name TEXT NOT NULL UNIQUE,
 criteria_json TEXT NOT NULL,
 created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS import_issues (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 source_file TEXT DEFAULT '',
 row_number INTEGER,
 reason TEXT NOT NULL,
 raw_json TEXT DEFAULT '',
 created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS public_data_sources (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 source_key TEXT NOT NULL UNIQUE,
 display_name TEXT NOT NULL,
 category TEXT NOT NULL,
 endpoint TEXT NOT NULL,
 enabled INTEGER NOT NULL DEFAULT 0,
 last_checked TEXT DEFAULT '',
 last_status TEXT DEFAULT '未检测',
 last_error TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS public_data_cache (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 source_key TEXT NOT NULL,
 cache_key TEXT NOT NULL,
 payload_json TEXT NOT NULL,
 fetched_at TEXT NOT NULL,
 expires_at TEXT DEFAULT '',
 UNIQUE(source_key, cache_key)
);
CREATE INDEX IF NOT EXISTS idx_public_cache_source ON public_data_cache(source_key, fetched_at DESC);
CREATE TABLE IF NOT EXISTS collection_records (
 id INTEGER PRIMARY KEY AUTOINCREMENT,
 page_title TEXT DEFAULT '',
 source_url TEXT NOT NULL,
 captured_text TEXT DEFAULT '',
 structured_json TEXT DEFAULT '',
 capture_mode TEXT DEFAULT 'auto',
 created_at TEXT NOT NULL,
 reviewed INTEGER NOT NULL DEFAULT 0,
 fingerprint TEXT DEFAULT '',
 reviewed_at TEXT DEFAULT '',
 review_note TEXT DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_collection_source_created ON collection_records(source_url, created_at DESC);
"""


class Database:
    def __init__(self):
        self.conn = sqlite3.connect(DB_PATH, timeout=8.0)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA busy_timeout=8000")
        try:
            self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA synchronous=NORMAL")
        except sqlite3.Error:
            logging.getLogger("聚财MAX-MT").exception(
                "启用 SQLite WAL 模式失败，继续使用当前数据库模式"
            )
        self.conn.executescript(SCHEMA)
        ensure_contacts(self.conn, repair=False)
        # Upgrade existing databases without deleting user data.
        site_cols = {r[1] for r in self.conn.execute("PRAGMA table_info(websites)")}
        if "api_url" not in site_cols:
            self.conn.execute("ALTER TABLE websites ADD COLUMN api_url TEXT DEFAULT ''")
        task_cols = {
            r[1] for r in self.conn.execute("PRAGMA table_info(collection_tasks)")
        }
        if "run_time" not in task_cols:
            self.conn.execute(
                "ALTER TABLE collection_tasks ADD COLUMN run_time TEXT DEFAULT '09:00'"
            )
        collection_cols = {
            r[1] for r in self.conn.execute("PRAGMA table_info(collection_records)")
        }
        if "fingerprint" not in collection_cols:
            self.conn.execute(
                "ALTER TABLE collection_records ADD COLUMN fingerprint TEXT DEFAULT ''"
            )
        if "reviewed_at" not in collection_cols:
            self.conn.execute(
                "ALTER TABLE collection_records ADD COLUMN reviewed_at TEXT DEFAULT ''"
            )
        if "review_note" not in collection_cols:
            self.conn.execute(
                "ALTER TABLE collection_records ADD COLUMN review_note TEXT DEFAULT ''"
            )
        # Backfill fingerprints for records created by earlier versions.
        legacy_rows = self.conn.execute(
            "SELECT id,source_url,captured_text FROM collection_records WHERE COALESCE(fingerprint,'')=''"
        )
        for legacy in legacy_rows:
            normalized = (
                re.sub(r"\s+", " ", legacy["captured_text"] or "").strip().casefold()
            )
            digest = hashlib.sha256(
                (
                    (legacy["source_url"] or "").rstrip("/").casefold()
                    + "\n"
                    + normalized
                ).encode("utf-8")
            ).hexdigest()
            self.conn.execute(
                "UPDATE collection_records SET fingerprint=? WHERE id=?",
                (digest, legacy["id"]),
            )
        self.conn.commit()
        self.conn.execute(
            "CREATE INDEX IF NOT EXISTS mt_page_content ON collection_records(fingerprint)"
        )
        self.seed_sites()
        self.config = load_config(
            APP_DIR,
            Path(sys.executable).parent
            if getattr(sys, "frozen", False)
            else PROJECT_ROOT,
        )
        initialize(self.conn, self.config)
        self.conn.execute("PRAGMA busy_timeout=150")
        try:
            self.conn.execute("PRAGMA optimize")
        except sqlite3.Error:
            logging.getLogger("聚财MAX-MT").exception("SQLite optimize 执行失败")

    @staticmethod
    def daily_backup():
        folder = APP_DIR / "backups"
        folder.mkdir(exist_ok=True)
        target = folder / f"聚财MAX-MT_local_{datetime.now():%Y%m%d}.db"
        if target.exists():
            return
        temp = target.with_suffix(".partial")
        with (
            closing(sqlite3.connect(DB_PATH, timeout=8)) as src,
            closing(sqlite3.connect(temp)) as dest,
        ):
            src.backup(dest, pages=1024)
        os.replace(temp, target)

    def seed_sites(self):
        defaults = [
            ("SEC 企业公开披露", "https://www.sec.gov/edgar/search/", "企业公开披露"),
            ("US Census 地区统计", "https://data.census.gov/", "人口与地区汇总统计"),
            ("Data.gov 政府开放数据", "https://data.gov/", "政府开放数据目录"),
            ("其他公开数据源（自定义）", "https://", "用户指定的公开数据"),
        ]
        for name, url, cat in defaults:
            exists = self.conn.execute(
                "SELECT 1 FROM websites WHERE name=?", (name,)
            ).fetchone()
            if not exists:
                self.conn.execute(
                    "INSERT INTO websites(name,url,category) VALUES(?,?,?)",
                    (name, url, cat),
                )
        self.conn.commit()

    def close(self):
        self.conn.close()


class ContactDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("添加授权联系人")
        self.setMinimumWidth(420)
        form = QFormLayout(self)
        self.name = QLineEdit()
        self.source = QLineEdit()
        self.country = QLineEdit()
        self.state = QLineEdit()
        self.city = QLineEdit()
        self.age = QSpinBox()
        self.age.setRange(0, 2147483647)
        self.age.setSpecialValueText("未知")
        self.gender = QComboBox()
        self.gender.addItems(["未提供", "男", "女", "其他"])
        self.asset_value = QDoubleSpinBox()
        self.asset_value.setRange(0, 1.0e100)
        self.asset_value.setDecimals(0)
        self.asset_value.setPrefix("USD ")
        self.property_value = QDoubleSpinBox()
        self.property_value.setRange(0, 1.0e100)
        self.property_value.setDecimals(0)
        self.property_value.setPrefix("USD ")
        self.occupation = QLineEdit()
        self.industry = QLineEdit()
        self.keywords = QLineEdit()
        self.email = QLineEdit()
        self.website = QLineEdit()
        self.consent = QCheckBox(
            "我确认有权保存和处理此联系人的资料，且已取得必要授权/同意"
        )
        self.notes = QTextEdit()
        self.notes.setMaximumHeight(70)
        for label, widget in [
            ("姓名/显示名称*", self.name),
            ("来源网站/数据集", self.source),
            ("国家", self.country),
            ("州/省/地区", self.state),
            ("城市", self.city),
            ("年龄（本人提供）", self.age),
            ("性别（本人明确提供）", self.gender),
            ("申报资产值 USD（自愿提供）", self.asset_value),
            ("申报房产值 USD（自愿提供）", self.property_value),
            ("职业", self.occupation),
            ("行业", self.industry),
            ("关键词", self.keywords),
            ("邮箱（可选）", self.email),
            ("来源网址（可选）", self.website),
            ("备注", self.notes),
            ("授权确认*", self.consent),
        ]:
            form.addRow(label, widget)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def values(self):
        return (
            self.name.text().strip(),
            self.source.text().strip(),
            self.country.text().strip(),
            self.state.text().strip(),
            self.city.text().strip(),
            self.occupation.text().strip(),
            self.industry.text().strip(),
            self.keywords.text().strip(),
            self.age.value() or None,
            "" if self.gender.currentIndex() == 0 else self.gender.currentText(),
            self.asset_value.value() or None,
            self.property_value.value() or None,
            self.email.text().strip(),
            self.website.text().strip(),
            int(self.consent.isChecked()),
            self.notes.toPlainText().strip(),
            datetime.now().isoformat(timespec="seconds"),
        )


class ContactsRefreshWorker(QThread):
    """Fetch the contact list off the GUI thread; rendering is separately batched."""

    completed = Signal(object)
    failed = Signal(str)

    def __init__(self, db_path, sql, args):
        super().__init__()
        self.db_path = str(db_path)
        self.sql = str(sql)
        self.args = list(args)

    def run(self):
        conn = None
        try:
            conn = sqlite3.connect(self.db_path, timeout=8.0)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA busy_timeout=8000")
            cursor = conn.execute(self.sql, self.args)
            rows = []
            while True:
                if self.isInterruptionRequested():
                    return
                batch = cursor.fetchmany(500)
                if not batch:
                    break
                rows.extend(dict(row) for row in batch)
            if not self.isInterruptionRequested():
                self.completed.emit(rows)
        except Exception as exc:
            self.failed.emit(f"{type(exc).__name__}: {exc}")
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass


class MainWindow(Tasks, SourcePage, Browser, QMainWindow):
    def __init__(self):
        super().__init__()
        self.db = Database()
        self.start_workers(DB_PATH, self.db.config)
        self.setWindowTitle("聚财Pro MT | 任务筛选与数据工作台")
        icon_path = resource_path("聚财_logo.ico")
        if icon_path.is_file():
            self.setWindowIcon(QIcon(str(icon_path)))
        self.resize(1255, 871)
        self.setMinimumSize(1080, 680)
        self.build_ui()
        if meta(self.db.conn)["deferred"]:

            def repair():
                with closing(connect(self.path)) as c:
                    rebuild(c)

            self.monitor_status.setText("检测到中断，正在后台修复索引")
            self.submit(
                "repair",
                repair,
                lambda _: self.monitor_status.setText("索引已恢复"),
                self._task_failure,
                True,
            )
        self.submit("backup", self.db.daily_backup, local=True)
        self.bit_timer = QTimer(self)
        self.bit_timer.timeout.connect(self.refresh_bit_windows)
        self.bit_timer.start(30000)
        if self.db.conn.execute("SELECT 1 FROM mt_runs LIMIT 1").fetchone():
            self.page()
        if self._settings_path().exists():
            self.apply_settings_filter(silent=True)
        self.task_timer = QTimer(self)
        self.task_timer.timeout.connect(self.check_due_tasks)
        self.task_timer.start(30000)
        self.initial_reminder = QTimer(self)
        self.initial_reminder.setSingleShot(True)
        self.initial_reminder.timeout.connect(self.check_due_tasks)
        self.initial_reminder.start(2500)

    def build_ui(self):
        central = QWidget()
        central.setObjectName("appRoot")
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(18, 12, 18, 12)
        root.setSpacing(8)
        header = QHBoxLayout()
        logo_label = QLabel()
        logo_path = resource_path("聚财_logo.png")
        if logo_path.is_file():
            logo_label.setPixmap(
                QPixmap(str(logo_path)).scaled(
                    48, 48, Qt.KeepAspectRatio, Qt.SmoothTransformation
                )
            )
            logo_label.setFixedSize(52, 52)
            header.addWidget(logo_label, 0, Qt.AlignVCenter)
        title_box = QVBoxLayout()
        title = QLabel("聚财Pro MT")
        title.setStyleSheet("font-weight:800;font-size:16pt")
        title_box.addWidget(title)
        header.addLayout(title_box)
        nav = QHBoxLayout()
        nav.setSpacing(6)
        header.addSpacing(10)
        header.addLayout(nav)
        header.addStretch()
        self.bit_header_status = QLabel("比特浏览器 · 状态待刷新")
        self.bit_header_status.setStyleSheet("font-weight:600;padding:6px 10px")
        header.addWidget(self.bit_header_status)
        bit_refresh = QPushButton("刷新窗口")
        bit_refresh.clicked.connect(self._refresh_header_bit_status)
        header.addWidget(bit_refresh)
        root.addLayout(header)
        self.stack = QStackedWidget()
        self.nav_group = QButtonGroup(self)
        self.nav_group.setExclusive(True)
        self.nav_buttons = []

        self.nav_specs = [
            ("任务筛选", "filter"),
            ("公开数据源", "public"),
            ("网页查看与提取", "browser"),
            ("设置", "settings"),
        ]
        for index, (label, key) in enumerate(self.nav_specs):
            btn = QPushButton(label)
            btn.setCheckable(True)
            btn.setMinimumHeight(34)
            self.nav_group.addButton(btn, index)
            nav.addWidget(btn)
            self.nav_buttons.append(btn)

        self.build_browser_page()

        def scrollable(page):
            wrap = QScrollArea()
            wrap.setWidgetResizable(True)
            wrap.setFrameShape(QFrame.NoFrame)
            wrap.setWidget(page)
            return wrap

        self.page_widgets = {
            "filter": self.build_smart_filter_page(),
            "public": self.build_public_sources_page(),
            "browser": scrollable(self.browser_page),
            "settings": self.build_settings_page(),
        }
        for key in ("filter", "public", "browser", "settings"):
            self.stack.addWidget(self.page_widgets[key])
        self._refresh_header_bit_status()
        root.addWidget(self.stack, 1)
        self.nav_group.idClicked.connect(self.navigate_to)
        self.nav_buttons[0].setChecked(True)
        self.stack.setCurrentIndex(0)
        self.apply_appearance()

    def navigate_to(self, index):
        if 0 <= index < self.stack.count():
            self.stack.setCurrentIndex(index)
            if index == 2 and hasattr(self, "bit_windows_table"):
                self.refresh_bit_windows()
                self.refresh_bit_groups()
            if index == 1:
                self.refresh_public_sources_table()

    def build_overview_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        heading = QLabel("工作总览")
        heading.setStyleSheet("font-weight:700;color:#17365D")
        layout.addWidget(heading)
        intro = QLabel(
            "在一个窗口中管理本地资料、企业公开信息参考、授权数据导入与筛选，并提供网页查看与文本提取。"
        )
        intro.setWordWrap(True)
        intro.setStyleSheet("color:#667085;padding-bottom:8px")
        layout.addWidget(intro)
        backup_row = QHBoxLayout()
        local_path = QLabel(f"本地数据目录：{APP_DIR}")
        local_path.setWordWrap(True)
        backup_btn = QPushButton("立即备份本地数据库")
        backup_btn.clicked.connect(self.backup_database_now)
        manage_btn = QPushButton("备份管理与恢复")
        manage_btn.clicked.connect(self.manage_backups)
        backup_row.addWidget(local_path, 1)
        backup_row.addWidget(backup_btn)
        backup_row.addWidget(manage_btn)
        layout.addLayout(backup_row)

        cards = QHBoxLayout()
        card_data = [
            ("网页查看", "内置浏览器与页面文本提取", "保留用户主动访问功能"),
            ("公开数据", "SEC、Census、BLS、BEA、FRED 等官方来源", "按需启用"),
            ("人员资料", "本地联系人记录与基础筛选", "基础功能已接入"),
            ("企业资料", "企业档案、注册信息、来源追踪", "本地模块已接入"),
        ]
        for name, detail, status in card_data:
            card = QGroupBox(name)
            card.setStyleSheet(
                "QGroupBox{font-weight:700;border:1px solid #D0D5DD;border-radius:9px;"
                "margin-top:8px;padding:10px;color:#344054;} "
                "QGroupBox::title{subcontrol-origin:margin;left:10px;padding:0 4px;}"
            )
            box = QVBoxLayout(card)
            d = QLabel(detail)
            d.setWordWrap(True)
            st = QLabel(status)
            st.setStyleSheet("color:#667085;")
            box.addWidget(d)
            box.addStretch()
            box.addWidget(st)
            cards.addWidget(card)
        layout.addLayout(cards)

        roadmap = QGroupBox("开发路线")
        rlayout = QVBoxLayout(roadmap)
        for line in [
            "第一阶段：主界面与工作导航",
            "第二阶段：网页查看与文本提取体验完善",
            "第三至第五阶段：企业资料、人员资料与智能筛选",
            "第六至第九阶段：数据导出、联网协同、账号授权与正式发布",
            "数据引擎：优先读取本地缓存，再按官方 API 限速请求",
        ]:
            label = QLabel("• " + line)
            label.setStyleSheet("padding:5px;color:#344054")
            rlayout.addWidget(label)
        layout.addWidget(roadmap)
        layout.addStretch()
        return page

    def build_export_center_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        title = QLabel("数据导出中心")
        title.setStyleSheet("font-weight:700;color:#17365D")
        layout.addWidget(title)
        note = QLabel(
            "按数据类型、授权状态和地区筛选后导出。个人资料仅导出明确确认授权的记录；待确认和明确拒绝记录不会进入个人资料导出。网页查看文本与结构化字段分开导出。"
        )
        note.setWordWrap(True)
        note.setStyleSheet("background:#EEF4FF;padding:10px;border-radius:7px")
        layout.addWidget(note)
        group = QGroupBox("导出条件")
        form = QFormLayout(group)
        self.ex_type = QComboBox()
        self.ex_type.addItems(["联系人资料", "网页查看文本历史", "企业资料"])
        self.ex_country = QLineEdit()
        self.ex_country.setPlaceholderText("可留空")
        self.ex_state = QLineEdit()
        self.ex_state.setPlaceholderText("可留空")
        self.ex_consent = QComboBox()
        self.ex_consent.addItems(["仅已确认授权 / 已审核", "全部记录（包含未审核）"])
        self.ex_format = QComboBox()
        self.ex_format.addItems(["Excel 工作簿 XLSX", "CSV 文件", "JSON 文件"])
        self.ex_split = QCheckBox("按国家/地区自动建立子文件夹")
        self.ex_split.setChecked(False)
        form.addRow("数据类型", self.ex_type)
        form.addRow("国家筛选", self.ex_country)
        form.addRow("州/省筛选", self.ex_state)
        form.addRow("授权范围", self.ex_consent)
        form.addRow("导出格式", self.ex_format)
        form.addRow(self.ex_split)
        layout.addWidget(group)
        row = QHBoxLayout()
        preview = QPushButton("预览记录数量")
        preview.clicked.connect(self.preview_export_count)
        export = QPushButton("选择目录并导出")
        export.clicked.connect(self.export_center_data)
        row.addWidget(preview)
        row.addWidget(export)
        row.addStretch()
        layout.addLayout(row)
        self.ex_status = QLabel("尚未生成导出任务")
        self.ex_status.setWordWrap(True)
        layout.addWidget(self.ex_status)
        layout.addStretch()
        return page

    def _export_center_rows(self):
        if self.ex_type.currentIndex() == 2:
            sql = "SELECT company_name,website,country,state,city,industry,registration_id,source_url,notes,consent_or_basis,created_at FROM companies WHERE 1=1"
            args = []
            if self.ex_country.text().strip():
                sql += " AND country LIKE ?"
                args.append("%" + self.ex_country.text().strip() + "%")
            if self.ex_state.text().strip():
                sql += " AND state LIKE ?"
                args.append("%" + self.ex_state.text().strip() + "%")
            sql += " ORDER BY created_at DESC"
            rows = self.db.conn.execute(sql, args).fetchall()
            return [dict(r) for r in rows], "companies"
        if self.ex_type.currentIndex() == 0:
            sql = "SELECT name,source,country,state,city,age,gender,asset_value,property_value,occupation,industry,email,website,consent,notes,created_at FROM contacts WHERE 1=1"
            args = []
            sql += " AND consent=1"
            if self.ex_country.text().strip():
                sql += " AND country LIKE ?"
                args.append("%" + self.ex_country.text().strip() + "%")
            if self.ex_state.text().strip():
                sql += " AND state LIKE ?"
                args.append("%" + self.ex_state.text().strip() + "%")
            sql += " ORDER BY created_at DESC"
            rows = self.db.conn.execute(sql, args).fetchall()
            return [dict(r) for r in rows], "contacts"
        sql = "SELECT page_title,source_url,captured_text,structured_json,capture_mode,created_at,reviewed FROM collection_records WHERE 1=1"
        args = []
        if self.ex_country.text().strip() or self.ex_state.text().strip():
            # Collection records do not currently have normalized region columns.
            pass
        if self.ex_consent.currentIndex() == 0:
            # Collection history is not equivalent to an authorized person record.
            # Only reviewed records are exported in the restricted mode.
            sql += " AND reviewed=1"
        sql += " ORDER BY created_at DESC"
        rows = self.db.conn.execute(sql, args).fetchall()
        return [dict(r) for r in rows], "collection_history"

    def preview_export_count(self):
        try:
            rows, _ = self._export_center_rows()
            self.ex_status.setText(f"符合当前条件的记录：{len(rows)} 条。")
        except Exception as e:
            self.ex_status.setText("预览失败：" + str(e))

    def export_center_data(self):
        try:
            rows, stem = self._export_center_rows()
            if not rows:
                QMessageBox.information(
                    self, "没有可导出的记录", "当前筛选条件没有匹配记录。"
                )
                return
            directory = QFileDialog.getExistingDirectory(
                self, "选择导出目录", str(Path.home() / "Documents")
            )
            if not directory:
                return
            base = Path(directory)
            fmt = self.ex_format.currentIndex()
            groups = {}
            if self.ex_split.isChecked() and stem in ("contacts", "companies"):
                for row in rows:
                    key = (row.get("country") or "未分类").strip() or "未分类"
                    groups.setdefault(key, []).append(row)
            else:
                groups = {"全部数据": rows}
            outputs = []
            for label, items in groups.items():
                safe = re.sub(r'[\\\\/:*?"<>|]+', "_", label).strip(" .") or "未分类"
                folder = base / safe if self.ex_split.isChecked() else base
                folder.mkdir(parents=True, exist_ok=True)
                if fmt == 0:
                    try:
                        from openpyxl import Workbook
                    except ImportError:
                        raise RuntimeError(
                            "缺少 openpyxl，请先运行 install.bat 安装依赖。"
                        )
                    wb = Workbook()
                    ws = wb.active
                    ws.title = "导出数据"
                    headers = list(items[0].keys())
                    ws.append(headers)
                    for row in items:
                        ws.append([row.get(h) for h in headers])
                    ws.freeze_panes = "A2"
                    ws.auto_filter.ref = ws.dimensions
                    for cell in ws[1]:
                        cell.font = __import__("openpyxl").styles.Font(bold=True)
                    for col_cells in ws.columns:
                        letter = col_cells[0].column_letter
                        width = min(
                            max(
                                max(len(str(c.value or "")) for c in col_cells) + 2, 12
                            ),
                            42,
                        )
                        ws.column_dimensions[letter].width = width
                    path = folder / f"{stem}_{safe}.xlsx"
                    wb.save(path)
                elif fmt == 1:
                    path = folder / f"{stem}_{safe}.csv"
                    with path.open("w", encoding="utf-8-sig", newline="") as f:
                        headers = list(items[0].keys())
                        writer = csv.DictWriter(f, fieldnames=headers)
                        writer.writeheader()
                        writer.writerows(items)
                else:
                    path = folder / f"{stem}_{safe}.json"
                    path.write_text(
                        json.dumps(items, ensure_ascii=False, indent=2),
                        encoding="utf-8-sig",
                    )
                outputs.append(str(path))
            self.ex_status.setText(
                f"导出完成：{len(rows)} 条记录，生成 {len(outputs)} 个文件。\n"
                + "\n".join(outputs[:12])
            )
            QMessageBox.information(self, "导出完成", f"已导出 {len(rows)} 条记录。")
        except Exception as e:
            QMessageBox.critical(self, "导出失败", str(e))

    def build_company_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        title = QLabel("企业资料库")
        title.setStyleSheet("font-weight:700;color:#17365D")
        layout.addWidget(title)
        note = QLabel(
            "管理公开企业信息或经授权提供的企业资料。记录注册编号、官方网站、地区、行业和来源链接；不自动推断企业所有人的个人资产。"
        )
        note.setWordWrap(True)
        note.setStyleSheet("background:#EEF4FF;padding:9px;border-radius:7px")
        layout.addWidget(note)
        row = QHBoxLayout()
        self.company_search = QLineEdit()
        self.company_search.setPlaceholderText("搜索企业名称、行业、注册编号或地区")
        self.company_search.textChanged.connect(self.refresh_companies)
        add = QPushButton("新增企业")
        add.clicked.connect(self.add_company)
        refresh = QPushButton("刷新")
        refresh.clicked.connect(self.refresh_companies)
        delete = QPushButton("删除选中")
        delete.clicked.connect(self.delete_company)
        export = QPushButton("导出企业 CSV")
        export.clicked.connect(self.export_companies)
        row.addWidget(self.company_search, 2)
        for b in [add, refresh, delete, export]:
            row.addWidget(b)
        row.addStretch()
        layout.addLayout(row)
        self.company_table = QTableWidget(0, 9)
        self.company_table.setHorizontalHeaderLabels(
            [
                "企业名称",
                "官方网站",
                "国家",
                "州/省",
                "城市",
                "行业",
                "注册编号",
                "来源链接",
                "创建时间",
            ]
        )
        self.company_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.company_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.company_table.setEditTriggers(QTableWidget.NoEditTriggers)
        layout.addWidget(self.company_table, 1)
        self.company_count = QLabel("0 家企业")
        layout.addWidget(self.company_count)
        self.refresh_companies()
        return page

    def add_company(self):
        dlg = QDialog(self)
        dlg.setWindowTitle("新增企业资料")
        dlg.resize(520, 560)
        form = QFormLayout(dlg)
        fields = {}
        for key, label in [
            ("company_name", "企业名称"),
            ("website", "官方网站"),
            ("country", "国家"),
            ("state", "州/省/地区"),
            ("city", "城市"),
            ("industry", "行业"),
            ("registration_id", "注册编号"),
            ("source_url", "来源网址"),
            ("consent_or_basis", "资料来源/处理依据"),
        ]:
            w = QLineEdit()
            w.setPlaceholderText(label)
            fields[key] = w
            form.addRow(label, w)
        notes = QTextEdit()
        fields["notes"] = notes
        form.addRow("备注", notes)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        form.addRow(buttons)
        if dlg.exec() != QDialog.Accepted:
            return
        vals = {
            k: (
                v.toPlainText().strip()
                if isinstance(v, QTextEdit)
                else v.text().strip()
            )
            for k, v in fields.items()
        }
        if not vals["company_name"]:
            QMessageBox.warning(self, "资料不完整", "企业名称不能为空。")
            return
        self.db.conn.execute(
            """INSERT INTO companies(company_name,website,country,state,city,industry,registration_id,source_url,notes,consent_or_basis,created_at)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
            (
                vals["company_name"],
                vals["website"],
                vals["country"],
                vals["state"],
                vals["city"],
                vals["industry"],
                vals["registration_id"],
                vals["source_url"],
                vals["notes"],
                vals["consent_or_basis"],
                datetime.now().isoformat(timespec="seconds"),
            ),
        )
        self.db.conn.commit()
        self.refresh_companies()

    def refresh_companies(self):
        if not hasattr(self, "company_table"):
            return
        term = (
            self.company_search.text().strip()
            if hasattr(self, "company_search")
            else ""
        )
        if term:
            like = f"%{term}%"
            rows = self.db.conn.execute(
                """SELECT * FROM companies WHERE company_name LIKE ? OR industry LIKE ? OR registration_id LIKE ? OR country LIKE ? OR state LIKE ? OR city LIKE ? ORDER BY created_at DESC""",
                (like, like, like, like, like, like),
            ).fetchall()
        else:
            rows = self.db.conn.execute(
                "SELECT * FROM companies ORDER BY created_at DESC"
            ).fetchall()
        self.visible_company_ids = [int(r["id"]) for r in rows]
        self.company_table.setRowCount(len(rows))
        for i, r in enumerate(rows):
            vals = [
                r["company_name"],
                r["website"],
                r["country"],
                r["state"],
                r["city"],
                r["industry"],
                r["registration_id"],
                r["source_url"],
                r["created_at"],
            ]
            for j, v in enumerate(vals):
                self.company_table.setItem(i, j, QTableWidgetItem(str(v or "")))
        self.company_count.setText(f"共 {len(rows)} 家企业")

    def delete_company(self):
        row = self.company_table.currentRow()
        if row < 0:
            QMessageBox.information(self, "选择企业", "请先选择一条企业记录。")
            return
        item = self.company_table.item(row, 0)
        if not item:
            return
        name = item.text()
        if (
            QMessageBox.question(
                self,
                "确认删除",
                f"确定删除企业 {name} 吗？",
                QMessageBox.Yes | QMessageBox.No,
            )
            != QMessageBox.Yes
        ):
            return
        # Use stable displayed row order to find selected record by name + creation timestamp.
        created = self.company_table.item(row, 8).text()
        self.db.conn.execute(
            "DELETE FROM companies WHERE company_name=? AND created_at=?",
            (name, created),
        )
        self.db.conn.commit()
        self.refresh_companies()

    def export_companies(self):
        rows = self.db.conn.execute(
            "SELECT * FROM companies ORDER BY created_at DESC"
        ).fetchall()
        if not rows:
            QMessageBox.information(self, "没有数据", "企业资料库为空。")
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "导出企业资料", "companies.csv", "CSV 文件 (*.csv)"
        )
        if not path:
            return
        fields = list(rows[0].keys())
        with open(path, "w", encoding="utf-8-sig", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fields)
            writer.writeheader()
            writer.writerows([dict(r) for r in rows])
        QMessageBox.information(self, "导出完成", f"已导出 {len(rows)} 条企业记录。")

    def build_review_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        title = QLabel("去重与审核中心")
        title.setStyleSheet("font-weight:700;color:#17365D")
        layout.addWidget(title)
        note = QLabel(
            "系统只提示潜在重复项，不自动合并或删除记录。请人工核对来源、授权状态和字段差异后再处理。"
        )
        note.setWordWrap(True)
        note.setStyleSheet(
            "background:#FFF4E5;color:#7A4B00;padding:9px;border-radius:7px"
        )
        layout.addWidget(note)
        row = QHBoxLayout()
        scan = QPushButton("扫描潜在重复联系人")
        scan.clicked.connect(self.scan_duplicates)
        mark = QPushButton("标记选中为待审核")
        mark.clicked.connect(self.mark_reviewed)
        row.addWidget(scan)
        row.addWidget(mark)
        row.addStretch()
        layout.addLayout(row)
        self.review_table = QTableWidget(0, 6)
        self.review_table.setHorizontalHeaderLabels(
            ["记录编号", "姓名", "邮箱", "城市", "来源", "提示原因"]
        )
        self.review_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.review_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.review_table.setEditTriggers(QTableWidget.NoEditTriggers)
        layout.addWidget(self.review_table, 1)
        self.review_status = QLabel("等待扫描")
        layout.addWidget(self.review_status)
        return page

    def scan_duplicates(self):
        rows = self.db.conn.execute(
            "SELECT id,name,email,city,source,consent FROM contacts ORDER BY id"
        ).fetchall()
        buckets = {}
        for r in rows:
            email = (r["email"] or "").strip().casefold()
            name = (r["name"] or "").strip().casefold()
            city = (r["city"] or "").strip().casefold()
            key = (
                ("email", email)
                if email
                else (("name_city", name, city) if name and city else None)
            )
            if key:
                buckets.setdefault(key, []).append(r)
        dupes = []
        for key, items in buckets.items():
            if len(items) > 1:
                reason = "邮箱完全一致" if key[0] == "email" else "姓名与城市一致"
                dupes.extend((r, reason) for r in items)
        self.review_table.setRowCount(len(dupes))
        for i, (r, reason) in enumerate(dupes):
            vals = [r["id"], r["name"], r["email"], r["city"], r["source"], reason]
            for j, v in enumerate(vals):
                self.review_table.setItem(i, j, QTableWidgetItem(str(v or "")))
        self.review_status.setText(
            f"发现 {len(dupes)} 条潜在重复记录，涉及 {len({r['id'] for r, _ in dupes})} 条不同记录。未自动合并。"
        )

    def mark_reviewed(self):
        row = self.review_table.currentRow()
        if row < 0:
            QMessageBox.information(self, "选择记录", "请先选择一条记录。")
            return
        item = self.review_table.item(row, 0)
        if not item:
            return
        record_id = int(item.text())
        self.db.conn.execute(
            "UPDATE contacts SET notes=COALESCE(notes,'') || ? WHERE id=?",
            (
                f"\n[人工审核标记 {datetime.now().isoformat(timespec='seconds')}] 已复核潜在重复项。",
                record_id,
            ),
        )
        self.db.conn.commit()
        QMessageBox.information(self, "已记录", "已将人工复核标记写入该联系人备注。")

    def build_tasks_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        title = QLabel("自动化任务中心")
        title.setStyleSheet("font-weight:700;color:#17365D")
        layout.addWidget(title)
        note = QLabel(
            "任务中心用于管理允许访问的网页来源。执行任务会在聚财内置浏览器打开页面，网页内容由用户检查后手动触发识别和保存；不会后台绕过网站访问控制或批量提取个人档案。"
        )
        note.setWordWrap(True)
        note.setStyleSheet(
            "background:#FFF4E5;color:#7A4B00;padding:9px;border-radius:7px"
        )
        layout.addWidget(note)
        form = QGroupBox("新增网页任务")
        f = QFormLayout(form)
        self.task_name = QLineEdit()
        self.task_name.setPlaceholderText("例如：公司官网公开新闻核对")
        self.task_url = QLineEdit()
        self.task_url.setPlaceholderText("https://example.com")
        self.task_schedule = QComboBox()
        self.task_schedule.addItems(["手动执行", "每天提醒", "每周提醒"])
        self.task_time = QTimeEdit()
        self.task_time.setDisplayFormat("HH:mm")
        self.task_time.setTime(QTime(9, 0))
        f.addRow("任务名称", self.task_name)
        f.addRow("网页地址", self.task_url)
        f.addRow("执行安排", self.task_schedule)
        f.addRow("提醒时间", self.task_time)
        layout.addWidget(form)
        row = QHBoxLayout()
        add = QPushButton("保存任务")
        add.clicked.connect(self.add_collection_task)
        run = QPushButton("在浏览器打开选中任务")
        run.clicked.connect(self.run_collection_task)
        delete = QPushButton("删除任务")
        delete.clicked.connect(self.delete_collection_task)
        refresh = QPushButton("刷新")
        refresh.clicked.connect(self.refresh_collection_tasks)
        logs = QPushButton("运行日志")
        logs.clicked.connect(self.show_task_logs)
        for b in [add, run, delete, refresh, logs]:
            row.addWidget(b)
        row.addStretch()
        layout.addLayout(row)
        self.task_table = QTableWidget(0, 7)
        self.task_table.setHorizontalHeaderLabels(
            ["编号", "任务名称", "网页地址", "执行安排", "提醒时间", "状态", "上次打开"]
        )
        self.task_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.task_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.task_table.setEditTriggers(QTableWidget.NoEditTriggers)
        layout.addWidget(self.task_table, 1)
        self.refresh_collection_tasks()
        return page

    def refresh_collection_tasks(self):
        if not hasattr(self, "task_table"):
            return
        rows = self.db.conn.execute(
            "SELECT * FROM collection_tasks ORDER BY id DESC"
        ).fetchall()
        self.task_table.setRowCount(len(rows))
        for i, r in enumerate(rows):
            vals = [
                r["id"],
                r["task_name"],
                r["source_url"],
                r["schedule_note"],
                r["run_time"] if "run_time" in r.keys() else "09:00",
                r["status"],
                r["last_run"],
            ]
            for j, v in enumerate(vals):
                self.task_table.setItem(i, j, QTableWidgetItem(str(v or "")))

    def add_collection_task(self):
        name = self.task_name.text().strip()
        url = self.task_url.text().strip()
        parsed = urlparse(url)
        if not name or parsed.scheme not in ("http", "https") or not parsed.netloc:
            QMessageBox.warning(
                self, "信息不完整", "请填写任务名称和有效的 HTTP/HTTPS 网页地址。"
            )
            return
        host = (parsed.hostname or "").lower()
        blocked = {"fastpeoplesearch.com", "whitepages.com", "truepeoplesearch.com"}
        if any(host == d or host.endswith("." + d) for d in blocked):
            QMessageBox.warning(
                self,
                "不支持自动任务",
                "这三个个人资料搜索网站仅保留人工访问入口，不加入自动化采集任务。",
            )
            return
        self.db.conn.execute(
            "INSERT INTO collection_tasks(task_name,source_url,schedule_note,run_time,status,created_at) VALUES(?,?,?,?,?,?)",
            (
                name,
                url,
                self.task_schedule.currentText(),
                self.task_time.time().toString("HH:mm"),
                "待执行",
                datetime.now().isoformat(timespec="seconds"),
            ),
        )
        self.db.conn.commit()
        self.task_name.clear()
        self.task_url.clear()
        self.refresh_collection_tasks()

    def log_task_event(self, task_id, task_name, event, detail=""):
        self.db.conn.execute(
            "INSERT INTO task_logs(task_id,task_name,event,detail,created_at) VALUES(?,?,?,?,?)",
            (
                task_id,
                task_name,
                event,
                detail,
                datetime.now().isoformat(timespec="seconds"),
            ),
        )
        self.db.conn.commit()

    def show_task_logs(self):
        rows = self.db.conn.execute(
            "SELECT * FROM task_logs ORDER BY id DESC LIMIT 1000"
        ).fetchall()
        dlg = QDialog(self)
        dlg.setWindowTitle("任务运行日志")
        dlg.resize(1050, 560)
        layout = QVBoxLayout(dlg)
        table = QTableWidget(len(rows), 5)
        table.setHorizontalHeaderLabels(
            ["时间", "任务名称", "事件", "详情", "任务编号"]
        )
        table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        for i, r in enumerate(rows):
            vals = [
                r["created_at"],
                r["task_name"],
                r["event"],
                r["detail"],
                r["task_id"],
            ]
            for j, v in enumerate(vals):
                table.setItem(i, j, QTableWidgetItem(str(v or "")))
        layout.addWidget(table)
        close = QPushButton("关闭")
        close.clicked.connect(dlg.accept)
        layout.addWidget(close)
        dlg.exec()

    def run_collection_task(self):
        row = self.task_table.currentRow()
        if row < 0:
            QMessageBox.information(self, "选择任务", "请先选择一个任务。")
            return
        task_id = int(self.task_table.item(row, 0).text())
        record = self.db.conn.execute(
            "SELECT source_url,task_name FROM collection_tasks WHERE id=?", (task_id,)
        ).fetchone()
        if not record:
            return
        url = record["source_url"]
        self.web_view.setUrl(QUrl(url))
        self.db.conn.execute(
            "UPDATE collection_tasks SET status='已打开待人工核对',last_run=? WHERE id=?",
            (datetime.now().isoformat(timespec="seconds"), task_id),
        )
        self.db.conn.commit()
        self.log_task_event(task_id, record["task_name"], "手动打开网页", url)
        self.refresh_collection_tasks()
        self.nav_buttons[2].click()

    def check_due_tasks(self):
        """Check local reminders; never scrape silently. Opening requires a user click."""
        if self.shutdown.is_set() or self.busy() or any(k.startswith("sync:") for k in self.callbacks):
            return
        now = datetime.now()
        today = now.strftime("%Y-%m-%d")
        current = now.strftime("%H:%M")
        rows = self.db.conn.execute(
            "SELECT * FROM collection_tasks WHERE schedule_note IN ('每天提醒','每周提醒')"
        ).fetchall()
        for r in rows:
            if (r["run_time"] or "09:00") > current:
                continue
            last = (r["last_run"] or "")[:10]
            if last == today:
                continue
            if r["schedule_note"] == "每周提醒" and now.weekday() != 0:
                continue
            self.db.conn.execute(
                "UPDATE collection_tasks SET status='提醒待确认',last_run=? WHERE id=?",
                (now.isoformat(timespec="seconds"), r["id"]),
            )
            self.db.conn.commit()
            self.log_task_event(r["id"], r["task_name"], "到期提醒", "等待用户确认")
            answer = QMessageBox.question(
                self,
                "网页任务提醒",
                f"任务：{r['task_name']}\n现在打开来源网页进行人工核对吗？",
                QMessageBox.Yes | QMessageBox.No,
            )
            if answer == QMessageBox.Yes:
                self.web_view.setUrl(QUrl(r["source_url"]))
                self.nav_buttons[2].click()
                self.db.conn.execute(
                    "UPDATE collection_tasks SET status='已打开待人工核对' WHERE id=?",
                    (r["id"],),
                )
                self.log_task_event(
                    r["id"], r["task_name"], "用户确认打开", r["source_url"]
                )
            else:
                self.db.conn.execute(
                    "UPDATE collection_tasks SET status='已跳过本次提醒' WHERE id=?",
                    (r["id"],),
                )
                self.log_task_event(
                    r["id"], r["task_name"], "用户跳过提醒", "本次提醒已跳过"
                )
            self.db.conn.commit()
            if hasattr(self, "task_table"):
                self.refresh_collection_tasks()

    def delete_collection_task(self):
        row = self.task_table.currentRow()
        if row < 0:
            return
        task_id = int(self.task_table.item(row, 0).text())
        self.db.conn.execute("DELETE FROM collection_tasks WHERE id=?", (task_id,))
        self.db.conn.commit()
        self.refresh_collection_tasks()

    def build_placeholder_page(self, title, description):
        page = QWidget()
        layout = QVBoxLayout(page)
        heading = QLabel(title)
        heading.setStyleSheet("font-weight:700;color:#17365D")
        detail = QLabel(description)
        detail.setWordWrap(True)
        detail.setStyleSheet(
            "color:#475467;background:#F2F4F7;padding:14px;border-radius:8px"
        )
        layout.addWidget(heading)
        layout.addWidget(detail)
        layout.addStretch()
        return page

    def clear_page(self):
        while self.page_layout.count():
            item = self.page_layout.takeAt(0)
            w = item.widget()
            if w:
                w.setParent(None)

    def switch_page(self, index):
        self.clear_page()
        pages = (self.contacts_page, self.sites_page, self.browser_page, self.help_page)
        if 0 <= index < len(pages):
            self.page_layout.addWidget(pages[index])

    def build_contacts_page(self):
        self.contacts_page = QWidget()
        layout = QVBoxLayout(self.contacts_page)
        filters = QGroupBox("本地资料管理（授权状态分别显示）")
        f = QHBoxLayout(filters)
        self.q = QLineEdit()
        self.q.setPlaceholderText("关键词：姓名、职业、行业、地区等")
        self.country_filter = QLineEdit()
        self.country_filter.setPlaceholderText("国家/地区")
        self.min_age = OptionalNumberEdit(integer=True)
        self.min_age.setPlaceholderText("年龄最小值；留空不限")
        self.max_age = OptionalNumberEdit(integer=True)
        self.max_age.setPlaceholderText("年龄最大值；留空不限")
        self.gender_filter = QComboBox()
        self.gender_filter.addItems(["不限", "男", "女", "其他", "未提供"])
        self.source_filter = QComboBox()
        self.source_filter.addItems(
            ["全部来源", "Facebook", "LinkedIn", "交友网站", "其他网页"]
        )
        self.only_consented = QCheckBox("仅显示已确认授权")
        self.only_consented.setChecked(False)
        for w in [
            self.q,
            self.country_filter,
            self.min_age,
            self.max_age,
            self.gender_filter,
            self.source_filter,
            self.only_consented,
        ]:
            f.addWidget(w)
        layout.addWidget(filters)
        btns = QHBoxLayout()
        add = QPushButton("＋ 添加联系人")
        add.clicked.connect(self.add_contact)
        imp = QPushButton("导入文件（CSV/TSV/Excel/VCF/JSON/XML/TXT）")
        imp.clicked.connect(self.import_file)
        exp = QPushButton("导出筛选结果（多格式）")
        exp.clicked.connect(self.export_file)
        refresh = QPushButton("刷新")
        refresh.clicked.connect(self.refresh_contacts)
        edit = QPushButton("编辑选中")
        edit.clicked.connect(self.edit_selected_contact)
        delete = QPushButton("删除选中")
        delete.clicked.connect(self.delete_selected_contact)
        for b in [add, imp, exp, refresh, edit, delete]:
            btns.addWidget(b)
        layout.addLayout(btns)
        self.table = QTableWidget(0, 12)
        self.table.setHorizontalHeaderLabels(
            [
                "姓名/显示名称",
                "来源",
                "国家",
                "州/省",
                "城市",
                "年龄",
                "性别",
                "资产值 USD",
                "房产值 USD",
                "职业",
                "行业",
                "授权状态",
            ]
        )
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.table.setSelectionBehavior(QTableWidget.SelectRows)
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        layout.addWidget(self.table, 1)
        self.count_label = QLabel("0 条记录")
        layout.addWidget(self.count_label)
        for w in [
            self.q,
            self.country_filter,
            self.min_age,
            self.max_age,
            self.gender_filter,
            self.source_filter,
            self.only_consented,
        ]:
            if isinstance(w, QLineEdit):
                w.textChanged.connect(self.refresh_contacts)
            elif isinstance(w, QSpinBox):
                w.valueChanged.connect(self.refresh_contacts)
            elif isinstance(w, QComboBox):
                w.currentTextChanged.connect(self.refresh_contacts)
            else:
                w.stateChanged.connect(self.refresh_contacts)

    def build_sites_page(self):
        self.sites_page = QWidget()
        layout = QVBoxLayout(self.sites_page)
        intro = QLabel(
            "管理网站入口和接入地址。API 接口仅登记地址；实际调用需拥有平台授予的权限。"
        )
        intro.setWordWrap(True)
        layout.addWidget(intro)
        review_box = QGroupBox("人员资料核对参考站点（手动打开）")
        review_layout = QVBoxLayout(review_box)
        review_note = QLabel(
            "以下入口仅供人工核对你本人或已授权人员主动提供的资料。聚财不会自动搜索、抓取、解析或保存这些网站的个人档案；"
            "请勿将其用于批量搜集住址、电话号码、亲属关系或资产信息。核对结论应以本人确认及官方记录为准。"
        )
        review_note.setWordWrap(True)
        review_note.setStyleSheet(
            "background:#FFF4E5;color:#7A4B00;padding:8px;border-radius:6px"
        )
        review_layout.addWidget(review_note)
        shortcut_row = QHBoxLayout()
        for label, url in [
            ("打开 FastPeopleSearch", "https://www.fastpeoplesearch.com/"),
            ("打开 Whitepages Phone", "https://www.whitepages.com/phone/"),
            ("打开 TruePeopleSearch", "https://www.truepeoplesearch.com/"),
        ]:
            btn = QPushButton(label)
            btn.clicked.connect(
                lambda checked=False, target=url: webbrowser.open(target)
            )
            shortcut_row.addWidget(btn)
        review_layout.addLayout(shortcut_row)
        layout.addWidget(review_box)
        row1 = QHBoxLayout()
        self.site_name = QLineEdit()
        self.site_name.setPlaceholderText("网站名称")
        self.site_category = QComboBox()
        self.site_category.addItems(["社交平台", "职业平台", "交友网站", "其他网页"])
        add = QPushButton("添加网站")
        add.clicked.connect(self.add_site)
        row1.addWidget(self.site_name, 3)
        row1.addWidget(self.site_category, 1)
        row1.addWidget(add)
        layout.addLayout(row1)
        row2 = QHBoxLayout()
        self.site_url = QLineEdit()
        self.site_url.setPlaceholderText("网站 URL，例如 https://example.com")
        self.site_api_url = QLineEdit()
        self.site_api_url.setPlaceholderText(
            "API 接口 URL（可选，例如 https://api.example.com/v1）"
        )
        open_btn = QPushButton("打开网站")
        open_btn.clicked.connect(self.open_site)
        open_api_btn = QPushButton("打开 API 接口")
        open_api_btn.clicked.connect(self.open_api_site)
        row2.addWidget(self.site_url, 2)
        row2.addWidget(self.site_api_url, 2)
        row2.addWidget(open_btn)
        row2.addWidget(open_api_btn)
        layout.addLayout(row2)
        self.site_table = QTableWidget(0, 6)
        self.site_table.setHorizontalHeaderLabels(
            ["网站", "网站 URL", "API 接口 URL", "分类", "接入方式", "状态"]
        )
        self.site_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.site_table.setSelectionBehavior(QTableWidget.SelectRows)
        layout.addWidget(self.site_table, 1)

    def local_api_base(self):
        field = getattr(self, "cfg_local_api_base", None)
        value = (
            field.text().strip()
            if field is not None
            else getattr(self, "_local_api_base_url", LOCAL_API_DEFAULT)
        )
        return value.rstrip("/")

    @staticmethod
    def _bit_window_is_open(raw_status):
        if isinstance(raw_status, bool):
            return raw_status
        value = str(raw_status or "").strip().casefold()
        return value in {"1", "true", "open", "opened", "running", "已打开", "运行中"}

    def clear_bit_window_filters(self):
        self.bit_filter_name.clear()
        self.bit_filter_opened.setChecked(False)
        self.bit_filter_owned.setChecked(False)
        self.refresh_bit_windows()

    def _selected_bit_group(self):
        row = self.bit_groups_table.currentRow()
        if row < 0:
            QMessageBox.information(self, "选择分组", "请先在分组列表中选择一行。")
            return None

        def value(col):
            item = self.bit_groups_table.item(row, col)
            return item.text().strip() if item else ""

        return {"name": value(0), "id": value(1), "sort": value(2)}

    def add_bit_group(self):
        name, ok = QInputDialog.getText(self, "新增分组", "分组名称：")
        if not ok or not name.strip():
            return
        try:
            self.operation("/group/add", {"groupName": name.strip(), "sortNum": 0})
        except Exception as e:
            self.bit_api_status.setText("新增分组失败：" + str(e))

    def edit_bit_group(self):
        group = self._selected_bit_group()
        if not group:
            return
        name, ok = QInputDialog.getText(
            self, "修改分组", "分组名称：", text=group["name"]
        )
        if not ok or not name.strip():
            return
        try:
            self.operation(
                "/group/edit",
                {
                    "id": group["id"],
                    "groupName": name.strip(),
                    "sortNum": int(group["sort"] or 0),
                },
            )
        except Exception as e:
            self.bit_api_status.setText("修改分组失败：" + str(e))

    def delete_bit_group(self):
        group = self._selected_bit_group()
        if not group:
            return
        if (
            QMessageBox.question(
                self,
                "确认删除分组",
                f"确定删除分组 {group['name']}？请先确认该分组不再使用。",
                QMessageBox.Yes | QMessageBox.No,
            )
            != QMessageBox.Yes
        ):
            return
        try:
            self.operation("/group/delete", {"id": group["id"]})
        except Exception as e:
            self.bit_api_status.setText("删除分组失败：" + str(e))

    def _selected_bit_window_id(self):
        rows = self.bit_windows_table.selectionModel().selectedRows()
        if not rows:
            if hasattr(self, "bit_api_status"):
                self.bit_api_status.setText(
                    "尚未选择窗口。请先点击「刷新窗口」，再在窗口列表中单击一行。"
                )
            return ""
        item = self.bit_windows_table.item(rows[0].row(), 2)
        return item.data(Qt.UserRole) or item.text().strip() if item else ""

    def _selected_bit_window_ids(self):
        rows = self.bit_windows_table.selectionModel().selectedRows()
        ids = []
        for row in rows:
            item = self.bit_windows_table.item(row.row(), 2)
            if item and item.text().strip():
                ids.append(item.text().strip())
        return ids

    def arrange_bit_windows(self):
        mode, ok = QInputDialog.getItem(
            self, "窗口排列", "排列方式：", ["box", "diagonal"], 0, False
        )
        if not ok:
            return
        try:
            self.operation(
                "/windowbounds",
                {
                    "type": mode,
                    "startX": 0,
                    "startY": 0,
                    "width": 900,
                    "height": 650,
                    "col": 2,
                    "spaceX": 12,
                    "spaceY": 12,
                    "offsetX": 40,
                    "offsetY": 40,
                },
            )
            self.bit_api_status.setText("已提交窗口排列请求。")
        except Exception as e:
            self.bit_api_status.setText("窗口排列失败：" + str(e))

    def assign_selected_windows_to_group(self):
        ids = self._selected_bit_window_ids()
        group = self._selected_bit_group()
        if not ids or not group:
            return
        try:
            self.operation(
                "/browser/group/update", {"groupId": group["id"], "browserIds": ids}
            )
            self.bit_api_status.setText(
                f"已将 {len(ids)} 个窗口移入分组 {group['name']}。"
            )
        except Exception as e:
            self.bit_api_status.setText("调整分组失败：" + str(e))

    def remark_selected_windows(self):
        ids = self._selected_bit_window_ids()
        if not ids:
            return
        remark, ok = QInputDialog.getText(self, "批量修改备注", "请输入统一备注：")
        if not ok:
            return
        try:
            self.operation(
                "/browser/remark/update", {"browserIds": ids, "remark": remark}
            )
            self.bit_api_status.setText(f"已更新 {len(ids)} 个窗口备注。")
        except Exception as e:
            self.bit_api_status.setText("修改备注失败：" + str(e))

    def export_capture_text(self):
        record = getattr(self, "_last_capture", None)
        if not record:
            QMessageBox.information(self, "没有记录", "请先提取页面可见文本。")
            return
        path, _ = QFileDialog.getSaveFileName(
            self, "导出网页文本", "网页文本.txt", "Text (*.txt)"
        )
        if not path:
            return
        text_out = f"网页标题：{record['title']}\n网页地址：{record['url']}\n采集时间：{record['captured_at']}\n\n{record['text']}"
        self.submit(
            "export-text",
            lambda: Path(path).write_text(text_out, encoding="utf-8-sig"),
            lambda _: self.statusBar().showMessage("文本已导出", 5000),
        )

    def build_browser_page(self):
        """Readable BitBrowser control page and explicit visible-text capture."""
        self.browser_page = QWidget()
        outer = QVBoxLayout(self.browser_page)
        outer.setContentsMargins(10, 10, 10, 10)
        outer.setSpacing(9)
        tabs = QTabWidget()
        tabs.setDocumentMode(True)
        outer.addWidget(tabs)

        capture_tab = QWidget()
        layout = QVBoxLayout(capture_tab)
        layout.setSpacing(9)
        note = QLabel(
            "仅读取你主动选择的已打开网页标签中的可见文本。不会读取 Cookie、密码、Local Storage、隐藏字段或浏览器指纹；不绕过登录、验证码、付费墙或访问控制。"
        )
        note.setWordWrap(True)
        note.setObjectName("infoBanner")
        layout.addWidget(note)
        target_row = QHBoxLayout()
        target_row.setSpacing(7)
        target_row.addWidget(QLabel("比特浏览器目标窗口"))
        self.bit_capture_window_combo = QComboBox()
        self.bit_capture_window_combo.setMinimumHeight(38)
        self.bit_capture_window_combo.setMinimumWidth(260)
        self.bit_capture_window_combo.addItem("先刷新窗口列表并选择目标窗口", "")
        refresh_targets = QPushButton("刷新目标窗口")
        refresh_targets.clicked.connect(self.refresh_bit_capture_targets)
        target_row.addWidget(self.bit_capture_window_combo, 1)
        target_row.addWidget(refresh_targets)
        layout.addLayout(target_row)

        row = QHBoxLayout()
        row.setSpacing(7)
        self.browser_url = QLineEdit("https://example.com")
        self.browser_url.setMinimumHeight(38)
        go = QPushButton("内置浏览器打开")
        go.clicked.connect(self.navigate_embedded)
        cap = QPushButton("提取内置页面可见文本")
        cap.clicked.connect(self.capture_embedded_page)
        bitcap = QPushButton("读取所选比特窗口当前页")
        bitcap.clicked.connect(self.capture_bitbrowser_current_page)
        save = QPushButton("保存本地记录")
        save.clicked.connect(self.save_capture_to_database)
        export = QPushButton("导出文本")
        export.clicked.connect(self.export_capture_text)
        for w in (self.browser_url, go, cap, bitcap, save, export):
            row.addWidget(w)
        layout.addLayout(row)
        zoom_row = QHBoxLayout()
        zoom_row.addWidget(QLabel("网页缩放"))
        self.web_zoom = QComboBox()
        self.web_zoom.addItems(
            ["75%", "90%", "100%", "110%", "125%", "150%", "175%", "200%"]
        )
        self.web_zoom.setCurrentText("100%")
        self.web_zoom.currentTextChanged.connect(
            lambda value: (
                self.web_view.setZoomFactor(int(value.rstrip("%")) / 100.0)
                if hasattr(self, "web_view")
                else None
            )
        )
        zoom_row.addWidget(self.web_zoom)
        zoom_row.addStretch()
        zoom_row.addWidget(
            QLabel("下方预览为网页可见文本，可保存为本地记录或导出 TXT。")
        )
        layout.addLayout(zoom_row)
        self.web_view = QWebEngineView()
        self.web_view.setUrl(QUrl("about:blank"))
        self.web_view.setMinimumHeight(220)
        self.capture_output = QPlainTextEdit()
        self.capture_output.setReadOnly(True)
        self.capture_output.setPlaceholderText(
            "网页可见文本预览\n先打开网页，再点击提取按钮。"
        )
        self.capture_output.setMinimumHeight(150)
        browser_splitter = QSplitter(Qt.Vertical)
        browser_splitter.setChildrenCollapsible(False)
        browser_splitter.addWidget(self.web_view)
        browser_splitter.addWidget(self.capture_output)
        browser_splitter.setStretchFactor(0, 3)
        browser_splitter.setStretchFactor(1, 2)
        browser_splitter.setSizes([520, 300])
        layout.addWidget(browser_splitter, 1)
        tabs.addTab(capture_tab, "网页查看与文本提取")

        api_tab = QWidget()
        api_layout = QVBoxLayout(api_tab)
        api_layout.setSpacing(8)
        api_note = QLabel(
            "本机 Local API 管理窗口和分组。列表默认读取全部窗口，再由本软件进行本地筛选。仅显示安全窗口元数据，不展示账号密码、Cookie、代理凭据或指纹对象。"
        )
        api_note.setWordWrap(True)
        api_note.setObjectName("infoBannerBlue")
        api_layout.addWidget(api_note)
        filter_row = QHBoxLayout()
        filter_row.setSpacing(7)
        self.bit_filter_name = QLineEdit()
        self.bit_filter_name.setPlaceholderText("按窗口名称筛选（留空显示全部）")
        self.bit_filter_name.setMinimumHeight(36)
        self.bit_filter_opened = QCheckBox("仅已打开")
        self.bit_filter_owned = QCheckBox("仅自建窗口（7.1.2+）")
        self.bit_filter_opened.setChecked(False)
        self.bit_filter_owned.setChecked(False)
        apply_filter = QPushButton("应用筛选")
        apply_filter.clicked.connect(self.refresh_bit_windows)
        clear_filter = QPushButton("清空筛选")
        clear_filter.clicked.connect(self.clear_bit_window_filters)
        filter_row.addWidget(self.bit_filter_name, 2)
        filter_row.addWidget(self.bit_filter_opened)
        filter_row.addWidget(self.bit_filter_owned)
        filter_row.addWidget(apply_filter)
        filter_row.addWidget(clear_filter)
        api_layout.addLayout(filter_row)
        actions = QGridLayout()
        actions.setHorizontalSpacing(7)
        actions.setVerticalSpacing(7)
        actions_map = [
            ("刷新窗口", self.refresh_bit_windows),
            ("刷新分组", self.refresh_bit_groups),
            ("打开选中窗口", self.open_selected_bit_window),
            ("关闭选中窗口", self.close_selected_bit_window),
            ("安全详情", self.show_selected_bit_window_detail),
            ("检查进程", self.check_bit_open_processes),
            ("排列窗口", self.arrange_bit_windows),
            ("新增分组", self.add_bit_group),
            ("修改分组", self.edit_bit_group),
            ("删除分组", self.delete_bit_group),
            ("所选窗口移入分组", self.assign_selected_windows_to_group),
            ("批量改名称", self.rename_selected_windows),
            ("批量改备注", self.remark_selected_windows),
        ]
        self.api_headless = QCheckBox("无头模式")
        self.api_load_extensions = QCheckBox("加载扩展")
        self.api_load_extensions.setChecked(True)
        actions.addWidget(self.api_headless, 0, 0)
        actions.addWidget(self.api_load_extensions, 0, 1)
        for i, (label, callback) in enumerate(actions_map):
            button = QPushButton(label)
            button.clicked.connect(callback)
            button.setMinimumHeight(36)
            actions.addWidget(button, 1 + i // 5, i % 5)
        api_layout.addLayout(actions)
        self.bit_api_status = QLabel(
            "尚未读取窗口。点击「刷新窗口」；读取当前页前，请先在窗口表格中选择一行。"
        )
        self.bit_api_status.setWordWrap(True)
        self.bit_api_status.setObjectName("statusBanner")
        api_layout.addWidget(self.bit_api_status)
        api_layout.addWidget(QLabel("浏览器窗口（可多选；单击一行即可选中）"))
        self.bit_windows_table = QTableWidget(0, 5)
        self.bit_windows_table.setHorizontalHeaderLabels(
            ["窗口名称", "序号", "窗口 ID", "备注", "状态"]
        )
        self.bit_windows_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.bit_windows_table.setSelectionMode(QTableWidget.ExtendedSelection)
        self.bit_windows_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.bit_windows_table.setAlternatingRowColors(True)
        self.bit_windows_table.verticalHeader().setDefaultSectionSize(34)
        self.bit_windows_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.Stretch
        )
        self.bit_windows_table.setMinimumHeight(230)
        api_layout.addWidget(self.bit_windows_table, 3)
        api_layout.addWidget(QLabel("浏览器分组（单选后可执行分组操作）"))
        self.bit_groups_table = QTableWidget(0, 3)
        self.bit_groups_table.setHorizontalHeaderLabels(["分组名称", "分组 ID", "排序"])
        self.bit_groups_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.bit_groups_table.setSelectionMode(QTableWidget.SingleSelection)
        self.bit_groups_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.bit_groups_table.setAlternatingRowColors(True)
        self.bit_groups_table.verticalHeader().setDefaultSectionSize(32)
        self.bit_groups_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.Stretch
        )
        self.bit_groups_table.setMinimumHeight(130)
        api_layout.addWidget(self.bit_groups_table, 2)
        tabs.addTab(api_tab, "比特浏览器窗口管理")

    def _valid_http_url(self, url):
        return url.startswith(("https://", "http://"))

    def navigate_embedded(self):
        url = self.browser_url.text().strip()
        if not self._valid_http_url(url):
            QMessageBox.warning(
                self, "网址无效", "请输入以 http:// 或 https:// 开头的网址。"
            )
            return
        self.web_view.setUrl(QUrl(url))

    def _chromium_path(self):
        candidates = [
            shutil.which("chrome"),
            shutil.which("msedge"),
            str(Path("C:/Program Files/Google/Chrome/Application/chrome.exe")),
            str(Path("C:/Program Files (x86)/Google/Chrome/Application/chrome.exe")),
            str(Path("C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe")),
            str(Path("C:/Program Files/Microsoft/Edge/Application/msedge.exe")),
        ]
        return next((p for p in candidates if p and Path(p).exists()), None)

    def launch_external_browser(self):
        url = self.browser_url.text().strip()
        if not self._valid_http_url(url):
            QMessageBox.warning(
                self, "网址无效", "请输入以 http:// 或 https:// 开头的网址。"
            )
            return
        exe = self._chromium_path()
        if not exe:
            QMessageBox.warning(
                self,
                "未找到浏览器",
                "未找到 Chrome 或 Edge。请安装其中一个浏览器后重试。",
            )
            return
        profile = APP_DIR / "browser_profile"
        profile.mkdir(exist_ok=True)
        try:
            subprocess.Popen(
                [
                    exe,
                    "--remote-debugging-port=9222",
                    f"--user-data-dir={profile}",
                    "--no-first-run",
                    "--new-window",
                    url,
                ]
            )
            QMessageBox.information(
                self,
                "外部浏览器已启动",
                "已打开独立的浏览器配置目录。请在该窗口中自行访问允许处理的网页；需要登录时由你本人操作。\n\n"
                "返回聚财后点击“读取外部浏览器当前页”。",
            )
        except Exception as e:
            QMessageBox.critical(self, "启动失败", str(e))

    def _is_people_search_reference(self, url):
        host = urlparse(url or "").hostname or ""
        host = host.lower().removeprefix("www.")
        return host in {
            "fastpeoplesearch.com",
            "whitepages.com",
            "truepeoplesearch.com",
        } or any(
            host.endswith("." + domain)
            for domain in {
                "fastpeoplesearch.com",
                "whitepages.com",
                "truepeoplesearch.com",
            }
        )

    def capture_embedded_page(self):
        current_url = self.web_view.url().toString()
        if self._is_people_search_reference(current_url):
            QMessageBox.warning(
                self,
                "此网站仅支持人工核对",
                "为保护个人隐私，聚财不会从人员搜索网站自动提取或保存个人档案。请在网站内人工查看，并仅将本人确认或已授权的信息记录到资料库。",
            )
            return
        js = r"""JSON.stringify((() => {
          const text = document.body ? ((document.body.innerText || '').slice(0,500000)) : '';
          const tables = Array.from(document.querySelectorAll('table')).slice(0,10).map(t =>
            Array.from(t.querySelectorAll('tr')).slice(0,100).map(tr =>
              Array.from(tr.querySelectorAll('th,td')).slice(0,20).map(td => (td.innerText || '').trim().slice(0,200))
            ).filter(row => row.some(Boolean))
          ).filter(t => t.length);
          return {url: location.href, title: document.title, text, tables,
                  readyState: document.readyState};
        })())"""
        self.web_view.page().runJavaScript(js, self._show_capture_result)

    def capture_external_page(self):
        try:
            import requests, websocket
        except ImportError:
            QMessageBox.warning(
                self, "缺少组件", "请运行 install.bat 安装联网浏览器组件。"
            )
            return
        try:
            tabs = requests.get("http://127.0.0.1:9222/json", timeout=3).json()
            page = next(
                (
                    t
                    for t in tabs
                    if t.get("type") == "page" and t.get("webSocketDebuggerUrl")
                ),
                None,
            )
            if not page:
                raise RuntimeError(
                    "没有找到可读取的网页标签。请先用聚财的“打开外部 Chrome/Edge”启动网页。"
                )
            if self._is_people_search_reference(page.get("url", "")):
                QMessageBox.warning(
                    self,
                    "此网站仅支持人工核对",
                    "为保护个人隐私，聚财不会从人员搜索网站自动提取或保存个人档案。请在网站内人工查看，并仅将本人确认或已授权的信息记录到资料库。",
                )
                return
            ws = websocket.create_connection(
                page["webSocketDebuggerUrl"], timeout=8, suppress_origin=True
            )
            try:
                ws.send(
                    json.dumps(
                        {
                            "id": 1,
                            "method": "Runtime.evaluate",
                            "params": {
                                "expression": "(() => {const text=document.body?document.body.innerText:'';const tables=Array.from(document.querySelectorAll('table')).slice(0,10).map(t=>Array.from(t.querySelectorAll('tr')).slice(0,100).map(tr=>Array.from(tr.querySelectorAll('th,td')).map(td=>(td.innerText||'').trim())).filter(r=>r.some(Boolean))).filter(t=>t.length);return {url:location.href,title:document.title,text,tables};})()",
                                "returnByValue": True,
                            },
                        }
                    )
                )
                deadline = time.time() + 8
                payload = None
                while time.time() < deadline:
                    msg = json.loads(ws.recv())
                    if msg.get("id") == 1:
                        payload = msg
                        break
                if payload is None:
                    raise RuntimeError("读取网页超时，请确认网页已加载完成后重试。")
                value = payload.get("result", {}).get("result", {}).get("value")
                if value is None:
                    raise RuntimeError("网页未返回可读取的页面内容。")
                self._show_capture_result(value)
            finally:
                ws.close()
        except Exception as e:
            QMessageBox.critical(
                self,
                "读取外部网页失败",
                f"{e}\n\n请确认外部浏览器由聚财启动且仍在运行。",
            )

    def capture_external_selected_text(self):
        try:
            import requests, websocket

            tabs = requests.get("http://127.0.0.1:9222/json", timeout=3).json()
            page = next(
                (
                    t
                    for t in tabs
                    if t.get("type") == "page" and t.get("webSocketDebuggerUrl")
                ),
                None,
            )
            if not page:
                raise RuntimeError("没有找到由聚财启动的外部浏览器页面。")
            if self._is_people_search_reference(page.get("url", "")):
                QMessageBox.warning(
                    self,
                    "仅支持人工核对",
                    "该网站只允许人工查看，不能通过聚财提取个人档案。",
                )
                return
            ws = websocket.create_connection(
                page["webSocketDebuggerUrl"], timeout=8, suppress_origin=True
            )
            try:
                ws.send(
                    json.dumps(
                        {
                            "id": 2,
                            "method": "Runtime.evaluate",
                            "params": {
                                "expression": "({url:location.href,title:document.title,text:(window.getSelection?String(window.getSelection()):'').trim()})",
                                "returnByValue": True,
                            },
                        }
                    )
                )
                deadline = time.time() + 8
                payload = None
                while time.time() < deadline:
                    msg = json.loads(ws.recv())
                    if msg.get("id") == 2:
                        payload = msg
                        break
                value = (
                    payload.get("result", {}).get("result", {}).get("value")
                    if payload
                    else None
                )
                if not value:
                    raise RuntimeError("未能读取选中文本。")
                self._show_selected_capture(value)
            finally:
                ws.close()
        except Exception as e:
            QMessageBox.critical(self, "提取失败", str(e))

    def _show_capture_result(self, data):
        # QWebEngine/PySide6 versions may marshal JS objects differently.
        # JSON text is stable across supported Windows/PySide6 combinations.
        if isinstance(data, (bytes, bytearray)):
            data = data.decode("utf-8", errors="replace")
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except (TypeError, ValueError) as exc:
                QMessageBox.warning(self, "提取失败", f"网页返回内容无法解析：{exc}")
                return
        if not isinstance(data, dict):
            QMessageBox.warning(
                self,
                "提取失败",
                f"网页没有返回有效内容（返回类型：{type(data).__name__}）。请确认网页加载完成后重试。",
            )
            return
        if self._is_people_search_reference(data.get("url", "")):
            QMessageBox.warning(
                self,
                "此网站仅支持人工核对",
                "该人员搜索网站不允许通过聚财自动提取个人档案。",
            )
            return
        data["capture_mode"] = "auto"
        self.current_capture = data
        self._last_capture = {
            **data,
            "captured_at": datetime.now().isoformat(timespec="seconds"),
        }
        text = data.get("text", "")
        tables = data.get("tables", [])
        output = [
            f"网页标题：{data.get('title', '')}",
            f"网页地址：{data.get('url', '')}",
            "",
            "=== 当前页面可见文本 ===",
            text,
        ]
        for i, table in enumerate(tables, 1):
            output.extend(["", f"=== 表格 {i} ==="])
            output.extend(["\t".join(str(cell) for cell in row) for row in table])
        self.capture_output.setPlainText("\n".join(output))
        if not text.strip() and not tables:
            QMessageBox.warning(
                self,
                "页面内容为空",
                "网页已连接，但当前页面没有可读取的可见文字或表格。可能仍在加载，或内容由受限脚本/嵌入框架提供。",
            )
            return
        QMessageBox.information(
            self,
            "提取完成",
            f"已读取当前页面可见文本和 {len(tables)} 个表格。\n请检查内容后再决定是否保存。",
        )

    def capture_selected_text(self):
        current_url = self.web_view.url().toString()
        if self._is_people_search_reference(current_url):
            QMessageBox.warning(
                self,
                "仅支持人工核对",
                "该人员搜索网站只允许人工查看。请勿通过聚财提取或保存其个人档案。",
            )
            return
        js = r"""JSON.stringify({
          url: location.href, title: document.title,
          text: (window.getSelection ? String(window.getSelection()) : '').trim()
        })"""
        self.web_view.page().runJavaScript(js, self._show_selected_capture)

    def _show_selected_capture(self, data):
        if not isinstance(data, dict) or not data.get("text"):
            QMessageBox.information(
                self,
                "没有选中文本",
                "请先在网页中选中允许处理的文字，再点击提取选中文字。",
            )
            return
        data["capture_mode"] = "selected_text"
        self.current_capture = data
        self.capture_output.setPlainText(
            f"网页标题：{data.get('title', '')}\n网页地址：{data.get('url', '')}\n\n=== 人工选中的文字 ===\n{data.get('text', '')}"
        )
        QMessageBox.information(self, "提取完成", "已提取选中的文字。请核对后再保存。")

    def _suggest_capture_fields(self, data):
        """Extract only explicitly labelled fields; never infer personal attributes."""
        text = (data.get("text") or "")[:100000]
        fields = {
            "source_url": data.get("url", ""),
            "page_title": data.get("title", ""),
            "captured_at": datetime.now().isoformat(timespec="seconds"),
            "name": None,
            "age": None,
            "gender": None,
            "country": None,
            "state": None,
            "city": None,
            "company": None,
            "asset_value": None,
            "property_value": None,
        }
        label_patterns = {
            "name": r"(?im)^\s*(?:name|full\s+name|姓名|名称)\s*[:：]\s*(.{1,120})\s*$",
            "country": r"(?im)^\s*(?:country|国家|国家\/地区)\s*[:：]\s*(.{1,120})\s*$",
            "state": r"(?im)^\s*(?:state|province|州|省|州\/省|地区)\s*[:：]\s*(.{1,120})\s*$",
            "city": r"(?im)^\s*(?:city|城市)\s*[:：]\s*(.{1,120})\s*$",
            "company": r"(?im)^\s*(?:company|organization|企业名称|公司名称|机构)\s*[:：]\s*(.{1,120})\s*$",
            "asset_value": r"(?im)^\s*(?:declared\s+assets|asset\s+value|申报资产|资产申报值)\s*[:：]\s*([$€£]?\s*[\d,]+(?:\.\d{1,2})?)\s*$",
            "property_value": r"(?im)^\s*(?:declared\s+property\s+value|property\s+value|申报房产价值|房产申报值)\s*[:：]\s*([$€£]?\s*[\d,]+(?:\.\d{1,2})?)\s*$",
        }
        for key, pattern in label_patterns.items():
            match = re.search(pattern, text)
            if match:
                value = match.group(1).strip()
                if key in ("asset_value", "property_value"):
                    numeric = re.sub(r"[^0-9.]", "", value)
                    try:
                        fields[key] = float(numeric) if numeric else None
                    except ValueError:
                        fields[key] = None
                else:
                    fields[key] = value
        age_match = re.search(
            r"(?im)^\s*(?:age|aged|年龄)\s*[:：]\s*(\d{1,3})\s*(?:years?\s*old|岁)?\s*$",
            text,
        )
        if age_match:
            age = int(age_match.group(1))
            if 0 <= age <= 120:
                fields["age"] = age
        gender_match = re.search(
            r"(?im)^\s*(?:gender|sex|性别)\s*[:：]\s*(male|female|nonbinary|man|woman|男|女|非二元|其他)\s*$",
            text,
        )
        if gender_match:
            raw = gender_match.group(1).casefold()
            fields["gender"] = {
                "male": "male",
                "man": "male",
                "female": "female",
                "woman": "female",
                "nonbinary": "nonbinary",
                "男": "male",
                "女": "female",
                "非二元": "nonbinary",
                "其他": "other",
            }.get(raw, raw)
        return fields

    def export_capture_fields(self):
        data = getattr(self, "current_capture", None)
        if not data:
            QMessageBox.information(
                self, "没有采集记录", "请先自动识别当前页或提取选中文字。"
            )
            return
        fields = self._suggest_capture_fields(data)
        path, selected = QFileDialog.getSaveFileName(
            self,
            "导出结构化字段",
            "capture_fields.json",
            "JSON 文件 (*.json);;CSV 文件 (*.csv)",
        )
        if not path:
            return
        target = Path(path)
        if not target.suffix:
            target = target.with_suffix(".json" if "JSON" in selected else ".csv")
        try:
            if target.suffix.lower() == ".json":
                target.write_text(
                    json.dumps(fields, ensure_ascii=False, indent=2),
                    encoding="utf-8-sig",
                )
            elif target.suffix.lower() == ".csv":
                with target.open("w", encoding="utf-8-sig", newline="") as f:
                    writer = csv.DictWriter(f, fieldnames=list(fields.keys()))
                    writer.writeheader()
                    writer.writerow(fields)
            else:
                raise ValueError("仅支持 JSON 和 CSV。")
            QMessageBox.information(self, "导出完成", f"结构化字段已导出：\n{target}")
        except Exception as e:
            QMessageBox.critical(self, "导出失败", str(e))

    def show_capture_history(self):
        rows = self.db.conn.execute(
            "SELECT id,page_title,source_url,capture_mode,created_at,reviewed FROM collection_records ORDER BY id DESC LIMIT 500"
        ).fetchall()
        dlg = QDialog(self)
        dlg.setWindowTitle("本地采集历史与审核")
        dlg.resize(1100, 620)
        layout = QVBoxLayout(dlg)
        table = QTableWidget(len(rows), 6)
        table.setHorizontalHeaderLabels(
            ["编号", "网页标题", "来源网址", "采集模式", "采集时间", "审核状态"]
        )
        table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        table.setSelectionBehavior(QTableWidget.SelectRows)
        table.setEditTriggers(QTableWidget.NoEditTriggers)
        for i, row in enumerate(rows):
            values = [
                row["id"],
                row["page_title"],
                row["source_url"],
                row["capture_mode"],
                row["created_at"],
                "已审核" if row["reviewed"] else "待审核",
            ]
            for j, value in enumerate(values):
                table.setItem(i, j, QTableWidgetItem(str(value)))
        layout.addWidget(table, 1)
        actions = QHBoxLayout()

        def selected_id():
            r = table.currentRow()
            item = table.item(r, 0) if r >= 0 else None
            return int(item.text()) if item else None

        def inspect():
            rid = selected_id()
            if rid is None:
                QMessageBox.information(dlg, "选择记录", "请先选择一条采集记录。")
                return
            record = self.db.conn.execute(
                "SELECT * FROM collection_records WHERE id=?", (rid,)
            ).fetchone()
            if not record:
                return
            detail = QDialog(dlg)
            detail.setWindowTitle(f"采集记录 #{rid}")
            detail.resize(850, 650)
            form = QVBoxLayout(detail)
            meta = QLabel(
                f"标题：{record['page_title']}\n来源：{record['source_url']}\n采集时间：{record['created_at']}\n审核状态：{'已审核' if record['reviewed'] else '待审核'}\n审核时间：{record['reviewed_at'] or '未审核'}\n审核备注：{record['review_note'] or '无'}"
            )
            meta.setWordWrap(True)
            form.addWidget(meta)
            fields = QPlainTextEdit()
            fields.setReadOnly(True)
            try:
                fields.setPlainText(
                    json.dumps(
                        json.loads(record["structured_json"] or "{}"),
                        ensure_ascii=False,
                        indent=2,
                    )
                )
            except Exception:
                fields.setPlainText(record["structured_json"] or "")
            form.addWidget(QLabel("结构化字段建议"))
            form.addWidget(fields, 1)
            body = QPlainTextEdit()
            body.setReadOnly(True)
            body.setPlainText(record["captured_text"] or "")
            form.addWidget(QLabel("网页可见文本"))
            form.addWidget(body, 2)
            close = QPushButton("关闭")
            close.clicked.connect(detail.accept)
            form.addWidget(close)
            detail.exec()

        def approve():
            rid = selected_id()
            if rid is None:
                QMessageBox.information(dlg, "选择记录", "请先选择一条采集记录。")
                return
            reviewed_at = datetime.now().isoformat(timespec="seconds")
            self.db.conn.execute(
                "UPDATE collection_records SET reviewed=1, reviewed_at=?, review_note=? WHERE id=?",
                (reviewed_at, "人工标记为已审核", rid),
            )
            self.db.conn.commit()
            table.item(table.currentRow(), 5).setText("已审核")
            QMessageBox.information(dlg, "审核完成", "该采集记录已标记为已审核。")

        view = QPushButton("查看记录详情")
        view.clicked.connect(inspect)
        approve_btn = QPushButton("标记为已审核")
        approve_btn.clicked.connect(approve)
        close = QPushButton("关闭")
        close.clicked.connect(dlg.accept)
        actions.addWidget(view)
        actions.addWidget(approve_btn)
        actions.addStretch()
        actions.addWidget(close)
        layout.addLayout(actions)
        dlg.exec()

    def backup_database_now(self):
        try:
            backup_dir = APP_DIR / "backups"
            backup_dir.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            target = backup_dir / f"聚财MAX-MT_manual_{stamp}.db"
            dest = sqlite3.connect(target)
            try:
                self.db.conn.backup(dest)
            finally:
                dest.close()
            QMessageBox.information(
                self, "本地备份完成", f"数据库备份已保存到：\n{target}"
            )
        except Exception as e:
            QMessageBox.critical(self, "备份失败", str(e))

    def manage_backups(self):
        backup_dir = APP_DIR / "backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        dlg = QDialog(self)
        dlg.setWindowTitle("本地备份管理")
        dlg.resize(820, 460)
        layout = QVBoxLayout(dlg)
        info = QLabel(
            f"备份目录：{backup_dir}\n恢复前会自动创建当前数据库备份。仅允许恢复该目录内通过 SQLite 完整性检查的备份。"
        )
        info.setWordWrap(True)
        layout.addWidget(info)
        table = QTableWidget(0, 3)
        table.setHorizontalHeaderLabels(["备份文件", "大小", "修改时间"])
        table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        files = sorted(
            backup_dir.glob("*.db"), key=lambda p: p.stat().st_mtime, reverse=True
        )
        table.setRowCount(len(files))
        for i, p in enumerate(files):
            table.setItem(i, 0, QTableWidgetItem(p.name))
            table.setItem(i, 1, QTableWidgetItem(f"{p.stat().st_size:,} bytes"))
            table.setItem(
                i,
                2,
                QTableWidgetItem(
                    datetime.fromtimestamp(p.stat().st_mtime).isoformat(
                        timespec="seconds"
                    )
                ),
            )
        layout.addWidget(table, 1)
        row = QHBoxLayout()
        refresh = QPushButton("刷新列表")
        restore = QPushButton("恢复选中备份")
        close = QPushButton("关闭")
        refresh.clicked.connect(lambda: (dlg.accept(), self.manage_backups()))
        restore.clicked.connect(lambda: self.restore_selected_backup(table, files, dlg))
        close.clicked.connect(dlg.accept)
        row.addWidget(refresh)
        row.addWidget(restore)
        row.addStretch()
        row.addWidget(close)
        layout.addLayout(row)
        dlg.exec()

    def restore_selected_backup(self, table, files, dialog):
        row = table.currentRow()
        if row < 0 or row >= len(files):
            QMessageBox.information(self, "选择备份", "请先选择一个备份文件。")
            return
        source_path = files[row]
        if source_path.parent.resolve() != (APP_DIR / "backups").resolve():
            QMessageBox.warning(self, "路径不允许", "只能恢复备份目录中的文件。")
            return
        try:
            check = sqlite3.connect(source_path)
            integrity = check.execute("PRAGMA integrity_check").fetchone()[0]
            tables = {
                r[0]
                for r in check.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            check.close()
            if integrity != "ok" or not {"contacts", "websites"}.issubset(tables):
                raise RuntimeError("备份完整性检查失败或缺少必要数据表。")
            answer = QMessageBox.warning(
                self,
                "确认恢复",
                f"将使用 {source_path.name} 替换当前本地数据库内容。恢复前会自动备份当前数据库。此操作无法直接撤销，是否继续？",
                QMessageBox.Yes | QMessageBox.No,
            )
            if answer != QMessageBox.Yes:
                return
            self.db.daily_backup()
            src_conn = sqlite3.connect(source_path)
            try:
                src_conn.backup(self.db.conn)
            finally:
                src_conn.close()
            self.db.conn.commit()
            # Refresh all visible database-backed views.
            self.refresh_contacts()
            self.refresh_sites()
            if hasattr(self, "company_table"):
                self.refresh_companies()
            if hasattr(self, "task_table"):
                self.refresh_collection_tasks()
            QMessageBox.information(
                self, "恢复完成", "数据库已恢复。建议重新打开相关页面检查资料。"
            )
            dialog.accept()
        except Exception as e:
            QMessageBox.critical(self, "恢复失败", str(e))

    def build_smart_filter_page(self):
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 2, 0, 0)
        layout.setSpacing(8)
        self.filter_header_status = QLabel("就绪")
        stats = QHBoxLayout()
        stats.setSpacing(8)
        self.stat_total = self._make_stat_card(
            "当前任务进度", "0 / 0", "已导入记录"
        )
        self.stat_match = self._make_stat_card("当前任务符合", "0", "符合条件")
        self.stat_reject = self._make_stat_card("当前任务不符合", "0", "未符合条件")
        self.stat_all = self._make_stat_card("全库累计已查", "0", "本地授权资料")
        self.stat_speed = self._make_stat_card("实时速度 · 条/分", "0", "后台任务速度")
        for card in [
            self.stat_total,
            self.stat_match,
            self.stat_reject,
            self.stat_all,
            self.stat_speed,
        ]:
            stats.addWidget(card, 1)
        layout.addLayout(stats)

        work = QHBoxLayout()
        work.setSpacing(10)
        import_group = QGroupBox("任务与数据导入")
        il = QVBoxLayout(import_group)
        task_row = QHBoxLayout()
        task_row.addWidget(QLabel("当前任务"))
        self.task_select = QComboBox()
        self.task_select.setMinimumWidth(115)
        self.task_select.setSizeAdjustPolicy(
            QComboBox.AdjustToMinimumContentsLengthWithIcon
        )
        task_row.addWidget(self.task_select, 1)
        self.refresh_tasks(0)
        button(task_row, "新建", self.new_task)
        button(task_row, "历史", self.history)
        button(task_row, "删除", self.recycle)
        button(task_row, "回收站", lambda: self.recycle(True))
        il.setContentsMargins(3, 3, 3, 3)
        il.setSpacing(4)
        il.addLayout(task_row)
        self.import_status = QLabel(
            "CSV / TSV / TXT / JSON / JSONL / Excel / XML / VCF"
        )
        self.import_status.setWordWrap(True)
        il.addWidget(self.import_status)
        pastebar = QHBoxLayout()
        il.addLayout(pastebar)
        self.pasted = QPlainTextEdit()
        self.pasted.setPlaceholderText("批量粘贴号码或带表头的表格。大文件请直接导入。")
        self.pasted.setFixedHeight(46)
        pastebar.addWidget(self.pasted, 1)
        button(pastebar, "追加粘贴", lambda: self.import_file(paste=True))
        self.mapping = QLineEdit()
        self.mapping.setPlaceholderText("无表头可填列顺序，如 phone,name,state,consent")
        self.mapping.setVisible(False)
        il.addWidget(self.mapping)
        bar = QHBoxLayout()
        il.addLayout(bar)
        self.upload_btn = button(bar, "选择文件并导入", self.import_file)
        button(bar, "断点续传", self.resume_job)
        button(bar, "跳过明细", self.last_skips)
        button(bar, "列映射", lambda: self.mapping.setVisible(self.mapping.isHidden()))
        bar = QHBoxLayout()
        il.addLayout(bar)
        self.pause_btn = button(bar, "暂停", self.pause_import)
        self.pause_btn.setEnabled(False)
        self.stop_btn = button(bar, "取消 / 停止", self.stop_job)
        self.stop_btn.setEnabled(False)
        self.keep_unknown = QCheckBox("保留缺失项")
        self.keep_unknown.setChecked(True)
        bar.addWidget(self.keep_unknown)
        paste_label = QLabel(
            "统一导入入口：支持多种文件和粘贴数据；系统自动整理并核对公开信息。明确拒绝处理的资料不会进入筛选。"
        )
        paste_label.setWordWrap(True)
        il.addWidget(paste_label)
        il.addStretch()
        work.addWidget(import_group, 5)

        criteria_group = QGroupBox("筛选策略与条件设置")
        cf = QGridLayout(criteria_group)
        cf.setContentsMargins(3, 3, 3, 3)
        cf.setHorizontalSpacing(6)
        cf.setVerticalSpacing(4)
        self.sf_gender = QComboBox()
        self.sf_gender.addItems(["不限", "男", "女", "其他", "未提供"])
        self.sf_age_min = OptionalNumberEdit(integer=True)
        self.sf_age_min.setPlaceholderText("最低年龄")
        self.sf_age_max = OptionalNumberEdit(integer=True)
        self.sf_age_max.setPlaceholderText("最高年龄")
        self.sf_country = QLineEdit()
        self.sf_country.setPlaceholderText("国家")
        self.sf_state = QLineEdit()
        self.sf_state.setPlaceholderText("州/省/地区")
        self.sf_city = QLineEdit()
        self.sf_city.setPlaceholderText("城市")
        fields = [
            ("性别", self.sf_gender),
            ("年龄从", self.sf_age_min),
            ("年龄至", self.sf_age_max),
            ("国家", self.sf_country),
            ("州/省/地区", self.sf_state),
            ("城市", self.sf_city),
        ]
        for idx, (label, w) in enumerate(fields):
            r = idx // 3 + 1
            c = (idx % 3) * 2
            cf.addWidget(QLabel(label), r, c)
            cf.addWidget(w, r, c + 1)
        cf.setColumnStretch(1, 1)
        cf.setColumnStretch(3, 1)
        cf.setColumnStretch(5, 1)
        asset_title = QLabel("资产筛选条件")
        asset_title.setStyleSheet("font-weight:700;padding-top:4px")
        self.mode = QComboBox()
        self.mode.addItems(["极速模式", "深度模式"])
        self.mode.setToolTip(
            "极速按导入字段筛选。深度同时检查已同步的本地邮编对照，不一致时标为待确认。"
        )
        cf.addWidget(self.mode, 3, 0, 1, 3)
        self.custom_asset_rows = []
        self.custom_asset_host = QWidget()
        self.custom_asset_layout = QVBoxLayout(self.custom_asset_host)
        self.custom_asset_layout.setContentsMargins(0, 0, 0, 0)
        self.custom_asset_layout.setSpacing(4)
        cf.addWidget(self.custom_asset_host, 4, 0, 1, 6)
        add_asset = QPushButton("＋ 添加资产条件")
        add_asset.setMinimumHeight(28)
        add_asset.setMaximumWidth(150)
        add_asset.setStyleSheet("padding:3px 10px;font-size:9pt;font-weight:600;")
        add_asset.clicked.connect(lambda: self.add_custom_asset_filter())
        cf.addWidget(add_asset, 3, 3, 1, 3, Qt.AlignRight)
        self.add_custom_asset_filter("房产价值")
        self.add_custom_asset_filter("总资产")
        buttons = QHBoxLayout()
        run = QPushButton("开始筛选")
        run.clicked.connect(self.run_local_smart_filter)
        buttons.addWidget(run)
        self.filter_run_btn = run
        stop = QPushButton("清空条件")
        stop.clicked.connect(self.clear_smart_filter)
        buttons.addWidget(stop)
        save = QPushButton("保存方案")
        save.clicked.connect(self.save_filter_preset)
        buttons.addWidget(save)
        self.preset_combo = QComboBox()
        self.preset_combo.setMinimumWidth(120)
        buttons.addWidget(self.preset_combo)
        load = QPushButton("载入方案")
        load.clicked.connect(self.load_filter_preset)
        buttons.addWidget(load)
        run.setStyleSheet(
            "background:#17624E;color:white;border:1px solid #145844;font-weight:700;"
        )
        self.upload_btn.setStyleSheet("background:#265882;color:white;font-weight:700;")
        cf.addLayout(buttons, 0, 0, 1, 6)
        self.refresh_filter_presets()
        work.addWidget(criteria_group, 7)
        body = QWidget()
        body.setLayout(work)
        work.setContentsMargins(0, 0, 0, 0)
        workscroll = QScrollArea()
        workscroll.setFrameShape(QFrame.NoFrame)
        workscroll.setWidgetResizable(True)
        workscroll.setWidget(body)
        workscroll.setMinimumHeight(165)
        workscroll.setMaximumHeight(267)
        layout.addWidget(workscroll, 4)

        monitor_box = QGroupBox("窗口监控 / 任务监控")
        ml = QVBoxLayout(monitor_box)
        ml.setContentsMargins(4, 3, 4, 3)
        ml.setSpacing(2)
        monitor_actions = QHBoxLayout()
        ml.addLayout(monitor_actions)
        self.monitor_status = QLabel("等待任务")
        self.monitor_status.setWordWrap(True)
        monitor_actions.addWidget(self.monitor_status, 1)
        self.monitor_system = QLabel("CPU · 内存 · 数据库")
        monitor_actions.addWidget(self.monitor_system)
        info = QHBoxLayout()
        ml.addLayout(info)
        self.monitor_records = QLabel("已处理 0 条")
        info.addWidget(self.monitor_records, 1)
        self.window_status = QLabel("窗口状态待刷新")
        self.window_status.setWordWrap(True)
        info.addWidget(self.window_status, 1)
        self.monitor_toggle_btn = QPushButton("收起监控")
        self.monitor_toggle_btn.clicked.connect(self.toggle_monitor_visibility)
        self.monitor_popup_btn = QPushButton("弹出悬浮小窗")
        self.monitor_popup_btn.clicked.connect(self.show_monitor_popup)
        monitor_actions.addWidget(self.monitor_toggle_btn)
        monitor_actions.addWidget(self.monitor_popup_btn)

        layout.addWidget(monitor_box)
        self.monitor_box = monitor_box
        self.monitor_timer = QTimer(self)
        self.monitor_timer.timeout.connect(self.refresh_system_monitor)
        self.monitor_timer.start(500)

        results_group = QGroupBox("筛选结果")
        rl = QVBoxLayout(results_group)
        rl.setContentsMargins(4, 4, 4, 4)
        rl.setSpacing(3)
        result_toolbar = QHBoxLayout()
        self.sf_count = QLabel("当前视图 0 条")
        result_toolbar.addWidget(self.sf_count)
        result_toolbar.addWidget(self.filter_header_status)
        result_toolbar.addStretch()
        button(result_toolbar, "上一页", lambda: self.page(-1))
        button(result_toolbar, "下一页", lambda: self.page(1))
        button(result_toolbar, "比特打开来源", self.open_result)
        button(result_toolbar, "导出 Excel / CSV", self.export_file)
        self.export_scope = QComboBox()
        self.export_scope.addItems(
            ["当前视图", "仅符合", "待确认", "全部结果", "当前页"]
        )
        result_toolbar.insertWidget(3, self.export_scope)
        self.export_detail = QCheckBox("详细列")
        result_toolbar.insertWidget(4, self.export_detail)
        self.result_tab = QTabBar()
        for name in (
            "全部结果",
            "极速系列",
            "深度系列",
            "仅看符合项",
            "待确认",
            "不符合",
        ):
            self.result_tab.addTab(name)
        self.result_tab.setExpanding(False)
        self.result_tab.setStyleSheet(
            "QTabBar::tab{padding:3px 7px;min-height:22px;min-width:48px}"
        )
        self.result_tab.currentChanged.connect(lambda _: self.page())
        self.task_select.currentIndexChanged.connect(lambda _: self.change_task())
        rl.addLayout(result_toolbar)
        rl.addWidget(self.result_tab)
        self.result_stack = QStackedWidget()
        empty = QWidget()
        empty_layout = QVBoxLayout(empty)
        empty_layout.addStretch()
        empty_title = QLabel("暂无筛选结果")
        empty_title.setAlignment(Qt.AlignCenter)
        empty_title.setStyleSheet("font-weight:700;color:#87909B")
        empty_hint = QLabel("导入资料并设置条件；开始筛选后自动核对可查询的公开网页信息，并生成 Excel + CSV，保存在 exports 文件夹。")
        empty_hint.setAlignment(Qt.AlignCenter)
        empty_layout.addWidget(empty_title)
        empty_layout.addWidget(empty_hint)
        empty_layout.addStretch()
        self.result_stack.addWidget(empty)
        self.sf_results = QTableWidget(0, 8)
        self.sf_results.setHorizontalHeaderLabels(
            [
                "姓名/标识",
                "国家",
                "州/省",
                "城市",
                "年龄",
                "性别",
                "申报资产 USD",
                "申报房产 USD",
            ]
        )
        self.sf_results.horizontalHeader().setSectionResizeMode(QHeaderView.Interactive)
        self.sf_results.setSelectionBehavior(QTableWidget.SelectRows)
        self.sf_results.setEditTriggers(QTableWidget.NoEditTriggers)
        self.sf_results.setAlternatingRowColors(True)
        self.sf_results.verticalHeader().setDefaultSectionSize(29)
        self.result_stack.addWidget(self.sf_results)
        rl.addWidget(self.result_stack, 1)
        layout.addWidget(results_group, 3)
        self._refresh_dashboard_stats()
        return page

    def add_custom_asset_filter(self, default_name=""):
        row_widget = QWidget()
        row = QHBoxLayout(row_widget)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(5)
        name = QLineEdit(default_name)
        name.setPlaceholderText("资产名称，例如：房产价值、股票、现金")
        minimum = OptionalNumberEdit()
        minimum.setPlaceholderText("最低 USD")
        maximum = OptionalNumberEdit()
        maximum.setPlaceholderText("最高 USD")
        remove = QPushButton("移除")
        remove.setMaximumWidth(58)
        item = {"widget": row_widget, "name": name, "min": minimum, "max": maximum}
        remove.clicked.connect(
            lambda checked=False, entry=item: self.remove_custom_asset_filter(entry)
        )
        row.addWidget(name, 2)
        row.addWidget(minimum, 1)
        row.addWidget(maximum, 1)
        row.addWidget(remove)
        self.custom_asset_layout.addWidget(row_widget)
        self.custom_asset_rows.append(item)

    def remove_custom_asset_filter(self, item):
        if item in self.custom_asset_rows:
            self.custom_asset_rows.remove(item)
            item["widget"].deleteLater()

    def _make_stat_card(self, heading, value, caption):
        card = QGroupBox()
        card.setObjectName("statCard")
        tint = {
            "当前任务符合": "#18836C",
            "当前任务不符合": "#AD6433",
            "实时速度 · 条/分": "#3273AF",
        }.get(heading, "#315572")
        card.setStyleSheet(
            "QGroupBox#statCard{background:white;padding:3px;margin:0;border-left:4px solid "
            + tint
            + ";}"
        )
        box = QVBoxLayout(card)
        box.setContentsMargins(10, 7, 10, 7)
        box.setSpacing(1)
        h = QLabel(heading)
        h.setStyleSheet("color:#344054;font-weight:600")
        v = QLabel(value)
        v.setStyleSheet("font-weight:900;font-size:17pt;color:" + tint)
        c = QLabel(caption)
        c.setStyleSheet("color:#475467;font-weight:500")
        box.addWidget(h)
        box.addWidget(v)
        box.addWidget(c)
        card.value_label = v
        card.caption_label = c
        return card

    def _smart_criteria(self):
        assets = []
        for item in getattr(self, "custom_asset_rows", []):
            name = item["name"].text().strip()
            if not name:
                continue
            low = item["min"].value()
            high = item["max"].value()
            if low is not None or high is not None:
                assets.append({"name": name, "min": low, "max": high})
        return {
            "schema_version": 3,
            "mode": self.mode.currentIndex(),
            "keep_unknown": self.keep_unknown.isChecked(),
            "gender": ""
            if self.sf_gender.currentText() == "不限"
            else self.sf_gender.currentText(),
            "age_min": self.sf_age_min.value(),
            "age_max": self.sf_age_max.value(),
            "country": self.sf_country.text().strip(),
            "state": self.sf_state.text().strip(),
            "city": self.sf_city.text().strip(),
            "custom_asset_filters": assets,
        }

    def refresh_filter_presets(self):
        if not hasattr(self, "preset_combo"):
            return
        self.preset_combo.clear()
        rows = self.db.conn.execute(
            "SELECT preset_name FROM filter_presets ORDER BY preset_name"
        ).fetchall()
        for r in rows:
            self.preset_combo.addItem(r["preset_name"])

    def save_filter_preset(self):
        name, ok = QInputDialog.getText(self, "保存筛选方案", "方案名称：")
        if not ok or not name.strip():
            return
        criteria = self._smart_criteria()
        try:
            self.db.conn.execute(
                "INSERT INTO filter_presets(preset_name,criteria_json,created_at) VALUES(?,?,?) ON CONFLICT(preset_name) DO UPDATE SET criteria_json=excluded.criteria_json,created_at=excluded.created_at",
                (
                    name.strip(),
                    json.dumps(criteria, ensure_ascii=False),
                    datetime.now().isoformat(timespec="seconds"),
                ),
            )
            self.db.conn.commit()
            self.refresh_filter_presets()
            self.preset_combo.setCurrentText(name.strip())
            QMessageBox.information(self, "已保存", "筛选方案已保存在本地数据库。")
        except Exception as e:
            QMessageBox.critical(self, "保存失败", str(e))

    def load_filter_preset(self):
        name = self.preset_combo.currentText()
        if not name:
            return
        row = self.db.conn.execute(
            "SELECT criteria_json FROM filter_presets WHERE preset_name=?", (name,)
        ).fetchone()
        if not row:
            return
        try:
            c = json.loads(row["criteria_json"])
            self.mode.setCurrentIndex(int(c.get("mode", 0)))
            self.keep_unknown.setChecked(c.get("keep_unknown", True))
            self.sf_gender.setCurrentText(c.get("gender") or "不限")
            legacy_age_min = c.get("age_min")
            if int(c.get("schema_version", 0) or 0) < 3 and legacy_age_min in (0, "0"):
                legacy_age_min = None
            self.sf_age_min.setValue(legacy_age_min)
            legacy_age_max = c.get("age_max")
            if int(c.get("schema_version", 0) or 0) < 3 and legacy_age_max in (
                0,
                120,
                "120",
            ):
                legacy_age_max = None
            self.sf_age_max.setValue(legacy_age_max)
            self.sf_country.setText(c.get("country") or "")
            self.sf_state.setText(c.get("state") or "")
            self.sf_city.setText(c.get("city") or "")
            for item in list(self.custom_asset_rows):
                self.remove_custom_asset_filter(item)
            saved_assets = c.get("custom_asset_filters") or []
            if not saved_assets and any(
                c.get(k) is not None for k in ("property_min", "property_max")
            ):
                saved_assets = [
                    {
                        "name": "房产价值",
                        "min": c.get("property_min"),
                        "max": c.get("property_max"),
                    }
                ]
            if not saved_assets:
                saved_assets = [{"name": "房产价值"}]
            for saved in saved_assets:
                self.add_custom_asset_filter(saved.get("name", ""))
                item = self.custom_asset_rows[-1]
                legacy_min = saved.get("min")
                if int(c.get("schema_version", 0) or 0) < 3 and legacy_min in (0, "0"):
                    legacy_min = None
                item["min"].setValue(legacy_min)
                legacy_max = saved.get("max")
                if int(c.get("schema_version", 0) or 0) < 3 and legacy_max in (
                    1e12,
                    1000000000000,
                    "1000000000000",
                ):
                    legacy_max = None
                item["max"].setValue(legacy_max)
            self.run_local_smart_filter()
        except Exception as e:
            QMessageBox.critical(self, "载入失败", str(e))

    def clear_smart_filter(self):
        if self.busy():
            return
        self.view = []
        self.matched = 0
        self.view_run = None
        self.sf_gender.setCurrentIndex(0)
        self.sf_age_min.setValue(None)
        self.sf_age_max.setValue(None)
        self.sf_country.clear()
        self.sf_state.clear()
        self.sf_city.clear()
        for item in list(self.custom_asset_rows):
            self.remove_custom_asset_filter(item)
        self.add_custom_asset_filter("房产价值")
        self.sf_results.setRowCount(0)
        self.result_stack.setCurrentIndex(0)
        self.sf_count.setText("筛选条件已清空")

    def run_cloud_smart_filter(self):
        url = self.sf_source_url.text().strip()
        if not url.startswith(("https://", "http://")):
            QMessageBox.warning(self, "数据源无效", "请填写授权 JSON/CSV 数据集 URL。")
            return
        if (
            not self.cloud_token.text().strip()
            or not self.cloud_base_url.text().strip()
        ):
            QMessageBox.warning(
                self, "尚未连接云端", "请先到云端中心配置服务地址和 API 密钥。"
            )
            return
        if (
            QMessageBox.question(
                self,
                "确认联网筛选",
                "请确认数据源允许你访问和处理，且个人记录均已取得必要授权。继续？",
                QMessageBox.Yes | QMessageBox.No,
            )
            != QMessageBox.Yes
        ):
            return
        try:
            result = self._cloud_request(
                "POST",
                "/screening",
                payload={
                    "source_url": url,
                    "criteria": self._smart_criteria(),
                    "authorization_confirmed": True,
                },
            )
            rows = result.get("matches", [])
            self.display_text(
                "云端任务预览 · 前 200 条",
                json.dumps(rows[:200], ensure_ascii=False, indent=2),
            )
            self.sf_cloud_status.setText(
                f"云端筛选完成：{len(rows)} 条匹配；检查 {result.get('records_checked', 0)} 条记录。未授权记录已自动排除。"
            )
            self.sf_count.setText(f"云端匹配：{len(rows)} 条")
        except Exception as e:
            self.sf_cloud_status.setText("云端筛选失败：" + str(e))

    def build_cloud_page(self):
        """Cloud connection and authorized online collection client."""
        self.cloud_page = QWidget()
        layout = QVBoxLayout(self.cloud_page)
        heading = QLabel("云端与联网采集中心")
        heading.setStyleSheet("font-weight:700;color:#17365D")
        layout.addWidget(heading)
        note = QLabel(
            "连接已部署的聚财云端服务，提交单个明确指定的网址进行采集。"
            "仅处理你有权访问且允许处理的公开网页、官方 API 或自有数据；"
            "不进行站点遍历、登录绕过、验证码绕过或批量私人资料收集。"
        )
        note.setWordWrap(True)
        note.setStyleSheet(
            "background:#FFF4E5;color:#7A4B00;padding:10px;border-radius:7px"
        )
        layout.addWidget(note)

        connection = QGroupBox("云端连接")
        form = QFormLayout(connection)
        self.cloud_base_url = QLineEdit()
        self.cloud_base_url.setPlaceholderText("例如 https://cloud.example.com")
        self.cloud_token = QLineEdit()
        self.cloud_token.setEchoMode(QLineEdit.Password)
        self.cloud_token.setPlaceholderText("输入云端管理员分配的 API 密钥")
        self.cloud_token.setToolTip("密钥仅保留在本次程序运行内存中，不写入配置文件。")
        form.addRow("云端服务地址", self.cloud_base_url)
        form.addRow("API 密钥", self.cloud_token)
        conn_buttons = QHBoxLayout()
        test_btn = QPushButton("测试云端连接")
        test_btn.clicked.connect(self.test_cloud_connection)
        save_btn = QPushButton("保存服务地址")
        save_btn.clicked.connect(self.save_cloud_settings)
        conn_buttons.addWidget(test_btn)
        conn_buttons.addWidget(save_btn)
        conn_buttons.addStretch()
        form.addRow(conn_buttons)
        self.cloud_connection_status = QLabel("尚未测试连接")
        self.cloud_connection_status.setWordWrap(True)
        form.addRow("连接状态", self.cloud_connection_status)
        layout.addWidget(connection)

        collect = QGroupBox("联网采集任务")
        cf = QFormLayout(collect)
        self.cloud_task_name = QLineEdit()
        self.cloud_task_name.setPlaceholderText("例如：公司官网公开信息整理")
        self.cloud_source_url = QLineEdit()
        self.cloud_source_url.setPlaceholderText("https://example.com/about")
        self.cloud_source_type = QComboBox()
        self.cloud_source_type.addItems(
            ["authorized_site", "official_api", "owned_data"]
        )
        self.cloud_authorized = QCheckBox("我确认拥有访问和处理该来源数据的适当权限")
        cf.addRow("任务名称", self.cloud_task_name)
        cf.addRow("指定网址", self.cloud_source_url)
        cf.addRow("来源类型", self.cloud_source_type)
        cf.addRow(self.cloud_authorized)
        task_buttons = QHBoxLayout()
        submit_btn = QPushButton("提交云端采集")
        submit_btn.clicked.connect(self.submit_cloud_task)
        refresh_btn = QPushButton("查询任务状态")
        refresh_btn.clicked.connect(self.refresh_cloud_task)
        task_buttons.addWidget(submit_btn)
        task_buttons.addWidget(refresh_btn)
        task_buttons.addStretch()
        cf.addRow(task_buttons)
        layout.addWidget(collect)

        self.cloud_task_output = QPlainTextEdit()
        self.cloud_task_output.setReadOnly(True)
        self.cloud_task_output.setPlaceholderText(
            "云端任务状态、采集结果和错误信息会显示在这里。"
        )
        layout.addWidget(self.cloud_task_output, 1)

        self.cloud_config_path = APP_DIR / "cloud_config.json"
        self.legacy_cloud_config_path = Path.home() / "JuCaiV3" / "cloud_config.json"
        self.cloud_task_id = None
        self.load_cloud_settings()

    def load_cloud_settings(self):
        try:
            config_source = self.cloud_config_path
            if not config_source.exists() and self.legacy_cloud_config_path.exists():
                config_source = self.legacy_cloud_config_path
            if config_source.exists():
                cfg = json.loads(config_source.read_text(encoding="utf-8"))
                self.cloud_base_url.setText(cfg.get("base_url", ""))
                if config_source == self.legacy_cloud_config_path:
                    self.cloud_config_path.parent.mkdir(parents=True, exist_ok=True)
                    self.cloud_config_path.write_text(
                        json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8"
                    )
        except Exception:
            self.cloud_connection_status.setText(
                "配置文件读取失败，请重新填写服务地址。"
            )

    def save_cloud_settings(self):
        url = self.cloud_base_url.text().strip().rstrip("/")
        if not url.startswith(("https://", "http://")):
            QMessageBox.warning(
                self, "地址无效", "请输入以 https:// 或 http:// 开头的云端服务地址。"
            )
            return
        if url.startswith("http://") and not any(
            x in url for x in ("127.0.0.1", "localhost")
        ):
            QMessageBox.warning(
                self, "连接不安全", "远程云端服务必须使用 HTTPS；HTTP 仅允许本机调试。"
            )
            return
        try:
            self.cloud_config_path.parent.mkdir(parents=True, exist_ok=True)
            self.cloud_config_path.write_text(
                json.dumps({"base_url": url}, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            self.cloud_base_url.setText(url)
            self.cloud_connection_status.setText(
                "服务地址已保存。API 密钥不会保存到磁盘。"
            )
        except Exception as e:
            QMessageBox.critical(self, "保存失败", str(e))

    def _cloud_request(self, method, path, payload=None, auth=True):
        import requests

        base = self.cloud_base_url.text().strip().rstrip("/")
        if not base.startswith(("https://", "http://")):
            raise RuntimeError("请先填写云端服务地址。")
        if base.startswith("http://") and not any(
            x in base for x in ("127.0.0.1", "localhost")
        ):
            raise RuntimeError("远程云端服务必须使用 HTTPS。")
        headers = {"Accept": "application/json"}
        if auth:
            token = self.cloud_token.text().strip()
            if not token:
                raise RuntimeError("请先输入云端 API 密钥。")
            headers["Authorization"] = "Bearer " + token
        response = requests.request(
            method, base + path, json=payload, headers=headers, timeout=(5, 25)
        )
        if response.status_code >= 400:
            try:
                detail = response.json().get("detail", response.text)
            except Exception:
                detail = response.text
            raise RuntimeError(f"云端返回 HTTP {response.status_code}：{detail}")
        return response.json()

    def test_cloud_connection(self):
        try:
            health = self._cloud_request("GET", "/health", auth=False)
            auth_result = self._cloud_request("GET", "/auth/check", auth=True)
            self.cloud_connection_status.setText(
                f"连接成功 · {health.get('service', '聚财MAX-MT Cloud')} · 身份验证通过 · {auth_result.get('authenticated', False)}"
            )
        except Exception as e:
            self.cloud_connection_status.setText("连接失败：" + str(e))

    def submit_cloud_task(self):
        name = self.cloud_task_name.text().strip()
        url = self.cloud_source_url.text().strip()
        if not name or not url.startswith(("https://", "http://")):
            QMessageBox.warning(self, "信息不完整", "请填写任务名称和有效的网址。")
            return
        if not self.cloud_authorized.isChecked():
            QMessageBox.warning(
                self, "需要授权确认", "请确认拥有访问和处理该来源数据的适当权限。"
            )
            return
        payload = {
            "name": name,
            "source_url": url,
            "source_type": self.cloud_source_type.currentText(),
            "authorization_confirmed": True,
        }
        try:
            result = self._cloud_request("POST", "/tasks", payload=payload)
            self.cloud_task_id = result.get("task_id")
            self.cloud_task_output.setPlainText(
                "云端任务已提交\n"
                f"任务编号：{self.cloud_task_id}\n"
                f"当前状态：{result.get('status', 'queued')}\n"
                "点击“查询任务状态”获取采集结果。"
            )
        except Exception as e:
            QMessageBox.critical(self, "提交失败", str(e))

    def refresh_cloud_task(self):
        if not self.cloud_task_id:
            QMessageBox.information(self, "没有任务", "请先提交一个云端采集任务。")
            return
        try:
            result = self._cloud_request("GET", "/tasks/" + self.cloud_task_id)
            lines = [
                f"任务编号：{result.get('task_id', self.cloud_task_id)}",
                f"任务名称：{result.get('name', '')}",
                f"任务状态：{result.get('status', 'unknown')}",
                f"来源网址：{result.get('source_url', '')}",
                f"创建时间：{result.get('created_at', '')}",
                f"完成时间：{result.get('finished_at', '') or ''}",
            ]
            if result.get("error"):
                lines.extend(["", "错误信息：", result["error"]])
            data = result.get("result") or {}
            if data:
                lines.extend(
                    [
                        "",
                        "采集结果",
                        f"网页标题：{data.get('title', '')}",
                        f"内容类型：{data.get('content_type', '')}",
                        f"采集字节：{data.get('bytes_read', '')}",
                        "",
                        data.get("text", ""),
                    ]
                )
            self.cloud_task_output.setPlainText("\n".join(lines))
        except Exception as e:
            QMessageBox.critical(self, "查询失败", str(e))

    def build_settings_page(self):
        page = QWidget()
        root_layout = QVBoxLayout(page)
        root_layout.setContentsMargins(0, 2, 0, 0)
        root_layout.setSpacing(8)

        title = QLabel("系统设置与筛选运行")
        title.setStyleSheet("font-weight:700;color:#17365D")
        root_layout.addWidget(title)

        note = QLabel(
            "本地筛选不上传资料。运行模式仅控制自定义网址，公开接口按需调用。"
        )
        note.setWordWrap(True)
        note.setStyleSheet(
            "background:#FFF4E5;color:#7A4B00;padding:10px;border-radius:7px"
        )
        root_layout.addWidget(note)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(4, 4, 12, 8)
        layout.setSpacing(12)

        # 1. 比特指纹浏览器 Local API
        api_group = QGroupBox("比特指纹浏览器 Local API")
        api_form = QFormLayout(api_group)
        api_form.setSpacing(10)
        self.cfg_local_api_base = QLineEdit(LOCAL_API_DEFAULT)
        self.cfg_local_api_base.setPlaceholderText("http://127.0.0.1:54345")
        self.cfg_local_api_base.setMinimumHeight(34)
        self.local_api_test_btn = QPushButton("测试本地 API 连接")
        self.local_api_test_btn.setMinimumHeight(34)
        self.local_api_test_btn.clicked.connect(
            lambda: self.test_local_api_connection(True)
        )
        api_row = QHBoxLayout()
        api_row.addWidget(self.cfg_local_api_base, 1)
        api_row.addWidget(self.local_api_test_btn)
        button(api_row, "生成诊断", self.bit_diagnostics)
        self.local_api_status = QLabel(
            "尚未检测连接；健康检查使用 POST /health，JSON body {}"
        )
        self.local_api_status.setWordWrap(True)
        api_form.addRow("本地 API 地址", api_row)
        api_form.addRow("连接状态", self.local_api_status)
        bit = self.config["bitbrowser"]
        self.cfg_local_api_base.setText(bit["base_url"])
        self.bit_enabled = QCheckBox("启用本机比特浏览器接口")
        self.bit_enabled.setChecked(bool(bit["enabled"]))
        self.bit_key = QLineEdit(bit.get("api_key", ""))
        self.bit_key.setEchoMode(QLineEdit.Password)
        self.bit_timeout = QSpinBox()
        self.bit_timeout.setRange(1, 60)
        self.bit_timeout.setValue(int(bit["timeout_seconds"]))
        api_form.addRow(self.bit_enabled)
        api_form.addRow("本机 API Key", self.bit_key)
        api_form.addRow("连接超时秒数", self.bit_timeout)
        layout.addWidget(api_group)

        # Public data sources: opt-in official company and aggregate datasets.
        public_group = QGroupBox("公开数据源管理")
        public_layout = QVBoxLayout(public_group)
        public_note = QLabel(
            "管理官方企业披露、政府开放数据和地区汇总统计接口。"
            "公开源按需同步，增强服务默认关闭。"
            "不用于跨网站拼接或推断可识别个人的敏感属性。"
        )
        public_note.setWordWrap(True)
        public_layout.addWidget(public_note)
        public_btn = QPushButton("管理公开数据源")
        public_btn.setMinimumHeight(36)
        public_btn.clicked.connect(self.manage_public_data_sources)
        public_layout.addWidget(public_btn)
        layout.addWidget(public_group)

        # 2. 筛选默认值
        group = QGroupBox("筛选默认值")
        form = QFormLayout(group)
        form.setSpacing(10)
        self.cfg_source_type = QComboBox()
        self.cfg_source_type.addItems(["本地数据文件", "自定义网址 / URL"])
        self.cfg_run_mode = QComboBox()
        self.cfg_run_mode.addItems(["本地运行", "联网运行"])
        self.cfg_source_url = QLineEdit()
        self.cfg_source_url.setPlaceholderText(
            "输入你有权访问的数据网址或官方 API URL，例如 https://..."
        )
        self.cfg_local_file = QLineEdit()
        self.cfg_local_file.setReadOnly(True)
        self.cfg_local_file.setPlaceholderText(
            "选择本地 CSV、TSV、Excel、JSON、XML 或 VCF 文件"
        )
        self.cfg_local_file_btn = QPushButton("选择文件")
        self.cfg_local_file_btn.clicked.connect(self.choose_settings_data_file)
        local_row = QHBoxLayout()
        local_row.addWidget(self.cfg_local_file, 1)
        local_row.addWidget(self.cfg_local_file_btn)
        self.cfg_gender = QComboBox()
        self.cfg_gender.addItems(["不限", "男", "女", "其他", "未提供"])
        self.cfg_age_min = OptionalNumberEdit(integer=True)
        self.cfg_age_min.setPlaceholderText("最低年龄")
        self.cfg_age_max = OptionalNumberEdit(integer=True)
        self.cfg_age_max.setPlaceholderText("最高年龄")
        self.cfg_country = QLineEdit()
        self.cfg_country.setPlaceholderText("国家")
        self.cfg_state = QLineEdit()
        self.cfg_state.setPlaceholderText("州/省/地区")
        self.cfg_city = QLineEdit()
        self.cfg_city.setPlaceholderText("城市")
        self.cfg_asset_min = OptionalNumberEdit()
        self.cfg_asset_min.setPlaceholderText("最低 USD")
        self.cfg_asset_max = OptionalNumberEdit()
        self.cfg_asset_max.setPlaceholderText("最高 USD")
        self.cfg_property_min = OptionalNumberEdit()
        self.cfg_property_min.setPlaceholderText("最低 USD")
        self.cfg_property_max = OptionalNumberEdit()
        self.cfg_property_max.setPlaceholderText("最高 USD")

        for w in (
            self.cfg_source_type,
            self.cfg_run_mode,
            self.cfg_source_url,
            self.cfg_local_file,
            self.cfg_local_file_btn,
            self.cfg_gender,
            self.cfg_age_min,
            self.cfg_age_max,
            self.cfg_country,
            self.cfg_state,
            self.cfg_city,
        ):
            w.setMinimumHeight(34)

        form.addRow("数据来源", self.cfg_source_type)
        form.addRow("运行模式", self.cfg_run_mode)
        form.addRow("网址 / URL", self.cfg_source_url)
        form.addRow("本地数据上传", local_row)

        grid_row = QGridLayout()
        grid_row.setHorizontalSpacing(10)
        grid_row.setVerticalSpacing(8)
        grid_row.addWidget(QLabel("性别（明确提供）"), 0, 0)
        grid_row.addWidget(self.cfg_gender, 0, 1)
        grid_row.addWidget(QLabel("国家"), 0, 2)
        grid_row.addWidget(self.cfg_country, 0, 3)
        grid_row.addWidget(QLabel("年龄最小值"), 1, 0)
        grid_row.addWidget(self.cfg_age_min, 1, 1)
        grid_row.addWidget(QLabel("州/省/地区"), 1, 2)
        grid_row.addWidget(self.cfg_state, 1, 3)
        grid_row.addWidget(QLabel("年龄最大值"), 2, 0)
        grid_row.addWidget(self.cfg_age_max, 2, 1)
        grid_row.addWidget(QLabel("城市"), 2, 2)
        grid_row.addWidget(self.cfg_city, 2, 3)
        grid_row.setColumnStretch(1, 1)
        grid_row.setColumnStretch(3, 1)
        form.addRow(grid_row)

        self.cfg_asset_rows = []
        self.cfg_asset_host = QWidget()
        self.cfg_asset_layout = QVBoxLayout(self.cfg_asset_host)
        self.cfg_asset_layout.setContentsMargins(0, 0, 0, 0)
        self.cfg_asset_layout.setSpacing(6)
        add_cfg_asset = QPushButton("＋ 添加资产筛选条件")
        add_cfg_asset.setMinimumHeight(34)
        add_cfg_asset.clicked.connect(lambda: self.add_settings_asset_condition())
        asset_cfg_box = QVBoxLayout()
        asset_cfg_box.setSpacing(6)
        asset_cfg_box.addWidget(self.cfg_asset_host)
        add_btn_row = QHBoxLayout()
        add_btn_row.addWidget(add_cfg_asset)
        add_btn_row.addStretch()
        asset_cfg_box.addLayout(add_btn_row)
        form.addRow("资产筛选条件", asset_cfg_box)
        self.add_settings_asset_condition("房产价值")
        self.add_settings_asset_condition("总资产")

        source_actions = QHBoxLayout()
        self.cfg_source_run_btn = QPushButton("执行当前数据源")
        self.cfg_source_run_btn.setMinimumHeight(34)
        self.cfg_source_run_btn.clicked.connect(self.run_settings_data_source)
        self.cfg_source_help = QLabel("默认本地运行；如确有需要，可在此切换联网模式。")
        self.cfg_source_help.setWordWrap(True)
        source_actions.addWidget(self.cfg_source_run_btn)
        source_actions.addWidget(self.cfg_source_help, 1)
        form.addRow(source_actions)
        layout.addWidget(group)

        # 3. 筛选间隔与文件保留
        timing = QGroupBox("筛选间隔与文件保留")
        tf = QFormLayout(timing)
        tf.setSpacing(10)
        self.cfg_interval = QSpinBox()
        self.cfg_interval.setRange(1, 1440)
        self.cfg_interval.setValue(15)
        self.cfg_interval.setSuffix(" 分钟")
        self.cfg_interval.setMinimumHeight(34)
        self.cfg_auto_filter = QCheckBox("按间隔自动重新筛选本地授权数据")
        self.cfg_batch_size = QSpinBox()
        self.cfg_batch_size.setRange(5000, 10000)
        self.cfg_batch_size.setValue(
            int(self.config.get("import", {}).get("batch_size", 5000))
        )
        self.cfg_batch_size.setSuffix(" 条/批")
        self.cfg_batch_size.setMinimumHeight(34)
        self.cfg_keep_original = QCheckBox("导入时保留原始文件副本（不修改原文件）")
        self.cfg_keep_original.setChecked(True)
        tf.addRow("筛选间隔", self.cfg_interval)
        tf.addRow("定时运行", self.cfg_auto_filter)
        tf.addRow("每批写入行数", self.cfg_batch_size)
        tf.addRow("原始文件", self.cfg_keep_original)
        layout.addWidget(timing)

        # 4. 界面外观（2x2 双列布局）
        appearance = QGroupBox("界面外观")
        af = QGridLayout(appearance)
        af.setHorizontalSpacing(12)
        af.setVerticalSpacing(10)
        self.cfg_theme = QComboBox()
        self.cfg_theme.addItems(["跟随系统", "白天模式", "黑夜模式", "自定义颜色/图片"])
        self.cfg_theme.setMinimumHeight(34)
        self.cfg_font_size = QSpinBox()
        self.cfg_font_size.setRange(10, 24)
        self.cfg_font_size.setValue(10)
        self.cfg_font_size.setSuffix(" pt")
        self.cfg_font_size.setMinimumHeight(34)
        self.cfg_bg_color = QLineEdit("#F3F5F8")
        self.cfg_bg_color.setReadOnly(True)
        self.cfg_bg_color.setMinimumHeight(34)
        self.cfg_bg_image = QLineEdit()
        self.cfg_bg_image.setReadOnly(True)
        self.cfg_bg_image.setPlaceholderText("未选择背景图片")
        self.cfg_bg_image.setMinimumHeight(34)
        color_row = QHBoxLayout()
        color_row.addWidget(self.cfg_bg_color, 1)
        color_btn = QPushButton("选择颜色")
        color_btn.setMinimumHeight(34)
        color_btn.clicked.connect(self.choose_background_color)
        color_row.addWidget(color_btn)
        image_row = QHBoxLayout()
        image_row.addWidget(self.cfg_bg_image, 1)
        image_btn = QPushButton("选择照片")
        image_btn.setMinimumHeight(34)
        image_btn.clicked.connect(self.choose_background_image)
        image_row.addWidget(image_btn)

        af.addWidget(QLabel("显示模式"), 0, 0)
        af.addWidget(self.cfg_theme, 0, 1)
        af.addWidget(QLabel("界面字体大小"), 0, 2)
        af.addWidget(self.cfg_font_size, 0, 3)
        af.addWidget(QLabel("背景颜色"), 1, 0)
        af.addLayout(color_row, 1, 1)
        af.addWidget(QLabel("背景照片"), 1, 2)
        af.addLayout(image_row, 1, 3)
        af.setColumnStretch(1, 1)
        af.setColumnStretch(3, 1)

        preview = QPushButton("预览并应用外观")
        preview.setMinimumHeight(36)
        preview.clicked.connect(self.apply_appearance)
        af.addWidget(preview, 2, 0, 1, 4)
        layout.addWidget(appearance)
        layout.addStretch()

        scroll.setWidget(content)
        root_layout.addWidget(scroll, 1)

        footer = QHBoxLayout()
        footer.setSpacing(8)
        for label, fn in [
            ("保存设置", self.save_app_settings),
            ("恢复全部默认条件", self.reset_default_filter_settings),
            ("启动间隔筛选", self.start_interval_filter),
            ("暂停间隔筛选", self.stop_interval_filter),
        ]:
            b = QPushButton(label)
            b.setMinimumHeight(36)
            b.clicked.connect(fn)
            footer.addWidget(b)
        root_layout.addLayout(footer)

        self.settings_status = QLabel("设置尚未保存")
        self.settings_status.setWordWrap(True)
        root_layout.addWidget(self.settings_status)

        self.filter_timer = QTimer(self)
        self.filter_timer.timeout.connect(self._run_interval_filter)
        self.load_app_settings()
        if self.cfg_auto_filter.isChecked():
            self.filter_timer.start(self.cfg_interval.value() * 60000)
        for widget_type in (
            QLineEdit,
            QComboBox,
            QSpinBox,
            QDoubleSpinBox,
            QTimeEdit,
            QPushButton,
        ):
            for widget in page.findChildren(widget_type):
                widget.setMinimumHeight(max(34, widget.minimumHeight()))
        return page

    def choose_background_color(self):
        color = QColorDialog.getColor()
        if color.isValid():
            self.cfg_bg_color.setText(color.name())

    def choose_background_image(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "选择界面背景照片", "", "图片文件 (*.png *.jpg *.jpeg *.bmp *.webp)"
        )
        if path:
            self.cfg_bg_image.setText(path)

    def apply_appearance(self):
        theme = (
            self.cfg_theme.currentText() if hasattr(self, "cfg_theme") else "跟随系统"
        )
        size = self.cfg_font_size.value() if hasattr(self, "cfg_font_size") else 13
        if theme == "黑夜模式":
            bg = "#20242A"
            panel = "#2B3139"
            fg = "#F3F6FA"
            muted = "#C4CDD7"
            accent = "#405A74"
            btn = "#35485D"
            border = "#596574"
            selected = "#315D82"
        elif theme == "自定义颜色/图片":
            bg = (
                self.cfg_bg_color.text() if hasattr(self, "cfg_bg_color") else "#F3F5F8"
            )
            panel = "#FFFFFF"
            fg = "#182230"
            muted = "#465466"
            accent = "#DCE8F5"
            btn = "#E8EEF5"
            border = "#AEBBC9"
            selected = "#315D82"
        else:
            bg = "#F4F0E6" if theme == "白天模式" else "#F3F5F8"
            panel = "#FFFCF5" if theme == "白天模式" else "#FFFFFF"
            fg = "#182230"
            muted = "#465466"
            accent = "#DCE8F5"
            btn = "#E8EEF5"
            border = "#AEBBC9"
            selected = "#315D82"
        image_path = (
            self.cfg_bg_image.text().strip() if hasattr(self, "cfg_bg_image") else ""
        )
        image_rule = ""
        if theme == "自定义颜色/图片" and image_path and os.path.isfile(image_path):
            safe = image_path.replace("\\", "/")
            image_rule = f'background-image: url("{safe}"); background-position: center; background-repeat: no-repeat;'
        app = QApplication.instance()
        if app:
            app.setFont(QFont("Microsoft YaHei UI", size))
            app.setStyleSheet(f"""QWidget {{ color:{fg}; font-family:"Microsoft YaHei UI"; font-size:{size}pt; }}
                QMainWindow,QDialog {{ background:{bg}; }}
                QLabel {{ color:{fg}; }}
                QLabel#infoBanner {{ background:#FFF2D9; color:#704600; border:1px solid #E6C98E; border-radius:6px; padding:10px; }}
                QLabel#infoBannerBlue {{ background:#EAF2FF; color:#183B67; border:1px solid #B9CDE8; border-radius:6px; padding:10px; }}
                QLabel#statusBanner {{ background:{panel}; color:{fg}; border:1px solid {border}; border-radius:6px; padding:9px; font-weight:600; }}
                QGroupBox {{ background:{panel}; color:{fg}; border:1px solid {border}; border-radius:7px; margin-top:10px; padding:10px; padding-top:16px; font-weight:600; }}
                QGroupBox::title {{ subcontrol-origin: margin; left: 10px; padding: 0 4px; }}
                QPushButton {{ background:{btn}; color:{fg}; border:1px solid {border}; border-radius:5px; padding:4px 8px; min-height:24px; font-size:{size}pt; font-weight:500; }}
                QPushButton:hover {{ background:{accent}; border-color:#6686A8; }}
                QPushButton:pressed {{ background:#C8D8E8; }}
                QPushButton:disabled {{ color:#7A8490; background:#E6E9ED; }}
                QPushButton:checked {{ background:{selected}; color:#FFFFFF; border:1px solid {selected}; }}
                QLineEdit,QComboBox,QSpinBox,QDoubleSpinBox,QPlainTextEdit,QTextEdit,QTableWidget {{ background:{panel}; color:{fg}; border:1px solid {border}; border-radius:4px; padding:4px 6px; min-height:24px; selection-background-color:{selected}; selection-color:#FFFFFF; font-size:{size}pt; }}
                QComboBox QAbstractItemView {{ background:{panel}; color:{fg}; selection-background-color:{selected}; selection-color:#FFFFFF; font-size:{size}pt; }}
                QTabWidget::pane {{ background:{panel}; border:1px solid {border}; border-radius:5px; top:-1px; }}
                QTabBar {{ background:{bg}; qproperty-drawBase:0; }}
                QTabBar::tab {{ background:{btn}; color:{fg}; border:1px solid {border}; padding:10px 18px; min-height:34px; min-width:125px; margin-right:4px; border-top-left-radius:5px; border-top-right-radius:5px; font-weight:600; }}
                QTabBar::tab:selected {{ background:{selected}; color:#FFFFFF; border:1px solid {selected}; font-weight:700; }}
                QTabBar::tab:!selected:hover {{ background:{accent}; color:{fg}; }}
                QTabBar::tab:!selected:hover {{ background:{accent}; }}
                QHeaderView {{ background:{btn}; }}
                QHeaderView::section {{ background-color:{btn}; color:{fg}; border:1px solid {border}; padding:4px 5px; min-height:22px; font-size:{size}pt; font-weight:700; }}
                QTableWidget {{ gridline-color:{border}; alternate-background-color:{"#F1F4F7" if theme != "黑夜模式" else "#343C46"}; }}
                QTableWidget::item {{ padding:6px; color:{fg}; }}
                QTableWidget::item:selected {{ background:{selected}; color:#FFFFFF; }}
                QLineEdit:focus,QComboBox:focus,QSpinBox:focus,QDoubleSpinBox:focus,QPlainTextEdit:focus {{ border:2px solid {selected}; }}
                QCheckBox:disabled,QLabel:disabled {{ color:{muted}; }}
                QTableWidget {{ alternate-background-color:{"#F1F4F7" if theme != "黑夜模式" else "#343C46"}; gridline-color:{border}; }}
                QTableWidget::item {{ padding:5px; }}
                QCheckBox {{ spacing:7px; color:{fg}; }}
                QToolTip {{ background:{panel}; color:{fg}; border:1px solid {border}; padding:5px; }}
                QScrollBar:vertical {{ width:15px; background:{bg}; }}
                QScrollBar::handle:vertical {{ background:{border}; min-height:28px; border-radius:5px; }}""")
        if self.centralWidget():
            self.centralWidget().setStyleSheet(
                f"QWidget#appRoot {{ background-color:{bg}; color:{fg}; {image_rule} }}"
            )
        if hasattr(self, "capture_output"):
            self.capture_output.setFont(QFont("Microsoft YaHei UI", size + 1))

    def _settings_path(self):
        return APP_DIR / "app_settings.json"

    def load_app_settings(self):
        p = self._settings_path()
        if not p.exists():
            return
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
            filter_version = int(d.get("filter_defaults_version", 0) or 0)
            if filter_version >= 2:
                self.cfg_gender.setCurrentText(d.get("gender", "不限"))
                saved_age_min = d.get("age_min")
                if filter_version < 3 and saved_age_min in (0, "0"):
                    saved_age_min = None
                self.cfg_age_min.setValue(saved_age_min)
                saved_age_max = d.get("age_max")
                if filter_version < 3 and saved_age_max in (0, 120, "120"):
                    saved_age_max = None
                self.cfg_age_max.setValue(saved_age_max)
                self.cfg_country.setText(d.get("country", ""))
                self.cfg_state.setText(d.get("state", ""))
                self.cfg_city.setText(d.get("city", ""))
                saved_asset_min = d.get("asset_min")
                if filter_version < 3 and saved_asset_min in (0, "0"):
                    saved_asset_min = None
                self.cfg_asset_min.setValue(saved_asset_min)
                old_asset_max = d.get("asset_max")
                if filter_version < 3 and old_asset_max in (
                    1e12,
                    1000000000000,
                    "1000000000000",
                ):
                    old_asset_max = None
                self.cfg_asset_max.setValue(old_asset_max)
                saved_property_min = d.get("property_min")
                if filter_version < 3 and saved_property_min in (0, "0"):
                    saved_property_min = None
                self.cfg_property_min.setValue(saved_property_min)
                old_property_max = d.get("property_max")
                if filter_version < 3 and old_property_max in (
                    1e12,
                    1000000000000,
                    "1000000000000",
                ):
                    old_property_max = None
                self.cfg_property_max.setValue(old_property_max)
            else:
                self.cfg_gender.setCurrentText("不限")
                self.cfg_age_min.setValue(None)
                self.cfg_age_max.setValue(None)
                self.cfg_country.clear()
                self.cfg_state.clear()
                self.cfg_city.clear()
                self.cfg_asset_min.setValue(None)
                self.cfg_asset_max.setValue(None)
                self.cfg_property_min.setValue(None)
                self.cfg_property_max.setValue(None)
            self.cfg_interval.setValue(int(d.get("interval_minutes") or 15))
            self.cfg_auto_filter.setChecked(bool(d.get("auto_filter", False)))
            self.cfg_batch_size.setValue(int(d.get("batch_size") or self.cfg_batch_size.value()))
            self.cfg_keep_original.setChecked(bool(d.get("keep_original", True)))
            self.cfg_theme.setCurrentText(d.get("theme", "跟随系统"))
            self.cfg_font_size.setValue(int(d.get("font_size") or 13))
            self.cfg_bg_color.setText(d.get("background_color", "#F3F5F8"))
            self.cfg_bg_image.setText(d.get("background_image", ""))
            self.cfg_source_type.setCurrentText(
                d.get("source_type", "自定义网址 / URL")
            )
            self.cfg_run_mode.setCurrentText(d.get("run_mode") or "本地运行")
            self.cfg_source_url.setText(d.get("source_url", ""))
            self.cfg_local_file.setText(d.get("local_file", ""))
            self.cfg_local_api_base.setText(self.config["bitbrowser"]["base_url"])
            for item in list(self.cfg_asset_rows):
                self.remove_settings_asset_condition(item)
            if filter_version >= 2:
                asset_filters = d.get("asset_filters") or []
                if "asset_filters" not in d and (
                    d.get("property_min") is not None
                    or d.get("property_max") is not None
                ):
                    asset_filters = [
                        {
                            "name": "房产价值",
                            "min": d.get("property_min"),
                            "max": d.get("property_max"),
                        }
                    ]
            else:
                asset_filters = []
            if "asset_filters" not in d and (
                d.get("asset_min") is not None or d.get("asset_max") is not None
            ):
                asset_filters.append(
                    dict(name="总资产", min=d.get("asset_min"), max=d.get("asset_max"))
                )
            if not asset_filters:
                asset_filters = [{"name": "房产价值"}, {"name": "总资产"}]
            for saved in asset_filters:
                self.add_settings_asset_condition(saved.get("name", ""))
                item = self.cfg_asset_rows[-1]
                legacy_min = saved.get("min")
                if filter_version < 3 and legacy_min in (0, "0"):
                    legacy_min = None
                item["min"].setValue(legacy_min)
                legacy_max = saved.get("max")
                if filter_version < 3 and legacy_max in (
                    1e12,
                    1000000000000,
                    "1000000000000",
                ):
                    legacy_max = None
                item["max"].setValue(legacy_max)
            self.settings_status.setText(f"已读取本机设置：{p}")
            if filter_version < 3:
                self.save_app_settings()
                self.settings_status.setText(
                    "旧版设置已迁移：原有有效筛选条件与外观、API、间隔设置已保留；旧版上限哨兵值已转换为不限。"
                )
        except Exception as e:
            self.settings_status.setText(f"设置读取失败，使用默认值：{e}")

    def add_settings_asset_condition(self, default_name=""):
        w = QWidget()
        row = QHBoxLayout(w)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(5)
        name = QLineEdit(default_name)
        name.setPlaceholderText("资产名称：房产价值、股票、现金等")
        low = OptionalNumberEdit()
        low.setPlaceholderText("最低 USD")
        high = OptionalNumberEdit()
        high.setPlaceholderText("最高 USD")
        item = {"widget": w, "name": name, "min": low, "max": high}
        remove = QPushButton("移除")
        remove.setMaximumWidth(58)
        remove.clicked.connect(
            lambda checked=False, entry=item: self.remove_settings_asset_condition(
                entry
            )
        )
        row.addWidget(name, 2)
        row.addWidget(low, 1)
        row.addWidget(high, 1)
        row.addWidget(remove)
        self.cfg_asset_layout.addWidget(w)
        self.cfg_asset_rows.append(item)

    def remove_settings_asset_condition(self, item):
        if item in self.cfg_asset_rows:
            self.cfg_asset_rows.remove(item)
            item["widget"].deleteLater()

    def choose_settings_data_file(self):
        filters = "支持的数据文件 (*.csv *.tsv *.xlsx *.xls *.vcf *.json *.xml *.txt);;所有文件 (*.*)"
        path, _ = QFileDialog.getOpenFileName(self, "选择本地数据文件", "", filters)
        if path:
            self.cfg_local_file.setText(path)
            self.cfg_source_type.setCurrentText("本地数据文件")

    def run_settings_data_source(self):
        self.save_app_settings()
        self.apply_settings_filter(silent=True)
        if self.cfg_source_type.currentText() == "本地数据文件":
            path = self.cfg_local_file.text().strip()
            if not path or not Path(path).is_file():
                QMessageBox.warning(self, "未选择文件", "请先选择一个本地数据文件。")
                return
            self._filter_after_import = True
            self.import_file(path)
            return
        url = self.cfg_source_url.text().strip()
        if not url.startswith(("https://", "http://")):
            QMessageBox.warning(
                self, "网址无效", "请输入完整的 http:// 或 https:// 数据网址。"
            )
            return
        if self.cfg_run_mode.currentText() != "联网运行":
            QMessageBox.warning(
                self, "运行模式不匹配", "自定义网址数据源需要选择联网运行。"
            )
            return
        self.browser_url.setText(url)
        self.nav_buttons[2].click()
        self.navigate_embedded()

    def save_app_settings(self):
        d = {
            "filter_defaults_version": 3,
            "gender": self.cfg_gender.currentText(),
            "age_min": self.cfg_age_min.value(),
            "age_max": self.cfg_age_max.value(),
            "country": self.cfg_country.text().strip(),
            "state": self.cfg_state.text().strip(),
            "city": self.cfg_city.text().strip(),
            "asset_min": self.cfg_asset_min.value(),
            "asset_max": self.cfg_asset_max.value(),
            "property_min": self.cfg_property_min.value(),
            "property_max": self.cfg_property_max.value(),
            "interval_minutes": self.cfg_interval.value(),
            "auto_filter": self.cfg_auto_filter.isChecked(),
            "batch_size": self.cfg_batch_size.value(),
            "keep_original": self.cfg_keep_original.isChecked(),
            "theme": self.cfg_theme.currentText(),
            "font_size": self.cfg_font_size.value(),
            "background_color": self.cfg_bg_color.text(),
            "background_image": self.cfg_bg_image.text(),
            "source_type": self.cfg_source_type.currentText(),
            "run_mode": self.cfg_run_mode.currentText(),
            "source_url": self.cfg_source_url.text().strip(),
            "local_file": self.cfg_local_file.text().strip(),
            "local_api_base_url": self.cfg_local_api_base.text().strip()
            or LOCAL_API_DEFAULT,
            "asset_filters": [
                {
                    "name": x["name"].text().strip(),
                    "min": x["min"].value(),
                    "max": x["max"].value(),
                }
                for x in self.cfg_asset_rows
                if x["name"].text().strip()
                and (x["min"].value() is not None or x["max"].value() is not None)
            ],
        }
        try:
            path = self._settings_path()
            path.parent.mkdir(parents=True, exist_ok=True)
            previous = (
                json.loads(path.read_text(encoding="utf-8-sig"))
                if path.exists()
                else {}
            )
            self.config["bitbrowser"].update(
                base_url=d["local_api_base_url"],
                timeout_seconds=self.bit_timeout.value(),
                api_key=self.bit_key.text().strip(),
                enabled=self.bit_enabled.isChecked(),
            )
            atomic_json(APP_DIR / "config.json", self.config)
            atomic_json(path, {**previous, **d})
            self.settings_status.setText(f"设置已安全保存：{path}")
            if self.cfg_auto_filter.isChecked():
                self.filter_timer.start(self.cfg_interval.value() * 60000)
            else:
                self.filter_timer.stop()
        except Exception as exc:
            logging.getLogger("聚财MAX-MT").exception("保存设置失败")
            QMessageBox.critical(self, "保存设置失败", str(exc))

    def reset_default_filter_settings(self):
        self.cfg_gender.setCurrentText("不限")
        self.cfg_age_min.setValue(None)
        self.cfg_age_max.setValue(None)
        self.cfg_country.clear()
        self.cfg_state.clear()
        self.cfg_city.clear()
        self.cfg_asset_min.setValue(None)
        self.cfg_asset_max.setValue(None)
        self.cfg_property_min.setValue(None)
        self.cfg_property_max.setValue(None)
        for item in list(self.cfg_asset_rows):
            self.remove_settings_asset_condition(item)
        self.add_settings_asset_condition("房产价值")
        self.cfg_asset_rows[-1]["min"].setValue(None)
        self.cfg_asset_rows[-1]["max"].setValue(None)
        self.apply_settings_filter()
        self.save_app_settings()
        self.settings_status.setText(
            "已恢复默认条件：性别、年龄、地区和资产均不限；已保存。"
        )

    def apply_settings_filter(self, silent=False):
        self.sf_gender.setCurrentText(self.cfg_gender.currentText())
        self.sf_age_min.setValue(self.cfg_age_min.value())
        self.sf_age_max.setValue(self.cfg_age_max.value())
        self.sf_country.setText(self.cfg_country.text())
        self.sf_state.setText(self.cfg_state.text())
        self.sf_city.setText(self.cfg_city.text())
        for item in list(self.custom_asset_rows):
            self.remove_custom_asset_filter(item)
        saved = [
            x
            for x in self.cfg_asset_rows
            if x["name"].text().strip()
            and (x["min"].value() is not None or x["max"].value() is not None)
        ]
        for source in saved:
            self.add_custom_asset_filter(source["name"].text().strip())
            target = self.custom_asset_rows[-1]
            target["min"].setValue(source["min"].value())
            target["max"].setValue(source["max"].value())
        if not self.custom_asset_rows:
            self.add_custom_asset_filter("房产价值")
            self.add_custom_asset_filter("总资产")
        if not silent:
            QMessageBox.information(
                self, "已应用", "设置页的动态资产条件已应用到任务筛选页面。"
            )

    def start_interval_filter(self):
        self.cfg_auto_filter.setChecked(True)
        self.save_app_settings()
        self.filter_timer.start(self.cfg_interval.value() * 60000)
        self.settings_status.setText(
            f"间隔筛选已启动：每 {self.cfg_interval.value()} 分钟筛选一次本地授权数据。"
        )

    def stop_interval_filter(self):
        self.filter_timer.stop()
        self.cfg_auto_filter.setChecked(False)
        self.save_app_settings()
        self.settings_status.setText("间隔筛选已暂停。")

    def _run_interval_filter(self):
        if self.shutdown.is_set() or self.busy() or any(k.startswith("sync:") for k in self.callbacks):
            if hasattr(self, "settings_status"):
                self.settings_status.setText(
                    "定时筛选本轮跳过：已有导入或筛选任务正在运行。"
                )
            return
        try:
            self.sf_gender.setCurrentText(self.cfg_gender.currentText())
            self.sf_age_min.setValue(self.cfg_age_min.value())
            self.sf_age_max.setValue(self.cfg_age_max.value())
            self.sf_country.setText(self.cfg_country.text())
            self.sf_state.setText(self.cfg_state.text())
            self.sf_city.setText(self.cfg_city.text())
            for item in list(self.custom_asset_rows):
                self.remove_custom_asset_filter(item)
            saved = [
                x
                for x in self.cfg_asset_rows
                if x["name"].text().strip()
                and (x["min"].value() is not None or x["max"].value() is not None)
            ]
            for source in saved:
                self.add_custom_asset_filter(source["name"].text().strip())
                asset_item = self.custom_asset_rows[-1]
                asset_item["min"].setValue(source["min"].value())
                asset_item["max"].setValue(source["max"].value())
            self.run_local_smart_filter(show_busy_dialog=False)
            self.settings_status.setText(
                f"最近筛选：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}；间隔 {self.cfg_interval.value()} 分钟。"
            )
        except Exception as e:
            self.settings_status.setText(f"定时筛选失败：{e}")

    def build_help_page(self):
        self.help_page = QWidget()
        layout = QVBoxLayout(self.help_page)
        help_text = QTextEdit()
        help_text.setReadOnly(True)
        help_text.setPlainText(
            "聚财MAX-MT 使用说明\n\n"
            "1. 多网页管理：登记网站 URL 和可选 API 接口 URL，并可分别打开。\n"
            "2. 联网采集中心：支持内置浏览器与独立 Chrome/Edge 两种模式，读取当前页面可见文本及表格。\n"
            "3. 联系人管理：手动添加或导入你有权处理的联系人资料。\n"
            "4. 导入格式：CSV、TSV、Excel（XLSX/XLS）、vCard（VCF）、JSON、XML、TXT。\n"
            "5. 导出格式：CSV、TSV、Excel（XLSX/XLS）、vCard（VCF）、JSON、XML、TXT。\n"
            "6. 筛选：支持关键词、国家/地区、年龄范围、明确提供的性别、来源网站和授权状态。\n"
            "7. 导出只包含当前筛选结果中已确认授权的记录。\n\n"
            "授权说明：导入文件若没有明确的授权字段，记录默认标记为未确认；不会自动视为已授权。\n"
            "API 说明：API URL 栏只用于登记和打开接口地址，不会自动绕过平台权限。正式 API 接入需按平台规则取得相应授权。\n"
            "网页提取：仅读取当前页面渲染后的可见文本和表格；不绕过登录、验证码、付费墙、隐私设置或访问控制，不自动遍历用户资料或批量抓取个人信息。"
        )
        layout.addWidget(help_text)

    def add_contact(self):
        dlg = ContactDialog(self)
        if dlg.exec() != QDialog.Accepted:
            return
        vals = dlg.values()
        if not vals[0]:
            QMessageBox.warning(self, "资料不完整", "请填写姓名/显示名称。")
            return
        if not vals[14]:
            QMessageBox.warning(
                self, "需要授权确认", "请确认你有权处理该资料并已取得必要授权/同意。"
            )
            return
        consent_status = "confirmed" if vals[14] == 1 else "unknown"
        self.db.conn.execute(
            """INSERT INTO contacts
        (name,source,country,state,city,occupation,industry,keywords,age,gender,asset_value,property_value,email,website,consent,consent_status,notes,created_at)
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            vals[:15] + (consent_status,) + vals[15:],
        )
        self.db.conn.commit()
        self.refresh_contacts()

    def refresh_contacts(self):
        if not hasattr(self, "table"):
            return
        if getattr(self, "_contacts_refresh_active", False):
            self._contacts_refresh_pending = True
            return
        sql = "SELECT id,name,source,country,city,state,age,gender,occupation,industry,keywords,asset_value,property_value,custom_assets,email,website,consent,consent_status,notes,created_at FROM contacts WHERE 1=1"
        args = []
        term = self.q.text().strip()
        if term:
            sql += " AND (name LIKE ? OR occupation LIKE ? OR industry LIKE ? OR keywords LIKE ? OR city LIKE ? OR state LIKE ? OR country LIKE ? OR email LIKE ?)"
            args += [f"%{term}%"] * 8
        if self.country_filter.text().strip():
            sql += " AND country LIKE ?"
            args.append(f"%{self.country_filter.text().strip()}%")
        if self.min_age.value() is not None:
            sql += " AND age >= ?"
            args.append(self.min_age.value())
        if self.max_age.value() is not None:
            sql += " AND age <= ?"
            args.append(self.max_age.value())
        gender = self.gender_filter.currentText()
        if gender == "未提供":
            sql += " AND (gender='' OR gender IS NULL)"
        elif gender != "不限":
            sql += " AND gender=?"
            args.append(gender)
        source = self.source_filter.currentText()
        if source != "全部来源":
            sql += " AND source LIKE ?"
            args.append(f"%{source}%")
        if self.only_consented.isChecked():
            sql += " AND consent=1"
        sql += " ORDER BY id DESC LIMIT 200"
        self._contacts_refresh_active = True
        self._contacts_refresh_pending = False
        if hasattr(self, "count_label"):
            self.count_label.setText("正在后台读取联系人…")
        self._contacts_refresh_worker = ContactsRefreshWorker(DB_PATH, sql, args)
        self._contacts_refresh_worker.completed.connect(
            self._on_contacts_refresh_completed
        )
        self._contacts_refresh_worker.failed.connect(self._on_contacts_refresh_failed)
        self._contacts_refresh_worker.start()

    def _on_contacts_refresh_completed(self, rows):
        self._contacts_render_rows = rows or []
        self._contacts_render_index = 0
        self.visible_contact_ids = []
        self.table.setSortingEnabled(False)
        self.table.setUpdatesEnabled(False)
        self.table.clearContents()
        self.table.setRowCount(0)
        QTimer.singleShot(0, self._render_contacts_batch)

    def _on_contacts_refresh_failed(self, message):
        self._contacts_refresh_active = False
        logging.getLogger("聚财MAX-MT").error("后台刷新联系人失败：%s", message)
        if hasattr(self, "count_label"):
            self.count_label.setText("联系人刷新失败：" + message)
        if getattr(self, "_contacts_refresh_pending", False):
            self._contacts_refresh_pending = False
            QTimer.singleShot(0, self.refresh_contacts)

    def _render_contacts_batch(self):
        rows = getattr(self, "_contacts_render_rows", [])
        index = getattr(self, "_contacts_render_index", 0)
        stop = min(index + 200, len(rows))
        try:
            self.table.setRowCount(stop)
            for row_index in range(index, stop):
                row = rows[row_index]
                status = row.get("consent_status") or (
                    "confirmed" if row.get("consent") else "unknown"
                )
                status_label = {
                    "confirmed": "已确认",
                    "unknown": "待确认",
                    "denied": "明确拒绝",
                }.get(status, "待确认")
                values = [
                    row.get("name", ""),
                    row.get("source", ""),
                    row.get("country", ""),
                    row.get("state", ""),
                    row.get("city", ""),
                    row.get("age") or "",
                    row.get("gender", ""),
                    row.get("asset_value") or "",
                    row.get("property_value") or "",
                    row.get("occupation", ""),
                    row.get("industry", ""),
                    status_label,
                ]
                for column, value in enumerate(values):
                    self.table.setItem(row_index, column, QTableWidgetItem(str(value)))
                if row.get("id") is not None:
                    self.visible_contact_ids.append(int(row["id"]))
            self._contacts_render_index = stop
            self.table.setUpdatesEnabled(True)
            if stop < len(rows):
                QTimer.singleShot(0, self._render_contacts_batch)
                return
            if hasattr(self, "count_label"):
                self.count_label.setText(f"当前筛选：{len(rows):,} 条记录")
        except Exception as exc:
            logging.getLogger("聚财MAX-MT").exception("分批渲染联系人列表失败")
            self.table.setUpdatesEnabled(True)
            if hasattr(self, "count_label"):
                self.count_label.setText("联系人列表渲染失败：" + str(exc))
        finally:
            if stop >= len(rows):
                self._contacts_refresh_active = False
                if getattr(self, "_contacts_refresh_pending", False):
                    self._contacts_refresh_pending = False
                    QTimer.singleShot(0, self.refresh_contacts)

    def edit_selected_contact(self):
        row = self.table.currentRow()
        if row < 0 or row >= len(getattr(self, "visible_contact_ids", [])):
            QMessageBox.information(self, "选择记录", "请先选择一条联系人记录。")
            return
        record_id = self.visible_contact_ids[row]
        record = self.db.conn.execute(
            "SELECT * FROM contacts WHERE id=?", (record_id,)
        ).fetchone()
        if not record:
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("编辑联系人资料")
        dlg.resize(540, 680)
        form = QFormLayout(dlg)
        widgets = {}
        specs = [
            ("name", "姓名/显示名称"),
            ("source", "来源"),
            ("country", "国家"),
            ("state", "州/省"),
            ("city", "城市"),
            ("occupation", "职业"),
            ("industry", "行业"),
            ("keywords", "关键词"),
            ("age", "年龄"),
            ("gender", "性别"),
            ("asset_value", "申报资产值 USD"),
            ("property_value", "申报房产值 USD"),
            ("email", "邮箱"),
            ("website", "网站"),
            ("consent", "授权确认 0 或 1"),
        ]
        for key, label in specs:
            w = QLineEdit()
            value = record[key]
            w.setText("" if value is None else str(value))
            widgets[key] = w
            form.addRow(label, w)
        notes = QTextEdit()
        notes.setPlainText(record["notes"] or "")
        form.addRow("备注", notes)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        form.addRow(buttons)
        if dlg.exec() != QDialog.Accepted:
            return
        values = {k: w.text().strip() for k, w in widgets.items()}
        if not values["name"]:
            QMessageBox.warning(self, "资料不完整", "姓名/显示名称不能为空。")
            return
        try:
            age = int(values["age"]) if values["age"] else None
            if age is not None and age < 0:
                raise ValueError("年龄不能为负数。")
            consent = int(values["consent"] or "0")
            if consent not in (0, 1):
                raise ValueError("授权确认只能填写 0 或 1。")

            def num_or_none(v):
                if not v:
                    return None
                n = float(v)
                if n < 0:
                    raise ValueError("申报金额不能为负数。")
                return n

            self.db.conn.execute(
                """UPDATE contacts SET name=?,source=?,country=?,state=?,city=?,occupation=?,industry=?,keywords=?,age=?,gender=?,asset_value=?,property_value=?,email=?,website=?,consent=?,consent_status=?,notes=? WHERE id=?""",
                (
                    values["name"],
                    values["source"],
                    values["country"],
                    values["state"],
                    values["city"],
                    values["occupation"],
                    values["industry"],
                    values["keywords"],
                    age,
                    values["gender"],
                    num_or_none(values["asset_value"]),
                    num_or_none(values["property_value"]),
                    values["email"],
                    values["website"],
                    consent,
                    "confirmed" if consent == 1 else "unknown",
                    notes.toPlainText(),
                    record_id,
                ),
            )
            self.db.conn.commit()
            self.refresh_contacts()
            QMessageBox.information(self, "保存成功", "联系人资料已更新。")
        except Exception as e:
            QMessageBox.warning(self, "输入有误", str(e))

    def delete_selected_contact(self):
        row = self.table.currentRow()
        if row < 0 or row >= len(getattr(self, "visible_contact_ids", [])):
            QMessageBox.information(self, "选择记录", "请先选择一条联系人记录。")
            return
        record_id = self.visible_contact_ids[row]
        record = self.db.conn.execute(
            "SELECT name FROM contacts WHERE id=?", (record_id,)
        ).fetchone()
        if not record:
            return
        answer = QMessageBox.question(
            self,
            "确认删除",
            f"确定从本地数据库删除 {record['name']} 这条记录吗？建议先备份。",
            QMessageBox.Yes | QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        self.db.conn.execute("DELETE FROM contacts WHERE id=?", (record_id,))
        self.db.conn.commit()
        self.refresh_contacts()

    def show_import_issues(self):
        rows = self.db.conn.execute(
            "SELECT id,source_file,row_number,reason,raw_json,created_at FROM import_issues ORDER BY id DESC LIMIT 200"
        ).fetchall()
        dlg = QDialog(self)
        dlg.setWindowTitle(f"待复核导入行 · {len(rows)} 条")
        dlg.resize(1000, 620)
        layout = QVBoxLayout(dlg)
        note = QLabel(
            "这些行因缺少姓名或字段无法自动识别而被保留在复核区，不会被当作已授权个人资料参与筛选。"
        )
        note.setWordWrap(True)
        layout.addWidget(note)
        table = QTableWidget(len(rows), 5)
        table.setHorizontalHeaderLabels(
            ["来源文件", "原始行号", "问题", "原始内容", "记录时间"]
        )
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        table.horizontalHeader().setStretchLastSection(True)
        for r, row in enumerate(rows):
            vals = [
                row["source_file"],
                row["row_number"],
                row["reason"],
                row["raw_json"],
                row["created_at"],
            ]
            for c, value in enumerate(vals):
                table.setItem(r, c, QTableWidgetItem(str(value or "")))
        layout.addWidget(table, 1)
        close = QPushButton("关闭")
        close.clicked.connect(dlg.accept)
        layout.addWidget(close)
        dlg.exec()

    def refresh_sites(self):
        if not hasattr(self, "site_table"):
            return
        rows = self.db.conn.execute("SELECT * FROM websites ORDER BY id").fetchall()
        self.site_table.setRowCount(len(rows))
        for r, row in enumerate(rows):
            vals = [
                row["name"],
                row["url"],
                row["api_url"] or "",
                row["category"],
                row["access_method"],
                row["status"],
            ]
            for c, val in enumerate(vals):
                self.site_table.setItem(r, c, QTableWidgetItem(str(val)))

    def add_site(self):
        name = self.site_name.text().strip()
        url = self.site_url.text().strip()
        api_url = self.site_api_url.text().strip()
        if not name or not url.startswith(("https://", "http://")):
            QMessageBox.warning(
                self,
                "输入有误",
                "请填写网站名称和以 http:// 或 https:// 开头的网站 URL。",
            )
            return
        if api_url and not api_url.startswith(("https://", "http://")):
            QMessageBox.warning(
                self,
                "输入有误",
                "API 接口 URL 必须以 http:// 或 https:// 开头，或留空。",
            )
            return
        self.db.conn.execute(
            "INSERT INTO websites(name,url,api_url,category) VALUES(?,?,?,?)",
            (name, url, api_url, self.site_category.currentText()),
        )
        self.db.conn.commit()
        self.site_name.clear()
        self.site_url.clear()
        self.site_api_url.clear()
        self.refresh_sites()

    def open_site(self):
        row = self.site_table.currentRow()
        if row < 0:
            QMessageBox.information(self, "提示", "请先选择一个网站。")
            return
        url = self.site_table.item(row, 1).text()
        if url in ("https://", "http://"):
            QMessageBox.warning(self, "提示", "请先填写有效网站 URL。")
            return
        webbrowser.open(url)

    def open_api_site(self):
        row = self.site_table.currentRow()
        if row < 0:
            QMessageBox.information(self, "提示", "请先选择一个网站。")
            return
        url = self.site_table.item(row, 2).text().strip()
        if not url:
            QMessageBox.information(self, "提示", "该网站尚未登记 API 接口 URL。")
            return
        webbrowser.open(url)


_CRASH_FAULT_HANDLE = None


def configure_crash_logging():
    """Install durable Python, thread, Qt and fatal-signal diagnostics under JuCaiV2."""
    global _CRASH_FAULT_HANDLE
    log_dir = APP_DIR / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / "crash.log"
    logger = logging.getLogger("聚财MAX-MT")
    logger.setLevel(logging.INFO)
    if not any(
        isinstance(h, logging.FileHandler)
        and getattr(h, "baseFilename", "") == str(log_path)
        for h in logger.handlers
    ):
        handler = logging.FileHandler(log_path, encoding="utf-8")
        handler.setFormatter(
            logging.Formatter("%(asctime)s [聚财MAX-MT] [%(levelname)s] %(message)s")
        )
        logger.addHandler(handler)
    try:
        if _CRASH_FAULT_HANDLE is None:
            _CRASH_FAULT_HANDLE = open(log_path, "ab", buffering=0)
            faulthandler.enable(file=_CRASH_FAULT_HANDLE, all_threads=True)
    except Exception:
        logger.exception("安装 fatal-signal 崩溃日志钩子失败")

    def handle_exception(exc_type, exc_value, exc_tb):
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return
        formatted = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
        logger.critical("未捕获的 Python 异常：\n%s", formatted)
        try:
            app = QApplication.instance()
            if app is not None and QThread.currentThread() == app.thread():
                QMessageBox.critical(
                    None,
                    "聚财MAX-MT 遇到未预期错误",
                    "程序遇到未预期错误。详细堆栈已保存至：\n" + str(log_path),
                )
        except Exception:
            pass

    def qt_message_handler(msg_type, context, message):
        try:
            kind = str(msg_type).lower()
            if "debug" in kind or "info" in kind:
                return
            level = (
                logging.CRITICAL
                if ("fatal" in kind or "critical" in kind)
                else logging.WARNING
            )
            logger.log(
                level,
                "Qt 消息 [%s] %s (%s:%s)",
                msg_type,
                message,
                getattr(context, "file", None),
                getattr(context, "line", None),
            )
        except Exception:
            pass

    sys.excepthook = handle_exception
    qInstallMessageHandler(qt_message_handler)
    try:
        import threading

        threading.excepthook = lambda args: handle_exception(
            args.exc_type, args.exc_value, args.exc_traceback
        )
    except Exception:
        logger.exception("安装线程异常钩子失败")
    return log_path


def main():
    configure_crash_logging()
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setApplicationName("聚财Pro MT")
    app.setWindowIcon(QIcon(str(resource_path("聚财_logo.ico"))))
    from PySide6.QtCore import QLockFile

    lock = QLockFile(str(APP_DIR / "mt.lock"))
    if not lock.tryLock(0):
        QMessageBox.information(
            None, "聚财MAX-MT", "当前数据目录已打开，请使用现有窗口。"
        )
        return
    try:
        win = MainWindow()
    except Exception as exc:
        logging.getLogger("聚财MAX-MT").exception("初始化失败")
        QMessageBox.critical(
            None,
            "聚财MAX-MT",
            f"初始化失败，请检查本机配置和数据库。{type(exc).__name__}\n{APP_DIR / 'logs' / 'crash.log'}",
        )
        sys.exit(1)
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
