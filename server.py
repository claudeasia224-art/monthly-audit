import http.server
import socketserver
import json
import os
import sys
import re
import urllib.parse
import gzip
import io
import time
import threading
import webbrowser
import requests
from collections import defaultdict

# ── PyInstaller bundle detection ─────────────────────────────────────────────
# When packaged as a .exe, sys.frozen is True and sys._MEIPASS points to the
# temporary folder where bundled assets are extracted.
# ASSETS_DIR  = where index.html / favicon.svg / ai_engine.js live (bundled)
# WORK_DIR    = where data.json / budgets.json / resources/ live (user's folder)

if getattr(sys, 'frozen', False):
    ASSETS_DIR = sys._MEIPASS
    WORK_DIR   = os.path.dirname(sys.executable)  # folder containing the .exe
else:
    ASSETS_DIR = os.path.dirname(os.path.abspath(__file__))
    WORK_DIR   = os.path.dirname(os.path.abspath(__file__))

# ── Import parse/analytics as modules (no subprocess needed) ─────────────────
if getattr(sys, 'frozen', False):
    import importlib.util, types
    # When frozen, parse_mpesa & analytics are bundled as .pyc inside the exe.
    # PyInstaller adds the bundle root to sys.path so direct import works.
    import parse_mpesa
    import analytics as analytics_mod
else:
    import parse_mpesa
    import analytics as analytics_mod

# ── Work-dir awareness for parse & analytics ──────────────────────────────────
parse_mpesa.set_work_dir(WORK_DIR)

def run_parse():
    parse_mpesa.main(work_dir=WORK_DIR)

def run_analytics():
    analytics_mod.main(work_dir=WORK_DIR)

# ── Periodic cleanup of app-generated litter ──────────────────────────────────
# Deliberately narrow scope: only files THIS app creates as transient byproducts
# (orphaned atomic-write temp files, growing corrupted-data backups). Never
# touches data.json, budgets.json, analytics.json, resources/*.pdf, or
# resources/passwords.json — those are hard-excluded by construction below
# (the glob patterns can only ever match data_tmp_*.json / *.bak).
_PROTECTED_NAMES = {'data.json', 'budgets.json', 'analytics.json'}

def cleanup_workdir(work_dir: str) -> dict:
    import glob as _glob
    now = time.time()
    removed = {'temp_files': [], 'backups': []}

    # Orphaned atomic-write temp files older than 1 hour. Normal ones are
    # replaced within milliseconds by _atomic_write_json; anything still
    # sitting around this long is a leftover from an interrupted write.
    for path in _glob.glob(os.path.join(work_dir, 'data_tmp_*.json')):
        name = os.path.basename(path)
        if name in _PROTECTED_NAMES:
            continue
        try:
            age = now - os.path.getmtime(path)
            if age > 3600:
                os.unlink(path)
                removed['temp_files'].append(name)
        except OSError:
            pass

    # *.bak backups (e.g. data.json.bak written when a corrupted data.json is
    # detected) older than 30 days — but always keep the single most recent one
    # regardless of age, in case it's the only recovery point available.
    bak_paths = [p for p in _glob.glob(os.path.join(work_dir, '*.bak'))
                 if os.path.basename(p) not in _PROTECTED_NAMES]
    bak_paths.sort(key=lambda p: os.path.getmtime(p), reverse=True)
    for path in bak_paths[1:]:  # skip the newest
        name = os.path.basename(path)
        try:
            age = now - os.path.getmtime(path)
            if age > 30 * 86400:
                os.unlink(path)
                removed['backups'].append(name)
        except OSError:
            pass

    if removed['temp_files'] or removed['backups']:
        print(f"[CLEANUP] Removed {len(removed['temp_files'])} orphaned temp file(s), "
              f"{len(removed['backups'])} old backup(s): "
              f"{removed['temp_files'] + removed['backups']}")
    return removed

