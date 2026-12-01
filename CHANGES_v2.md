# v2 — Grading reliability update

This update changes **how** sheets are graded so marks are consistent, traceable and checkable.
The UI flow is the same: Upload → Rubric → Grade → Review → Reports.

## What changed and why

### 1. Two-step grading (transcribe → grade)
`core/grading_engine.py`
- **Step 1, transcription:** the AI reads the handwriting **without seeing the rubric or model answers**.
  Before, it could "read" the expected answer into messy handwriting.
  Words it can't read are written as `[illegible]` instead of being guessed.
- **Step 2, grading:** the AI gets the rubric (sent as a cached system prompt), the transcription and,
  optionally, the page images. It returns a verdict for each rubric criterion
  (`met` / `partially_met` / `not_met`) and quotes the student's words as evidence.
- Removed the "award partial credit generously" instruction. Leniency now comes from the
  rubric and the faculty **Instructions** field only.

### 2. Marks are computed in code, not by the AI
`core/scoring.py`
- Marks are calculated from the rubric's `allocated_marks`. They can never exceed a criterion's or a question's maximum.
- **Every** rubric question appears in the result. Unattempted questions score 0. A question the AI skipped scores 0 **and is flagged**.
- Question numbers are matched leniently (`Q1`, `1.`, `Ans 1` and `Question 1` all count as the same question; so do `2(a)` and `2a`).
- **MCQs are checked deterministically** against the model answer's option letter. If two options are marked, the answer is flagged.
- If the raw total exceeds the exam total (choice questions), the total is capped and a warning is shown.
- Handwriting that isn't linked to any question is reported as a sheet-level warning.
- The rubric is checked before grading. For example, it warns when a question's criteria don't add up to its max marks.

### 3. Answers split across pages
Pages are transcribed in chunks (4 by default), and an answer that continues onto the next page or chunk is
stitched back together. The old version could keep only half of such an answer.

### 4. AI calls
`core/ai_client.py`
- **Claude** now uses forced tool use, so output always matches the schema.
  **Gemini** uses `response_schema`.
- **Truncated output is an error, not silently "repaired".** Claude retries once with a larger token limit.
  Before, cut-off output silently dropped the last questions.
- **The model is pinned per exam.** Grading never switches models mid-run. Each result stores
  `model_used` and `prompt_version`.
- **Prompt caching**: the rubric and question paper are cached across students (Claude), which cuts cost.

### 5. Better review flags
- `confidence_score` is no longer the AI's own guess. An answer is flagged when:
  - it contains `[illegible]` text,
  - **two grading passes disagree** (on by default; switch to 1 pass in ⚙️ Grading settings to save cost),
  - the AI explicitly marks it as uncertain,
  - an MCQ answer is ambiguous, or
  - the AI returned no assessment for the question.
- The review page shows *why* each answer was flagged, the transcription, and a per-criterion breakdown with evidence.

### 6. Audit trail
- The **AI's original marks are kept** (`ai_marks`) even after a faculty override.
- A reviewer name is required. Every decision goes into a new `review_log` table, shown on the Review page.
- "Approve all" now needs an explicit confirmation and is logged as `bulk_accept`.
- The Excel export has a new **Question Detail** sheet with AI marks vs final marks, reviewer, model and prompt version.

### 7. Student identity
- The student ID is the **PDF file name** (e.g. `Roll_101.pdf` → `Roll 101`). Before, a misread name could
  merge two students' results into one database row.
  The name read from the sheet is shown on the Review page for cross-checking.
- Original PDFs are matched to results by exact file name. Before, substring matching could attach Roll 1's sheet to Roll 12.

### 8. Accuracy Check page (new)
Grade ~30–50 sheets that teachers have already marked, upload the teacher marks as CSV (a template can be downloaded
from the page) and see:
- mean absolute error, % within ±1 mark, and leniency bias,
- results by question type and by question,
- the worst disagreements, and the % of big errors that the review flags caught.

Re-run it whenever you change the model or prompt.

### 9. Speed and security
- Students are graded **in parallel** (3 at a time by default, adjustable).
- **Login gate:** set `APP_PASSWORD`. The app will not run without it unless `ALLOW_NO_PASSWORD=1` is set (local use only).
  See DEPLOYMENT.md for data-privacy and persistence notes.

### 10. Bug fixes found along the way
- Annotated graded-sheet PDFs always failed (invalid font name `helv-bo`) and the error was hidden in the UI. Now fixed.
- Grading crashed when the exam hadn't been saved on the Upload page first (missing parent database row).
- Reloaded exams can now produce annotated PDFs again.
- Results that failed to load from the database were silently dropped. They are now logged.

## Upgrading
- Existing databases are migrated automatically. New columns are added and old results still load.
- Add `APP_PASSWORD` to your secrets or `.env` before deploying.
- Run the tests (the AI is mocked, so no API key is needed): `pip install pytest && python -m pytest -q`

## Suggested next steps
1. Run the Accuracy Check on a real calibration set before using marks officially.
2. Choice questions ("attempt any 4 of 6"): add best-N selection to the rubric model. Currently the total is capped and flagged.
3. Replace the shared password with university SSO.
