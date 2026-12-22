# INEC IReV Automated Election Collation & Audit Pipeline

An end-to-end Python and AI vision pipeline that automatically collects handwritten Form EC8A polling unit result sheets from INEC's IReV portal, extracts voter counts and party scores via the Gemini API, audits sheet arithmetic automatically, and collates verified results into clean spreadsheets.

---

## Problem Statement

When INEC uploads Form EC8A polling unit result sheets to the IReV portal, they are published as photos of handwritten paper forms. Manually opening thousands of images, transcribing numbers into spreadsheets, and checking arithmetic by hand is slow, labor-intensive, and prone to human error.

This project demonstrates a working, automated workflow that replaces manual data entry and narrows human review down to only the sheets with real mathematical or clerical discrepancies.

---

## How the Pipeline Works

1. **Automated Collection (`irev_poll.py`):** Connects to INEC IReV endpoints to track upload coverage (`irev_tracker.csv`) and download Form EC8A result sheet images.
2. **AI Handwriting Extraction (`extract_votes.py`):** Sends each Form EC8A image to Google's Gemini API (`gemini-3.5-flash-lite`) using a structured prompt to extract voter metrics (Registered, Accredited, Spoiled, Rejected, Valid, and Total Used Ballots) alongside individual party scores.
3. **Automated Arithmetic Auditing (`extract_votes.py`):** Validates every extracted sheet against four integrity rules:
   - `sum(party_votes) == valid_votes` (Box #7)
   - `valid_votes + rejected_votes + spoiled_votes == total_votes_cast` (Box #8)
   - `(valid_votes + rejected_votes) <= accredited_voters` (over-voting check)
   - Legibility and figures-vs-words consistency flags
4. **Targeted Verification & Collation:** Clean sheets are cleared automatically (`needs_review = NO`). Only flagged sheets (`needs_review = YES`) are visually verified against the original IReV images before rolling up into Ward/LGA totals and Turnout %.

---

## Pilot Results: 2026 INEC Mock Exercise (Zamfara State)

Tested on **35 uploaded polling unit sheets** across **19 wards** in **Shinkafi** and **Zurmi** LGAs, Zamfara State.

| LGA | Wards | Registered Voters | Accredited Voters | Valid Votes | Rejected Votes | Turnout % |
| :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **Shinkafi** | 10 | 14,001 | 217 | 206 | 9 | 1.55% |
| **Zurmi** | 9 | 10,401 | 176 | 176 | 0 | 1.69% |
| **Grand Total** | **19** | **24,402** | **393** | **382** | **9** | **1.61%** |

### Audit Highlights
- **88.6% Straight-Through Processing:** 31 of 35 sheets passed all automated math checks immediately.
- **4 Real Edge Cases Caught & Resolved:**
  - **2 Spoiled Ballot Cases** (`36/14/04/012` Kwangwam I & `36/11/04/019` Jangeru II): Total used ballots exceeded `valid + rejected` by 1 due to Box #5 spoiled ballot papers.
  - **1 Figures vs. Words Mismatch** (`36/11/05/012` Angawa / Bakin Buga Buga): Presiding Officer wrote `0` in figures and `ONE` in words for party `UP`; reconciling `UP = 1` balanced the sheet.
  - **1 Transposed Totals Error** (`36/11/08/006` Magaji Dango I): Presiding Officer swapped Box #7 (`14`) and Box #8 (`13`); individual party scores confirmed `13` valid + `1` rejected = `14` accredited/used ballots.
- **Post-Audit Patch:** `extract_votes.py` was updated to extract Box #5 (`spoiled_votes`), factor spoiled ballots into total-ballot validation, evaluate over-voting strictly against `(valid + rejected) > accredited_voters`, and flag figures-vs-words mismatches in `notes`.

---

## Repository Contents

| File | Description |
| :--- | :--- |
| `irev_poll.py` | Scraper script to poll IReV endpoints, log upload coverage, and download Form EC8A images. |
| `extract_votes.py` | Patched Gemini OCR & automated arithmetic auditing script. |
| `IReV Zamfara Mock Result.xlsx` | Final audited workbook (`irev_tracker`, `extracted_results_clean`, and `LGA_Summary`). |
| `INEC IReV Automated Election Collation & Audit Report...pdf` | Full end-to-end project documentation and pilot audit report. |

---

## Tech Stack

- **Language:** Python 3
- **AI / OCR:** Google Gemini API (`gemini-3.5-flash-lite`)
- **Data Processing & Reporting:** CSV, JSON, Google Sheets / Excel Pivot Tables

---

## Quick Start

1. **Clone the repository:**

   ```bash
   git clone https://github.com/Grey-Lemur/irev-election-audit-pipeline.git
   cd irev-election-audit-pipeline
   ```

2. **Set your Gemini API key:**

   ```bash
   export GEMINI_API_KEY="your_api_key_here"
   ```

3. **Configure target links & run the pipeline:**
   - Update the target election/LGA endpoints in `irev_poll.py` and run it to download Form EC8A sheets.
   - Run the OCR and audit script:

   ```bash
   python3 extract_votes.py
   ```

---

## Scaling Considerations

- **API Quota:** Small pilot batches fit within the Gemini API free tier, while state-wide or nationwide runs (thousands of polling units) require a pay-as-you-go Gemini API billing tier.
- **Throughput:** Adding parallel workers (e.g., Python's `ThreadPoolExecutor`) enables concurrent image processing for election-day scale.
