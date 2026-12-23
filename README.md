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

The pipeline uses a **hybrid deterministic + AI architecture** to combine fast, exact rule enforcement with contextual document understanding:

1. **Pre-processing & Duplicate Detection (Python):**
   - Reads `claims.csv` and extracts text from every PDF in `documents/` using `pypdf`.
   - Computes both filename frequencies and normalized SHA-256 text fingerprints across all extracted PDFs so duplicate receipts are caught even when submitted under different filenames.
2. **Policy Evaluation via Structured LLM Output (`gemini-flash-lite-latest`):**
   - Sends each claim's metadata (`employee`, `submitted_date`, `amount_eur`, `description`), duplicate flags, extracted PDF text, and the 10 company policy rules to Gemini.
   - Uses a Pydantic `ExpenseEvaluation` schema to guarantee valid categories (`meal`, `transport`, `accommodation`, `equipment`, `software`, `services`, `other`), two-decimal EUR amounts, valid decisions (`APPROVED`, `REJECTED`, `MANUAL_REVIEW`), and clear explanations (including specific check instructions for `MANUAL_REVIEW`).
   - Multi-line invoices are categorized by the line item with the largest total amount while checking all individual items against policy limits (e.g., alcohol, personal items, per-night hotel caps, and business purpose).
3. **Post-Validation Guardrails & Rate-Limit Resilience (Python):**
   - Enforces deterministic overrides so credit notes (`amount_eur < 0`) and duplicate submissions always route to `MANUAL_REVIEW` with explicit reviewer notes.
   - Spaces requests at `4.2s` intervals (~14 RPM) to respect free-tier rate limits and uses exponential backoff retries to recover gracefully from temporary HTTP `429` or `503` responses without crashing.

---

## 4. What I Would Improve With More Time

- **Multimodal Vision / OCR Fallback for Scanned PDFs:** Currently, the pipeline extracts embedded digital text via `pypdf`. For scanned images or photographed receipts with little or no extractable text, I would detect empty/low-character extractions and pass the PDF page directly to Gemini's multimodal vision input (or run an OCR fallback).
- **Multi-Currency Conversion & Date Validation:** Add automatic exchange-rate lookup (e.g., ECB rates on the invoice date) for receipts issued in non-EUR currencies (such as RSD, HUF, USD, or GBP), as well as deterministic checks comparing the invoice date against the claim's `submitted_date`.
- **Two-Stage Line-Item Extraction + Deterministic Rule Engine:** Split processing into (1) structured line-item extraction via Gemini (vendor, date, invoice number, currency, and each line item's category/amount) and (2) a pure Python policy engine that computes totals, per-night hotel averages, and threshold checks deterministically—making threshold math 100% auditable and eliminating LLM arithmetic variance.
- **Checkpointing & Resumable Runs:** Persist progress incrementally (or cache completed claim IDs) so that if a run is interrupted mid-batch by a network drop or daily quota limit, rerunning resumes from the first unprocessed claim instead of re-spending API quota on already-completed rows.

---

## Bonus: Protecting the Pipeline from Regressions

To ensure prompt edits, model upgrades, or rule changes do not break existing behavior, I would implement an automated evaluation harness run in CI before merging changes:

1. **Golden Evaluation Dataset:** Maintain a curated, version-controlled set of ~30–50 representative claims and PDFs (`eval/golden_claims.csv` + `eval/expected_results.csv`) covering every policy rule and edge case (client vs. solo meals, alcohol, disguised personal items, multi-night hotels, >200 EUR equipment, amount mismatches, duplicates across renamed files, and credit notes).
2. **Deterministic Schema & Guardrail Unit Tests (`pytest`):** Run fast offline unit tests with mocked LLM responses to verify that Pydantic validation, duplicate content hashing, credit-note overrides, EUR rounding, and `429`/`503` retry logic never regress.
3. **Automated Eval Benchmark & Accuracy Thresholds:** Run the pipeline against the golden dataset with `temperature=0` whenever the prompt, policy text, or model version changes, asserting:
   - **100% pass rate** on strict rule outcomes (`decision` and `amount_eur`) for unambiguous policy cases.
   - **Zero false approvals** on policy violations (alcohol, personal expenses, amount mismatches, duplicates, and credit notes).
   - **LLM-as-a-Judge / Rubric Check** verifying that `MANUAL_REVIEW` explanations explicitly tell the human reviewer what to verify.
4. **Versioned Prompts & Diff Reports:** Store prompts as versioned templates (`prompts/v1.txt`) and output a side-by-side diff report highlighting any claim whose `category` or `decision` changed compared to the baseline commit.
