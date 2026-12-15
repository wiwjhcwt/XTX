"""Loopback web interface; all progress comes from the running Agent."""
from __future__ import annotations

import argparse
import datetime as dt
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import secrets
import threading
import webbrowser

from agent import Agent, CASES
from docx_input import MAX_FILES, MAX_FILE_BYTES, MAX_UPLOAD_BYTES, ROLE_LABELS, classify_word, parse_uploads, read_uploads
from mysql_store import ReviewStore, normalize_project_id
from knowledge_store import KnowledgeStore
from review_api import ReviewAPI

PAGE = """<!doctype html>
<html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>毕设智能审阅 Agent · 本地演示</title>
<style>
body{font:16px/1.6 'Microsoft YaHei',sans-serif;background:#f0f4f8;color:#16304a;margin:0}main{max-width:1200px;margin:28px auto;padding:0 24px}h1{font-size:28px;margin-bottom:6px}.muted{color:#536779}section{background:white;border:1px solid #dce5ed;border-radius:12px;padding:20px;margin:18px 0}button,a.download{background:#155ca8;color:white;border:0;border-radius:7px;padding:12px 20px;font:inherit;cursor:pointer}button:disabled{background:#738aa2;cursor:wait}input{padding:9px;border:1px solid #9db0c1;border-radius:5px;font:inherit}pre{white-space:pre-wrap;overflow-wrap:anywhere;font:14px/1.7 Consolas,'Microsoft YaHei',monospace}#trace{max-height:520px;overflow:auto}details{margin:8px 0;padding:10px;background:#f3f7fb;border-radius:6px}summary{cursor:pointer}.grid{display:grid;grid-template-columns:1fr 1fr;gap:18px}.status{font-weight:bold;color:#155ca8}a{color:#155ca8}a.download{display:inline-block;text-decoration:none;margin-right:8px}#error{color:#b52323}footer{margin:20px 0;color:#536779}@media(max-width:850px){.grid{display:block}}
</style><main>
<h1>毕设智能审阅 Agent</h1><div class="muted">真实本地模型 · 自主工具调用 · 证据可追溯</div>
<section><label>材料来源 <select id="source"><option value="txt">内置 TXT 案例</option><option value="docx">上传 DOCX</option></select></label>
<div id="built-in"><label>模拟案例 <select id="case">__CASES__</select></label></div>
<fieldset id="uploads" hidden><legend>上传 Word 材料</legend>
<label>选择 DOCX 文件 <input type="file" id="files" accept=".docx" multiple></label>
<p id="classification-status" role="status">可选择一份或多份材料，每份最多 2 MB。</p>
<div id="classification"></div>
<small>识别结果仅供参考，可逐份修正。原文件仅发送至本机。</small></fieldset>
<div><label>项目编号 <input id="project" type="text" maxlength="48" placeholder="例如 DEMO-SE-01" autocomplete="off"></label>
<small>填写同一编号可对比上次审阅。留空时不关联历史。</small></div>
<label>审阅日期 <input id="date" type="date" value="__DATE__"></label> <button id="start">开始真实审阅</button>
<p id="status" class="status" role="status">尚未运行。点击后才会调用本机 LM Studio。</p><p id="error" role="alert"></p>
<small>报告仅供人工复核。推理期间请保持本机 LM Studio 运行。</small></section>
<div class="grid"><section><h2>实际执行轨迹</h2><div id="trace">等待启动</div></section><section><h2>生成的中文报告</h2><div id="downloads" hidden><a class="download" href="/report" download="审阅报告.md">下载报告</a><a href="/trace" download="trace.jsonl">下载完整轨迹</a></div><pre id="report">完成后显示真实报告。</pre></section></div>
<footer>支持内置 UTF-8 TXT 材料和本机上传的 DOCX 正文及表格。</footer></main>
<script>
const token='__TOKEN__';let count=-1;let submitting=false;let polling=false;
const source=document.getElementById('source');
const picker=document.getElementById('files');
const roles=__ROLE_LABELS__;
let selection=0, classified=[], running=false;
const canStart=()=>{document.getElementById('start').disabled=running||submitting||(source.value==='docx'&&!classified.length);};
source.onchange=()=>{const word=source.value==='docx';document.getElementById('uploads').hidden=!word;document.getElementById('built-in').hidden=word;canStart();};
function encodeFile(file){return new Promise((resolve,reject)=>{const reader=new FileReader();reader.onerror=()=>reject(Error('读取所选文件失败。'));reader.onload=()=>resolve({name:file.name,content:reader.result.split(',',2)[1]});reader.readAsDataURL(file);});}
async function post(endpoint,body){
 const response=await fetch(endpoint,{method:'POST',headers:{'Content-Type':'application/json','X-Agent-Token':token},body:JSON.stringify(body)});
 const result=await response.json();if(!response.ok)throw Error(result.error);return result;
}
picker.onchange=async()=>{
 const request=++selection, files=[...picker.files], status=document.getElementById('classification-status');
 const results=document.getElementById('classification');classified=[];results.replaceChildren();canStart();
 if(!files.length){status.textContent='请选择 DOCX 文件。';return;}
 status.textContent='正在识别材料类型…';
 try{
  if(files.length>__MAX_FILES__)throw Error('一次最多选择 __MAX_FILES__ 份 DOCX。');
  for(const file of files){
   if(!file.name.toLowerCase().endsWith('.docx'))throw Error(file.name+' 不是 DOCX 文件。');
   if(file.size<1||file.size>__MAX_FILE__)throw Error(file.name+' 的大小须在 2 MB 以内。');
  }
  const payload=await Promise.all(files.map(encodeFile));
  if(request!==selection)return;
  const {documents}=await post('/classify-docx',{files:payload});
  if(request!==selection)return;
  classified=documents.map((doc,i)=>{
   const row=document.createElement('p'), label=document.createElement('label'), select=document.createElement('select'), note=document.createElement('small');
   label.textContent=`${i+1}. ${doc.name} `;
   for(const [value,title] of Object.entries(roles))select.add(new Option(title,value));
   select.value=doc.role; note.textContent=' '+doc.reason;
   label.append(select);row.append(label,note);results.append(row);
   return {file:payload[i],select};
  });
  status.textContent='请核对识别结果。只有部分材料也可以开始审阅。';
 }catch(e){if(request===selection)status.textContent=e.message;}
 finally{if(request===selection)canStart();}
};
const labels={started:'开始任务',model_request:'模型正在推理',model_response:'模型返回',protocol_adapter:'转换模型工具指令',tool_call:'执行工具',tool_result:'工具返回',completed:'本地报告已生成',database_saved:'MySQL 记录已保存',database_failed:'MySQL 保存未完成',failed:'执行失败'};
async function refresh(){if(submitting||polling)return;polling=true;try{const r=await fetch('/status');if(!r.ok)throw Error('状态请求失败');const s=await r.json();if(submitting)return;
 running=s.running;canStart();
 const outcome=s.database_status==='saved'?'本地报告已生成，MySQL 记录已保存。':'本地报告已生成，MySQL 保存未完成。';
 document.getElementById('status').textContent=s.running?(s.database_status==='saving'?'报告已生成，正在写入 MySQL…':'正在调用本机模型并执行工具，请等待…'):(s.done?outcome:'就绪，可开始审阅。');
 if(s.error)document.getElementById('error').textContent=s.error;
 if(s.events.length!==count){count=s.events.length;const trace=document.getElementById('trace');trace.replaceChildren();
 for(const e of s.events){const d=document.createElement('details');const h=document.createElement('summary');h.textContent=e.time.slice(11,19)+' '+(labels[e.kind]||e.kind)+(e.name?' · '+e.name:'')+(e.step?'（第'+e.step+'轮）':'');const p=document.createElement('pre');p.textContent=JSON.stringify(e,null,2);d.append(h,p);trace.append(d)}trace.scrollTop=trace.scrollHeight;}
 if(s.done){document.getElementById('downloads').hidden=false;document.getElementById('report').textContent=s.report;}
}catch(e){document.getElementById('error').textContent='无法连接本地页面服务：'+e.message}finally{polling=false}}
document.getElementById('start').onclick=async()=>{
 submitting=true;canStart();document.getElementById('error').textContent='';
 try{const body={review_date:document.getElementById('date').value,case_id:document.getElementById('case').value,project_id:document.getElementById('project').value.trim()};
 let endpoint='/start';
 if(source.value==='docx'){
  endpoint='/start-docx';body.files=classified.map(({file,select})=>({...file,role:select.value}));
 }
 await post(endpoint,body);running=true;
 document.getElementById('downloads').hidden=true;document.getElementById('report').textContent='审阅进行中…';count=-1;
 }catch(e){document.getElementById('error').textContent=e.message;}
 finally{submitting=false;canStart();await refresh();}
};
setInterval(refresh,1200);refresh();
</script></html>"""


