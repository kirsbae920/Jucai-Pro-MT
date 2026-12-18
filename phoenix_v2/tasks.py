"""Qt bridge for bounded, cancellable work. Only the GUI thread touches widgets."""

import logging, threading, shutil, json, sqlite3, os
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import psutil
from PySide6.QtCore import QObject, Signal, Qt, QTimer, QUrl, Slot
from PySide6.QtGui import QDesktopServices, QColor
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFileDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QMessageBox,
    QInputDialog,
    QPlainTextEdit,
)
from core.scale_engine import ScaleImportEngine, ScaleStats, skip_preview
from core.contact_store import connect, meta, rebuild
from core.result_view import (
    filter_job,
    result_page,
    export_rows,
    export_rows_pair,
    SHORT,
    readable,
    run_info,
)
from core.data_engine import PublicDataEngine
from core.web_verification import verify_run, verify_phone_run, export_web_audit_pair


class Bridge(QObject):
    done = Signal(str, object, str)
    progress = Signal(object)


def button(layout, text, fn):
    b = QPushButton(text)
    b.clicked.connect(lambda _checked=False: fn())
    layout.addWidget(b)
    return b


def fill(table, rows, headers):
    table.setUpdatesEnabled(False)
    sorting = table.isSortingEnabled()
    table.setSortingEnabled(False)
    try:
        table.setColumnCount(len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.setRowCount(len(rows))
        for i, row in enumerate(rows):
            for j, v in enumerate(row):
                table.setItem(i, j, QTableWidgetItem("" if v is None else str(v)))
    finally:
        table.setSortingEnabled(sorting)
        table.setUpdatesEnabled(True)


class Tasks:
    def start_workers(self, path, config):
        self.path = path
        self.root = path.parent
        self.config = config
        self.bridge = Bridge(self)
        self.bridge.done.connect(self._finished, Qt.QueuedConnection)
        self.bridge.progress.connect(self._progress, Qt.QueuedConnection)
        self.pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="JuCaiMT")
        self.local_pool = ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="JuCaiIO"
        )
        self.callbacks = {}
        self.shutdown = threading.Event()
        self.engine = PublicDataEngine(path, config, self.shutdown)
        self._filter_running = self._import_worker_running = False
        self.stopping = threading.Event()
        self.play = threading.Event()
        self.play.set()
        self.view = []
        self.matched = 0
        self.windows = []
        self.latest = None
        self.pending = None

    def submit(self, tag, fn, done=None, fail=None, local=False):
        if tag in self.callbacks or len(self.callbacks) >= 20 or self.shutdown.is_set():
            self.statusBar().showMessage("已有相同任务或队列已满", 4000)
            return False
        self.callbacks[tag] = (done, fail)

        def run():
            try:
                value = fn()
            except Exception as e:
                # Keep the full traceback in CI/runtime logs. Previously only the
                # exception class was logged, hiding the real cause behind the
                # GUI's generic _task_failure callback.
                logging.getLogger("聚财MAX-MT").exception(
                    "后台任务 %s 执行失败：%s: %s", tag, type(e).__name__, e
                )
                self.bridge.done.emit(
                    tag, None, f"{type(e).__name__}: {e}"[:1000]
                )
            else:
                self.bridge.done.emit(tag, value, "")

        (self.local_pool if local else self.pool).submit(run)
        return True

    @Slot(str, object, str)
    def _finished(self, tag, value, error):
        done, fail = self.callbacks.pop(tag)
        if self.shutdown.is_set():
            if not self.callbacks:
                QTimer.singleShot(0, self.close)
            return
        if error:
            if fail:
                fail(error)
            else:
                self.statusBar().showMessage(error, 12000)
        elif done:
            done(value)

    def busy(self):
        return (
            self._filter_running
            or self._import_worker_running
            or bool(
                {"export", "auto-export", "page", "repair", "web-save", "review"}
                & self.callbacks.keys()
            )
        )

    def import_file(self, selected_path=None, job_id=None, paste=False):
        if self.busy() or any(k.startswith("sync:") for k in self.callbacks):
            self.monitor_status.setText("正在执行任务，本次导入已跳过")
            self._filter_after_import = False
            return
        text = self.pasted.toPlainText().strip() if paste else ""
        if paste:
            if not text:
                self.statusBar().showMessage("请先粘贴号码或表格", 4000)
                return
            import uuid

            selected_path = (
                self.root / "imports" / ("paste_" + uuid.uuid4().hex + ".txt")
            )
        if not isinstance(selected_path, (str, Path)):
            selected_path = QFileDialog.getOpenFileName(
                self,
                "选择文件",
                "",
                "资料 (*.csv *.tsv *.txt *.json *.jsonl *.ndjson *.xlsx *.xlsm *.xls *.xml *.vcf)",
            )[0]
        if not selected_path:
            return
        self._import_worker_running = True
        self.stopping.clear()
        self.play.set()
        self.pause_btn.setEnabled(True)
        self.stop_btn.setEnabled(True)
        self.pending = None
        self.latest = None
        self.monitor_status.setText("准备导入")
        self.import_status.setText(Path(selected_path).name)
        task = self.task_id()
        self.task_select.setEnabled(False)
        keep = self.cfg_keep_original.isChecked() and not paste
        batch = self.cfg_batch_size.value()
        mapping = {
            str(i + 1): v.strip()
            for i, v in enumerate(self.mapping.text().split(","))
            if v.strip()
        } or None

        def run():
            if paste:
                selected_path.parent.mkdir(exist_ok=True)
                selected_path.write_text(text + "\n", encoding="utf-8-sig")
            imp = ScaleImportEngine(
                self.path, batch, cancel_event=self.stopping, pause_event=self.play
            )
            return imp.import_file(
                selected_path,
                job_id,
                progress=self.bridge.progress.emit,
                resume=bool(job_id),
                keep_original=keep,
                mapping=mapping,
                task=task,
            )

        if not self.submit("import", run, self._import_done, self._task_failure, True):
            self._reset()

    def resume_job(self):
        rows = self.db.conn.execute(
            "SELECT job,path,updated,position FROM mt_jobs WHERE state!='done' ORDER BY updated DESC LIMIT 100"
        ).fetchall()
        if not rows:
            self.statusBar().showMessage("没有待续传任务", 5000)
            return
        labels = [
            f"{ts} · {Path(p).name} · {off} 字节 · {job[:8]}"
            for job, p, ts, off in rows
        ]
        item, ok = QInputDialog.getItem(
            self, "断点续传", "选择原文件未变的任务", labels, 0, False
        )
        if ok:
            job, p, *_ = rows[labels.index(item)]
            self.import_file(p, job)

    def pause_import(self):
        if self.play.is_set():
            self.play.clear()
            self.pause_btn.setText("继续")
        else:
            self.play.set()
            self.pause_btn.setText("暂停")

    def stop_job(self):
        self.stopping.set()
        self.play.set()
        self.stop_btn.setEnabled(False)
        self.monitor_status.setText("正在停止，已提交数据将保留")

    def _reset(self):
        self._import_worker_running = self._filter_running = False
        self.task_select.setEnabled(True)
        self.refresh_tasks()
        self.pending = None
        self.pause_btn.setText("暂停")
        self.pause_btn.setEnabled(False)
        self.stop_btn.setEnabled(False)
        self.filter_run_btn.setEnabled(True)
        self.stat_speed.value_label.setText("0")
        self._refresh_dashboard_stats()

    def _task_failure(self, error):
        self._filter_after_import = False
        self._reset()
        self.monitor_status.setText(error)
        self.filter_header_status.setText("任务结束，请检查监控")
        self.statusBar().showMessage(error, 15000)

    def _import_done(self, st):
        self.view = []
        self.view_run = None
        self.result_stack.setCurrentIndex(0)
        self.sf_count.setText("请重新筛选")
        self._reset()
        self.latest = st
        self._paint_progress(st)
        self.filter_header_status.setText(st.phase)
        if st.elapsed > 0:
            avg = st.read / st.elapsed
            self.monitor_records.setText(
                f"平均 {avg:,.0f} 条/秒 · {avg * 60:,.0f} 条/分 · 导入 {st.inserted:,} · 跳过 {st.skipped:,} · 重复 {st.duplicate:,}"
            )
        self.import_status.setText(
            f"{st.phase} · 已确认 {st.confirmed_authorized:,} · 待确认 {st.unconfirmed_authorized:,}"
        )
        if st.inserted == 0 and st.phase == "完成":
            self.monitor_status.setText("零导入，请检查重复与跳过原因")
        if st.phase == "完成":
            self.summary(st)
        auto = getattr(self, "_filter_after_import", False)
        self._filter_after_import = False
        if auto and st.phase == "完成":
            self.run_local_smart_filter(False)

    def summary(self, st):
        dlg = QDialog(self)
        dlg.setWindowTitle("聚财MAX-MT · 导入完成")
        dlg.resize(730, 255)
        box = QVBoxLayout(dlg)
        box.addWidget(
            QLabel(
                f"新增 {st.inserted:,}   已确认 {st.confirmed_authorized:,}   待确认 {st.unconfirmed_authorized:,}   重复 {st.duplicate:,}   跳过 {st.skipped:,}"
            )
        )
        box.addWidget(
            QLabel(
                f"无姓名 {st.skipped_no_name}   缺标识 {st.skipped_no_identifier}   明确拒绝 {st.skipped_unauthorized}   格式不完整 {st.skipped_incomplete}"
            )
        )
        path = QLineEdit(st.copy_file)
        path.setReadOnly(True)
        path.setPlaceholderText("未保留原件副本")
        box.addWidget(path)
        bar = QHBoxLayout()
        box.addLayout(bar)
        button(
            bar, "复制路径", lambda: QApplication.clipboard().setText(st.copy_file)
        ).setEnabled(bool(st.copy_file))
        button(
            bar,
            "打开所在文件夹",
            lambda: QDesktopServices.openUrl(
                QUrl.fromLocalFile(str(Path(st.copy_file).parent))
            ),
        ).setEnabled(bool(st.copy_file))
        button(bar, "查看跳过明细", lambda: self.preview_skips(st.skip_file))
        button(bar, "导出 CSV", lambda: self.save_skips(st.skip_file))
        button(bar, "关闭", dlg.accept)
        dlg.setAttribute(Qt.WA_DeleteOnClose)
        dlg.show()

    def last_skips(self):
        row = self.db.conn.execute(
            "SELECT stats FROM mt_jobs WHERE skip_bytes>0 ORDER BY updated DESC,rowid DESC LIMIT 1"
        ).fetchone()
        if row:
            self.preview_skips(json.loads(row[0])["skip_file"])
        else:
            self.show_import_issues()

    def preview_skips(self, file):
        def show(rows):
            d = QDialog(self)
            d.setWindowTitle("跳过明细 · 最多预览 200 条")
            d.resize(860, 480)
            layout = QVBoxLayout(d)
            table = QTableWidget()
            table.setEditTriggers(QTableWidget.NoEditTriggers)
            fill(table, rows, ["记录序号", "原因", "字段摘要"])
            table.horizontalHeader().setStretchLastSection(True)
            layout.addWidget(table)
            button(layout, "导出全部跳过明细 CSV", lambda: self.save_skips(file))
            d.setAttribute(Qt.WA_DeleteOnClose)
            d.show()

        self.submit("skip-preview", lambda: skip_preview(file), show)

    def save_skips(self, file):
        dst = QFileDialog.getSaveFileName(
            self, "导出全部跳过明细", Path(file).name, "CSV (*.csv)"
        )[0]
        if dst:
            self.submit(
                "skip-copy",
                lambda: shutil.copyfile(file, dst),
                lambda _: self.statusBar().showMessage("跳过明细已导出", 5000),
            )

    def _refresh_dashboard_stats(self, matched=None):
        m = meta(self.db.conn)
        if hasattr(self, "task_select") and self.task_id():
            row = self.db.conn.execute(
                "SELECT size,approved FROM mt_tasks WHERE id=?", (self.task_id(),)
            ).fetchone()
            if row:
                m.update(total=row[0], approved=row[1], pending=row[0] - row[1])
        self.stat_total.value_label.setText(f"{m['total']:,}")
        self.stat_total.caption_label.setText(
            f"已确认 {m['approved']:,} · 待确认 {m['pending']:,}"
        )
        self.stat_all.value_label.setText(f"{m['checked']:,}")
        self.stat_all.caption_label.setText("累计筛选记录数")
        if matched is not None:
            self.stat_match.value_label.setText(f"{matched:,}")

    @Slot(object)
    def _progress(self, value):
        self.pending = value

    def _paint_progress(self, st):
        if isinstance(st, ScaleStats):
            rate = st.rows_per_second
            eta = f" · 预计 {int(st.eta)} 秒" if st.eta is not None else ""
            pc = (
                f"{100 * st.offset / st.total:.1f}%"
                if st.offset and st.total
                else f"{st.read:,} 条"
            )
            self.monitor_status.setText(f"{st.phase} · {pc}{eta}")
            self.monitor_records.setText(
                f"{rate:,.0f} 条/秒 · {rate * 60:,.0f} 条/分 · 导入 {st.inserted:,} · 跳过 {st.skipped:,} · 重复 {st.duplicate:,}"
            )
            self.stat_total.value_label.setText(f"{st.read:,}")
            self.stat_total.caption_label.setText(f"本次读取 · 新增 {st.inserted:,}")
            if st.phase in ("完成", "已取消"):
                self._refresh_dashboard_stats()
        else:
            n, total, m, u, rate = st
            self.monitor_status.setText(f"筛选 {n:,} / {total:,}")
            self.monitor_records.setText(
                f"{rate:,.0f} 条/秒 · {rate * 60:,.0f} 条/分 · 待确认 {u:,}"
            )
            self.stat_total.value_label.setText(f"{n:,}")
            self.stat_total.caption_label.setText(f"剩余 {total - n:,}")
            self.stat_match.value_label.setText(f"{m:,}")
            self.stat_reject.value_label.setText(f"{n - m - u:,}")
        self.stat_speed.value_label.setText(f"{rate * 60:,.0f}")

    def refresh_system_monitor(self):
        if self.pending is not None:
            self._paint_progress(self.pending)
            self.pending = None
        try:
            size = sum(
                p.stat().st_size
                for p in (self.path, Path(str(self.path) + "-wal"))
                if p.exists()
            )
            self.monitor_system.setText(
                f"CPU {psutil.cpu_percent():.0f}% · 内存 {psutil.virtual_memory().percent:.0f}% · 数据库 {size / 1048576:,.1f} MiB"
            )
        except (OSError, psutil.Error):
            self.monitor_system.setText("系统采样暂不可用")
        self.stat_speed.caption_label.setText(
            f"窗口 {len(self.windows)} · 后台任务 {len(self.callbacks)}"
        )
        if getattr(self, "popup", None) and self.popup.isVisible():
            self.popup_text.setPlainText(
                "\n".join(
                    [
                        self.monitor_status.text(),
                        self.monitor_records.text(),
                        self.monitor_system.text(),
                        *self.windows,
                    ]
                )
            )

    def toggle_monitor_visibility(self):
        hidden = not self.monitor_status.isHidden()
        for w in (
            self.monitor_status,
            self.monitor_records,
            self.monitor_system,
            self.window_status,
        ):
            w.setVisible(not hidden)
        self.monitor_toggle_btn.setText("展开监控" if hidden else "收起监控")

    def show_monitor_popup(self):
        if not getattr(self, "popup", None):
            self.popup = QDialog(self)
            self.popup.setWindowTitle("聚财MAX-MT · 任务监控")
            self.popup.setWindowFlag(Qt.WindowStaysOnTopHint, True)
            self.popup.resize(670, 320)
            self.popup_text = QPlainTextEdit()
            self.popup_text.setReadOnly(True)
            QVBoxLayout(self.popup).addWidget(self.popup_text)
        self.popup.show()
        self.popup.raise_()
        self.refresh_system_monitor()

    def run_local_smart_filter(self, show_busy_dialog=True):
        if self.busy() or any(k.startswith("sync:") for k in self.callbacks):
            self.statusBar().showMessage("任务繁忙，已跳过本次筛选", 6000)
            return
        q = self._smart_criteria()
        q["keep_unknown"] = self.keep_unknown.isChecked()
        q["task"] = self.task_id()
        q["mode"] = "深度" if self.mode.currentIndex() else "极速"
        for lo, hi in [
            (q["age_min"], q["age_max"]),
            *((r["min"], r["max"]) for r in q["custom_asset_filters"]),
        ]:
            if lo is not None and hi is not None and lo > hi:
                self.monitor_status.setText("最低值不可高于最高值")
                return
        self.task_select.setEnabled(False)
        self._filter_running = True
        self.stopping.clear()
        self.stop_btn.setEnabled(True)
        self.filter_run_btn.setEnabled(False)
        self.monitor_status.setText("后台筛选中")
        self.filter_header_status.setText("正在筛选并自动核对公开网页（仅企业/机构记录）")

        def complete(result):
            checked, matched, unsure, self.matched = result
            self._reset()
            self.stat_match.value_label.setText(f"{matched:,}")
            self.stat_reject.value_label.setText(f"{checked - matched - unsure:,}")
            self.stat_reject.caption_label.setText(f"另有待确认 {unsure:,}")
            self.filter_header_status.setText("筛选完成")
            self.monitor_status.setText(f"已查 {checked:,} 条")
            self.monitor_records.setText(f"符合 {matched:,} · 待确认 {unsure:,}")
            self.result_tab.blockSignals(True)
            self.result_tab.setCurrentIndex(0 if q["keep_unknown"] else 3)
            self.result_tab.blockSignals(False)
            self.page()
            # Every successful run is archived locally in both requested formats.
            task_label = f"任务{q['task']}" if q["task"] else "全库"
            export_stem = f"聚财MAX-MT_{task_label}_筛选结果"
            export_dir = self.root / "exports"
            self.monitor_status.setText("筛选完成，正在自动生成 Excel + CSV")

            def auto_export_done(result):
                suffix = " · 已生成联网核对明细" if result.get("web_audit") else ""
                self.monitor_status.setText(
                    f"筛选与导出完成：符合 {matched:,} · 待确认 {unsure:,} · 导出 {result['count']:,} 条{suffix}"
                )
                self.statusBar().showMessage(
                    f"已自动保存 Excel + CSV：{export_dir}", 15000
                )

            def auto_export_fail(error):
                self.monitor_status.setText("筛选完成；自动导出失败：" + str(error)[:160])
                self.statusBar().showMessage("自动导出失败，请检查磁盘空间和 exports 目录权限", 12000)

            def write_auto_exports():
                with closing(connect(self.path, 8)) as c:
                    latest = run_info(c, q["task"], q["mode"])
                if not latest:
                    raise RuntimeError("找不到本次筛选记录，未生成导出文件")
                result = export_rows_pair(
                    self.path, export_dir, self.stopping, run=latest[0],
                    status=None if q["keep_unknown"] else 1,
                    detail=False, stem=export_stem,
                )
                web_cfg = self.config.get("web_verification", {})
                if web_cfg.get("enabled", True):
                    audit = export_web_audit_pair(self.path, export_dir, latest[0], export_stem)
                    result["web_audit"] = audit
                return result

            self.submit(
                "auto-export", write_auto_exports, auto_export_done,
                auto_export_fail, True,
            )

        def run_filter_and_web_verify():
            result = filter_job(self.path, q, self.stopping, self.bridge.progress.emit)
            web_cfg = self.config.get("web_verification", {})
            if web_cfg.get("enabled", True) and not self.stopping.is_set():
                with closing(connect(self.path, 8)) as c:
                    latest = run_info(c, q["task"], q["mode"])
                if latest:
                    def web_progress(done, total):
                        self.bridge.progress.emit((done, total, 0, 0, 0))
                    verify_run(
                        self.path, latest[0], stop=self.stopping,
                        max_records=web_cfg.get("max_records_per_run", 100),
                        timeout=web_cfg.get("timeout_seconds", 12),
                        progress=web_progress,
                    )
                    verify_phone_run(
                        self.path, latest[0], stop=self.stopping,
                        max_records=web_cfg.get("max_phone_records_per_run", 10000),
                        timeout=web_cfg.get("timeout_seconds", 12),
                        progress=web_progress,
                    )
            return result

        if not self.submit(
            "filter",
            run_filter_and_web_verify,
            complete,
            self._task_failure,
            True,
        ):
            self._reset()

    def task_id(self):
        return self.task_select.currentData() or 0

    def refresh_tasks(self, selected=None):
        if selected is None:
            selected = self.task_id()
        box = self.task_select
        box.blockSignals(True)
        box.clear()
        box.addItem("全库 · 全部资料", 0)
        for i, name, size in self.db.conn.execute(
            "SELECT id,name,size FROM mt_tasks WHERE archived=0 ORDER BY id DESC"
        ):
            box.addItem(f"{name} · {size:,}", i)
        box.setCurrentIndex(max(0, box.findData(selected)))
        box.blockSignals(False)

    def new_task(self):
        if self.busy():
            return
        name, ok = QInputDialog.getText(self, "新建任务", "任务名称")
        if ok and name.strip():
            with self.db.conn:
                tid = self.db.conn.execute(
                    "INSERT INTO mt_tasks(name) VALUES(?)", (name.strip()[:100],)
                ).lastrowid
            self.refresh_tasks(tid)
            self.change_task()

    def recycle(self, restore=False):
        if self.busy():
            return
        if restore:
            rows = self.db.conn.execute(
                "SELECT id,name FROM mt_tasks WHERE archived=1 ORDER BY id DESC"
            ).fetchall()
            labels = [f"{i} · {name}" for i, name in rows]
            if not labels:
                self.statusBar().showMessage("回收站为空", 3000)
                return
            name, ok = QInputDialog.getItem(
                self, "回收站", "选择要恢复的任务", labels, 0, False
            )
            if not ok:
                return
            tid = rows[labels.index(name)][0]
        else:
            tid = self.task_id()
            if not tid:
                self.statusBar().showMessage("全库不能删除", 3000)
                return
            if (
                QMessageBox.question(
                    self, "移入回收站", "仅隐藏当前任务，资料仍保存在全库。继续？"
                )
                != QMessageBox.Yes
            ):
                return
        with self.db.conn:
            self.db.conn.execute(
                "UPDATE mt_tasks SET archived=? WHERE id=?", (int(not restore), tid)
            )
        self.refresh_tasks(tid if restore else 0)
        self.change_task()

    def change_task(self):
        self.view = []
        self.matched = 0
        self.result_stack.setCurrentIndex(0)
        self._refresh_dashboard_stats(0)
        self.stat_reject.value_label.setText("0")
        self.view_run = None
        self.page()

    def history(self):
        rows = self.db.conn.execute(
            "SELECT created,mode,checked,matched,pending FROM mt_runs WHERE task=? ORDER BY id DESC LIMIT 100",
            (self.task_id(),),
        )
        self.display_text(
            "最近 100 次筛选 · UTC",
            "\n".join(
                f"{ts}  {mode}  已查 {n:,}  符合 {m:,}  待确认 {p:,}"
                for ts, mode, n, m, p in rows
            )
            or "暂无历史记录",
        )

    def page(self, direction=0):
        if self.busy() or direction and not self.view:
            return
        anchor = self.view[0 if direction < 0 else -1][0] if direction else 0
        task = self.task_id()
        tab = self.result_tab.currentIndex()
        mode = {1: "极速", 2: "深度"}.get(tab, "")

        def fetch():
            with closing(connect(self.path, 8)) as c:
                info = run_info(c, task, mode)
                if not info:
                    return [], None, None, 0
                run, n, m, u, keep, which = info
                status = {3: 1, 4: 2, 5: 0}.get(tab)
                count = {1: m, 2: u, 0: n - m - u}.get(status, n)
                return (
                    result_page(c, anchor, direction < 0, run=run, status=status),
                    info,
                    status,
                    count,
                )

        def show(result):
            if task != self.task_id() or tab != self.result_tab.currentIndex():
                self.page()
                return
            rows, info, status, count = result
            if not rows and direction:
                self.statusBar().showMessage("已到边界", 4000)
                return
            self.view = rows
            self.matched = count
            self.view_status = status
            self.view_run = info[0] if info else None
            fill(self.sf_results, [readable(x) for x in rows], SHORT)
            for i, width in enumerate([86, 138, 155, 166, 58, 58, 140, 119, 119]):
                self.sf_results.setColumnWidth(i, width)
            for i, x in enumerate(rows):
                self.sf_results.item(i, 0).setForeground(
                    QColor(("#B54444", "#008565", "#A46500")[x[1]])
                )
                self.sf_results.item(i, 2).setToolTip(x[-1] or "无来源网址")
            self.result_stack.setCurrentIndex(int(bool(rows)))
            self.sf_count.setText(f"{len(rows)} / {count:,} 条")
            if info:
                _, n, m, u, _, which = info
                self.stat_match.value_label.setText(f"{m:,}")
                self.stat_match.caption_label.setText(which + "模式 · 最近一次")
                self.stat_reject.value_label.setText(f"{n - m - u:,}")
                self.stat_reject.caption_label.setText(f"另有待确认 {u:,}")
                self.stat_total.value_label.setText(f"{n:,} / {n:,}")
                self.stat_total.caption_label.setText("筛选完成 · 剩余 0")
            else:
                self._refresh_dashboard_stats(0)
                self.stat_reject.value_label.setText("0")
                self.stat_match.caption_label.setText("暂无该模式结果")
                self.stat_reject.caption_label.setText("未符合条件")

        self.submit("page", fetch, show, local=True)

    def export_file(self):
        if self.busy() or not getattr(self, "view_run", None):
            self.statusBar().showMessage("请先完成筛选", 4000)
            return
        scope = self.export_scope.currentIndex()
        status = {0: self.view_status, 1: 1, 2: 2, 3: None, 4: self.view_status}.get(
            scope
        )
        current = self.view[:] if scope == 4 else None
        run = self.view_run
        detail = self.export_detail.isChecked()
        from datetime import datetime

        default = (
            "聚财MAX-MT_"
            + self.export_scope.currentText()
            + datetime.now().strftime("_%Y%m%d_%H%M")
            + ".xlsx"
        )
        path, fmt = QFileDialog.getSaveFileName(
            self, "导出筛选结果", default, "Excel (*.xlsx);;CSV (*.csv)"
        )
        if path:
            if not Path(path).suffix:
                path += ".csv" if "csv" in fmt else ".xlsx"
            self.stopping.clear()
            self.stop_btn.setEnabled(True)
            self.monitor_status.setText("正在后台导出")

            def finished(n):
                self.stop_btn.setEnabled(False)
                self.monitor_status.setText(f"导出完成 {n:,} 条")
                self.statusBar().showMessage(path, 10000)

            self.submit(
                "export",
                lambda: export_rows(
                    self.path, path, self.stopping, run, status, detail, current
                ),
                finished,
                self._task_failure,
                True,
            )

    def closeEvent(self, event):
        self.shutdown.set()
        self.stopping.set()
        self.play.set()
        self.filter_timer.stop()
        self.initial_reminder.stop()
        self.task_timer.stop()
        self.bit_timer.stop()
        if self.callbacks:
            self.statusBar().showMessage("正在安全结束后台工作")
            event.ignore()
            return
        self.pool.shutdown(wait=False)
        self.local_pool.shutdown(wait=False)
        self.monitor_timer.stop()
        self.db.close()
        event.accept()

    def pending_review(self):
        """Review the original supplied facts. Never turn missing consent into a match implicitly."""
        if self.busy():
            self.statusBar().showMessage("请等待当前任务结束", 5000)
            return
        task = self.task_id()
        dialog = QDialog(self)
        dialog.resize(880, 510)
        dialog.setWindowTitle("待确认授权资料")
        box = QVBoxLayout(dialog)
        grid = QTableWidget()
        grid.setSelectionBehavior(QTableWidget.SelectRows)
        grid.setEditTriggers(QTableWidget.NoEditTriggers)
        box.addWidget(grid)
        bar = QHBoxLayout()
        box.addLayout(bar)

        def refresh(anchor=0):
            sql = "SELECT c.id,c.name,c.phone,c.state,c.city,c.source FROM "
            args = []
            if task:
                sql += "mt_membership m CROSS JOIN contacts c ON c.id=m.record WHERE m.task=? AND m.record>?"
                args = [task, anchor]
            else:
                sql += "contacts c WHERE c.id>?"
                args = [anchor]
            sql += (
                " AND c.consent=0 AND c.consent_status='unknown' ORDER BY "
                + ("m.record" if task else "c.id")
                + " LIMIT 200"
            )

            def load():
                with closing(connect(self.path, 8)) as c:
                    return c.execute(sql, args).fetchall()

            self.submit(
                "pending",
                load,
                lambda rows: (
                    fill(
                        grid,
                        rows,
                        ["序号", "姓名 / 标识", "号码", "州", "城市", "来源"],
                    )
                    if dialog.isVisible()
                    else None
                ),
            )

        def confirm():
            ids = [
                int(grid.item(i.row(), 0).text())
                for i in grid.selectionModel().selectedRows()
            ]
            if not ids or self.busy():
                return
            reason, ok = QInputDialog.getText(
                dialog,
                "核实授权",
                f"请填写这 {len(ids)} 条资料的实际授权依据，未核实请取消",
            )
            if not ok or not reason.strip():
                return

            def update():
                with closing(connect(self.path, 8)) as c, c:
                    for i in ids:
                        if c.execute(
                            """UPDATE contacts SET consent=1,consent_status='confirmed'
                        WHERE id=? AND consent_status='unknown' AND consent=0""",
                            (i,),
                        ).rowcount:
                            c.execute(
                                "UPDATE mt_tasks SET approved=approved+1 WHERE id IN (SELECT task FROM mt_membership WHERE record=?)",
                                (i,),
                            )
                            c.execute(
                                "INSERT INTO task_logs(task_id,task_name,event,detail,created_at) VALUES(?,?,'核实授权',?,CURRENT_TIMESTAMP)",
                                (task, str(i), reason.strip()),
                            )

            def finished(_):
                self._refresh_dashboard_stats()
                if dialog.isVisible():
                    refresh()

            self.submit("review", update, finished, local=True)

        button(bar, "首页", refresh)
        button(
            bar,
            "下一页",
            lambda: (
                refresh(int(grid.item(grid.rowCount() - 1, 0).text()))
                if grid.rowCount()
                else None
            ),
        )
        button(bar, "核实所选记录授权", confirm)
        button(bar, "关闭", dialog.close)
        dialog.setWindowModality(Qt.WindowModal)
        dialog.show()
        refresh()
