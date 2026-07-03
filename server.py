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
import tempfile
import threading
import webbrowser
import requests
import logging
from logging.handlers import RotatingFileHandler
from collections import defaultdict

# ── Logging setup ─────────────────────────────────────────────────────────────
# Frozen-aware: in the packaged exe, __file__ lives in the throwaway _MEIPASS
# extraction dir — logs written there vanish and are impossible to find when
# debugging a user crash. Put findash.log next to the exe instead.
if getattr(sys, 'frozen', False):
    log_path = os.path.join(os.path.dirname(sys.executable), 'findash.log')
else:
    log_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'findash.log')
logging.basicConfig(
    handlers=[RotatingFileHandler(log_path, maxBytes=1_000_000, backupCount=3)],
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s',
    datefmt='%Y-%m-%d %H:%M:%S'
)
# Redirect standard output/error to logger optionally, or just leave it for errors
if sys.stdout is None:
    sys.stdout = open(os.devnull, 'w')
if sys.stderr is None:
    sys.stderr = open(os.devnull, 'w')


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

def _atomic_write_text(text: str, path: str):
    """Small atomic write for tiny local text files (.env). Not the 13MB-data
    retry machinery in parse_mpesa._atomic_write_json — just tempfile+replace."""
    dir_of = os.path.dirname(os.path.abspath(path))
    fd, tmp_path = tempfile.mkstemp(dir=dir_of, prefix='.env_tmp_')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            f.write(text)
        os.replace(tmp_path, path)
    except Exception:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise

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

        if clean_path == '/api/config-status':
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({
                "has_anthropic_key": bool(os.environ.get('ANTHROPIC_API_KEY'))
            }).encode('utf-8'))
            return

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

        elif clean_path == '/api/sync_qr':
            # ── Generate QR code containing the local LAN address for pairing ──
            import socket as _sock
            import qrcode
            from io import BytesIO

            # Find the local LAN IP (not 127.0.0.1)
            local_ip = '127.0.0.1'
            try:
                s = _sock.socket(_sock.AF_INET, _sock.SOCK_DGRAM)
                s.connect(('8.8.8.8', 80))
                local_ip = s.getsockname()[0]
                s.close()
            except Exception:
                pass

            # Read the active port from the .port file
            active_port = PORT
            port_file = os.path.join(WORK_DIR, '.port')
            if os.path.exists(port_file):
                try:
                    with open(port_file, 'r') as f:
                        active_port = int(f.read().strip())
                except Exception:
                    pass

            qr_payload = json.dumps({
                "host": local_ip,
                "port": active_port,
                "app": "FinDash Pro",
                "version": "2.0"
            })

            img = qrcode.make(qr_payload)
            buf = BytesIO()
            img.save(buf, format='PNG')
            qr_bytes = buf.getvalue()

            self.send_response(200)
            self.send_header('Content-Type', 'image/png')
            self.send_header('Content-Length', str(len(qr_bytes)))
            self.end_headers()
            self.wfile.write(qr_bytes)
            return

        elif clean_path == '/api/sync_status':
            # ── Return sync info: local IP, port, transaction counts ──
            import socket as _sock
            local_ip = '127.0.0.1'
            try:
                s = _sock.socket(_sock.AF_INET, _sock.SOCK_DGRAM)
                s.connect(('8.8.8.8', 80))
                local_ip = s.getsockname()[0]
                s.close()
            except Exception:
                pass

            active_port = PORT
            port_file = os.path.join(WORK_DIR, '.port')
            if os.path.exists(port_file):
                try:
                    with open(port_file, 'r') as f:
                        active_port = int(f.read().strip())
                except Exception:
                    pass

            # Count SMS vs PDF transactions
            sms_count = 0
            pdf_count = 0
            data_path = os.path.join(WORK_DIR, 'data.json')
            if os.path.exists(data_path):
                try:
                    with open(data_path, 'r', encoding='utf-8') as f:
                        data = json.load(f)
                    for tx in data.get('all_transactions', []):
                        if tx.get('source') == 'sms':
                            sms_count += 1
                        else:
                            pdf_count += 1
                except Exception:
                    pass

            # Real Google Drive state on THIS desktop (honest, not hardcoded):
            #  - credentials.json present = OAuth client configured
            #  - token.json present       = a Google account has authorized Drive
            #  - email (if the token carries id_token/scope) else null
            creds_present = os.path.exists(os.path.join(WORK_DIR, 'credentials.json'))
            token_path = os.path.join(WORK_DIR, 'token.json')
            drive_linked = os.path.exists(token_path)
            drive_email = None
            if drive_linked:
                try:
                    with open(token_path, 'r', encoding='utf-8') as f:
                        tok = json.load(f)
                    drive_email = tok.get('account') or tok.get('email') or None
                except Exception:
                    pass

            resp = json.dumps({
                "local_ip": local_ip,
                "port": active_port,
                "sms_transactions": sms_count,
                "pdf_transactions": pdf_count,
                "total_transactions": sms_count + pdf_count,
                "drive_configured": creds_present,
                "drive_linked": drive_linked,
                "drive_email": drive_email
            })
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(resp.encode('utf-8'))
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
            # read INSIDE try so a read failure still yields a response, never a
            # bare connection reset (which the browser's fetch() sees as a
            # network error and reports as "changes not saving").
            try:
                content_length = int(self.headers.get('Content-Length', 0))
                if content_length == 0:
                    self.send_response(400); self.end_headers(); return
                post_data = self.rfile.read(content_length)
                payload = json.loads(post_data.decode('utf-8'))
                data_path = os.path.join(WORK_DIR, 'data.json')

                # Server-side guard against the add-cash double-count bug: a
                # stale browser tab running old page code can re-save an
                # in-memory dataset where each manual cash entry appears twice
                # (identical receipt). Receipts are unique per add, so a repeat
                # within one payload can only be that bug — drop the extras.
                def _dedup_manual_cash(lst):
                    seen, out = set(), []
                    for t in lst:
                        if isinstance(t, dict) and t.get('source') == 'manual_cash':
                            r = t.get('receipt')
                            if r in seen:
                                continue
                            seen.add(r)
                        out.append(t)
                    return out
                if isinstance(payload.get('all_transactions'), list):
                    n_before = len(payload['all_transactions'])
                    payload['all_transactions'] = _dedup_manual_cash(payload['all_transactions'])
                    dropped = n_before - len(payload['all_transactions'])
                    if dropped:
                        print(f"[API] save-data: dropped {dropped} duplicated manual_cash rows (stale-tab double-add)")
                for acc in (payload.get('accounts') or {}).values():
                    if isinstance(acc, dict) and isinstance(acc.get('transactions'), list):
                        acc['transactions'] = _dedup_manual_cash(acc['transactions'])

                # Shared helper: retries on OneDrive/AV locks, never leaves temp litter.
                parse_mpesa._atomic_write_json(payload, data_path)

                # Respond AND FLUSH immediately — previously the 200 was written
                # but then run_analytics() ran synchronously for ~1.5s (13k txns)
                # before the handler returned, so the buffered response wasn't
                # delivered in time and the client got an empty reply (HTTP 000),
                # making every edit look unsaved. Flush first, then rebuild
                # analytics OFF the request path in a background thread.
                body = json.dumps({"status": "success"}).encode('utf-8')
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                self.wfile.flush()
                n_tx = len(payload.get('all_transactions', []))
                print(f"[API] Saved updated data.json ({n_tx} transactions)")
                threading.Thread(target=run_analytics, daemon=True).start()

            except json.JSONDecodeError:
                try:
                    self.send_response(400)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": "Invalid JSON"}).encode('utf-8'))
                except Exception:
                    pass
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

        elif self.path == '/api/drive-unlink':
            # Delink Google Drive on this desktop: delete token.json so the next
            # Drive access re-prompts for authorization. credentials.json (the
            # OAuth client) is left intact.
            try:
                token_path = os.path.join(WORK_DIR, 'token.json')
                existed = os.path.exists(token_path)
                if existed:
                    os.remove(token_path)
                self.send_response(200); self.send_header('Content-Type', 'application/json'); self.end_headers()
                self.wfile.write(json.dumps({"status": "success", "was_linked": existed}).encode('utf-8'))
                logging.info(f"[DRIVE] unlink requested (token existed={existed})")
            except Exception as e:
                self.send_response(500); self.send_header('Content-Type', 'application/json'); self.end_headers()
                self.wfile.write(json.dumps({"error": str(e)}).encode('utf-8'))

        elif self.path == '/api/setup-key':
            # First-run setup: let the user paste their own Claude API key
            # from the browser instead of hand-editing .env next to the exe.
            content_length = int(self.headers.get('Content-Length', 0))
            if content_length == 0:
                self.send_response(400); self.send_header('Content-Type', 'application/json'); self.end_headers()
                self.wfile.write(json.dumps({"error": "Empty request body"}).encode('utf-8')); return
            try:
                payload = json.loads(self.rfile.read(content_length).decode('utf-8'))
                key = (payload.get('api_key') or '').strip()
                if not key.startswith('sk-ant-'):
                    self.send_response(400); self.send_header('Content-Type', 'application/json'); self.end_headers()
                    self.wfile.write(json.dumps({"error": "That doesn't look like a Claude API key (should start with sk-ant-)."}).encode('utf-8'))
                    return
                env_path = os.path.join(WORK_DIR, '.env')
                lines = []
                if os.path.exists(env_path):
                    with open(env_path, 'r', encoding='utf-8') as f:
                        lines = [l for l in f.read().splitlines() if not l.strip().startswith('ANTHROPIC_API_KEY=')]
                lines.append(f'ANTHROPIC_API_KEY={key}')
                _atomic_write_text('\n'.join(lines) + '\n', env_path)
                os.environ['ANTHROPIC_API_KEY'] = key  # take effect immediately, no restart needed
                self.send_response(200); self.send_header('Content-Type', 'application/json'); self.end_headers()
                self.wfile.write(json.dumps({"status": "success"}).encode('utf-8'))
            except Exception as e:
                self.send_response(500); self.send_header('Content-Type', 'application/json'); self.end_headers()
                self.wfile.write(json.dumps({"error": str(e)}).encode('utf-8'))

        elif self.path == '/api/sync_sms':
            # ── Mobile Sync: Receive SMS-parsed transactions from Android app ──
            content_length = int(self.headers.get('Content-Length', 0))
            if content_length == 0:
                self.send_response(400)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(b'{"error": "Empty request body"}')
                return

            post_data = self.rfile.read(content_length)
            try:
                payload = json.loads(post_data.decode('utf-8'))
                transactions = payload.get('transactions', [])
                if not transactions:
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(b'{"status":"ok","merged":0}')
                    return

                data_path = os.path.join(WORK_DIR, 'data.json')
                if os.path.exists(data_path):
                    with open(data_path, 'r', encoding='utf-8') as f:
                        current_data = json.load(f)
                else:
                    current_data = {"all_transactions": []}

                # merge_synced_transactions is the single source of truth for
                # turning phone-parsed rows into canonical transaction records
                # (id/category/needs_review via the same functions parse_pdf()
                # uses) and deduping against PDF-sourced data via the composite
                # (receipt, date, amount, flow) key -- not receipt alone.
                stats = parse_mpesa.merge_synced_transactions(current_data, transactions, source='sms')

                if stats['merged'] > 0:
                    parse_mpesa._atomic_write_json(current_data, data_path)
                    try:
                        run_analytics()
                    except Exception:
                        pass

                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                # Echo full stats so the phone/desktop can show a real message
                # ("received 40, added 3, 37 already present"). `merged` kept for
                # backward-compat with older app builds.
                resp = json.dumps({"status": "success", "merged": stats['merged'],
                                   "received": stats['received'],
                                   "duplicates": stats['duplicates'],
                                   "skipped": stats['skipped']})
                self.wfile.write(resp.encode('utf-8'))
                logging.info(f"[SYNC] received={stats['received']} merged={stats['merged']} "
                             f"duplicates={stats['duplicates']} skipped={stats['skipped']}")

            except json.JSONDecodeError:
                self.send_response(400)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(b'{"error": "Invalid JSON"}')
            except BaseException as e:
                print(f"[SYNC] sync_sms failed: {e}")
                try:
                    self.send_response(500)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": str(e)}).encode('utf-8'))
                except Exception:
                    pass

        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, format, *args):
        first_arg = str(args[0]) if args else ''
        if '/api/' in first_arg:
            msg = "%s - - [%s] %s" % (
                self.address_string(),
                self.log_date_time_string(),
                format % args
            )
            import logging
            logging.info(msg)