class ReviewService:
    def __init__(self, agent_factory=Agent, record_store=None):
        self.lock = threading.Lock()
        self.model_lock = threading.Lock()
        self.agent_factory = agent_factory
        self.events = []
        self.running = False
        self.error = ""
        self.report = ""
        self.run_dir = None
        self.database_status = "not_started"
        self.record_store = record_store if record_store is not None else ReviewStore()
        self.token = secrets.token_urlsafe(32)

    def start(self, date, case_id="lost-found", word_documents=None, project_id=None):
        dt.date.fromisoformat(date)
        project_id = normalize_project_id(project_id)
        if not isinstance(case_id, str) or case_id not in CASES:
            raise ValueError("请选择页面列出的模拟案例。")
        with self.lock:
            if self.running:
                raise RuntimeError("已有审阅任务正在运行。")
            self.running, self.error, self.report, self.run_dir = True, "", "", None
            self.database_status = "not_started"
            self.events = []
        threading.Thread(target=self.work, args=(date, case_id, word_documents, project_id), daemon=True).start()

    def execute_review(self, date, case_id, word_documents, project_id, *, emit=None, run_id=None,
                       on_start=None, on_report=None):
        """One shared model slot for browser and API submissions."""
        with self.model_lock:
            if on_start:
                on_start()
            options = {"word_documents": word_documents} if word_documents is not None else {}
            if isinstance(self.record_store, ReviewStore):
                options["knowledge"] = KnowledgeStore(self.record_store)
            if project_id:
                options.update(project_id=project_id, history_store=self.record_store)
            agent = self.agent_factory(emit=emit or (lambda event: None), review_date=date, case_id=case_id, **options)
            directory = agent.run(run_id=run_id) if run_id else agent.run()
            if on_report:
                on_report(directory)
            error = agent.persist_review(self.record_store)
            return directory, error

    def work(self, date, case_id, word_documents, project_id=None):
        try:
            def emit(event):
                with self.lock:
                    self.events.append(event)
            def on_report(directory):
                report = (directory / "report.md").read_text(encoding="utf-8")
                with self.lock:
                    self.report, self.run_dir = report, directory
                    self.database_status = "saving"
            directory, error = self.execute_review(date, case_id, word_documents, project_id, emit=emit, on_report=on_report)
            with self.lock:
                self.database_status = "failed" if error else "saved"
                if error:
                    self.error = f"审阅编号 {directory.name} 的 MySQL 保存未完成：{error} 本地报告仍可下载。"
        except Exception as exc:
            with self.lock:
                self.error = str(exc)
                if self.database_status == "saving":
                    self.database_status = "failed"
        finally:
            with self.lock:
                self.running = False

    def snapshot(self):
        with self.lock:
            return {"running": self.running, "done": bool(self.report), "error": self.error,
                    "events": list(self.events), "report": self.report, "database_status": self.database_status,
                    "review_id": self.run_dir.name if self.run_dir else None}


