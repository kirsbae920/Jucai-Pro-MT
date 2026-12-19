"""Public-web corroboration for explicitly identified business entities.

Only business records with an explicit organization/company field are searched.
Person records are deliberately excluded. Search-engine snippets and fetched
public-page metadata are evidence leads, not proof of identity or legal status.
"""
from __future__ import annotations
import csv, html, ipaddress, json, re, socket, sqlite3, threading, time
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlparse, unquote
import requests
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Alignment

BUSINESS_KEYS = {"company", "company_name", "business_name", "企业名称", "公司名称", "企业", "公司", "organization", "organisation", "legal_name"}
PHONE_KEYS = {"phone", "phone_number", "mobile", "mobile_phone", "telephone", "tel", "号码", "电话号码", "手机号", "电话"}
UA = "JuCaiPro-MT/2.0 (public-web verification; contact: configured-in-app)"

class _SearchParser(HTMLParser):
    def __init__(self):
        super().__init__(); self.items=[]; self.current=None; self.capture=None
    def handle_starttag(self, tag, attrs):
        a=dict(attrs)
        if tag == 'a' and ('result__a' in a.get('class','') or 'result-link' in a.get('class','')):
            self.current={'title':'','url':a.get('href',''),'snippet':''}; self.items.append(self.current); self.capture='title'
        elif self.current and tag in ('a','div','td') and ('result__snippet' in a.get('class','') or 'result-snippet' in a.get('class','')):
            self.capture='snippet'
    def handle_endtag(self, tag):
        if tag == 'a' and self.capture == 'title': self.capture=None
        if tag in ('div','td') and self.capture == 'snippet': self.capture=None
    def handle_data(self, data):
        if self.current and self.capture in ('title','snippet'):
            self.current[self.capture] += data

class _BingParser(HTMLParser):
    def __init__(self):
        super().__init__(); self.items=[]; self.current=None; self.capture=None
    def handle_starttag(self, tag, attrs):
        a=dict(attrs); cls=a.get('class','')
        if tag=='li' and 'b_algo' in cls:
            self.current={'title':'','url':'','snippet':'','provider':'Bing'}; self.items.append(self.current)
        elif self.current and tag=='a' and not self.current['url']:
            href=a.get('href','')
            if href.startswith(('http://','https://')):
                self.current['url']=href; self.capture='title'
        elif self.current and tag=='p': self.capture='snippet'
    def handle_endtag(self, tag):
        if tag=='li': self.current=None; self.capture=None
        elif tag=='a' and self.capture=='title': self.capture=None
        elif tag=='p' and self.capture=='snippet': self.capture=None
    def handle_data(self, data):
        if self.current and self.capture in ('title','snippet'):
            self.current[self.capture] += data

class _MetaParser(HTMLParser):
    def __init__(self): super().__init__(); self.title=False; self.data={'title':'','description':''}
    def handle_starttag(self, tag, attrs):
        a=dict(attrs)
        if tag=='title': self.title=True
        if tag=='meta' and a.get('name','').lower() in ('description','og:description'):
            self.data['description'] = a.get('content','')[:1000]
        if tag=='meta' and a.get('property','').lower()=='og:title' and not self.data['title']:
            self.data['title']=a.get('content','')[:300]
    def handle_endtag(self, tag):
        if tag=='title': self.title=False
    def handle_data(self, data):
        if self.title: self.data['title'] += data

def _public_url(url):
    try:
        p=urlparse(url)
        if p.scheme not in ('http','https') or not p.hostname or p.username or p.password: return False
        host=p.hostname.lower()
        if host in ('localhost','localhost.localdomain') or host.endswith(('.local','.internal')): return False
        try: ips=[ipaddress.ip_address(host.strip('[]'))]
        except ValueError: ips=[ipaddress.ip_address(x[4][0]) for x in socket.getaddrinfo(host,p.port or (443 if p.scheme=='https' else 80),type=socket.SOCK_STREAM)]
        return all(x.is_global for x in ips)
    except Exception: return False

