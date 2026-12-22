import base64
import subprocess
import tempfile
import csv
import json
import os
import sys
import time
import warnings
from pathlib import Path

warnings.filterwarnings("ignore", message=".*OpenSSL.*")
import requests

API_KEY = os.environ.get("GEMINI_API_KEY", "").strip()
if not API_KEY:
    print('ERROR: GEMINI_API_KEY is not set. Run: export GEMINI_API_KEY="your_key"')
    sys.exit(1)

MODEL = "gemini-3.5-flash-lite"
API_URL = f"https://generativelanguage.googleapis.com/v1beta/models/{MODEL}:generateContent"

TRACKER_CSV = Path("data/irev_tracker.csv")
RAW_LGA_DIR = Path("data/raw_lgas")
OUT_CSV = Path("data/extracted_results.csv")
OUT_JSON_DIR = Path("data/extracted_json")
OUT_JSON_DIR.mkdir(parents=True, exist_ok=True)

MAJOR_PARTIES = ["APC", "PDP", "LP", "NNPP", "ADC", "APGA", "SDP", "YPP"]

FIELDNAMES = [
    "lga_name", "ward_name", "pu_code", "pu_name",
    "registered_voters", "accredited_voters", "valid_votes",
    "spoiled_votes", "rejected_votes", "total_votes_cast", "party_sum",
    "needs_review", "review_reason",
    *MAJOR_PARTIES,
    "all_party_votes", "sheet_readable", "notes", "doc_url", "file_path",
]

PROMPT = """You are reading an official Nigerian INEC election result sheet (Form EC8A).
Extract the handwritten numbers carefully. If a box is blank or unreadable, use null.
Return ONLY valid JSON matching this exact structure:
{
  "registered_voters": integer or null,
  "accredited_voters": integer or null,
  "valid_votes": integer or null,
  "spoiled_votes": integer or null,
  "rejected_votes": integer or null,
  "total_votes_cast": integer or null,
  "party_votes": {"PARTY_ACRONYM": integer},
  "sheet_readable": true or false,
  "notes": "short note on blur, cancellations, or missing totals"
}
For party_votes, include every political party that has a written vote figure (even 0), using standard uppercase acronyms like APC, PDP, LP, NNPP, ADC, APGA, SDP, YPP. Extract Box #5 (Spoiled Ballot Papers) as spoiled_votes, Box #6 as rejected_votes, Box #7 as valid_votes, and Box #8 (Total Used Ballot Papers) as total_votes_cast. If a party figure disagrees with its written words, mention it in notes."""

def load_ward_lookup():
    lga_names = {}
    ward_lookup = {}
    if not RAW_LGA_DIR.exists():
        return ward_lookup

    for p in RAW_LGA_DIR.glob("*_lgas.json"):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            items = data.get("data", []) if isinstance(data, dict) else []
            for item in items:
                if not isinstance(item, dict):
                    continue
                obj = item.get("lga") if isinstance(item.get("lga"), dict) else item
                lid = str(obj.get("_id") or obj.get("id") or "")
                lname = str(obj.get("name") or item.get("name") or "")
                if lid:
                    lga_names[lid] = lname
        except Exception:
            pass

    for p in RAW_LGA_DIR.glob("*_wards.json"):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            wards = data.get("data", {}).get("wards", []) if isinstance(data, dict) else []
            for w in wards:
                if not isinstance(w, dict):
                    continue
                wid = str(w.get("_id") or "")
                lid = str(w.get("lga") or "")
                wname = str(w.get("name") or "")
                if wid:
                    ward_lookup[wid] = (lga_names.get(lid, ""), wname)
        except Exception:
            pass
    return ward_lookup

def to_int(val):
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val
    s = str(val).strip().replace(",", "")
    return int(s) if s.isdigit() else None

