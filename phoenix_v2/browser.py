"""BitBrowser local controls, selected-tab review, and explicit persistence."""

import json, time, requests, websocket, hashlib, re
from contextlib import closing
from urllib.parse import urlsplit, quote
from PySide6.QtWidgets import (
    QInputDialog,
    QMessageBox,
    QDialog,
    QPlainTextEdit,
    QVBoxLayout,
    QLabel,
    QDialogButtonBox,
)
from PySide6.QtCore import Qt
from core.ports import safe_url, public_link, WEB, PortError
from core.contact_store import connect
from core.data_engine import put, stamp
from .tasks import fill


class Local:
    def __init__(self, opts, stop):
        self.opts = opts
        self.stop = stop

    def call(self, path, payload=None):
        if self.stop.is_set():
            raise PortError("已停止")
        if not self.opts.get("enabled", True):
            raise PortError("本地接口已关闭")
        url = safe_url(self.opts["base_url"].rstrip("/") + path, True)
        h = {}
        if self.opts.get("api_key"):
            h["X-Api-Key"] = self.opts["api_key"]
        with requests.Session() as s:
            s.trust_env = False
            r = s.post(
                url,
                json=payload or {},
                timeout=max(1, min(float(self.opts["timeout_seconds"]), 60)),
                headers=h,
                allow_redirects=False,
            )
            if r.status_code != 200:
                raise PortError(f"本地 API HTTP {r.status_code}")
            data = r.json()
            if not isinstance(data, dict) or data.get("success") is not True:
                raise PortError("本地 API 未返回成功状态")
            return data.get("data") or []

    def pages(self, path):
        rows = []
        seen = set()
        for page in range(100):
            data = self.call(path, dict(page=page, pageSize=100))
            batch = (
                data
                if isinstance(data, list)
                else next(
                    (
                        data[x]
                        for x in ("list", "items", "data", "records", "rows")
                        if isinstance(data.get(x), list)
                    ),
                    [],
                )
            )
            if not batch:
                break
            signature = tuple(str(x.get("id", x.get("browserId"))) for x in batch)
            if signature in seen:
                break
            seen.add(signature)
            rows.extend(
                {
                    k: v
                    for k, v in x.items()
                    if k
                    in (
                        "id",
                        "browserId",
                        "seq",
                        "name",
                        "status",
                        "isOpen",
                        "remark",
                        "sortNum",
                        "groupName",
                        "ownedByMe",
                        "isOwner",
                        "owner",
                    )
                }
                for x in batch
            )
            if len(batch) < 100:
                break
        return rows

    def browser(self, bid, ext, url=None):
        data = self.call(
            "/browser/open", {"id": bid, "args": [], "loadExtensions": ext}
        )
        addr = data.get("http") or data.get("debuggingAddress") or ""
        if not addr:
            raise PortError("未返回调试端口")
        base = safe_url(addr if "://" in addr else "http://" + addr, True).rstrip("/")
        with requests.Session() as s:
            s.trust_env = False
            if url:
                r = s.put(
                    base + "/json/new?" + quote(url, safe=""),
                    timeout=8,
                    allow_redirects=False,
                )
                if r.status_code != 200:
                    raise PortError("无法创建公开来源标签")
                return url
            r = s.get(base + "/json/list", timeout=8, allow_redirects=False)
            if r.status_code != 200:
                raise PortError("读取标签列表失败")
            return [
                x
                for x in r.json()
                if x.get("type") == "page"
                and x.get("webSocketDebuggerUrl")
                and public_link(x.get("url", ""))
            ]

    @staticmethod
    def read(target):
        url = target["webSocketDebuggerUrl"]
        u = urlsplit(url)
        if (
            u.scheme not in ("ws", "wss")
            or u.hostname not in ("127.0.0.1", "localhost", "::1")
            or u.username
        ):
            raise PortError("仅允许本机调试连接")
        ws = websocket.create_connection(
            url,
            timeout=8,
            suppress_origin=True,
            http_no_proxy=["localhost", "127.0.0.1", "::1"],
        )
        try:
            js = "({title:document.title,url:location.href,text:(document.body?.innerText||'').slice(0,500000)})"
            ws.send(
                json.dumps(
                    {
                        "id": 1,
                        "method": "Runtime.evaluate",
                        "params": {"expression": js, "returnByValue": True},
                    }
                )
            )
            deadline = time.monotonic() + 8
            while time.monotonic() < deadline:
                m = json.loads(ws.recv())
                if m.get("id") == 1:
                    data = m["result"]["result"]["value"]
                    if data["url"] != target["url"]:
                        raise PortError("网页已跳转，请重新选择")
                    return data
            raise PortError("读取超时")
        finally:
            ws.close()


