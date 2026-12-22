import csv
import hashlib
import json
import random
import sys
import time
import warnings
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import urljoin

warnings.filterwarnings("ignore", message=".*OpenSSL.*")
import requests

BASE_API = "https://dolphin-app-sleqh.ondigitalocean.app/api/v1"
ELECTION_ID = sys.argv[1] if len(sys.argv) > 1 else "6b095ccf8c06f4001e6180b2"

OUT_DIR = Path("data")
RAW_LGA_DIR = OUT_DIR / "raw_lgas"
RAW_WARD_DIR = OUT_DIR / "raw_wards"
IMG_DIR = Path("downloads/ec8a")
TRACKER_CSV = OUT_DIR / "irev_tracker.csv"

RAW_LGA_DIR.mkdir(parents=True, exist_ok=True)
RAW_WARD_DIR.mkdir(parents=True, exist_ok=True)
IMG_DIR.mkdir(parents=True, exist_ok=True)

HEADERS = {
    "User-Agent": "Mozilla/5.0",
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://inecelectionresults.ng/",
    "Origin": "https://inecelectionresults.ng",
}

FIELDNAMES = [
    "checked_utc", "election_id", "ward_id", "pu_code", "pu_name",
    "status", "result_updated_time", "doc_url", "file_hash", "file_path", "note"
]

def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()

def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()

def get_json_with_retry(session: requests.Session, url: str, params: Optional[dict] = None, retries: int = 4):
    for attempt in range(retries):
        resp = session.get(url, params=params, headers=HEADERS, timeout=25)
        if resp.status_code == 200:
            return resp.json()
        if resp.status_code in (429, 500, 502, 503, 504):
            time.sleep((2 ** attempt) + random.uniform(0.3, 1.0))
            continue
        resp.raise_for_status()
    raise RuntimeError(f"Retries exhausted for {url}")

def extract_ids(payload, entity_key: str):
    items = []
    if isinstance(payload, dict):
        if isinstance(payload.get("data"), list):
            items = payload["data"]
        elif isinstance(payload.get("data"), dict) and isinstance(payload["data"].get(entity_key + "s"), list):
            items = payload["data"][entity_key + "s"]
        elif isinstance(payload.get(entity_key + "s"), list):
            items = payload[entity_key + "s"]
    elif isinstance(payload, list):
        items = payload

    results = []
    seen = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        obj = item.get(entity_key)
        if isinstance(obj, dict):
            eid = str(obj.get("_id") or obj.get("id") or "")
            ename = str(obj.get("name") or item.get("name") or "")
        elif isinstance(obj, str) and len(obj) >= 12:
            eid = obj
            ename = str(item.get("name") or "")
        else:
            eid = str(item.get("_id") or item.get("id") or "")
            ename = str(item.get("name") or "")

        if eid and eid not in seen:
            seen.add(eid)
            results.append((eid, ename))
    return results

def extract_pus(payload):
    if isinstance(payload, dict) and isinstance(payload.get("data"), list):
        return payload["data"]
    return payload if isinstance(payload, list) else []

def find_doc_url(item: dict) -> str:
    doc = item.get("document")
    if isinstance(doc, dict):
        for key in ("url", "document_url", "doc_url", "file_url", "image_url", "rem_url"):
            val = doc.get(key)
            if isinstance(val, str) and val.startswith("http"):
                return val
            if isinstance(val, str) and val.startswith("/"):
                return urljoin("https://inc-s3-cache.incportals.com/", val)
    return ""

def download_file(session: requests.Session, doc_url: str, tag: str):
    resp = session.get(doc_url, headers=HEADERS, timeout=40)
    resp.raise_for_status()
    content = resp.content
    digest = sha256_bytes(content)
    ctype = resp.headers.get("Content-Type", "").lower()
    ext = ".pdf" if "pdf" in ctype or doc_url.lower().endswith(".pdf") else ".jpg"
    safe_tag = "".join(c if c.isalnum() or c in "-_" else "_" for c in tag)
    path = IMG_DIR / f"{safe_tag}_{digest[:12]}{ext}"
    if not path.exists():
        path.write_bytes(content)
    return str(path), digest