def search_public_web(query, *, timeout=12, max_results=5, session=None):
    session=session or requests.Session(); errors=[]
    engines=[('DuckDuckGo','https://html.duckduckgo.com/html/',_SearchParser,{'q':query}),
             ('Bing','https://www.bing.com/search',_BingParser,{'q':query})]
    for provider, endpoint, parser_type, params in engines:
        try:
            r=session.get(endpoint,params=params,headers={'User-Agent':UA,'Accept':'text/html'},timeout=timeout)
            r.raise_for_status(); parser=parser_type(); parser.feed(r.text[:2_000_000])
            out=[]; seen=set()
            for item in parser.items:
                url=html.unescape(item['url']).strip()
                if url.startswith('//'): url='https:'+url
                if not _public_url(url) or url in seen: continue
                seen.add(url); out.append({'provider':provider,'title':re.sub(r'\s+',' ',html.unescape(item['title'])).strip()[:300], 'url':url, 'snippet':re.sub(r'\s+',' ',html.unescape(item['snippet'])).strip()[:1000]})
                if len(out)>=max_results: break
            if out: return out
            errors.append(provider+':未返回可用结果')
        except Exception as exc:
            errors.append(provider+':'+type(exc).__name__)
    if errors: raise RuntimeError('；'.join(errors))
    return []

def fetch_public_page(url, *, timeout=10, session=None):
    if not _public_url(url): raise ValueError('非公开或不允许访问的 URL')
    session=session or requests.Session()
    r=session.get(url,headers={'User-Agent':UA,'Accept':'text/html,application/xhtml+xml'},timeout=timeout,allow_redirects=False,stream=True)
    try:
        if 300 <= r.status_code < 400:
            return {'final_url':r.headers.get('Location',r.url),'http_status':r.status_code,'title':'','description':'','content_type':'redirect-not-followed'}
        r.raise_for_status()
        ctype=r.headers.get('Content-Type','').lower()
        if 'html' not in ctype: return {'final_url':r.url,'http_status':r.status_code,'title':'','description':'','content_type':ctype}
        chunks=[]; size=0
        for chunk in r.iter_content(65536):
            size+=len(chunk); chunks.append(chunk)
            if size>=1_000_000: break
        parser=_MetaParser(); parser.feed(b''.join(chunks).decode(r.encoding or 'utf-8',errors='replace'))
        return {'final_url':r.url,'http_status':r.status_code,'title':re.sub(r'\s+',' ',parser.data['title']).strip()[:300], 'description':parser.data['description'][:1000], 'content_type':ctype}
    finally:
        r.close()

def _company(payload, fallback_name=''):
    try: data=json.loads(payload or '{}')
    except (ValueError,TypeError): data={}
    if not isinstance(data,dict): return ''
    for k,v in data.items():
        if str(k).casefold().strip() in BUSINESS_KEYS and v is not None and str(v).strip(): return str(v).strip()[:200]
    return ''

def ensure_schema(c):
    c.execute('''CREATE TABLE IF NOT EXISTS mt_web_verification(
      run_id INTEGER NOT NULL, contact_id INTEGER NOT NULL, entity_name TEXT NOT NULL,
      status TEXT NOT NULL, results_json TEXT NOT NULL, checked_at TEXT NOT NULL,
      PRIMARY KEY(run_id,contact_id))''')

def _eligible_rows(c, run_id, max_records, field, extract, stop):
    """Apply the quota only to matched, confirmed records with usable input."""
    limit = max(0, int(max_records))
    if not limit:
        return []
    rows = c.execute(f"""SELECT c.id,c.{field},c.raw_payload FROM mt_matches m
        JOIN contacts c ON c.id=m.id
        WHERE m.run=? AND m.status=1 AND c.consent=1 AND c.consent_status='confirmed'
        ORDER BY m.id""", (run_id,))
    selected = []
    for contact_id, fallback, payload in rows:
        if stop.is_set():
            break
        value = extract(payload, fallback)
        if value:
            selected.append((contact_id, value))
            if len(selected) >= limit:
                break
    return selected