def store_page(path, data, fields, ttl):
    url = public_link(data["url"])
    if not url:
        raise PortError("来源网址无效")
    ts = stamp()
    text = data.get("text", "")[:500000]
    fingerprint = hashlib.sha256(
        (url + "\n" + re.sub(r"\s+", " ", text).strip().casefold()).encode()
    ).hexdigest()
    fields = {**fields, "source_url": url}
    with closing(connect(path, 8)) as c, c:
        c.execute("BEGIN IMMEDIATE")
        rid = put(
            c,
            WEB,
            fingerprint,
            data.get("title") or url,
            url,
            {"fields": fields, "text": text, "tables": data.get("tables", [])},
            ttl,
            "用户已确认",
            ts,
        )
        if not c.execute(
            "SELECT 1 FROM collection_records WHERE fingerprint=? LIMIT 1",
            (fingerprint,),
        ).fetchone():
            c.execute(
                """INSERT INTO collection_records(page_title,source_url,captured_text,structured_json,capture_mode,created_at,reviewed,fingerprint)
            VALUES(?,?,?,?,?,?,1,?)""",
                (
                    data.get("title", ""),
                    url,
                    text,
                    json.dumps(fields, ensure_ascii=False),
                    "manual",
                    ts,
                    fingerprint,
                ),
            )
        c.execute("UPDATE mt_sources SET synced=? WHERE source=?", (ts, WEB))
        return rid


