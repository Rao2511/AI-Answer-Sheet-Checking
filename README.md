# upGrad School of Technology — AI Answer Sheet Grader

An end-to-end AI-assisted exam evaluation platform for scanned handwritten PDFs and mobile photos. Built with a **FastAPI** serverless backend and responsive SPA frontend on **Vercel** (`https://ai-answer-sheet-checking.vercel.app/`), backed by **Supabase PostgreSQL** (with local **SQLite** fallback and a companion **Streamlit** UI).

---

## Table of Contents
1. [Key Features](#key-features)
2. [How to Use (Step-by-Step Guide)](#how-to-use-step-by-step-guide)
3. [Project Architecture & File Map](#project-architecture--file-map)
4. [REST API Reference](#rest-api-reference)
5. [Local Setup & Environment Variables](#local-setup--environment-variables)
6. [Testing](#testing)

---

## Key Features

### 1. Capture & Document Preprocessing (`core/pdf_processor.py`, `core/handwriting_ocr.py`)
- **PDFs & Phone Photos:** Accepts multi-page scanned PDFs as well as mobile camera photos (`.jpg`, `.jpeg`, `.png`, `.webp`). Photos are EXIF-transposed and normalized into clean single-page PDFs (`normalize_uploaded_sheet_to_pdf`) so annotation and downloads work uniformly.
- **Automatic Deskewing:** Uses horizontal projection profile variance (`deskew_image`) to straighten tilted scans and camera captures cleanly.
- **Illumination & Shadow Cleaning:** Flattens uneven camera/scanner lighting (`clean_illumination_shadows`) while keeping colored ink hues vivid, plus autocontrast, contrast boost, and stroke sharpening (`enhance_handwriting_image`).
- **Manual Orientation Controls:** Per-sheet rotation dropdown (`0°`, `90°`, `180°`, `270°`) for sideways scans.
- **DPDP Privacy Option:** `mask_top_header_band` helper supports masking the Page 1 top header strip before sending images to external AI APIs; roll numbers are used as file identifiers.
- **Question Block Region Extraction:** Normalized `[ymin, xmin, ymax, xmax]` bounding boxes detected during transcription are cropped on demand (`crop_question_region`) for visual inspection inside Manual Review and Student Reports.

### 2. Handwriting OCR & Symbolic Formula Recognition (`core/grading_engine.py`, `core/math_parser.py`)
- **Two-Step Rubric-Blind Pipeline:** Step 1 transcribes student handwriting **without seeing the rubric or model answers**, preventing the AI from hallucinating expected answers into messy handwriting. Unreadable strokes are tagged `[illegible]`.
- **Multi-Page Continuation Stitching:** Processes pages in chunks (`merge_transcriptions`) and stitches answers that continue across page breaks.
- **Symbolic & Numeric Math Parser (`core/math_parser.py`):** Safe Python AST verifier parses LaTeX fractions (`\frac`), roots (`\sqrt`), exponents, trig/log functions, percentages, equations, and implicit multiplication (`2x`, `3(x+1)`). Verifies equivalent numeric and algebraic forms (e.g., `1/2 == 0.5 == 50%`, `(x+1)^2 == x^2 + 2x + 1`) via multi-point identity checks while ignoring English prose words.
- **KaTeX Formula Rendering:** Transcribed `$...$` and `$$...$$` math expressions render crisply across OCR Preview, Manual Review, and Student Reports.

### 3. Rubric Parsing & Deterministic Semantic Grading (`core/rubric_parser.py`, `core/scoring.py`)
- **Rubric & Question Paper Parser:** Extracts structured questions (`mcq`, `subjective`, `numerical`, `mathematical`), max marks, step-by-step criteria, model answers, and optional section rules from `.docx` and `.pdf` uploads.
- **Interactive Rubric Editor:** Edit exam titles, total marks, instructions, per-question model answers, criterion allocations, and **Best-N-of-M** `choice_rules` before grading.
- **Criterion-Level Verdicts & Code Scoring:** The AI assigns per-criterion verdicts (`met`, `partially_met`, `not_met`) with supporting evidence quotes and error deduction notes. Python (`core/scoring.py`) computes exact totals so scores never exceed rubric caps, unattempted questions score `0`, and extra optional questions are excluded automatically.
- **Deterministic MCQ Checking:** Extracts single selected option letters (`_single_option`), scores strictly against the rubric's answer key, and flags multi-marked or ambiguous choices.
- **1-Pass or 2-Pass Consistency Audit:** Optional 2-pass grading (`apply_second_pass`) compares independent AI runs and flags questions where scores diverge beyond threshold.

### 4. Multi-Provider AI Evaluation Engine (`core/ai_client.py`)
- **Anthropic Claude:** Structured tool-use JSON schemas and prompt caching (`CLAUDE_MODELS` + dynamic account model listing).
- **Google Gemini:** Structured `response_schema` JSON enforcement, optional context caching, and support for fine-tuned `tunedModels/...` IDs.
- **Custom Trained / OpenAI-Compatible VLM Endpoints:** Connect self-hosted or fine-tuned multimodal models (e.g., Qwen2.5-VL LoRA, vLLM, RunPod, Modal, Groq/Together Llama Vision) via OpenAI-compatible `/chat/completions`.
- **Pinned Per-Exam Model & Per-User API Keys:** Prevents mid-exam model drift and persists encrypted/database-stored API keys per user.

### 5. Human-in-the-Loop Review & Divergence Auditing (`api/index.py`, `public/app.js`)
- **Automatic Review Queue (`🔍 Manual Review`):** Flags answers containing `[illegible]` ink, missing assessments, ambiguous MCQs, 2-pass score disagreements, symbolic math mismatches on full-score items, or AI-flagged uncertainty.
- **Visual Cross-Check:** Displays cropped handwritten image blocks beside the transcription, rubric criterion breakdown, error notes, and override controls.
- **Preserved AI Baseline & Audit Trail:** Original `ai_marks` are preserved permanently even after manual overrides; every decision logs to `review_log`.
- **AI vs Human Divergence Flagging:** Highlights overridden scores with `AI → Human` delta badges and lists sheets whose totals diverged.

### 6. Reports, Analytics & Exports (`core/report_generator.py`, `core/pdf_annotator.py`)
- **Annotated Graded Sheet PDFs:** Color-coded answer bounding boxes, score badges, summary banner on Page 1, and margin feedback notes.
- **Student Report Card PDFs:** Per-student itemized scorecard PDF.
- **Class Analytics (`📊 Class Analytics`):** KPI metrics (Total Students, Class Average, Highest, Lowest, Pass Rate) and `Chart.js` visualizations for student scores and question-wise averages.
- **Export Hub (`📥 Export & Downloads`):** Multi-sheet Excel workbook (`.xlsx`), `.csv` summary, individual PDFs, and full exam `.zip` bundles.

### 7. Accuracy Benchmark (`🎯 Accuracy Check`, `core/evaluation.py`)
- Upload a teacher-graded CSV (`student_id,question_number,teacher_marks`) to benchmark original AI marks against human scores.
- Computes **Mean Absolute Error (MAE)**, **Exact Match %**, **Within ±1 Mark %**, **Bias (AI − Teacher)**, **Student Total Correlation ($r$)**, **Worst Discrepancies**, and **🚩 Flagged Divergent Sheets**.

### 8. Model Training & Faculty Calibration Hub (`🧠 Model Training`, `core/training.py`)
- **Active In-Context Calibration (Zero GPU):** Sync manually reviewed/overridden answers from graded sessions or manually add calibration examples into `calibration_examples`; subject-matched exemplars are injected automatically into `build_grading_system_prompt`.
- **Fine-Tuning Dataset Export (`.jsonl`):** Tracks SFT sample readiness and exports verified grading pairs in **Google Gemini SFT** (`contents`) or **Qwen2.5 / OpenAI Chat** (`messages`) `.jsonl` format.
- **Training Script Generator:** One-click download of `train_grader_model.py` supporting both Google Gemini supervised tuning (`--mode gemini`) and Hugging Face `peft` QLoRA fine-tuning (`--mode lora`).
- **Custom Model Connector:** Configure and test tuned Gemini model IDs or external OpenAI-compatible VLM endpoints.

### 9. Authentication, Universal Registration & Member Activity Logs (`core/auth.py`, `core/database.py`)
- **Security:** 200,000-iteration PBKDF2-HMAC-SHA256 password hashing with 16-byte per-user salts and HMAC-SHA256 `HttpOnly` session cookies.
- **First-Time Admin Setup & Universal Sign Up:** Initializes the first administrator account (`setup-admin`), then enables **🔐 Sign In** and **➕ Create Account** tabs (`allow_self_signup`) for universal user registration. Admins can toggle self-signup On/Off and optionally enforce a `registration_invite_code`.
- **Self-Service Password Change:** Every registered user (`admin` and `faculty`) can change their password (requiring current password verification) via the sidebar `🔑` shortcut or **My Profile**.
- **Complete Member Activity Audit Log:** Records logins, failed login attempts, registrations, password changes, uploads, OCR previews, rubric parses/edits, grading runs, manual review overrides, exports, benchmarks, training changes, and admin actions into `activity_log`. Admins can view per-member summaries, filter by member/category/search term, and export CSVs; faculty can view their own recent activity on **My Profile**.

---

## How to Use (Step-by-Step Guide)

### Step 1: Sign In or Create an Account
1. Open the portal URL (or local app).
2. **First Launch (Empty Database):** Complete **👑 First-Time Admin Setup** (`Full Name`, `Username`, `Password`) to create the administrator account.
3. **Additional Users:** Click **➕ Create Account** on the login screen to register your own credentials (enter an Invite Code if your admin enabled one), or have an admin create accounts in **👑 Admin Profile**.
4. **Password Changes:** Click the `🔑` button next to **Logout** in the sidebar (or visit **👤 My Profile** / **👑 Admin Profile**) anytime to update your password.

### Step 2: Configure the AI Evaluation Engine (Left Sidebar)
1. Select an engine under **⚡ AI EVALUATION ENGINE**:
   - **🔴 Anthropic Claude** (enter `sk-ant-...` key)
   - **🟢 Google Gemini** (enter `AIzaSy...` key)
   - **🟣 Custom Trained Model** (configured in **🧠 Model Training**)
2. Click **💾 Save Key** to store your key per user in the database, choose a **Model**, and click **🔌 Test Connection** to verify access.

### Step 3: Upload Documents (`📤 Upload Documents`)
1. Expand **🗄️ Database Records & Past Exams** at the top to select an existing exam session or create a new one (`+ New Exam`).
2. **Column 1 — Answer Sheets:** Upload one or more student `.pdf` files or phone photos (`.jpg`, `.jpeg`, `.png`, `.webp`). Set rotation (`0°`–`270°`) if sideways, or click **🔍 OCR** to preview transcribed text and equations.
3. **Column 2 — Question Paper (Recommended):** Upload the exam paper (`.pdf` or `.docx`) so the AI has exact questions and MCQ options.
4. **Column 3 — Rubric Document:** Upload your marking scheme (`.docx` or `.pdf`).
5. Click **⚙️ Parse Rubric & Question Paper**.

### Step 4: Review & Edit the Rubric (`📋 Rubric Review`)
1. Verify **Exam Title**, **Subject**, **Official Total Marks**, and **General Grading Instructions**.
2. Adjust per-question max marks, question types (`mcq`, `subjective`, `numerical`, `mathematical`), model answers, and individual grading step criteria.
3. Optionally configure **Optional Choice Rules (Best N of M)** for sections where students attempt a subset of questions.
4. Click **💾 Save Changes**.

### Step 5: Execute Auto-Grading (`⚡ Auto-Grade Exam`)
1. Confirm **Official Exam Total Marks** and select **Grading Passes** (`1-Pass` for speed or `2-Pass Audit` to automatically flag divergent AI scores).
2. Click **🚀 Start Auto-Grading**. Progress updates after each student sheet completes.

### Step 6: Review Flagged Answers & Inspect Reports (`🔍 Manual Review`, `📑 Student Reports`)
1. Open **🔍 Manual Review** (badged with flagged count) to inspect any answers needing attention.
2. Cross-check the **✂️ Extracted Question Region**, transcribed answer (with KaTeX math rendering), criterion verdicts, and error notes; enter **Final Marks** and a **Review Note**, then click **✅ Save & Approve**.
3. Use **📑 Student Reports** to inspect itemized student scorecards or download individual **Report Card PDFs** and **Graded Sheet PDFs**.

### Step 7: Analyze & Export (`📊 Class Analytics`, `📥 Export & Downloads`, `🎯 Accuracy Check`)
- **Class Analytics:** View distribution bar charts by student and question.
- **Export & Downloads:** Download `.xlsx`, `.csv`, individual PDFs, or the full `.zip` archive.
- **Accuracy Check:** Upload a teacher-marked CSV (`student_id,question_number,teacher_marks`) to view MAE, agreement %, bias, correlation, and flagged divergent sheets.

### Step 8: Calibrate or Train Models (`🧠 Model Training`)
1. Click **🔄 Sync Reviewed Answers from Current Session** (or add custom examples) to calibrate future grading prompts automatically with zero GPU.
2. Click **⬇️ Download Training Dataset (.jsonl)** (`Gemini SFT` or `Qwen2.5 / OpenAI Chat`) and **🐍 Download Colab / GPU Training Script (.py)** to fine-tune weights externally.
3. Paste a resulting `tunedModels/...` ID or custom OpenAI-compatible VLM URL under **🚀 Connect Fine-Tuned or Self-Hosted Model**.

### Step 9: Admin Governance & Member Activity Logs (`👑 Admin Profile`)
Admins can:
- Monitor **👥 Member Activity Summary** and search/filter/export the **📜 Live Member Activity Audit Log** (`auth.*`, `file.*`, `rubric.*`, `grading.*`, `review.*`, `export.*`, `accuracy.*`, `training.*`, `admin.*`).
- Toggle **Universal Self-Registration** and set/clear an optional Invite Code.
- Create, enable/disable, or review user accounts.

---

## Project Architecture & File Map

```text
answer-sheet-grader/
├── api/index.py                # FastAPI backend (Vercel serverless entry + REST endpoints + audit middleware)
├── public/
│   ├── index.html              # SPA shell, auth gate (Sign In / Create Account), password modal, KaTeX/Chart.js
│   ├── styles.css              # White & crimson theme, dropzones, cards, modals, criterion pills
│   └── app.js                  # Client state, page views, Chart.js & KaTeX integration
├── core/
│   ├── ai_client.py            # Claude, Gemini (incl. tunedModels), & OpenAI-compatible Custom Model client
│   ├── auth.py                 # PBKDF2 password hashing, user CRUD, self-change password, registration policy
│   ├── database.py             # Unified PostgreSQL / SQLite persistence (sessions, files, evals, logs, calibration)
│   ├── evaluation.py           # AI vs Teacher CSV benchmark & divergent sheet detection
│   ├── grading_engine.py       # 2-step transcribe -> grade pipeline + calibration prompt injection
│   ├── handwriting_ocr.py      # Pillow deskewing, shadow/illumination cleaning & HTR prompts
│   ├── math_parser.py          # Safe AST LaTeX/algebraic parser & multi-point equivalence verifier
│   ├── models.py               # Pydantic schemas (ExamRubric, GradedQuestion, StudentGradingResult, etc.)
│   ├── pdf_annotator.py        # PyMuPDF graded sheet bounding boxes, badges & summary banner
│   ├── pdf_processor.py        # PDF page rendering, phone photo normalization & question region cropping
│   ├── report_generator.py     # Excel (.xlsx), CSV, and student Report Card PDF generation
│   ├── rubric_parser.py        # .docx and .pdf rubric + question paper parser
│   ├── scoring.py              # Deterministic rubric scoring, MCQ checks, symbolic verification, 2-pass audit
│   └── training.py             # Calibration sync/formatting, SFT JSONL export, script generator & model config
├── app.py                      # Companion Streamlit entry point
├── ui/                         # Streamlit pages & sidebar (admin, training, upload, grading, review, analytics)
├── tests/test_grading_pipeline.py
├── vercel.json                 # Routes /api/* -> api/index.py and static assets from public/
├── requirements.txt            # Serverless / FastAPI dependencies
└── requirements-streamlit.txt  # Additional dependencies for Streamlit UI
```

---

## REST API Reference

| Category | Endpoints |
| :--- | :--- |
| **Health & Auth** | `GET /api/health`, `GET /api/auth/me`, `POST /api/auth/setup-admin`, `POST /api/auth/register`, `POST /api/auth/login`, `POST /api/auth/logout`, `POST /api/auth/change-password`, `GET /api/auth/my-activity` |
| **Admin & Logs** | `GET /api/admin/users`, `POST /api/admin/users`, `PATCH /api/admin/users/{username}`, `GET/PUT /api/admin/registration-settings`, `GET /api/admin/activity-log`, `GET /api/admin/activity-log/export` |
| **AI Settings** | `POST /api/settings/api-key`, `DELETE /api/settings/api-key/{provider_slug}`, `POST /api/ai/models`, `POST /api/ai/test` |
| **Sessions & Files** | `GET/POST /api/sessions`, `GET/DELETE /api/sessions/{session_id}`, `POST /api/sessions/{session_id}/files`, `DELETE /api/sessions/{session_id}/files/{file_type}/{filename}`, `POST /api/sessions/{session_id}/files/preview-ocr` |
| **Rubric & Grading** | `POST /api/sessions/{session_id}/parse-rubric`, `PUT /api/sessions/{session_id}/rubric`, `POST /api/sessions/{session_id}/grade-student`, `POST /api/sessions/{session_id}/recalculate-total` |
| **Review & Reports** | `POST /api/sessions/{session_id}/review`, `GET /api/sessions/{session_id}/review-log`, `GET /api/sessions/{session_id}/students/{student_idx}/question-crop/{question_number}`, `DELETE /api/sessions/{session_id}/students`, `DELETE /api/sessions/{session_id}/students/{student_name_or_id}` |
| **Exports & Accuracy** | `GET /api/sessions/{session_id}/download/{excel\|csv\|zip\|report-card/{idx}\|annotated/{idx}}`, `POST /api/sessions/{session_id}/accuracy` |
| **Model Training** | `GET /api/training/overview`, `PUT /api/training/config`, `POST /api/training/calibration/sync/{session_id}`, `POST /api/training/calibration`, `DELETE /api/training/calibration/{example_id}`, `POST /api/training/test-endpoint`, `GET /api/training/export/jsonl`, `GET /api/training/export/script` |

---

## Local Setup & Environment Variables

### Environment Variables
| Variable | Purpose |
| :--- | :--- |
| `DATABASE_URL` | PostgreSQL connection string (e.g., Supabase). Falls back to SQLite at `data/grader.db` locally if unset. |
| `APP_AUTH_SECRET` | Secret key used to sign `grader_auth_token` session cookies (recommended in production). |
| `ANTHROPIC_API_KEY` | Optional default Anthropic Claude API key. |
| `GEMINI_API_KEY` | Optional default Google Gemini API key. |
| `APP_PASSWORD` | Optional shared fallback access password. |
| `ALLOW_NO_PASSWORD` | Set to `1` only for local single-user development without login. |

### Run Locally (Streamlit)
```bash
pip install -r requirements-streamlit.txt
streamlit run app.py
```

### Run Locally (FastAPI + Web SPA)
```bash
pip install -r requirements.txt uvicorn
uvicorn api.index:app --reload --port 8000
```

See [DEPLOYMENT.md](file:///Users/bhavinhya.rao/.gemini/antigravity/scratch/answer-sheet-grader/DEPLOYMENT.md) for Streamlit Cloud, Render, Hugging Face Spaces, and Docker instructions.

---

## Testing

Offline grading pipeline tests mock AI calls and require no API key:
```bash
pip install pytest
python -m pytest -q
```