def verify_run(db_path, run_id, *, stop=None, max_records=100, timeout=12, progress=None, searcher=None, fetcher=None):
    stop=stop or threading.Event(); searcher=searcher or search_public_web; fetcher=fetcher or fetch_public_page
    c=sqlite3.connect(str(db_path),timeout=20); c.row_factory=sqlite3.Row
    try:
        ensure_schema(c)
        rows = _eligible_rows(c, run_id, min(int(max_records), 1000), "name", _company, stop)
        checked=0
        for contact_id, company in rows:
            if stop.is_set(): break
            evidence=[]; status='未找到公开网页证据'
            try:
                hits=searcher('"'+company.replace('"','')+'" company official website',timeout=timeout,max_results=5)
                for hit in hits[:5]:
                    if stop.is_set(): break
                    item=dict(hit)
                    try: item['page']=fetcher(item['url'],timeout=min(timeout,10))
                    except Exception as exc: item['page_error']=type(exc).__name__+': '+str(exc)[:160]
                    evidence.append(item)
                    time.sleep(0.25)
                if evidence:
                    status='找到公开网页线索（需人工判断）'
                    titles=' '.join((x.get('title','')+' '+x.get('snippet','')+' '+x.get('page',{}).get('title','')+' '+x.get('page',{}).get('description','')) for x in evidence).casefold()
                    if company.casefold() in titles: status='网页内容包含企业名称（非官方身份认证）'
            except Exception as exc:
                status='联网查询失败：'+type(exc).__name__
                evidence=[{'error':str(exc)[:300]}]
            c.execute('''INSERT OR REPLACE INTO mt_web_verification VALUES(?,?,?,?,?,?)''',
                (run_id,contact_id,company,status,json.dumps(evidence,ensure_ascii=False),datetime.now(timezone.utc).isoformat(timespec='seconds')))
            checked+=1
            if progress: progress(checked,len(rows))
            c.commit()
        return {'checked':checked,'eligible':len(rows)}
    finally: c.close()


def _phone(payload, fallback=""):
    """Return a phone explicitly present in the record; never infer a number."""
    try:
        data = json.loads(payload or "{}")
    except (ValueError, TypeError):
        data = {}
    if isinstance(data, dict):
        for key, value in data.items():
            if str(key).casefold().strip() in PHONE_KEYS and value is not None and str(value).strip():
                return str(value).strip()[:80]
    return str(fallback or "").strip()[:80]