# ── AI financial-advisor context ──────────────────────────────────────────────
ADVISOR_SYSTEM = (
    "You are a sharp, candid personal financial advisor for a Kenyan user whose "
    "money runs through M-PESA (currency is KES). You are given the user's own "
    "computed spending analytics below. Advise based on the actual TRENDS in that "
    "data, not generic tips. Be specific and numeric — cite exact KES figures and "
    "month-over-month changes. Prioritise: (1) what changed and why it matters, "
    "(2) the 2-3 highest-impact actions, each with a concrete KES target, (3) risks "
    "or leaks (fees, Fuliza/overdraft reliance, categories drifting over budget). "
    "Be direct about overspending; do not flatter. Keep it scannable."
)

def build_advisor_context() -> str:
    """Assemble a compact JSON-ish trend context from analytics.json + budgets.json
    to ground the AI advisor in the user's real numbers (kept small on purpose)."""
    import json as _json
    ctx = {}
    try:
        with open(os.path.join(WORK_DIR, 'analytics.json'), 'r', encoding='utf-8') as f:
            a = _json.load(f)
        latest = a.get('latest_month')
        monthly = a.get('monthly', {})
        # last up to 6 months of in/out/net + top categories
        months = sorted(monthly.keys())[-6:]
        ctx['recent_months'] = {
            m: {
                'in': monthly[m].get('in'), 'out': monthly[m].get('out'),
                'net': monthly[m].get('net'),
                'top_spend': dict(list((monthly[m].get('categories_out') or {}).items())[:6]),
            } for m in months
        }
        ctx['latest_month'] = latest
        # most recent month-over-month category deltas
        mom = a.get('mom_pairs', [])
        if mom:
            last = mom[-1]
            ctx['latest_mom'] = {
                'prev_month': last.get('prev_month'), 'curr_month': last.get('curr_month'),
                'out_delta': last.get('out_delta'), 'in_delta': last.get('in_delta'),
                'net_delta': last.get('net_delta'),
                'category_changes': {
                    k: {'prev': v.get('prev'), 'curr': v.get('curr'), 'delta': v.get('delta')}
                    for k, v in list((last.get('categories') or {}).items())[:10]
                },
            }
        if latest:
            ctx['recommendations'] = (a.get('per_month_recs', {}) or {}).get(latest, [])
            ctx['improvement_plan'] = (a.get('per_month_plans', {}) or {}).get(latest, [])
    except Exception:
        pass
    try:
        with open(os.path.join(WORK_DIR, 'budgets.json'), 'r', encoding='utf-8') as f:
            b = _json.load(f)
        ctx['budget_allocations'] = b.get('categories', {})
        ctx['monthly_income_config'] = b.get('monthly_income', 0)
    except Exception:
        pass
    return "\n\nUSER FINANCIAL DATA (their real computed analytics):\n" + _json.dumps(ctx, ensure_ascii=False)

# ── .env loader ───────────────────────────────────────────────────────────────
def load_env():
    # Try the work dir first, then the assets dir (for dev mode)
    for base in (WORK_DIR, ASSETS_DIR):
        env_path = os.path.join(base, '.env')
        if os.path.exists(env_path):
            with open(env_path, 'r', encoding='utf-8') as f:
                for line in f:
                    line = line.strip()
                    if line and not line.startswith('#') and '=' in line:
                        key, val = line.split('=', 1)
                        os.environ[key.strip()] = val.strip()
            break

load_env()

# ── Rate limiting ─────────────────────────────────────────────────────────────
_rate_limit_hits: dict = defaultdict(list)
_RATE_WINDOW = 60       # seconds
_RATE_MAX    = 10       # max uploads per window per IP

def _is_rate_limited(client_ip: str) -> bool:
    now = time.monotonic()
    hits = [t for t in _rate_limit_hits[client_ip] if now - t < _RATE_WINDOW]
    _rate_limit_hits[client_ip] = hits
    if len(hits) >= _RATE_MAX:
        return True
    hits.append(now)
    return False

PORT = int(os.environ.get('PORT', 8000))

