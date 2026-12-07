"""Auto-retry watchdog for APS V2 background jobs.
Automatically handles rate-limit approval pauses by waiting for quota cooldown and sending retry.
"""
import argparse
import os
import sys
import time
import requests


def main() -> int:
    parser = argparse.ArgumentParser(description="Auto-retry watchdog for APS V2 jobs")
    parser.add_argument("--job-id", default=os.getenv("BOOKDESK_JOB_ID", ""), help="Target job ID")
    parser.add_argument("--api-base", default=os.getenv("BOOKDESK_API_URL", "http://127.0.0.1:8000"), help="Backend base URL")
    parser.add_argument("--model", default=os.getenv("BOOKDESK_MODEL", ""), help="Fallback model override (optional)")
    parser.add_argument("--token", default=os.getenv("BOOKDESK_SESSION_TOKEN", ""), help="X-Session-Token if auth enabled")
    parser.add_argument("--cooldown", type=int, default=25, help="Cooldown seconds before sending retry")
    args = parser.parse_args()

    if not args.job_id:
        print("[-] Missing --job-id or BOOKDESK_JOB_ID env var.", file=sys.stderr, flush=True)
        return 2

    base = args.api_base.rstrip("/")
    api_url = f"{base}/api/v2/jobs/{args.job_id}"
    decision_url = f"{base}/api/v2/jobs/{args.job_id}/fallback-decision"
    headers = {"X-Session-Token": args.token} if args.token else {}

    print(f"[*] Started auto-retry watchdog for job {args.job_id}", flush=True)

    while True:
        try:
            resp = requests.get(api_url, headers=headers, timeout=10)
            if resp.status_code in (401, 403, 404):
                print(f"[!] Terminal HTTP {resp.status_code} for job {args.job_id}: {resp.text[:120]}. Exiting.", flush=True)
                return 1
            if resp.status_code != 200:
                print(f"[-] Unexpected HTTP {resp.status_code}: {resp.text[:120]}", flush=True)
                time.sleep(5)
                continue

            data = resp.json()
            status = data.get("status")
            progress = data.get("progress", 0)
            pending = data.get("pending_fallback")
            stage = data.get("current_stage", "")

            if status in ("complete", "completed", "failed", "cancelled"):
                print(f"[!] Job ended with status: {status}. Watchdog exiting.", flush=True)
                return 0

            if status == "waiting_approval" or pending is not None:
                print(f"[+] Detected {status} ({stage}) at {progress:.1f}%. Waiting {args.cooldown}s for quota cooldown...", flush=True)
                time.sleep(args.cooldown)
                payload = {"action": "retry"}
                chosen_model = args.model or (pending.get("current_model") if isinstance(pending, dict) else "")
                if chosen_model:
                    payload["model"] = chosen_model
                try:
                    retry_resp = requests.post(decision_url, json=payload, headers=headers, timeout=10)
                    print(f"[+] Sent retry decision: HTTP {retry_resp.status_code}, data={retry_resp.text[:100]}", flush=True)
                except Exception as post_err:
                    print(f"[-] Retry POST error: {post_err}", flush=True)
                time.sleep(10)
                continue
        except Exception as e:
            print(f"[-] Watchdog poll error: {e}", flush=True)

        time.sleep(5)


if __name__ == "__main__":
    raise SystemExit(main())
