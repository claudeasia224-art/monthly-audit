import http.server
import socketserver
import json
import os
import sys
import subprocess
import re
import urllib.parse
import gzip
import io
import time
import requests
from collections import defaultdict

def load_env():
    env_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), '.env')
    if os.path.exists(env_path):
        with open(env_path, 'r', encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith('#') and '=' in line:
                    key, val = line.split('=', 1)
                    os.environ[key.strip()] = val.strip()

load_env()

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

PORT = 8000
DIRECTORY = os.path.dirname(os.path.abspath(__file__))

class CustomHTTPRequestHandler(http.server.SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=DIRECTORY, **kwargs)

    def end_headers(self):
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type')
        if self.path.split('?', 1)[0].endswith('.json'):
            self.send_header('Cache-Control', 'no-store, no-cache, must-revalidate')
            self.send_header('Pragma', 'no-cache')
        super().end_headers()

    def do_GET(self):
        clean_path = self.path.split('?', 1)[0]
        if clean_path.endswith('.json'):
            filepath = os.path.join(DIRECTORY, clean_path.lstrip('/'))
            if os.path.isfile(filepath):
                file_size = os.path.getsize(filepath)
                accept_encoding = self.headers.get('Accept-Encoding', '')
                if file_size > 100_000 and 'gzip' in accept_encoding:
                    # Open the file FIRST — if this raises, no headers have been sent
                    # so we can safely fall through to super().do_GET().
                    try:
                        f = open(filepath, 'rb')
                    except OSError:
                        f = None
                    if f is not None:
                        # File opened successfully — commit to the response now.
                        try:
                            self.send_response(200)
                            self.send_header('Content-Type', 'application/json')
                            self.send_header('Content-Encoding', 'gzip')
                            self.send_header('Connection', 'close')
                            # Omit Content-Length — streaming, length unknown upfront
                            self.end_headers()
                            with f:
                                with gzip.GzipFile(fileobj=self.wfile, mode='wb', compresslevel=6) as gz:
                                    chunk = f.read(65536)   # 64 KB chunks
                                    while chunk:
                                        gz.write(chunk)
                                        chunk = f.read(65536)
                        except Exception:
                            # Headers already sent; we cannot send an error response.
                            # Just close the connection — the client will see a truncated body.
                            pass
                        finally:
                            self.close_connection = True
                        return  # Always return: we own this request now
        elif clean_path == '/api/export/csv':
            import csv
            from io import StringIO

            data_path = os.path.join(DIRECTORY, 'data.json')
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

            csv_bytes = buf.getvalue().encode('utf-8-sig')  # utf-8-sig adds BOM for Excel compatibility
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
            # Client closed the connection early, ignore safely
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

            try:
                post_data = self.rfile.read(content_length)
                payload = json.loads(post_data.decode('utf-8'))
                
                api_key = os.environ.get('GROQ_API_KEY')
                if not api_key:
                    self.send_response(500)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": "GROQ_API_KEY not configured on server"}).encode())
                    return

                headers = {
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json"
                }
                
                # Check if it's a streaming request
                is_stream = payload.get('stream', False)
                
                response = requests.post(
                    "https://api.groq.com/openai/v1/chat/completions",
                    headers=headers,
                    json=payload,
                    stream=is_stream
                )
                
                self.send_response(response.status_code)
                for k, v in response.headers.items():
                    # Skip hop-by-hop headers and let python http.server handle chunking properly
                    if k.lower() not in ('transfer-encoding', 'content-length', 'connection', 'content-encoding'):
                        self.send_header(k, v)
                
                if is_stream:
                    self.send_header('Content-Type', 'text/event-stream')
                    self.send_header('Cache-Control', 'no-cache')
                    self.send_header('Connection', 'keep-alive')
                    self.end_headers()
                    for chunk in response.iter_content(chunk_size=None):
                        if chunk:
                            self.wfile.write(chunk)
                            self.wfile.flush()
                else:
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(response.content)
            except Exception as e:
                print(f"[ERROR] /api/chat proxy failed: {e}")
                # We can't send a 500 if headers already sent (in streaming case), but we try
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
                with open(os.path.join(DIRECTORY, 'budgets.json'), 'w', encoding='utf-8') as f:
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

            # ── Security: sanitise filename ──────────────────────────────
            # 1. Strip to basename only (no directory traversal)
            safe_name = os.path.basename(raw_filename)
            # 2. Remove every character that is not alphanumeric, dash, underscore,
            #    dot, or space. This prevents null bytes, shell metacharacters, etc.
            safe_name = re.sub(r'[^\w.\- ]', '_', safe_name)
            # 3. Enforce .pdf extension (case-insensitive)
            if not safe_name.lower().endswith('.pdf'):
                self.send_response(400)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"error": "Only .pdf files are accepted."}).encode('utf-8'))
                return
            # 4. Guard against empty name after sanitisation
            if not safe_name or safe_name == '.pdf':
                safe_name = 'upload.pdf'
            # 5. Final path-traversal check: ensure the resolved path stays
            #    inside the resources directory.
            res_dir = os.path.join(DIRECTORY, 'resources')
            os.makedirs(res_dir, exist_ok=True)
            filepath = os.path.realpath(os.path.join(res_dir, safe_name))
            if not filepath.startswith(os.path.realpath(res_dir)):
                self.send_response(400)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"error": "Invalid filename."}).encode('utf-8'))
                return
            # ────────────────────────────────────────────────────────────

            content_length = int(self.headers.get('Content-Length', 0))
            if content_length == 0:
                self.send_response(400)
                self.end_headers()
                return

            # Optional: reject suspiciously large files (> 50 MB)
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
            print(f"[API] Triggering parser...")
            
            try:
                result = subprocess.run(
                    [sys.executable, 'parse_mpesa.py'],
                    check=True,
                    cwd=DIRECTORY,
                    capture_output=True,
                    text=True
                )
                print(result.stdout)
                print(f"[API] Parser completed. Rebuilding analytics...")

                analytics_result = subprocess.run(
                    [sys.executable, 'analytics.py'],
                    cwd=DIRECTORY,
                    capture_output=True,
                    text=True,
                    timeout=60
                )
                if analytics_result.returncode != 0:
                    print(f"[WARN] analytics.py failed: {analytics_result.stderr[:200]}")
                else:
                    print(f"[API] Analytics rebuilt successfully.")
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"status": "success"}).encode('utf-8'))
            except subprocess.CalledProcessError as e:
                print(f"[API] Parser failed: {e.stderr}")
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"error": "Parser failed", "detail": e.stderr}).encode('utf-8'))

        elif self.path == '/api/parse':
            # Trigger a re-parse of all PDFs in resources/
            print(f"[API] Manual re-parse triggered...")
            try:
                result = subprocess.run(
                    [sys.executable, 'parse_mpesa.py'],
                    cwd=DIRECTORY,
                    capture_output=True,
                    text=True,
                    timeout=120
                )
                print(result.stdout)
                print(f"[API] Parser completed. Rebuilding analytics...")

                analytics_result = subprocess.run(
                    [sys.executable, 'analytics.py'],
                    cwd=DIRECTORY,
                    capture_output=True,
                    text=True,
                    timeout=60
                )
                if analytics_result.returncode != 0:
                    print(f"[WARN] analytics.py failed: {analytics_result.stderr[:200]}")
                else:
                    print(f"[API] Analytics rebuilt successfully.")
                if result.returncode == 0:
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps({"status": "success", "output": result.stdout}).encode('utf-8'))
                else:
                    self.send_response(500)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": result.stderr}).encode('utf-8'))
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"error": str(e)}).encode('utf-8'))
        elif self.path == '/api/save-data':
            content_length = int(self.headers.get('Content-Length', 0))
            if content_length == 0:
                self.send_response(400)
                self.end_headers()
                return

            post_data = self.rfile.read(content_length)
            
            try:
                payload = json.loads(post_data.decode('utf-8'))
                # Atomic write — identical pattern to parse_mpesa.py (F11)
                # Prevents a truncated data.json if the server crashes mid-write.
                data_path = os.path.join(DIRECTORY, 'data.json')
                import tempfile
                import shutil as _shutil
                fd, tmp_path = tempfile.mkstemp(dir=DIRECTORY, prefix='data_tmp_', suffix='.json')
                try:
                    with os.fdopen(fd, 'w', encoding='utf-8') as f:
                        json.dump(payload, f, indent=2, ensure_ascii=False)
                    try:
                        os.replace(tmp_path, data_path)
                    except PermissionError:
                        # OneDrive may lock the target file; fall back to shutil.move
                        _shutil.move(tmp_path, data_path)
                except Exception as e:
                    if os.path.exists(tmp_path):
                        os.unlink(tmp_path)
                    raise

                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"status": "success"}).encode('utf-8'))
                n_tx = len(payload.get('all_transactions', []))
                print(f"[API] Saved updated data.json ({n_tx} transactions)")
                # Rebuild analytics.json so it reflects the updated categories
                try:
                    analytics_result = subprocess.run(
                        [sys.executable, 'analytics.py'],
                        cwd=DIRECTORY, capture_output=True, text=True, timeout=60
                    )
                    if analytics_result.returncode == 0:
                        print(f"[API] analytics.json rebuilt after save-data")
                    else:
                        print(f"[WARN] analytics.py failed: {analytics_result.stderr[:200]}")
                except Exception as ae:
                    print(f"[WARN] Could not rebuild analytics: {ae}")
                    
            except json.JSONDecodeError:
                self.send_response(400)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"error": "Invalid JSON"}).encode('utf-8'))

        elif self.path == '/api/rebuild-analytics':
            try:
                result = subprocess.run(
                    [sys.executable, 'analytics.py'],
                    cwd=DIRECTORY, capture_output=True, text=True, timeout=60
                )
                if result.returncode == 0:
                    print(f"[API] analytics.json rebuilt via /api/rebuild-analytics")
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps({"status": "success"}).encode('utf-8'))
                else:
                    self.send_response(500)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": result.stderr[:500]}).encode('utf-8'))
            except Exception as e:
                self.send_response(500)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"error": str(e)}).encode('utf-8'))

        elif self.path == '/api/reclassify':
            # Re-applies current category_rules to ALL existing transactions without re-reading PDFs.
            print(f"[API] Reclassify-all triggered...")
            try:
                result = subprocess.run(
                    [sys.executable, 'parse_mpesa.py', '--reclassify'],
                    cwd=DIRECTORY, capture_output=True, text=True, timeout=60
                )
                print(result.stdout)
                if result.returncode != 0:
                    self.send_response(500)
                    self.send_header('Content-Type', 'application/json')
                    self.end_headers()
                    self.wfile.write(json.dumps({"error": result.stderr[:500]}).encode('utf-8'))
                    return

                analytics_result = subprocess.run(
                    [sys.executable, 'analytics.py'],
                    cwd=DIRECTORY, capture_output=True, text=True, timeout=60
                )
                if analytics_result.returncode != 0:
                    print(f"[WARN] analytics.py failed: {analytics_result.stderr[:200]}")

                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.end_headers()
                self.wfile.write(json.dumps({"status": "success", "output": result.stdout}).encode('utf-8'))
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
    os.chdir(DIRECTORY)
    
    # Initialize default budgets.json if it doesn't exist
    budgets_path = os.path.join(DIRECTORY, 'budgets.json')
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

    # Ensure resources folder exists
    os.makedirs(os.path.join(DIRECTORY, 'resources'), exist_ok=True)
        
    with socketserver.ThreadingTCPServer(("", PORT), CustomHTTPRequestHandler) as httpd:
        print(f"[SERVER] FinDash Pro running at http://localhost:{PORT}")
        print(f"[SERVER] Press Ctrl+C to stop")
        httpd.serve_forever()