def make_server(port=8765, service=None, api=None):
    service = service or ReviewService()
    api = api if api is not None else ReviewAPI(service)
    allowed_hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def send(self, code, data, content_type="application/json; charset=utf-8", *, headers=None):
            raw = data.encode("utf-8") if isinstance(data, str) else json.dumps(data, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(raw)

        def trusted_host(self):
            # Avoid DNS rebinding; no CORS headers are provided.
            actual = self.server.server_port
            return self.headers.get("Host") in allowed_hosts | {f"127.0.0.1:{actual}", f"localhost:{actual}"}

        def do_GET(self):
            if self.path.split("?", 1)[0].startswith("/api/"):
                return api.handle(self, "GET")
            if not self.trusted_host():
                return self.send(403, {"error": "不允许的Host"})
            if self.path == "/":
                options = "".join(f'<option value="{escape(key)}">{escape(label)}</option>' for key, (label, _) in CASES.items())
                page = (PAGE.replace("__TOKEN__", service.token).replace("__DATE__", dt.date.today().isoformat())
                        .replace("__CASES__", options).replace("__MAX_FILE__", str(MAX_FILE_BYTES))
                        .replace("__MAX_FILES__", str(MAX_FILES)).replace("__ROLE_LABELS__", json.dumps(ROLE_LABELS, ensure_ascii=False)))
                return self.send(200, page, "text/html; charset=utf-8")
            if self.path == "/status":
                return self.send(200, service.snapshot())
            if self.path == "/report":
                report = service.snapshot()["report"]
                return self.send(200 if report else 404, report or "尚未生成报告", "text/plain; charset=utf-8")
            if self.path == "/trace":
                data = "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in service.snapshot()["events"])
                return self.send(200, data, "application/x-ndjson; charset=utf-8")
            return self.send(404, {"error": "未找到"})

        def do_POST(self):
            if self.path.split("?", 1)[0].startswith("/api/"):
                return api.handle(self, "POST")
            if not self.trusted_host() or self.headers.get("X-Agent-Token") != service.token:
                return self.send(403, {"error": "无效的本地操作令牌，请从本机首页操作。"})
            origin = self.headers.get("Origin")
            if origin and origin not in {f"http://127.0.0.1:{self.server.server_port}", f"http://localhost:{self.server.server_port}"}:
                return self.send(403, {"error": "不允许的来源"})
            if self.path not in {"/start", "/start-docx", "/classify-docx"}:
                return self.send(404, {"error": "未找到"})
            try:
                size = int(self.headers.get("Content-Length", "0"))
                word_upload = self.path != "/start"
                limit = MAX_UPLOAD_BYTES if word_upload else 1000
                if not 0 < size <= limit:
                    return self.send(413, {"error": "请求大小无效，DOCX 每份最多 2 MB。"})
                self.connection.settimeout(12)
                body = json.loads(self.rfile.read(size))
                if not isinstance(body, dict):
                    raise ValueError("请求格式无效。")
                if self.path == "/classify-docx":
                    results = []
                    for document in read_uploads(body.get("files")):
                        role, reason = classify_word(document)
                        results.append({"name": document.name, "role": role, "reason": reason})
                    return self.send(200, {"documents": results})
                if word_upload:
                    dt.date.fromisoformat(body["review_date"])
                    service.start(body["review_date"], word_documents=parse_uploads(body.get("files")), project_id=body.get("project_id"))
                else:
                    service.start(body["review_date"], body.get("case_id", "lost-found"), project_id=body.get("project_id"))
                return self.send(202, {"started": True})
            except RuntimeError as exc:
                return self.send(409, {"error": str(exc)})
            except (ValueError, KeyError, TypeError) as exc:
                return self.send(400, {"error": str(exc)})
            except TimeoutError:
                return self.send(408, {"error": "读取上传超时，请重试。"})

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    try:
        server = make_server(args.port)
    except OSError as exc:
        raise SystemExit(f"页面服务启动失败：{exc}。可用 --port 8766 更换端口。")
    url = f"http://127.0.0.1:{server.server_port}"
    print(f"本地演示页面：{url}\n保持本窗口和LM Studio运行。按Ctrl+C停止。", flush=True)
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("页面服务已停止。")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