def append_rows(rows):
    if not rows:
        return
    write_header = not TRACKER_CSV.exists()
    with TRACKER_CSV.open("a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDNAMES)
        if write_header:
            writer.writeheader()
        writer.writerows(rows)

def run_election(election_id: str, download_docs: bool = True):
    session = requests.Session()
    seen_docs = set()

    if TRACKER_CSV.exists():
        with TRACKER_CSV.open("r", newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                if r.get("election_id") == election_id and r.get("doc_url"):
                    seen_docs.add((r.get("pu_code", ""), r["doc_url"]))

    print(f"Fetching LGAs for election {election_id}...")
    lga_payload = get_json_with_retry(session, f"{BASE_API}/elections/{election_id}/lga")
    (RAW_LGA_DIR / f"{election_id}_lgas.json").write_text(json.dumps(lga_payload, indent=2), encoding="utf-8")
    lgas = extract_ids(lga_payload, "lga")
    print(f"Found {len(lgas)} LGAs.")

    total_pus = 0
    total_downloaded = 0

    for i, (lga_id, lga_name) in enumerate(lgas, 1):
        ward_payload = get_json_with_retry(session, f"{BASE_API}/elections/{election_id}/lga/{lga_id}")
        (RAW_LGA_DIR / f"{lga_id}_wards.json").write_text(json.dumps(ward_payload, indent=2), encoding="utf-8")
        wards = extract_ids(ward_payload, "ward")
        print(f"[{i}/{len(lgas)}] LGA {lga_name or lga_id}: {len(wards)} wards")

        for j, (ward_id, ward_name) in enumerate(wards, 1):
            rows = []
            try:
                pu_payload = get_json_with_retry(
                    session,
                    f"{BASE_API}/elections/{election_id}/pus",
                    params={"ward": ward_id},
                )
            except Exception as exc:
                print(f"  Ward {j}/{len(wards)} ERROR: {exc}")
                continue

            (RAW_WARD_DIR / f"{ward_id}.json").write_text(json.dumps(pu_payload, indent=2), encoding="utf-8")
            pus = extract_pus(pu_payload)
            ward_new = 0

            for item in pus:
                pu_code = str(item.get("pu_code") or "")
                pu_name = str(item.get("name") or "")
                doc = item.get("document") if isinstance(item.get("document"), dict) else {}
                doc_url = find_doc_url(item)
                has_doc = bool(doc_url or doc.get("status") == 1)
                status = "uploaded" if has_doc else "pending"
                updated_ts = str(item.get("result_updated_time") or "")
                file_hash = ""
                file_path = ""
                note = ""

                if download_docs and doc_url:
                    if (pu_code, doc_url) in seen_docs:
                        continue
                    try:
                        file_path, file_hash = download_file(session, doc_url, pu_code or ward_id)
                        seen_docs.add((pu_code, doc_url))
                        ward_new += 1
                        total_downloaded += 1
                    except Exception as exc:
                        status = "download_error"
                        note = str(exc)

                rows.append({
                    "checked_utc": utc_now(),
                    "election_id": election_id,
                    "ward_id": ward_id,
                    "pu_code": pu_code,
                    "pu_name": pu_name,
                    "status": status,
                    "result_updated_time": updated_ts,
                    "doc_url": doc_url,
                    "file_hash": file_hash,
                    "file_path": file_path,
                    "note": note,
                })
                total_pus += 1

            append_rows(rows)
            print(f"  Ward {j}/{len(wards)} ({ward_name or ward_id}): {len(pus)} PUs, {ward_new} new downloads")
            time.sleep(random.uniform(0.5, 1.2))

    print(f"Done! Logged {total_pus} PU records and downloaded {total_downloaded} new sheets.")

if __name__ == "__main__":
    run_election(ELECTION_ID, download_docs=True)