def verify_phone_run(db_path, run_id, *, stop=None, max_records=10000, timeout=12, progress=None, searcher=None, fetcher=None):
    """Check each matched phone against public web pages, without identity inference.

    A public search hit is only a public-footprint clue. It cannot prove subscriber
    identity, ownership, current assignment, or whether a line is reachable.
    """
    stop = stop or threading.Event()
    searcher = searcher or search_public_web
    fetcher = fetcher or fetch_public_page
    c = sqlite3.connect(str(db_path), timeout=20)
    c.row_factory = sqlite3.Row
    try:
        c.execute("""CREATE TABLE IF NOT EXISTS mt_phone_web_verification(
          run_id INTEGER NOT NULL, contact_id INTEGER NOT NULL, phone TEXT NOT NULL,
          status TEXT NOT NULL, results_json TEXT NOT NULL, checked_at TEXT NOT NULL,
          PRIMARY KEY(run_id,contact_id))""")
        rows = _eligible_rows(c, run_id, max_records, "phone", _phone, stop)
        total = len(rows)
        checked = 0
        for contact_id, phone in rows:
            if stop.is_set():
                break
            digits = re.sub(r"\D", "", phone)
            evidence = []
            if not 7 <= len(digits) <= 15:
                status = "号码格式不符合公开查询条件"
            else:
                try:
                    # Exact-number-only search: do not append names or identify people.
                    hits = searcher('"' + digits + '"', timeout=timeout, max_results=5)
                    for hit in hits[:5]:
                        if stop.is_set():
                            break
                        item = dict(hit)
                        try:
                            item["page"] = fetcher(item["url"], timeout=min(timeout, 10))
                        except Exception as exc:
                            item["page_error"] = type(exc).__name__ + ": " + str(exc)[:160]
                        evidence.append(item)
                        time.sleep(0.2)
                    status = ("找到公开网页号码线索（不代表号码持有人或有效性已确认）"
                              if evidence else "未找到公开网页号码线索")
                except Exception as exc:
                    status = "联网查询失败：" + type(exc).__name__
                    evidence = [{"error": str(exc)[:300]}]
            c.execute("""INSERT OR REPLACE INTO mt_phone_web_verification
              VALUES(?,?,?,?,?,?)""", (run_id, contact_id, phone, status,
              json.dumps(evidence, ensure_ascii=False),
              datetime.now(timezone.utc).isoformat(timespec="seconds")))
            checked += 1
            if progress:
                progress(checked, total)
            c.commit()
        return {"checked": checked, "eligible": total}
    finally:
        c.close()

def export_web_audit_pair(db_path, out_dir, run_id, stem):
    out=Path(out_dir); out.mkdir(parents=True,exist_ok=True)
    c=sqlite3.connect(str(db_path))
    business=c.execute('SELECT entity_name,status,checked_at,results_json FROM mt_web_verification WHERE run_id=? ORDER BY entity_name',(run_id,)).fetchall()
    try:
        phones=c.execute('SELECT phone,status,checked_at,results_json FROM mt_phone_web_verification WHERE run_id=? ORDER BY contact_id',(run_id,)).fetchall()
    except sqlite3.OperationalError:
        phones=[]
    c.close()
    headers=['核对类型','企业/号码','联网核对状态','核对时间','搜索引擎','来源标题','来源网址','搜索摘要','网页标题','网页描述','访问备注']
    xlsx=out/(stem+'_联网核对明细.xlsx'); csvp=out/(stem+'_联网核对明细.csv')
    flat=[]
    for kind, rows in [('企业/机构',business),('电话号码公开网页线索',phones)]:
        for name,status,ts,blob in rows:
            try: items=json.loads(blob or '[]')
            except ValueError: items=[]
            if not items: flat.append([kind,name,status,ts,'','','','','','','']); continue
            for item in items:
                page=item.get('page',{})
                flat.append([kind,name,status,ts,item.get('provider',''),item.get('title',''),item.get('url',''),item.get('snippet',''),page.get('title',''),page.get('description',''),item.get('page_error',item.get('error',''))])
    with csvp.open('w',encoding='utf-8-sig',newline='') as f:
        w=csv.writer(f); w.writerow(headers); w.writerows(flat)
    wb=Workbook(); ws=wb.active; ws.title='联网核对明细'; ws.append(headers)
    for cell in ws[1]: cell.font=Font(bold=True,color='FFFFFF'); cell.fill=PatternFill('solid',fgColor='18344F'); cell.alignment=Alignment(wrap_text=True)
    for row in flat: ws.append(row)
    ws.freeze_panes='A2'; ws.auto_filter.ref=ws.dimensions
    for col,width in {'A':22,'B':28,'C':48,'D':26,'E':16,'F':36,'G':60,'H':60,'I':36,'J':60,'K':36}.items(): ws.column_dimensions[col].width=width
    wb.save(xlsx)
    return {'count':len(flat),'business_count':len(business),'phone_count':len(phones),'xlsx':str(xlsx),'csv':str(csvp)}