class CustomHTTPRequestHandler(http.server.SimpleHTTPRequestHandler):
    """
    Serve static assets from ASSETS_DIR (bundled) while reading/writing
    data files (data.json, analytics.json, budgets.json) from WORK_DIR.
    """
    def __init__(self, *args, **kwargs):
        # Serve static files from the assets directory
        super().__init__(*args, directory=ASSETS_DIR, **kwargs)

    def end_headers(self):
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type')
        # No-cache for data files AND the app shell (index.html / ai_engine.js /
        # any served asset). Previously only *.json was no-cached, so browsers
        # served a stale index.html/ai_engine.js after edits until a hard refresh
        # — which made shipped changes appear "missing".
        clean = self.path.split('?', 1)[0]
        if clean.endswith(('.json', '.html', '.js', '.css', '.svg')) or clean == '/':
            self.send_header('Cache-Control', 'no-store, no-cache, must-revalidate')
            self.send_header('Pragma', 'no-cache')
            self.send_header('Expires', '0')
        super().end_headers()

    def do_GET(self):
        clean_path = self.path.split('?', 1)[0]

        # ── Serve data JSON files from WORK_DIR (not the bundled assets dir) ──
        DATA_FILES = ('data.json', 'analytics.json', 'budgets.json')
        if any(clean_path == f'/{f}' for f in DATA_FILES):
            filename = clean_path.lstrip('/')
            filepath = os.path.join(WORK_DIR, filename)
            if os.path.isfile(filepath):
                file_size = os.path.getsize(filepath)
                accept_encoding = self.headers.get('Accept-Encoding', '')
                if file_size > 100_000 and 'gzip' in accept_encoding:
                    try:
                        f = open(filepath, 'rb')
                    except OSError:
                        f = None
                    if f is not None:
                        try:
                            self.send_response(200)
                            self.send_header('Content-Type', 'application/json')
                            self.send_header('Content-Encoding', 'gzip')
                            self.send_header('Connection', 'close')
                            self.end_headers()
                            with f:
                                with gzip.GzipFile(fileobj=self.wfile, mode='wb', compresslevel=6) as gz:
                                    chunk = f.read(65536)
                                    while chunk:
                                        gz.write(chunk)
                                        chunk = f.read(65536)
                        except Exception:
                            pass
                        finally:
                            self.close_connection = True
                        return
                else:
                    try:
                        with open(filepath, 'rb') as f:
                            data = f.read()
                        self.send_response(200)
                        self.send_header('Content-Type', 'application/json')
                        self.send_header('Content-Length', str(len(data)))
                        self.end_headers()
                        self.wfile.write(data)
                    except Exception:
                        pass
                    return

        elif clean_path == '/api/export/csv':
            import csv
            from io import StringIO

            data_path = os.path.join(WORK_DIR, 'data.json')
            try:
                with open(data_path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
            except (OSError, json.JSONDecodeError) as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"error": str(e)}).encode())
                return

            fields = ['date', 'month', 'receipt', 'details', 'counterparty',
                      'category', 'flow', 'amount', 'balance', 'status', 'needs_review']

            buf = StringIO()
            writer = csv.DictWriter(buf, fieldnames=fields, extrasaction='ignore')
            writer.writeheader()
            for txn in data.get('all_transactions', []):
                writer.writerow(txn)

            csv_bytes = buf.getvalue().encode('utf-8-sig')
            self.send_response(200)
            self.send_header('Content-Type', 'text/csv; charset=utf-8')
            self.send_header('Content-Disposition', 'attachment; filename="transactions.csv"')
            self.send_header('Content-Length', str(len(csv_bytes)))
            self.end_headers()
            self.wfile.write(csv_bytes)
            return

        try:
            super().do_GET()
        except ConnectionAbortedError:
            pass

    def do_OPTIONS(self):
        self.send_response(200)
        self.end_headers()

    def do_POST(self):
        if self.path == '/api/chat':
            content_length = int(self.headers.get('Content-Length', 0))
            if content_length == 0:
                self.send_response(400)
                self.end_headers()
                return

            post_data = self.rfile.read(content_length)
            try:
                payload = json.loads(post_data.decode('utf-8'))
            except json.JSONDecodeError:
                self.send_response(400); self.send_header('Content-Type', 'application/json'); self.end_headers()
                self.wfile.write(json.dumps({"error": "Invalid JSON"}).encode()); return

            is_stream = payload.get('stream', False)
            anthropic_key = os.environ.get('ANTHROPIC_API_KEY')

            # ── Preferred path: Claude (Anthropic) ────────────────────────────
            if anthropic_key:
                try:
                    import anthropic
                    client = anthropic.Anthropic(api_key=anthropic_key)
                    msgs = payload.get('messages', [])
                    # Extract the caller's system prompt; drop temperature (Opus 4.8 rejects it).
                    sys_parts = [m.get('content', '') for m in msgs if m.get('role') == 'system']
                    system = "\n\n".join([ADVISOR_SYSTEM] + sys_parts) + build_advisor_context()
                    claude_msgs = [
                        {"role": m["role"], "content": m["content"]}
                        for m in msgs if m.get('role') in ('user', 'assistant') and m.get('content')
                    ]
                    if not claude_msgs:
                        claude_msgs = [{"role": "user", "content": "Analyze my finances."}]
                    # Room for adaptive thinking + answer; stream to avoid timeouts.
                    max_tokens = max(4000, min(int(payload.get('max_tokens', 2000)) * 2, 8000))

                    if is_stream:
                        self.send_response(200)
                        self.send_header('Content-Type', 'text/event-stream')
                        self.send_header('Cache-Control', 'no-cache')
                        self.send_header('Connection', 'keep-alive')
                        self.end_headers()
                        with client.messages.stream(
                            model="claude-opus-4-8", max_tokens=max_tokens,
                            system=system, messages=claude_msgs,
                            thinking={"type": "adaptive"},
                        ) as stream:
                            for text in stream.text_stream:
                                # Re-emit as OpenAI-style SSE so the existing frontend parser works.
                                chunk = {"choices": [{"delta": {"content": text}}]}
                                self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode('utf-8'))
                                self.wfile.flush()
                        self.wfile.write(b"data: [DONE]\n\n")
                        self.wfile.flush()
                    else:
                        resp = client.messages.create(
                            model="claude-opus-4-8", max_tokens=max_tokens,
                            system=system, messages=claude_msgs,
                        )
                        text = "".join(b.text for b in resp.content if b.type == "text")
                        out = {"choices": [{"message": {"content": text}}]}
                        self.send_response(200)
                        self.send_header('Content-Type', 'application/json')
                        self.end_headers()
                        self.wfile.write(json.dumps(out).encode('utf-8'))
                    return
                except BaseException as e:
                    print(f"[ERROR] /api/chat Claude call failed: {e}")
                    try:
                        if is_stream:
                            # If we already started streaming, just end; otherwise send an error frame.
                            err = {"choices": [{"delta": {"content": f"\n\n[AI error: {e}]"}}]}
                            self.wfile.write(f"data: {json.dumps(err)}\n\n".encode('utf-8'))
                            self.wfile.write(b"data: [DONE]\n\n"); self.wfile.flush()
                        else:
                            self.send_response(500); self.send_header('Content-Type', 'application/json'); self.end_headers()
                            self.wfile.write(json.dumps({"error": str(e)}).encode('utf-8'))
                    except Exception:
                        pass
                    return

            # ── Fallback path: Groq (only if no Anthropic key) ────────────────
            groq_key = os.environ.get('GROQ_API_KEY')
            if not groq_key:
                self.send_response(500); self.send_header('Content-Type', 'application/json'); self.end_headers()
                self.wfile.write(json.dumps({"error": "No AI key configured. Add ANTHROPIC_API_KEY to .env."}).encode())
                return
            try:
                headers = {"Authorization": f"Bearer {groq_key}", "Content-Type": "application/json"}
                response = requests.post(
                    "https://api.groq.com/openai/v1/chat/completions",
                    headers=headers, json=payload, stream=is_stream)
                self.send_response(response.status_code)
                for k, v in response.headers.items():
                    if k.lower() not in ('transfer-encoding', 'content-length', 'connection', 'content-encoding'):
                        self.send_header(k, v)
                if is_stream:
                    self.send_header('Content-Type', 'text/event-stream')
                    self.send_header('Cache-Control', 'no-cache')
                    self.send_header('Connection', 'keep-alive')
                    self.end_headers()
                    for chunk in response.iter_content(chunk_size=None):
                        if chunk:
                            self.wfile.write(chunk); self.wfile.flush()
                else:
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(response.content)
            except Exception as e:
                print(f"[ERROR] /api/chat Groq proxy failed: {e}")
                pass

        elif self.path == '/api/budgets':
            content_length = int(self.headers.get('Content-Length', 0))
            if content_length == 0:
                self.send_response(400)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"error": "Empty request body"}).encode('utf-8'))
                return

            post_data = self.rfile.read(content_length)
            
            try:
                payload = json.loads(post_data.decode('utf-8'))
                with open(os.path.join(WORK_DIR, 'budgets.json'), 'w', encoding='utf-8') as f:
                    json.dump(payload, f, indent=2)
                
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"status": "success"}).encode('utf-8'))
                
                if 'categories' in payload:
                    cats = list(payload['categories'].keys())
                    income = payload.get('monthly_income', 0)
                    print(f"[API] Saved budget config: {len(cats)} categories, income=KES {income:,.0f}")
                else:
                    print(f"[API] Saved budgets.json")
                    
            except json.JSONDecodeError:
                self.send_response(400)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"error": "Invalid JSON"}).encode('utf-8'))

        elif self.path.startswith('/api/upload'):
            if _is_rate_limited(self.client_address[0]):
                self.send_response(429)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Retry-After', str(_RATE_WINDOW))
                self.end_headers()
                self.wfile.write(json.dumps({"error": "Too many uploads. Wait a minute."}).encode())
                return

            parsed_path = urllib.parse.urlparse(self.path)
            query = urllib.parse.parse_qs(parsed_path.query)
            raw_filename = query.get('filename', ['upload.pdf'])[0]
            password     = query.get('password', [''])[0]  # optional password from frontend

            # ── Sanitise filename ──────────────────────────────────────────────
            safe_name = os.path.basename(raw_filename)
            safe_name = re.sub(r'[^\w.\- ]', '_', safe_name)
            if not safe_name.lower().endswith('.pdf'):
                self.send_response(400)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"error": "Only .pdf files are accepted."}).encode('utf-8'))
                return
            if not safe_name or safe_name == '.pdf':
                safe_name = 'upload.pdf'
            res_dir  = os.path.join(WORK_DIR, 'resources')
            os.makedirs(res_dir, exist_ok=True)
            filepath = os.path.realpath(os.path.join(res_dir, safe_name))
            if not filepath.startswith(os.path.realpath(res_dir)):
                self.send_response(400)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"error": "Invalid filename."}).encode('utf-8'))
                return

            content_length = int(self.headers.get('Content-Length', 0))
            if content_length == 0:
                self.send_response(400)
                self.end_headers()
                return

            MAX_UPLOAD = 50 * 1024 * 1024
            if content_length > MAX_UPLOAD:
                self.send_response(413)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"error": "File too large (max 50 MB)."}).encode('utf-8'))
                return

            post_data = self.rfile.read(content_length)
            with open(filepath, 'wb') as f:
                f.write(post_data)

            print(f"[API] Saved uploaded PDF to {filepath}")

            # ── Password check & discovery ─────────────────────────────────────
            try:
                import pdfplumber
                # If a password was provided by the user, try it first.
                # Otherwise try from the known password pool.
                if password:
                    try:
                        with pdfplumber.open(filepath, password=password) as test_pdf:
                            _ = test_pdf.pages
                        # Password works — save it to the pool
                        parse_mpesa.save_pdf_password(password)
                        print(f"[API] PDF password accepted and saved for future use.")
                    except Exception:
                        # Wrong password supplied
                        os.unlink(filepath)
                        self.send_response(401)
                        self.send_header('Content-Type', 'application/json')
                        self.end_headers()
                        self.wfile.write(json.dumps({
                            "error": "Incorrect password.",
                            "needs_password": True
                        }).encode('utf-8'))
                        return
                else:
                    # No password supplied — try pool (includes empty string)
                    try:
                        pdf_obj, _pwd = parse_mpesa.try_open_pdf(filepath)
                        pdf_obj.close()
                        # Opened fine
                    except Exception:
                        # Pool exhausted — notify frontend to ask user
                        os.unlink(filepath)
                        self.send_response(401)
                        self.send_header('Content-Type', 'application/json')
                        self.end_headers()
                        self.wfile.write(json.dumps({
                            "error": "This PDF is password-protected.",
                            "needs_password": True,
                            "filename": raw_filename
                        }).encode('utf-8'))
                        return
            except Exception as e:
                print(f"[WARN] PDF open check failed: {e}")

            # ── Trigger parse + analytics ──────────────────────────────────────
            print(f"[API] Triggering parser...")
            try:
                run_parse()
                print(f"[API] Parser completed. Rebuilding analytics...")
                run_analytics()
                print(f"[API] Analytics rebuilt successfully.")
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"status": "success"}).encode('utf-8'))
            except BaseException as e:
                # BaseException (not just Exception) so a stray SystemExit/KeyboardInterrupt
                # from a bundled module can never kill the worker thread mid-request and
                # leave the upload hanging with no response.
                print(f"[API] Parse/analytics failed: {e}")
                try:
                    self.send_response(500)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": str(e) or "Parse failed"}).encode('utf-8'))
                except Exception:
                    pass

        elif self.path == '/api/parse':
            print(f"[API] Manual re-parse triggered...")
            try:
                run_parse()
                print(f"[API] Parser completed. Rebuilding analytics...")
                run_analytics()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"status": "success"}).encode('utf-8'))
            except BaseException as e:
                print(f"[API] Re-parse failed: {e}")
                try:
                    self.send_response(500)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": str(e) or "Parse failed"}).encode('utf-8'))
                except Exception:
                    pass

        elif self.path == '/api/save-data':
            content_length = int(self.headers.get('Content-Length', 0))
            if content_length == 0:
                self.send_response(400)
                self.end_headers()
                return

            post_data = self.rfile.read(content_length)
            
            try:
                payload = json.loads(post_data.decode('utf-8'))
                data_path = os.path.join(WORK_DIR, 'data.json')
                # Shared helper: retries on OneDrive/AV locks, never leaves temp litter.
                parse_mpesa._atomic_write_json(payload, data_path)

                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"status": "success"}).encode('utf-8'))
                n_tx = len(payload.get('all_transactions', []))
                print(f"[API] Saved updated data.json ({n_tx} transactions)")
                try:
                    run_analytics()
                    print(f"[API] analytics.json rebuilt after save-data")
                except Exception as ae:
                    print(f"[WARN] Could not rebuild analytics: {ae}")
                    
            except json.JSONDecodeError:
                self.send_response(400)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"error": "Invalid JSON"}).encode('utf-8'))
            except BaseException as e:
                print(f"[API] save-data failed: {e}")
                try:
                    self.send_response(500)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": str(e) or "Save failed"}).encode('utf-8'))
                except Exception:
                    pass

        elif self.path == '/api/rebuild-analytics':
            try:
                run_analytics()
                print(f"[API] analytics.json rebuilt via /api/rebuild-analytics")
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"status": "success"}).encode('utf-8'))
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"error": str(e)}).encode('utf-8'))

        elif self.path == '/api/reclassify':
            print(f"[API] Reclassify-all triggered...")
            try:
                parse_mpesa.reclassify_existing(os.path.join(WORK_DIR, 'data.json'))
                run_analytics()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"status": "success"}).encode('utf-8'))
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"error": str(e)}).encode('utf-8'))

        elif self.path == '/api/unlock-pdf':
            # Submit a password for a PDF that's already sitting in resources/
            # (e.g. dropped in directly, found locked at startup) rather than
            # one freshly uploaded through /api/upload.
            content_length = int(self.headers.get('Content-Length', 0))
            if content_length == 0:
                self.send_response(400)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"error": "Empty request body"}).encode('utf-8'))
                return
            try:
                payload = json.loads(self.rfile.read(content_length).decode('utf-8'))
                filename = os.path.basename(payload.get('filename', ''))
                password = payload.get('password', '')
                filepath = os.path.realpath(os.path.join(WORK_DIR, 'resources', filename))
                res_dir = os.path.realpath(os.path.join(WORK_DIR, 'resources'))
                if not filename or not filepath.startswith(res_dir) or not os.path.isfile(filepath):
                    self.send_response(404)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": "File not found in resources/."}).encode('utf-8'))
                    return

                import pdfplumber
                try:
                    with pdfplumber.open(filepath, password=password) as test_pdf:
                        _ = test_pdf.pages
                except Exception:
                    self.send_response(401)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": "Incorrect password.", "needs_password": True}).encode('utf-8'))
                    return

                parse_mpesa.save_pdf_password(password)
                print(f"[API] Password accepted for {filename} — re-parsing...")
                run_parse()
                run_analytics()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"status": "success"}).encode('utf-8'))
            except BaseException as e:
                print(f"[API] unlock-pdf failed: {e}")
                try:
                    self.send_response(500)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": str(e) or "Unlock failed"}).encode('utf-8'))
                except Exception:
                    pass

        elif self.path == '/api/cleanup':
            try:
                removed = cleanup_workdir(WORK_DIR)
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"status": "success", "removed": removed}).encode('utf-8'))
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"error": str(e)}).encode('utf-8'))

        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format, *args):
        first_arg = str(args[0]) if args else ''
        if '/api/' in first_arg:
            super().log_message(format, *args)