class Browser:
    def local(self):
        opts = dict(
            self.config["bitbrowser"],
            base_url=self.local_api_base(),
            timeout_seconds=self.bit_timeout.value(),
            api_key=self.bit_key.text().strip(),
            enabled=self.bit_enabled.isChecked(),
        )
        return Local(opts, self.shutdown)

    def test_local_api_connection(self, show_dialog=True):
        client = self.local()
        self.submit(
            "health",
            lambda: client.call("/health"),
            lambda _: self.local_api_status.setText("连接正常"),
            lambda e: self.local_api_status.setText("未连接 · " + e),
        )

    def _refresh_header_bit_status(self):
        self.refresh_bit_windows()

    def refresh_bit_capture_targets(self):
        self.refresh_bit_windows()

    def refresh_bit_windows(self):
        if "windows" in self.callbacks:
            return
        client = self.local()

        def load():
            rows = client.pages("/browser/list")
            try:
                ids = client.call("/browser/opened/ids")
                if isinstance(ids, list) and all(
                    isinstance(i, (str, int)) for i in ids
                ):
                    active = set(map(str, ids))
                    for row in rows:
                        row["status"] = int(
                            str(row.get("id", row.get("browserId"))) in active
                        )
            except Exception:
                pass
            return rows

        def failed(e):
            self.windows = []
            self.bit_header_status.setText("比特浏览器 · 未连接")
            self.bit_api_status.setText("读取窗口失败 · " + e[:180])
            self.window_status.setText("比特浏览器未连接")
            self.bit_capture_window_combo.clear()
            self.bit_windows_table.setRowCount(0)

        self.submit("windows", load, self.render_windows, failed)

    def render_windows(self, rows):
        combo = self.bit_capture_window_combo
        prev = combo.currentData()
        combo.clear()
        combo.addItem("选择核对窗口", "")
        self.windows = []
        term = self.bit_filter_name.text().casefold().strip()
        visible = []
        active = 0
        selected = self._selected_bit_window_ids()
        for r in rows:
            bid = str(r.get("id", r.get("browserId", "")))
            if not bid:
                continue
            name = str(r.get("name") or bid)
            seq = r.get("seq") or len(self.windows) + 1
            raw = r.get("status", r.get("isOpen"))
            opened = self._bit_window_is_open(raw)
            state = (
                "已打开"
                if opened
                else "未打开"
                if raw in (0, "0", False, "closed", "未打开")
                else "状态未知"
            )
            active += int(opened)
            self.windows.append(f"[序号{seq}] {name} · {state}")
            combo.addItem(self.windows[-1], bid)
            if self.bit_filter_opened.isChecked() and not opened:
                continue
            if self.bit_filter_owned.isChecked() and r.get(
                "ownedByMe", r.get("isOwner", r.get("owner"))
            ) not in (True, "true", "1", 1):
                continue
            if term not in name.casefold():
                continue
            visible.append((name, seq, bid, r.get("remark", ""), state))
        i = combo.findData(prev)
        combo.setCurrentIndex(i if i > 0 else int(combo.count() == 2))
        self.bit_header_status.setText(f"比特浏览器 · {len(self.windows)}个窗口")
        self.window_status.setText("   ".join(self.windows[:3])[:85] or "未创建窗口")
        self.window_status.setToolTip("\n".join(self.windows[:40]))
        fill(
            self.bit_windows_table,
            visible,
            ["窗口名称", "序号", "窗口 ID", "备注", "状态"],
        )
        for i, v in enumerate(visible):
            if v[2] in selected:
                self.bit_windows_table.selectRow(i)
        self.bit_api_status.setText(
            f"共 {len(self.windows)} 个窗口 · 已打开 {active} · 显示 {len(visible)}"
        )

    def refresh_bit_groups(self):
        client = self.local()
        self.submit(
            "groups",
            lambda: client.pages("/group/list"),
            lambda rows: fill(
                self.bit_groups_table,
                [
                    (
                        r.get("groupName", r.get("name", "")),
                        r.get("id", ""),
                        r.get("sortNum", 0),
                    )
                    for r in rows
                ],
                ["分组名称", "分组 ID", "排序"],
            ),
            self.bit_api_status.setText,
        )

    def operation(self, path, payload, callback=None):
        client = self.local()

        def run():
            if not isinstance(payload, list):
                return client.call(path, payload)
            done = 0
            for p in payload:
                if self.shutdown.is_set():
                    break
                try:
                    client.call(path, p)
                    done += 1
                except Exception:
                    continue
                self.shutdown.wait(0.15)
            return f"操作成功 {done}/{len(payload)}"

        def finish(value):
            if callback:
                callback(value)
            elif path.startswith("/group/"):
                self.refresh_bit_groups()
            else:
                self.refresh_bit_windows()
            if isinstance(value, str):
                self.statusBar().showMessage(value, 6000)

        self.submit("bit:" + path, run, finish, self.bit_api_status.setText)

    def show_selected_bit_window_detail(self):
        bid = self._selected_bit_window_id()
        if bid:
            self.operation(
                "/browser/detail",
                {"id": bid},
                lambda d: self.display_text(
                    "安全详情",
                    json.dumps(
                        {
                            k: d.get(k)
                            for k in (
                                "id",
                                "seq",
                                "name",
                                "platform",
                                "status",
                                "remark",
                                "createdTime",
                                "updateTime",
                            )
                        },
                        ensure_ascii=False,
                        indent=2,
                    ),
                ),
            )

    def check_bit_open_processes(self):
        self.operation(
            "/browser/pids/all",
            {},
            lambda v: self.display_text("进程状态", json.dumps(v, ensure_ascii=False)),
        )

    def open_selected_bit_window(self):
        ids = self._selected_bit_window_ids()
        if (
            len(ids) > 1
            and QMessageBox.question(self, "批量打开", f"确认打开 {len(ids)} 个窗口？")
            != QMessageBox.Yes
        ):
            return
        if ids:
            self.operation(
                "/browser/open",
                [
                    {
                        "id": x,
                        "args": ["--headless"] if self.api_headless.isChecked() else [],
                        "loadExtensions": self.api_load_extensions.isChecked(),
                    }
                    for x in ids
                ],
            )

    def close_selected_bit_window(self):
        ids = self._selected_bit_window_ids()
        if (
            ids
            and QMessageBox.question(self, "关闭窗口", f"确认关闭 {len(ids)} 个窗口？")
            == QMessageBox.Yes
        ):
            self.operation("/browser/close", [{"id": x} for x in ids])

    def rename_selected_windows(self):
        ids = self._selected_bit_window_ids()
        if not ids:
            return
        name, ok = QInputDialog.getText(self, "修改窗口", "名称前缀")
        if ok and name.strip():
            self.operation(
                "/browser/update/partial",
                [
                    {
                        "ids": [x],
                        "browserFingerPrint": {},
                        "name": f"{name.strip()} {i}",
                    }
                    for i, x in enumerate(ids, 1)
                ],
            )

    def target_id(self):
        combo = self.bit_capture_window_combo
        if combo.currentData():
            return combo.currentData()
        if combo.count() < 2:
            self.refresh_bit_windows()
            self.statusBar().showMessage("请先连接比特浏览器并刷新窗口", 5000)
            return
        names = [combo.itemText(i) for i in range(1, combo.count())]
        choice, ok = QInputDialog.getItem(
            self, "比特浏览器", "选择窗口", names, 0, False
        )
        if ok:
            combo.setCurrentIndex(1 + names.index(choice))
            return combo.currentData()

    def open_result(self):
        i = self.sf_results.currentRow()
        if 0 <= i < len(self.view):
            self.open_link(self.view[i][-1])
        else:
            self.statusBar().showMessage("请先选择一条结果", 4000)

    def open_link(self, link):
        url = public_link(link)
        if not url:
            self.statusBar().showMessage("这条记录没有可打开的网页网址", 6000)
            return
        bid = self.target_id()
        if not bid:
            return
        client = self.local()
        ext = self.api_load_extensions.isChecked()
        self.submit(
            "open-link",
            lambda: client.browser(bid, ext, url),
            lambda _: self.statusBar().showMessage("已在所选窗口新建标签页", 5000),
        )

    def capture_bitbrowser_current_page(self):
        bid = self.target_id()
        if not bid:
            return
        client = self.local()
        ext = self.api_load_extensions.isChecked()

        def choose(tabs):
            if not tabs:
                self.statusBar().showMessage("没有可读网页", 4000)
                return
            options = [
                f"{i + 1} · {t.get('title', '')} · {public_link(t['url'])}"
                for i, t in enumerate(tabs)
            ]
            item, ok = QInputDialog.getItem(
                self, "确认标签页", "只读当前可见文本", options, 0, False
            )
            if not ok:
                return
            target = tabs[options.index(item)]
            if self._is_people_search_reference(target["url"]):
                self.statusBar().showMessage("仅供人工核对", 5000)
                return
            self.submit("text", lambda: client.read(target), self._show_capture_result)

        self.submit("tabs", lambda: client.browser(bid, ext), choose)

    def save_capture_to_database(self):
        data = getattr(self, "current_capture", None)
        if (
            not data
            or not public_link(data.get("url"))
            or self._is_people_search_reference(data["url"])
        ):
            self.statusBar().showMessage("请先提取可保存的公开网页", 5000)
            return
        if not self.options(WEB)["enabled"] or self.busy():
            self.statusBar().showMessage("网页来源已关闭或后台任务繁忙", 5000)
            return
        fields = {
            k: v for k, v in self._suggest_capture_fields(data).items() if v is not None
        }
        fields["source_url"] = public_link(data["url"])
        dlg = QDialog(self)
        dlg.setWindowTitle("确认回写")
        dlg.resize(700, 420)
        layout = QVBoxLayout(dlg)
        layout.addWidget(QLabel("确认有权保存预览文本和下列字段。可在保存前修订字段。"))
        editor = QPlainTextEdit(json.dumps(fields, ensure_ascii=False, indent=2))
        layout.addWidget(editor)
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dlg.accept)
        buttons.rejected.connect(dlg.reject)
        layout.addWidget(buttons)
        if dlg.exec() != QDialog.Accepted:
            return
        try:
            fields = json.loads(editor.toPlainText())
            if not isinstance(fields, dict):
                raise ValueError
        except ValueError:
            self.statusBar().showMessage("请输入有效 JSON 对象", 5000)
            return
        ttl = self.options(WEB)["ttl_days"]
        self.submit(
            "web-save",
            lambda: store_page(self.path, data, fields, ttl),
            lambda rid: self.statusBar().showMessage(
                f"本地网页记录 #{rid} 已保存", 6000
            ),
            local=True,
        )

    def bit_diagnostics(self):
        """Check just the configured loopback service. No credential or port discovery."""
        client = self.local()

        def check():
            from pathlib import Path
            from datetime import datetime

            lines = ["聚财MAX-MT · 比特浏览器连接诊断", stamp()]
            try:
                local = safe_url(client.opts["base_url"], True)
                lines.append("本机端口 " + str(urlsplit(local).port or "默认"))
                lines.append(
                    "API 密钥 " + ("已设置" if client.opts.get("api_key") else "未设置")
                )
                for path, payload in [
                    ("/health", {}),
                    ("/browser/list", dict(page=0, pageSize=1)),
                ]:
                    try:
                        client.call(path, payload)
                        result = "成功"
                    except requests.Timeout:
                        result = "连接超时"
                    except requests.ConnectionError:
                        result = "无法连接，请启动比特并核对本机端口"
                    except PortError as e:
                        result = (
                            "请核对密钥或接口权限"
                            if re.search("401|403", str(e))
                            else str(e)
                        )
                    except Exception as e:
                        result = type(e).__name__
                    lines.append(path + "  " + result)
            except PortError as e:
                lines.append(str(e))
            folder = self.root / "logs"
            folder.mkdir(exist_ok=True)
            target = folder / "bitbrowser_api_diag.log"
            target.write_text("\n".join(lines), encoding="utf-8-sig")
            return "\n".join(lines + [str(target)])

        self.submit(
            "bit-diagnostic",
            check,
            lambda text: self.display_text("比特浏览器诊断", text),
        )
