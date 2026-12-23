import csv
import hashlib
import os
import re
import time
from collections import Counter
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from google import genai
from google.genai import errors, types
from pydantic import BaseModel, Field
from pypdf import PdfReader

load_dotenv()

MODEL_NAME = "gemini-flash-lite-latest"
CLAIMS_CSV = Path("claims.csv")
DOCUMENTS_DIR = Path("documents")
RESULTS_CSV = Path("results.csv")

# Free tier limit for Flash-Lite is ~15 RPM -> 4.2s spacing stays safely under ~14 RPM
MIN_REQUEST_INTERVAL_SEC = 4.2
MAX_RETRIES = 5

EXPENSE_POLICY = """
Categories (choose exactly one; if multiple line items exist, pick the category with the largest total amount):
- meal
- transport
- accommodation
- equipment
- software
- services
- other

Expense policy rules:
1. Meal: at most 30 EUR. Meal with a client: at most 80 EUR, with the client's name stated.
2. Transport: public transport is always approved. Taxi is approved only when it is for business.
3. Accommodation: at most 120 EUR per night.
4. Equipment, software and services: up to and including 200 EUR is approved. Over 200 EUR goes to MANUAL_REVIEW.
5. Alcohol is not reimbursed -> REJECTED.
6. Personal expenses are not reimbursed -> REJECTED.
7. Every claim must have a clear business purpose (vague descriptions like 'misc' or 'Expenses' with generic items violate this).
8. The amount in the claim must match the document.
9. The same document submitted more than once goes to MANUAL_REVIEW.
10. A credit note (negative amount) goes to MANUAL_REVIEW.
""".strip()


class ExpenseEvaluation(BaseModel):
    category: Literal[
        "meal",
        "transport",
        "accommodation",
        "equipment",
        "software",
        "services",
        "other",
    ] = Field(description="Exact expense category based on the largest line-item total.")
    amount_eur: float = Field(
        description="Total amount in EUR from the document (or claim if matching), rounded to 2 decimals."
    )
    decision: Literal["APPROVED", "REJECTED", "MANUAL_REVIEW"] = Field(
        description="Policy decision: APPROVED, REJECTED, or MANUAL_REVIEW."
    )
    reasoning: str = Field(
        description="1 to 2 clear, human-readable sentences explaining the decision. If MANUAL_REVIEW, explicitly state what the human reviewer should check."
    )


def extract_pdf_text(pdf_path: Path) -> str:
    """Extract clean text from all pages of a PDF document."""
    if not pdf_path.exists():
        return "[ERROR: Attached PDF file not found]"
    reader = PdfReader(str(pdf_path))
    pages = [page.extract_text() or "" for page in reader.pages]
    return "\n".join(pages).strip()


def normalize_content_hash(text: str) -> str:
    """Create a normalized SHA-256 fingerprint to detect duplicate receipts even if renamed."""
    cleaned = re.sub(r"\s+", " ", text).strip().lower()
    return hashlib.sha256(cleaned.encode("utf-8")).hexdigest()


def evaluate_with_gemini(
    client: genai.Client,
    claim: dict,
    pdf_text: str,
    duplicate_reasons: list[str],
) -> ExpenseEvaluation:
    """Call Gemini with structured output and retry handling for 429/503 errors."""
    duplicate_note = (
        "YES - " + "; ".join(duplicate_reasons)
        if duplicate_reasons
        else "NO"
    )

    prompt = f"""
You are an automated expense compliance auditor at Example Ltd.
Evaluate the employee expense claim against the attached PDF receipt/invoice and company policy.

{EXPENSE_POLICY}

--- CLAIM SUBMISSION ---
Claim ID: {claim['id']}
Employee: {claim['employee']}
Submitted Date: {claim['submitted_date']}
Claimed Amount (EUR): {claim['amount_eur']}
Employee Description: {claim['description']}
Attached Filename: {claim['document']}
Duplicate Submission Flag: {duplicate_note}

--- EXTRACTED PDF DOCUMENT TEXT ---
{pdf_text}

--- EVALUATION INSTRUCTIONS ---
1. Determine the single category from the allowed list. If a receipt contains multiple categories (e.g., hotel room + dinner + parking, or laptop + software + setup), assign the category of the line item with the largest total amount, and evaluate each line item against its respective policy limit.
2. Check if the claimed amount matches the document total. If they differ, flag/reject per policy.
3. Check for hidden policy violations in the PDF text:
   - Alcohol items (beer, wine, spirits/brandy, etc.) -> REJECTED.
   - Personal or non-business items (e.g., video games, game controllers, or late-night weekend leisure taxi rides disguised as business meetings) -> REJECTED.
   - Vague descriptions without a clear business purpose (e.g., 'misc', 'Expenses' with generic items) -> REJECTED or MANUAL_REVIEW (explain clearly).
   - Client meals must state the client's name and be <= 80 EUR; regular meals must be <= 30 EUR.
   - Accommodation must be <= 120 EUR per night (check number of nights on multi-night invoices).
   - Equipment, software, or services <= 200 EUR -> APPROVED; > 200 EUR -> MANUAL_REVIEW.
   - Credit notes (negative amount) -> MANUAL_REVIEW.
   - Duplicate submission flag = YES -> MANUAL_REVIEW.
4. Write 1-2 concise, readable sentences for `reasoning`. If `decision` is `MANUAL_REVIEW`, clearly tell the reviewer what specific item, threshold, duplicate, or credit note to verify.
""".strip()

    for attempt in range(1, MAX_RETRIES + 1):
        try:
            response = client.models.generate_content(
                model=MODEL_NAME,
                contents=prompt,
                config=types.GenerateContentConfig(
                    response_mime_type="application/json",
                    response_schema=ExpenseEvaluation,
                    temperature=0.1,
                ),
            )
            if response.parsed is not None:
                return response.parsed
            return ExpenseEvaluation.model_validate_json(response.text)

        except errors.APIError as e:
            status_code = getattr(e, "code", None)
            if status_code in (429, 503) and attempt < MAX_RETRIES:
                wait_time = (2 ** attempt) * 3
                print(
                    f"  [API {status_code}] Temporary rate/server limit on claim {claim['id']}. "
                    f"Retrying in {wait_time}s (attempt {attempt}/{MAX_RETRIES})..."
                )
                time.sleep(wait_time)
            else:
                raise
        except Exception as e:
            if attempt < MAX_RETRIES:
                wait_time = (2 ** attempt) * 2
                print(
                    f"  [Warning] Error on claim {claim['id']}: {e}. "
                    f"Retrying in {wait_time}s (attempt {attempt}/{MAX_RETRIES})..."
                )
                time.sleep(wait_time)
            else:
                raise