if __name__ == '__main__':
    os.chdir(WORK_DIR)

    # ── Ensure required directories and files exist ────────────────────────────
    os.makedirs(os.path.join(WORK_DIR, 'resources'), exist_ok=True)

    budgets_path = os.path.join(WORK_DIR, 'budgets.json')
    if not os.path.exists(budgets_path):
        default_budgets = {
            "categories": {
                "Rent":        {"pct": 40, "limit": 35000},
                "Food":        {"pct": 15, "limit": 15000},
                "Electricity": {"pct": 5,  "limit": 5000},
                "Internet":    {"pct": 3,  "limit": 3000},
                "Water":       {"pct": 2,  "limit": 2000},
                "Savings":     {"pct": 20, "limit": 0},
                "Transport":   {"pct": 5,  "limit": 5000},
                "Transfer and Payment Charges": {"pct": 2, "limit": 0},
                "Other":       {"pct": 8, "limit": 0}
            },
            "monthly_income": 0
        }
        with open(budgets_path, 'w', encoding='utf-8') as f:
            json.dump(default_budgets, f, indent=2)
        print(f"[INIT] Created default budgets.json")

    # ── Run initial parse + analytics on startup ───────────────────────────────
    print(f"\n[1/3] Scanning resources\\ for new PDFs...")
    try:
        run_parse()
    except Exception as e:
        print(f"[WARN] Parser had an issue: {e}")

    try:
        run_analytics()
    except Exception as e:
        print(f"[WARN] Analytics had an issue: {e}")

    try:
        cleanup_workdir(WORK_DIR)
    except Exception as e:
        print(f"[WARN] Cleanup had an issue: {e}")

    # ── Kill any process already on port 8000 ─────────────────────────────────
    print(f"\n[2/3] Freeing port {PORT}...")
    try:
        import subprocess
        for line in subprocess.check_output(
            f'netstat -ano 2>nul | findstr ":{PORT} "', shell=True
        ).decode().splitlines():
            parts = line.strip().split()
            if parts:
                pid = parts[-1]
                try:
                    subprocess.run(['taskkill', '/f', '/pid', pid],
                                   capture_output=True)
                except Exception:
                    pass
        time.sleep(0.3)
    except Exception:
        pass

    # ── Start browser (delayed) ────────────────────────────────────────────────
    def open_browser():
        time.sleep(1.5)
        webbrowser.open(f"http://localhost:{PORT}")

    threading.Thread(target=open_browser, daemon=True).start()

    # ── Start HTTP server ──────────────────────────────────────────────────────
    print(f"[2/3] Starting local server on http://localhost:{PORT} ...")
    print(f"[3/3] Opening FinDash Pro in your default browser...")
    print(f"\n =================================================")
    print(f"   FinDash Pro is now running!")
    print(f"   Close this window to stop.")
    print(f" =================================================\n")

    with socketserver.ThreadingTCPServer(("", PORT), CustomHTTPRequestHandler) as httpd:
        httpd.serve_forever()
