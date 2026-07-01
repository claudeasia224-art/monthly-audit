import os
import json
import time
import threading
from io import BytesIO

# Try to import Google libs. If they fail, we just degrade gracefully
try:
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from google_auth_oauthlib.flow import InstalledAppFlow
    from googleapiclient.discovery import build
    from googleapiclient.http import MediaIoBaseDownload, MediaFileUpload
    GOOGLE_API_AVAILABLE = True
except ImportError:
    GOOGLE_API_AVAILABLE = False

# If modifying these scopes, delete the file token.json.
# We need drive.appdata scope to read/write the hidden app data folder
SCOPES = ['https://www.googleapis.com/auth/drive.appdata']

def get_credentials(work_dir):
    """Gets valid user credentials from storage or initiates OAuth2 flow."""
    if not GOOGLE_API_AVAILABLE: return None
    creds = None
    token_path = os.path.join(work_dir, 'token.json')
    creds_path = os.path.join(work_dir, 'credentials.json')

    if not os.path.exists(creds_path):
        return None

    if os.path.exists(token_path):
        try:
            creds = Credentials.from_authorized_user_file(token_path, SCOPES)
        except Exception as e:
            print(f"[DriveSync] Error loading token.json: {e}")

    # If there are no (valid) credentials available, let the user log in.
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
            except Exception as e:
                print(f"[DriveSync] Token refresh failed: {e}. Need re-auth.")
                creds = None
        
        if not creds:
            try:
                # This will open a browser window for authentication
                flow = InstalledAppFlow.from_client_secrets_file(creds_path, SCOPES)
                creds = flow.run_local_server(port=0)
            except Exception as e:
                print(f"[DriveSync] Authentication flow failed: {e}")
                return None
        
        # Save the credentials for the next run
        with open(token_path, 'w') as token:
            token.write(creds.to_json())

    return creds

def sync_from_drive(work_dir):
    """Fetches transactions_sync.json from Drive appDataFolder, merges it, and clears it."""
    if not GOOGLE_API_AVAILABLE: return 0
    creds = get_credentials(work_dir)
    if not creds: return 0

    try:
        service = build('drive', 'v3', credentials=creds)

        # 1. Find the file in appDataFolder
        results = service.files().list(
            spaces='appDataFolder',
            q="name='transactions_sync.json'",
            fields="files(id, name)"
        ).execute()
        
        items = results.get('files', [])
        if not items:
            return 0
        
        file_id = items[0]['id']
        
        # 2. Download the file
        request = service.files().get_media(fileId=file_id)
        fh = BytesIO()
        downloader = MediaIoBaseDownload(fh, request)
        done = False
        while done is False:
            status, done = downloader.next_chunk()
        
        content = fh.getvalue().decode('utf-8')
        if not content.strip(): return 0
            
        payload = json.loads(content)
        transactions = payload.get('transactions', [])
        if not transactions: return 0

        # 3. Merge into data.json
        import parse_mpesa
        data_path = os.path.join(work_dir, 'data.json')
        if os.path.exists(data_path):
            with open(data_path, 'r', encoding='utf-8') as f:
                current_data = json.load(f)
        else:
            current_data = {"all_transactions": []}

        existing_receipts = {tx.get("Receipt No.") for tx in current_data.get("all_transactions", []) if tx.get("Receipt No.")}
        merged_count = 0
        
        for tx in transactions:
            receipt = tx.get("Receipt No.")
            if not receipt: continue
            if receipt not in existing_receipts:
                tx.setdefault("source", "sms")
                current_data["all_transactions"].append(tx)
                existing_receipts.add(receipt)
                merged_count += 1
                
        if merged_count > 0:
            current_data["all_transactions"].sort(key=lambda x: str(x.get('date', '')), reverse=True)
            parse_mpesa._atomic_write_json(current_data, data_path)
            
            try:
                from server import run_analytics
                run_analytics()
            except Exception:
                pass
                
        # 4. Clear the file on Drive so we don't redownload
        if merged_count > 0:
            empty_payload = json.dumps({"transactions": []}).encode('utf-8')
            temp_path = os.path.join(work_dir, 'resources', '.temp_clear.json')
            with open(temp_path, 'wb') as tf:
                tf.write(empty_payload)
            
            media_body = MediaFileUpload(temp_path, mimetype='application/json')
            service.files().update(
                fileId=file_id,
                media_body=media_body
            ).execute()
            
            if os.path.exists(temp_path):
                os.unlink(temp_path)
                
        print(f"[DriveSync] Merged {merged_count} new transactions from Google Drive.")
        return merged_count

    except Exception as e:
        print(f"[DriveSync] Error during sync: {e}")
        return 0

def start_background_sync(work_dir, interval_seconds=3600):
    """Starts a background thread that polls Drive every N seconds."""
    if not GOOGLE_API_AVAILABLE: return None
    def worker():
        # Delay initial sync slightly to not block startup
        time.sleep(5)
        while True:
            if os.path.exists(os.path.join(work_dir, 'credentials.json')):
                sync_from_drive(work_dir)
            time.sleep(interval_seconds)
            
    t = threading.Thread(target=worker, daemon=True)
    t.start()
    return t