def call_gemini(img_path: Path):
    mime = "application/pdf" if img_path.suffix.lower() == ".pdf" else "image/jpeg"
    raw_bytes = img_path.read_bytes()
    if mime == "image/jpeg":
        with tempfile.NamedTemporaryFile(suffix=".jpg", delete=False) as tf:
            tmp = Path(tf.name)
        try:
            subprocess.run(["sips", "-Z", "1800", "-s", "formatOptions", "75", str(img_path), "--out", str(tmp)],
                           check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            raw_bytes = tmp.read_bytes()
        except Exception:
            pass
        finally:
            tmp.unlink(missing_ok=True)
    b64 = base64.b64encode(raw_bytes).decode("utf-8")
    payload = {
        "contents": [{
            "parts": [
                {"text": PROMPT},
                {"inline_data": {"mime_type": mime, "data": b64}},
            ]
        }],
        "generationConfig": {
            "responseMimeType": "application/json",
            "temperature": 0,
            "thinkingConfig": {"thinkingLevel": "LOW"},
        },
    }
    headers = {"x-goog-api-key": API_KEY, "Content-Type": "application/json"}

    for attempt in range(5):
        try:
            resp = requests.post(API_URL, headers=headers, json=payload, timeout=90)
        except requests.exceptions.RequestException as exc:
            wait = 10 * (attempt + 1)
            print(f"  Network timeout ({exc}), retrying in {wait}s...")
            time.sleep(wait)
            continue
        if resp.status_code == 200:
            parts = resp.json()["candidates"][0]["content"]["parts"]
            text = "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()
            if text.startswith("```"):
                text = text.strip("`").replace("json\n", "", 1).strip()
            return json.loads(text)
        if resp.status_code in (400, 401, 403):
            raise SystemExit(f"API error {resp.status_code}: {resp.text[:300]}")
        if resp.status_code in (429, 500, 502, 503, 504):
            wait = 12 * (attempt + 1)
            print(f"  Rate limit/server busy ({resp.status_code}), waiting {wait}s...")
            time.sleep(wait)
            continue
        resp.raise_for_status()
    raise RuntimeError("Max retries exceeded")

def main():
    if not TRACKER_CSV.exists():
        print("ERROR: data/irev_tracker.csv not found.")
        sys.exit(1)

    limit = int(sys.argv[1]) if len(sys.argv) > 1 else None
    ward_lookup = load_ward_lookup()

    done_files = set()
    if OUT_CSV.exists():
        with OUT_CSV.open("r", newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                if r.get("file_path"):
                    done_files.add(r["file_path"])

    targets = []
    seen_targets = set()
    with TRACKER_CSV.open("r", newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            fp = (r.get("file_path") or "").strip()
            if r.get("status") == "uploaded" and fp and fp not in done_files and fp not in seen_targets:
                if Path(fp).exists():
                    seen_targets.add(fp)
                    targets.append(r)

    if limit:
        targets = targets[:limit]

    print(f"Sheets to extract: {len(targets)} (already done: {len(done_files)})")
    if not targets:
        print("Nothing new to process.")
        return

    write_header = not OUT_CSV.exists()
    with OUT_CSV.open("a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=FIELDNAMES)
        if write_header:
            writer.writeheader()

        for idx, row in enumerate(targets, 1):
            fp = Path(row["file_path"])
            pu_code = row.get("pu_code", "")
            lga_name, ward_name = ward_lookup.get(row.get("ward_id", ""), ("", ""))
            print(f"[{idx}/{len(targets)}] Reading {pu_code} ({row.get('pu_name', '')})...")

            try:
                data = call_gemini(fp)
            except Exception as exc:
                print(f"  FAILED: {exc}")
                continue

            safe_name = fp.stem
            (OUT_JSON_DIR / f"{safe_name}.json").write_text(json.dumps(data, indent=2), encoding="utf-8")

            raw_pv = data.get("party_votes")
            party_votes = {}
            if isinstance(raw_pv, dict):
                for k, v in raw_pv.items():
                    iv = to_int(v)
                    if iv is not None:
                        party_votes[str(k).strip().upper()] = iv

            reg = to_int(data.get("registered_voters"))
            acc = to_int(data.get("accredited_voters"))
            val = to_int(data.get("valid_votes"))
            spo = to_int(data.get("spoiled_votes"))
            rej = to_int(data.get("rejected_votes"))
            tot = to_int(data.get("total_votes_cast"))
            party_sum = sum(party_votes.values()) if party_votes else None
            readable = bool(data.get("sheet_readable", True))

            reasons = []
            if not readable:
                reasons.append("low_readability")
            if party_sum is not None and val is not None and party_sum != val:
                reasons.append(f"party_sum({party_sum})!=valid({val})")
            spo_val = spo or 0
            if val is not None and rej is not None and tot is not None and (val + rej + spo_val) != tot:
                reasons.append(f"valid+rej+spoiled({val + rej + spo_val})!=total({tot})")
            if acc is not None and val is not None and (val + (rej or 0)) > acc:
                reasons.append("over_voting_flag")
            if party_sum is None:
                reasons.append("no_party_votes_read")

            out_row = {
                "lga_name": lga_name,
                "ward_name": ward_name,
                "pu_code": pu_code,
                "pu_name": row.get("pu_name", ""),
                "registered_voters": reg if reg is not None else "",
                "accredited_voters": acc if acc is not None else "",
                "valid_votes": val if val is not None else "",
                "spoiled_votes": spo if spo is not None else "",
                "rejected_votes": rej if rej is not None else "",
                "total_votes_cast": tot if tot is not None else "",
                "party_sum": party_sum if party_sum is not None else "",
                "needs_review": "YES" if reasons else "NO",
                "review_reason": "; ".join(reasons),
                "all_party_votes": json.dumps(party_votes, sort_keys=True),
                "sheet_readable": str(readable),
                "notes": str(data.get("notes") or ""),
                "doc_url": row.get("doc_url", ""),
                "file_path": str(fp),
            }
            for party in MAJOR_PARTIES:
                out_row[party] = party_votes.get(party, "")

            writer.writerow(out_row)
            f.flush()
            print(f"  -> Valid: {val} | Party sum: {party_sum} | Needs review: {out_row['needs_review']}")
            time.sleep(5)

    print(f"Done! Results saved to {OUT_CSV}")

if __name__ == "__main__":
    main()