if __name__ == '__main__':
    os.chdir(WORK_DIR)

    # ── Single Instance Lock (checked FIRST, before any parsing/analytics) ────
    # The lock port is derived from WORK_DIR so that two DIFFERENT installs
    # (e.g. one run from source, another a packaged .exe copy, each with its
    # own data.json) never collide -- only a second launch of the SAME
    # install (same WORK_DIR) is blocked, and it can find that install's own
    # .port file to redirect to. Checking this before parse/analytics means a
    # redundant relaunch exits immediately instead of burning several seconds
    # re-processing thousands of transactions first.
    import socket
    import signal
    import hashlib

    _lock_port = 28000 + (int(hashlib.md5(os.path.abspath(WORK_DIR).encode('utf-8')).hexdigest(), 16) % 1000)
    lock_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        lock_socket.bind(('127.0.0.1', _lock_port))
    except socket.error:
        print("[INIT] FinDash Pro is already running from this folder.")
        try:
            with open(os.path.join(WORK_DIR, '.port'), 'r') as f:
                active_port = int(f.read().strip())
            webbrowser.open(f"http://localhost:{active_port}")
        except Exception:
            pass
        sys.exit(0)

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

    # ── Initialize Google Drive Background Sync ──────────────────────────────
    try:
        import google_drive_sync
        google_drive_sync.start_background_sync(WORK_DIR, interval_seconds=3600)
    except Exception as e:
        print(f"[INIT] Google Drive sync module failed to start: {e}")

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

    # Find an available port starting at PORT (8000)
    class SafeTCPServer(socketserver.ThreadingTCPServer):
        def handle_error(self, request, client_address):
            import traceback, logging
            logging.error("Exception happened during processing of request from %s", client_address)
            logging.error(traceback.format_exc())

    bound_port = PORT
    httpd = None
    for p in range(PORT, PORT + 10):
        try:
            httpd = SafeTCPServer(("", p), CustomHTTPRequestHandler)
            bound_port = p
            break
        except OSError:
            continue
            
    if httpd is None:
        print("[ERROR] Could not find an open port between 8000-8010.")
        sys.exit(1)

    # Save the active port so subsequent launches can redirect to it
    with open(os.path.join(WORK_DIR, '.port'), 'w') as f:
        f.write(str(bound_port))

    # ── Graceful Shutdown ──────────────────────────────────────────────────────
    def shutdown_handler(signum, frame):
        print("\n[SHUTDOWN] Shutting down FinDash Pro gracefully...")
        try:
            os.remove(os.path.join(WORK_DIR, '.port'))
        except OSError:
            pass
        if httpd:
            threading.Thread(target=httpd.shutdown, daemon=True).start()
    
    try:
        signal.signal(signal.SIGINT, shutdown_handler)
        signal.signal(signal.SIGTERM, shutdown_handler)
        if hasattr(signal, 'SIGBREAK'):
            signal.signal(signal.SIGBREAK, shutdown_handler)
    except ValueError:
        pass  # not in main thread (rare)

    # ── Start browser (delayed) ────────────────────────────────────────────────
    def open_browser():
        time.sleep(1.5)
        webbrowser.open(f"http://localhost:{bound_port}")

    threading.Thread(target=open_browser, daemon=True).start()

    # ── Start HTTP server ──────────────────────────────────────────────────────
    print(f"[2/3] Starting local server on http://localhost:{bound_port} ...")
    print(f"[3/3] Opening FinDash Pro in your default browser...")
    print(f"\n =================================================")
    print(f"   FinDash Pro is now running!")
    print(f"   Close this window to stop.")
    print(f" =================================================\n")

    # ── System Tray Icon ────────────────────────────────────────────────────────
    def setup_tray(port):
        try:
            import pystray
            from PIL import Image
            
            icon_path = os.path.join(ASSETS_DIR, 'favicon.ico')
            if not os.path.exists(icon_path):
                image = Image.new('RGB', (64, 64), color='#1a7fd4')
            else:
                image = Image.open(icon_path)
            
            def open_dash(icon, item):
                webbrowser.open(f"http://localhost:{port}")
                
            def exit_app(icon, item):
                icon.stop()
                shutdown_handler(None, None)
                
            menu = pystray.Menu(
                pystray.MenuItem("Open Dashboard", open_dash, default=True),
                pystray.MenuItem("Quit", exit_app)
            )
            
            tray = pystray.Icon("FinDash Pro", image, "FinDash Pro", menu)
            tray.run()
            return  # user chose Quit from the tray menu
        except ImportError:
            print("[WARN] pystray or PIL not installed, running without system tray.")
        except Exception as e:
            # CRITICAL: setup_tray runs on the MAIN thread while the HTTP server
            # runs in a daemon thread. If the tray fails for ANY reason (icon
            # decode error, no shell tray, pystray/win32 quirk), letting the
            # exception propagate exits the process and silently kills the
            # server — the browser then opens 1.5s later to a dead port and
            # shows "can't connect"/offline. Fall back to serving headless.
            import logging as _logging
            _logging.error(f"[TRAY] System tray failed ({e}); continuing without it.")
        # Headless fallback: keep the process (and thus the daemon HTTP
        # thread) alive by blocking here.
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            pass
        finally:
            shutdown_handler(None, None)

    # Start the HTTP server in a daemon thread
    threading.Thread(target=httpd.serve_forever, daemon=True).start()

    # Run the tray icon (this blocks the main thread)
    try:
        import pyi_splash
        pyi_splash.close()
    except ImportError:
        pass

    setup_tray(bound_port)
