"""Auto-retry watchdog for APS V2 background jobs.
Automatically handles rate-limit approval pauses by waiting for quota cooldown and sending retry.
"""
import time
import requests
import sys

JOB_ID = "3f065e58-da3d-4558-8e6c-f91088f91055"
API_URL = f"http://127.0.0.1:8000/api/v2/jobs/{JOB_ID}"
DECISION_URL = f"http://127.0.0.1:8000/api/v2/jobs/{JOB_ID}/fallback-decision"

print(f"[*] Started auto-retry watchdog for job {JOB_ID}", flush=True)

while True:
    try:
        resp = requests.get(API_URL, timeout=10)
        if resp.status_code == 200:
            data = resp.json()
            status = data.get("status")
            progress = data.get("progress", 0)
            pending = data.get("pending_fallback")
            stage = data.get("current_stage", "")

            if status in ("complete", "failed", "cancelled"):
                print(f"[!] Job ended with status: {status}. Watchdog exiting.", flush=True)
                break

            if status == "waiting_approval" or pending is not None:
                print(f"[+] Detected {status} ({stage}) at {progress:.1f}%. Waiting 25s for Google quota cooldown...", flush=True)
                time.sleep(25)
                try:
                    retry_resp = requests.post(DECISION_URL, json={"action": "retry", "model": "gemini-3.7-flash"}, timeout=10)
                    print(f"[+] Sent retry decision: HTTP {retry_resp.status_code}, data={retry_resp.text[:100]}", flush=True)
                except Exception as post_err:
                    print(f"[-] Retry POST error: {post_err}", flush=True)
                time.sleep(10)
                continue
    except Exception as e:
        print(f"[-] Watchdog poll error: {e}", flush=True)

    time.sleep(5)
