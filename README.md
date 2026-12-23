# Expense Processing AI Pipeline

An automated Python pipeline that evaluates employee expense claims (`claims.csv`) against attached PDF invoices/receipts (`documents/`) and Example Ltd's expense policy, outputting structured decisions and human-readable explanations to `results.csv`.

---

## 1. How to Run the Pipeline & Set the API Key

### Prerequisites
- Python 3.10 or higher
- A Google Gemini API key from [Google AI Studio](https://google.com)

### Installation
1. Clone the repository and navigate into the project directory:
   ```bash
   git clone <your-repo-url>
   cd <your-repo-folder>
   ```
2. Create and activate a virtual environment:
   - **Windows:**
     ```bash
     python -m venv venv
     venv\Scripts\activate
     ```
   - **macOS / Linux:**
     ```bash
     python3 -m venv venv
     source venv/bin/activate
     ```
3. Install dependencies:
   ```bash
   pip install -r requirements.txt
   ```

### Setting the API Key
Create a `.env` file in the root directory (see `.env.example`) and add your API key:
```env
GEMINI_API_KEY=your_api_key_here
```
Alternatively, export it directly in your terminal session:
- **Windows (Command Prompt):** `set GEMINI_API_KEY=your_api_key_here`
- **Windows (PowerShell):** `$env:GEMINI_API_KEY="your_api_key_here"`
- **macOS / Linux:** `export GEMINI_API_KEY="your_api_key_here"`

### Running the Pipeline
Ensure `claims.csv` and the `documents/` folder are in the project root, then run:
```bash
python pipeline.py
```
The script processes all 40 claims and writes the output to `results.csv`.

---

## 2. AI Model & Service Used

- **Provider & SDK:** Google Gemini API via the official `google-genai` Python SDK (`v1beta` endpoint).
- **Model:** `gemini-flash-lite-latest`
- **Why this model:**
  - **Free-tier quota headroom:** On the Gemini free tier, Flash-Lite models support ~15 requests per minute (RPM) and ~500 requests per day, comfortably covering all 40 documents in a single run (~2.8 minutes) without hitting daily caps.
  - **Structured Output reliability:** Combined with Pydantic (`response_schema`), `gemini-flash-lite-latest` reliably enforces strict enum values for `category` and `decision`, rounded EUR amounts, and concise 1–2 sentence explanations at low latency.

---

## 3. How the Pipeline Arrives at Its Results

1. **Pre-processing & Duplicate Detection (Python):**
   - Reads `claims.csv` and extracts text from every PDF in `documents/` using `pypdf`.
   - Computes both filename frequencies and normalized SHA-256 text fingerprints across all extracted PDFs so duplicate receipts are caught even when submitted under different filenames.
2. **Policy Evaluation via Structured LLM Output (`gemini-flash-lite-latest`):**
   - Sends each claim's metadata (`employee`, `submitted_date`, `amount_eur`, `description`), duplicate flags, extracted PDF text and policy rules to Gemini.
   - Uses a Pydantic `ExpenseEvaluation` schema to guarantee valid categories (`meal`, `transport`, `accommodation`, `equipment`, `software`, `services`, `other`), two-decimal EUR amounts, valid decisions (`APPROVED`, `REJECTED`, `MANUAL_REVIEW`), and clear explanations (including specific check instructions for `MANUAL_REVIEW`).
   - Multi-line invoices are categorized by the line item with the largest total amount while checking all individual items against policy limits (e.g., alcohol, personal items, per-night hotel caps, and business purpose).
3. **Post-Validation Guardrails & Rate-Limit Resilience (Python):**
   - Enforces deterministic overrides so credit notes (`amount_eur < 0`) and duplicate submissions always route to `MANUAL_REVIEW` with explicit reviewer notes.
   - Spaces requests at `4.2s` intervals (~14 RPM) to respect free-tier rate limits and uses exponential backoff retries to recover gracefully from temporary HTTP `429` or `503` responses without crashing.

The logic behind processing was that parts of processing that can be done manually in code, meaning, deterministically, should be done in code and not left to LLM to do. Parts that would take too much time to code or practically impossible to code should be left to LLM.

---

## 4. What I Would Improve With More Time

- **Multimodal Vision / OCR Fallback for Scanned PDFs:** Currently, the pipeline extracts embedded digital text via `pypdf`. For scanned images or photographed receipts with little or no extractable text, I would detect empty/low-character extractions and pass the PDF page directly to Gemini's multimodal vision input (or run an OCR fallback).
- **Multi-Currency Conversion & Date Validation:** Add automatic exchange-rate lookup (e.g., ECB rates on the invoice date) for receipts issued in non-EUR currencies (such as RSD, HUF, USD, or GBP), as well as deterministic checks comparing the invoice date against the claim's `submitted_date` if needed.
- **Separate Fact Extraction from Policy Rules:** Right now, the model reads the receipt and applies the policy rules in a single step. One way of improving is splitting this into two stages: let the model purely extract structured line items from the PDF (each item's category, amount, night count, and flags like alcohol or personal use), and let plain Python code handle all the math, category totals, and threshold checks. That way, bigger part of processing is deterministic (but can be bad if there is a lot of policy rules because then it requires a lot of if-else asking in code base).
- **Checkpointing & Resumable Runs:** Persist progress incrementally (or cache completed claim IDs) so that if a run is interrupted by a network drop or daily quota limit, rerunning resumes from the first unprocessed claim instead of re-spending API quota on already-completed rows (if even possible to process it in one quota span).

---

## Bonus: Protecting the Pipeline from Regressions

Some of the points I would consider if implementing regression protection:

1. Maintain set of representative claims and PDFs (for example: `eval/golden_claims.csv` + `eval/expected_results.csv`) covering all policy rules and edge cases.
2. Make `pytest` tests if needed to confirm that pure Python part of system is working properly (especially if bigger part of system is pure Python code as mentioned earlier in text).
3. On model, prompt or policy changes run processing on representative set and confirm that policy rules apply, along with having zero false approvals (since they are detrimental to system).
4. Keep prompt changes history and running processing on multiple version confirming that results are the same (in case that policy rules does not change).