def main() -> None:
    api_key = os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError(
            "GEMINI_API_KEY is not set. Add it to your .env file or export it in your shell."
        )

    if not CLAIMS_CSV.exists():
        raise FileNotFoundError(f"Could not find {CLAIMS_CSV}")

    client = genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(api_version="v1beta"),
    )

    with CLAIMS_CSV.open(mode="r", encoding="utf-8-sig", newline="") as f:
        claims = list(csv.DictReader(f))

    print(f"Loaded {len(claims)} claims from {CLAIMS_CSV}.")

    # Pre-pass: extract PDF text and detect duplicates by filename AND by PDF text fingerprint
    pdf_texts: dict[str, str] = {}
    content_hashes: dict[str, str] = {}
    filename_counts = Counter(row["document"].strip() for row in claims)
    hash_counts: Counter[str] = Counter()

    for row in claims:
        claim_id = row["id"].strip()
        doc_name = row["document"].strip()
        text = extract_pdf_text(DOCUMENTS_DIR / doc_name)
        doc_hash = normalize_content_hash(text)
        pdf_texts[claim_id] = text
        content_hashes[claim_id] = doc_hash
        hash_counts[doc_hash] += 1

    results: list[dict] = []
    last_call_timestamp = 0.0

    for idx, row in enumerate(claims, start=1):
        claim_id = row["id"].strip()
        doc_name = row["document"].strip()
        claimed_amount = float(row["amount_eur"])
        doc_hash = content_hashes[claim_id]

        duplicate_reasons: list[str] = []
        if filename_counts[doc_name] > 1:
            duplicate_reasons.append(
                f"Filename '{doc_name}' was submitted {filename_counts[doc_name]} times"
            )
        if hash_counts[doc_hash] > 1:
            matching_ids = [
                c["id"].strip()
                for c in claims
                if content_hashes[c["id"].strip()] == doc_hash
            ]
            duplicate_reasons.append(
                f"Identical receipt content appears across claim IDs {', '.join(matching_ids)}"
            )

        # Enforce pacing to stay within Gemini Flash-Lite free tier RPM (~15 RPM)
        elapsed = time.time() - last_call_timestamp
        if last_call_timestamp > 0 and elapsed < MIN_REQUEST_INTERVAL_SEC:
            time.sleep(MIN_REQUEST_INTERVAL_SEC - elapsed)

        print(f"[{idx}/{len(claims)}] Processing claim #{claim_id} ({doc_name})...")
        last_call_timestamp = time.time()

        evaluation = evaluate_with_gemini(
            client=client,
            claim=row,
            pdf_text=pdf_texts[claim_id],
            duplicate_reasons=duplicate_reasons,
        )

        # Deterministic post-validation guardrails for strict policy rules
        final_amount = round(evaluation.amount_eur, 2)
        final_decision = evaluation.decision
        final_reasoning = " ".join(evaluation.reasoning.split())

        if (claimed_amount < 0 or final_amount < 0) and final_decision != "MANUAL_REVIEW":
            final_decision = "MANUAL_REVIEW"
            final_reasoning += (
                " Reviewer should verify this credit note (negative amount) against the original purchase."
            )

        if duplicate_reasons:
            other_claims = [
                f"#{c['id'].strip()} ({c['document'].strip()})"
                for c in claims
                if c["id"].strip() != claim_id
                and (
                    c["document"].strip() == doc_name
                    or content_hashes[c["id"].strip()] == doc_hash
                )
            ]
            other_list = ", ".join(other_claims)
            final_decision = "MANUAL_REVIEW"
            if other_list not in final_reasoning:
                final_reasoning = (
                    f"{final_reasoning.rstrip('.')}."
                    f" Reviewer should check duplicate document also submitted in claim {other_list}."
                )

        results.append(
            {
                "id": claim_id,
                "category": evaluation.category,
                "amount_eur": f"{final_amount:.2f}",
                "decision": final_decision,
                "reasoning": final_reasoning,
            }
        )

    with RESULTS_CSV.open(mode="w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=["id", "category", "amount_eur", "decision", "reasoning"],
        )
        writer.writeheader()
        writer.writerows(results)

    print(f"\nDone! Saved {len(results)} processed claims to {RESULTS_CSV}.")


if __name__ == "__main__":
    main()
