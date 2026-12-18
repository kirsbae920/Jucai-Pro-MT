"""Public and explicitly authorized providers on the original public-data tab."""

import json, copy, os
from contextlib import closing
from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QWidget,
    QLabel,
    QComboBox,
    QVBoxLayout,
    QHBoxLayout,
    QLineEdit,
    QTableWidget,
    QDialog,
    QMessageBox,
    QTableWidgetItem,
    QHeaderView,
    QPlainTextEdit,
    QSplitter,
    QFormLayout,
    QCheckBox,
    QSpinBox,
    QDoubleSpinBox,
    QDialogButtonBox,
)
from core.ports import (
    SOURCES,
    WEB,
    WP,
    PLUGIN,
    PAID,
    GEO,
    SEC,
    FACTS,
    atomic_json,
    safe_url,
)
from core.data_engine import catalog_page, geo_lookup
from core.contact_store import connect
from .tasks import button, fill


class SourcePage:
    def build_public_sources_page(self):
        page = QWidget()
        box = QVBoxLayout(page)
        split = QSplitter(Qt.Vertical)
        box.addWidget(split, 1)
        top = QWidget()
        layout = QVBoxLayout(top)
        layout.setContentsMargins(0, 0, 0, 0)
        split.addWidget(top)
        row = QHBoxLayout()
        layout.addLayout(row)
        button(row, "配置所选接口", self.configure_source)
        button(row, "连接测试", lambda: self.sync_one(test=True))
        button(row, "同步所选", self.sync_one)
        button(row, "同步已启用公开源", self.sync_all)
        button(row, "失败日志", self.source_logs)
        row.addStretch()
        table = self.sources_table = QTableWidget(len(SOURCES), 6)
        table.setHorizontalHeaderLabels(
            ["数据来源", "启用", "有效天数", "已入库", "最近同步 UTC", "运行状态"]
        )
        table.setSelectionBehavior(QTableWidget.SelectRows)
        table.setSelectionMode(QTableWidget.SingleSelection)
        table.setEditTriggers(QTableWidget.NoEditTriggers)
        table.setAlternatingRowColors(True)
        table.verticalHeader().setDefaultSectionSize(35)
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(table, 1)
        for i, (k, (label, *_)) in enumerate(SOURCES.items()):
            table.setItem(i, 0, QTableWidgetItem(label))
            toggle = QCheckBox()
            toggle.setChecked(self.options(k)["enabled"] is True)
            toggle.clicked.connect(
                lambda flag, key=k, w=toggle: self.toggle_source(key, flag, w)
            )
            table.setCellWidget(i, 1, toggle)
        self.src_status = QLabel(
            "按需联网，先查本地缓存。连接测试会发出实际请求，增强服务仅手动执行。"
        )
        self.src_status.setWordWrap(True)
        layout.addWidget(self.src_status)
        bottom = QWidget()
        lay = QVBoxLayout(bottom)
        lay.setContentsMargins(0, 0, 0, 0)
        split.addWidget(bottom)
        row = QHBoxLayout()
        lay.addLayout(row)
        self.wp_combo = QComboBox()
        self.wp_combo.addItems(["人员搜索", "电话搜索", "房产搜索"])
        self.wp_combo.currentIndexChanged.connect(self.wp_template)
        row.addWidget(self.wp_combo)
        self.query = QLineEdit()
        self.query.setPlaceholderText("输入查询参数 JSON")
        row.addWidget(self.query, 1)
        self.execute_source = button(
            row, "执行查询", lambda: self.sync_one(custom=True)
        )
        self.search = QLineEdit()
        self.search.setPlaceholderText("本地标题前缀")
        self.search.returnPressed.connect(self.search_local)
        row = QHBoxLayout()
        lay.addLayout(row)
        row.addWidget(self.search, 1)
        button(row, "离线检索", self.search_local)
        button(row, "邮编与区号", self.geo_dialog)
        button(row, "下一页", lambda: self.search_local(next_page=True))
        button(row, "查看字段", self.view_source)
        button(row, "比特打开来源", self.open_source)
        self.local_table = QTableWidget()
        self.local_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.local_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.local_table.setAlternatingRowColors(True)
        self.local_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.local_table.cellDoubleClicked.connect(lambda *_: self.view_source())
        lay.addWidget(self.local_table, 1)
        self.records = []
        self.request_id = ""
        self.src_epoch = 0
        table.currentCellChanged.connect(self.source_changed)
        table.cellDoubleClicked.connect(lambda *_: self.configure_source())
        table.selectRow(0)
        self.refresh_public_sources_table()
        split.setSizes([340, 260])
        return page

    def options(self, k):
        return self.config["public_data"]["sources"][k]

    def selected_source(self):
        return tuple(SOURCES)[max(0, self.sources_table.currentRow())]

    def wp_template(self, i):
        self.query.setText(
            json.dumps(
                [
                    dict(kind="person", name="", city="", state=""),
                    dict(kind="phone", phone=""),
                    dict(kind="property", address="", city="", state="", zipcode=""),
                ][i],
                ensure_ascii=False,
            )
        )

    def source_changed(self, *_):
        k = self.selected_source()
        self.query.setText(json.dumps(SOURCES[k][2], ensure_ascii=False))
        self.wp_combo.setVisible(k == WP)
        self.wp_combo.setCurrentIndex(1) if k == WP else None
        self.query.setEnabled(k != WEB)
        self.execute_source.setEnabled(k != WEB)
        self.execute_source.setText("授权查询" if k in PAID else "执行查询")
        self.search.clear()
        self.records = []
        self.local_table.setRowCount(0)
        self.search_local()

    def manage_public_data_sources(self):
        self.nav_buttons[1].click()

    def refresh_public_sources_table(self):
        rows = {
            r[0]: r[1:]
            for r in self.db.conn.execute("""SELECT s.source,s.records,s.synced,p.last_status,p.last_error
        FROM mt_sources s JOIN public_data_sources p ON p.source_key=s.source""")
        }
        for i, k in enumerate(SOURCES):
            n, ts, status, error = rows[k]
            opt = self.options(k)
            w = self.sources_table.cellWidget(i, 1)
            w.setChecked(opt["enabled"] is True)
            self.sources_table.item(i, 0).setToolTip(opt["base_url"])
            for j, v in enumerate(
                [
                    f"{opt['ttl_days']:g}",
                    f"{n:,}",
                    ts[:19].replace("T", " ") or "尚未同步",
                    error or status or "可用",
                ],
                2,
            ):
                item = QTableWidgetItem(str(v))
                item.setToolTip(str(v))
                self.sources_table.setItem(i, j, item)

    def persist(self, k, opt, user=None):
        if "sync:" + k in self.callbacks:
            raise ValueError("请等待该来源完成同步")
        conf = copy.deepcopy(self.config)
        conf["public_data"]["sources"][k] = opt
        if user is not None:
            conf["public_data"]["user_agent"] = user
        atomic_json(self.root / "config.json", conf)
        self.config = conf
        self.engine.config = conf
        self.refresh_public_sources_table()

    def toggle_source(self, k, flag, w):
        try:
            if (
                flag
                and k in PAID
                and QMessageBox.question(
                    self,
                    "可能产生费用",
                    "仅可核验明确授权或合法持有的资料。启用此接口？",
                    QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.No,
                )
                != QMessageBox.Yes
            ):
                w.setChecked(False)
                return
            self.persist(k, {**self.options(k), "enabled": flag})
        except Exception as exc:
            w.setChecked(not flag)
            self.src_status.setText(str(exc))

    def configure_source(self):
        k = self.selected_source()
        opt = self.options(k).copy()
        d = QDialog(self)
        d.setWindowTitle("接口设置 · " + SOURCES[k][0])
        d.resize(660, 450)
        form = QFormLayout(d)
        url = QLineEdit(opt["base_url"])
        key = QLineEdit(opt.get("api_key", ""))
        key.setEchoMode(QLineEdit.Password)
        user = QLineEdit(self.config["public_data"].get("user_agent", ""))
        if k not in (WEB, GEO):
            form.addRow("Base URL", url)
            form.addRow("API Key", key)
        if k in (SEC, FACTS):
            form.addRow("SEC 联系标识及邮箱", user)
        controls = {}
        for name, title, mini, maxi in [
            ("ttl_days", "缓存天数", 0, 3650),
            ("timeout_seconds", "超时秒数", 1, 120),
            ("requests_per_minute", "每分钟请求", 1, 600),
            ("retries", "重试次数", 0, 5),
            ("max_queries", "每批上限，含重试", 1, 10000),
        ]:
            if k in (WEB, GEO) and name != "ttl_days":
                continue
            w = QDoubleSpinBox() if name == "ttl_days" else QSpinBox()
            if name == "ttl_days":
                w.setDecimals(5)
            w.setRange(mini, maxi)
            w.setValue(opt[name])
            controls[name] = w
            form.addRow(title, w)
        form.addRow(
            QLabel("密钥仅存本机配置，可用环境变量覆盖。更换主机时请重新填写密钥。")
        )
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(d.accept)
        buttons.rejected.connect(d.reject)
        form.addRow(buttons)
        if d.exec() != QDialog.Accepted:
            return
        try:
            base = url.text().strip()
            if k not in (WEB, GEO):
                safe_url(base)
                if (
                    base != opt["base_url"]
                    and key.text()
                    and key.text() == opt.get("api_key")
                ):
                    raise ValueError("更换网址时请清除原密钥并分两次保存")
            opt.update({n: w.value() for n, w in controls.items()})
            opt.update(base_url=base, api_key=key.text().strip())
            self.persist(k, opt, user.text().strip() if k in (SEC, FACTS) else None)
            self.src_status.setText("配置已保存")
        except Exception as exc:
            self.src_status.setText(str(exc))

    def sync_all(self):
        for k in SOURCES:
            if k not in (*PAID, WEB) and self.options(k)["enabled"]:
                self.sync_one(k)

    def sync_one(self, k=None, custom=False, test=False):
        if self.busy():
            self.src_status.setText("正在导入或筛选，请完成后再同步")
            return
        k = k or self.selected_source()
        if k == WEB:
            self.nav_buttons[2].click()
            return
        if not self.options(k)["enabled"]:
            self.src_status.setText("请先启用所选来源")
            return
        if k in PAID and not custom:
            self.src_status.setText("增强服务必须用授权查询按钮单独提交")
            return
        try:
            args = (
                json.loads(self.query.text())
                if custom or (test and k == self.selected_source())
                else SOURCES[k][2]
            )
        except ValueError:
            self.src_status.setText("请检查 JSON 参数格式")
            return
        if k in PAID:
            n = len(args) if isinstance(args, list) else 1
            if (
                QMessageBox.question(
                    self,
                    "授权核验",
                    f"确认具有合法依据，向 {self.options(k)['base_url']} 提交 {n} 项查询？可能产生费用，结果会保存在本机。",
                    QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.No,
                )
                != QMessageBox.Yes
            ):
                return
        if (
            k == WP
            and isinstance(args, dict)
            and args.get("kind")
            != ["person", "phone", "property"][self.wp_combo.currentIndex()]
        ):
            self.src_status.setText("接口类型与参数不一致，请核对")
            return
        if test and k == GEO:
            args = {"zipcode": "94109"}
        label = SOURCES[k][0]
        self.src_status.setText(label + " · 排队中")

        def done(r):
            self.refresh_public_sources_table()
            self.src_status.setText(
                f"{label} · 结果 {r['records']:,} 条 · 请求 {r['calls']} · 缓存命中 {r['hits']}"
            )
            if self.selected_source() == k:
                self.search.clear()
                self.search_local(request=r["request"])

        def fail(e):
            self.refresh_public_sources_table()
            self.src_status.setText(label + " · " + e)

        self.submit(
            "sync:" + k,
            lambda: self.engine.sync(k, args, explicit=custom, test=test),
            done,
            fail,
        )

    def search_local(self, next_page=False, request=""):
        self.src_epoch += 1
        epoch = self.src_epoch
        k = self.selected_source()
        term = self.search.text().strip()
        if not next_page:
            self.request_id = request
        req = self.request_id
        anchor = self.records[-1][0] if next_page and self.records else 0

        def read():
            with closing(connect(self.path, 8)) as c:
                return catalog_page(c, k, term, anchor, req)

        def show(rows):
            if epoch != self.src_epoch:
                return
            if not rows and next_page:
                self.statusBar().showMessage("已到最后一页", 3000)
                return
            self.records = rows
            fill(
                self.local_table,
                [r[1:] for r in rows],
                ["记录", "来源网址", "更新时间 UTC", "核验状态", "有效天数"],
            )
            if rows:
                self.local_table.selectRow(0)

        self.submit(f"read:{epoch}", read, show)

    def open_source(self):
        i = self.local_table.currentRow()
        if 0 <= i < len(self.records):
            self.open_link(self.records[i][2])
        else:
            self.statusBar().showMessage("请先选择来源记录", 4000)

    def view_source(self):
        i = self.local_table.currentRow()
        if not 0 <= i < len(self.records):
            return
        rid = self.records[i][0]

        def read():
            with closing(connect(self.path, 8)) as c:
                row = c.execute(
                    "SELECT source_name,source_url,entity_key,updated_at,ttl_days,confidence,substr(raw_payload,1,32000) FROM mt_records WHERE id=?",
                    (rid,),
                ).fetchone()
                return "\n".join(map(str, row))

        self.submit(
            "detail",
            read,
            lambda text: self.display_text("本地记录 · 正文最多显示 32000 字符", text),
        )

    def display_text(self, title, text):
        dlg = QDialog(self)
        dlg.resize(860, 520)
        dlg.setWindowTitle(title)
        view = QPlainTextEdit()
        view.setReadOnly(True)
        view.setPlainText(text)
        QVBoxLayout(dlg).addWidget(view)
        dlg.setAttribute(Qt.WA_DeleteOnClose)
        dlg.show()

    def source_logs(self):
        logs = self.db.conn.execute(
            "SELECT ts,error FROM mt_errors WHERE source=? ORDER BY id DESC LIMIT 100",
            (self.selected_source(),),
        )
        self.display_text(
            "最近 100 条失败日志",
            "\n".join("  ".join(l) for l in logs) or "暂无失败记录",
        )

    def geo_dialog(self):
        d = QDialog(self)
        d.resize(700, 500)
        d.setWindowTitle("本地地理校验 · 先同步美国邮编表")
        form = QFormLayout(d)
        edits = [QLineEdit() for _ in range(4)]
        for title, edit in zip(("邮编", "城市", "州缩写", "区号"), edits):
            form.addRow(title, edit)
        grid = QTableWidget()
        grid.setEditTriggers(QTableWidget.NoEditTriggers)
        status = QLabel()

        def run():
            args = [e.text() for e in edits]

            def read():
                with closing(connect(self.path, 8)) as c:
                    return geo_lookup(c, *args)

            def show(rows):
                fill(grid, rows, ["邮编", "城市", "州", "区号"])
                status.setText(
                    "对照表匹配，区号仅供参考" if rows else "未命中，请检查离线库和输入"
                )

            self.submit("geo", read, show)

        b = QHBoxLayout()
        button(b, "本地交叉查询", run)
        form.addRow(b)
        form.addRow(status)
        form.addRow(grid)
        d.show()
