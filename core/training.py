"""
Model Training, Few-Shot Faculty Calibration, and Fine-Tuning Dataset Module.

Supports:
1. Active In-Context Calibration: stores teacher-reviewed/overridden answers in DB and
   injects subject-matched exemplars into the grading prompt.
2. Fine-Tuning Dataset Export (.jsonl): builds Gemini Supervised Fine-Tuning (SFT) or
   OpenAI/Qwen2.5/Unsloth Chat SFT JSONL datasets from verified evaluations.
3. Custom Tuned Model Config: persists tuned Gemini model IDs or OpenAI-compatible
   self-hosted VLM endpoints (vLLM / RunPod / Modal / Hugging Face).
4. Ready-to-run Colab/GPU Python fine-tuning script generator.
"""
import json
from typing import Any, Dict, List, Optional

from core.database import (
    add_calibration_example,
    get_setting,
    list_all_sessions,
    list_calibration_examples,
    load_full_session,
    save_setting,
)

_TRAINING_CONFIG_KEY = "training_config_v1"


def get_training_config(include_secret: bool = False) -> Dict[str, Any]:
    """Loads persisted model-training and custom-model settings."""
    defaults: Dict[str, Any] = {
        "use_calibration_few_shot": True,
        "custom_gemini_tuned_model": "",
        "custom_endpoint_url": "",
        "custom_endpoint_model": "",
        "custom_endpoint_api_key": "",
        "has_endpoint_key": False,
    }
    raw = get_setting(_TRAINING_CONFIG_KEY)
    if raw:
        try:
            saved = json.loads(raw)
            if isinstance(saved, dict):
                defaults.update({k: v for k, v in saved.items() if k in defaults})
        except Exception:
            pass

    defaults["has_endpoint_key"] = bool((defaults.get("custom_endpoint_api_key") or "").strip())
    if not include_secret:
        defaults["custom_endpoint_api_key"] = ""
    return defaults


def save_training_config(
    use_calibration_few_shot: Optional[bool] = None,
    custom_gemini_tuned_model: Optional[str] = None,
    custom_endpoint_url: Optional[str] = None,
    custom_endpoint_model: Optional[str] = None,
    custom_endpoint_api_key: Optional[str] = None,
    clear_endpoint_key: bool = False,
) -> Dict[str, Any]:
    """Updates persisted model-training configuration."""
    cur = get_training_config(include_secret=True)
    if use_calibration_few_shot is not None:
        cur["use_calibration_few_shot"] = bool(use_calibration_few_shot)
    if custom_gemini_tuned_model is not None:
        cur["custom_gemini_tuned_model"] = custom_gemini_tuned_model.strip()
    if custom_endpoint_url is not None:
        cur["custom_endpoint_url"] = custom_endpoint_url.strip().rstrip("/")
    if custom_endpoint_model is not None:
        cur["custom_endpoint_model"] = custom_endpoint_model.strip()
    if clear_endpoint_key:
        cur["custom_endpoint_api_key"] = ""
    elif custom_endpoint_api_key is not None and custom_endpoint_api_key.strip():
        cur["custom_endpoint_api_key"] = custom_endpoint_api_key.strip()

    save_setting(_TRAINING_CONFIG_KEY, json.dumps(cur))
    return get_training_config(include_secret=False)


def sync_reviewed_examples_from_session(session_id: str, created_by: str = "Faculty") -> int:
    """
    Imports all manually reviewed / teacher-overridden answers from `session_id`
    into `calibration_examples`, deduplicating against existing records.
    Returns count of newly added examples.
    """
    bundle = load_full_session(session_id)
    if not bundle or not bundle.get("grading_session"):
        return 0

    gs = bundle["grading_session"]
    rubric = bundle.get("rubric") or getattr(gs, "exam_rubric", None)
    q_meta = {}
    subject = ""
    if rubric:
        subject = rubric.subject or rubric.exam_title or ""
        for rq in rubric.questions:
            q_meta[str(rq.question_number)] = rq

    existing = list_calibration_examples(limit=500)
    seen = {
        (
            (e.get("question_number") or "").strip(),
            (e.get("student_answer") or "").strip()[:200],
            float(e.get("teacher_marks") or 0.0),
        )
        for e in existing
    }

    added = 0
    for student in gs.student_results:
        for q in student.results:
            if not q.manually_reviewed:
                continue
            ans = (q.transcription or "").strip()
            if not ans:
                continue
            key = (str(q.question_number), ans[:200], float(q.marks_awarded))
            if key in seen:
                continue
            seen.add(key)
            rq = q_meta.get(str(q.question_number))
            crit_list = [
                {
                    "step_description": c.step_description,
                    "allocated_marks": c.allocated_marks,
                    "verdict": c.verdict,
                    "marks_awarded": c.marks_awarded,
                }
                for c in (q.criterion_results or [])
            ]
            add_calibration_example(
                student_answer=ans,
                max_marks=float(q.max_marks),
                teacher_marks=float(q.marks_awarded),
                subject=subject,
                question_number=str(q.question_number),
                question_type=(rq.question_type.value if rq and hasattr(rq.question_type, "value") else "subjective"),
                question_text=(rq.question_text or "") if rq else "",
                model_answer=(rq.model_answer or "") if rq else "",
                teacher_feedback=(q.review_note or q.step_by_step_feedback or ""),
                criterion_verdicts=crit_list,
                source_session_id=session_id,
                created_by=created_by,
            )
            added += 1
    return added


def format_calibration_examples_for_prompt(subject: Optional[str] = None, limit: int = 5) -> str:
    """
    Formats faculty-verified calibration examples into an in-context learning block
    for the grading system prompt when `use_calibration_few_shot` is enabled.
    """
    cfg = get_training_config(include_secret=False)
    if not cfg.get("use_calibration_few_shot", True):
        return ""

    examples = list_calibration_examples(subject=subject, limit=limit)
    if not examples:
        return ""

    lines = [
        "FACULTY CALIBRATION EXAMPLES (MATCH THIS GRADING STRICTNESS & PARTIAL-CREDIT STYLE):"
    ]
    for i, ex in enumerate(examples[:limit], start=1):
        subj = f"[{ex['subject']}] " if ex.get("subject") else ""
        qnum = f"Q{ex['question_number']}" if ex.get("question_number") else "Sample"
        ans = (ex.get("student_answer") or "").strip().replace("\n", " ")[:280]
        model = (ex.get("model_answer") or "").strip().replace("\n", " ")[:180]
        fb = (ex.get("teacher_feedback") or "").strip().replace("\n", " ")[:200]
        entry = (
            f"Example {i} {subj}({qnum}, {ex['question_type']}): "
            f"Score Awarded = {ex['teacher_marks']:g}/{ex['max_marks']:g}. "
        )
        if model:
            entry += f"Model Answer: {model} | "
        entry += f"Student Answer: \"{ans}\""
        if fb:
            entry += f" | Faculty Rationale: {fb}"
        lines.append(entry)
    return "\n".join(lines) + "\n\n"


def collect_training_samples(
    session_id: Optional[str] = None,
    reviewed_only: bool = False,
) -> List[Dict[str, Any]]:
    """
    Collects structured training samples across one session or all saved sessions.
    """
    if session_id:
        sids = [session_id]
    else:
        sids = [s["session_id"] for s in list_all_sessions()]

    samples: List[Dict[str, Any]] = []
    for sid in sids:
        bundle = load_full_session(sid)
        if not bundle or not bundle.get("grading_session"):
            continue
        gs = bundle["grading_session"]
        rubric = bundle.get("rubric") or getattr(gs, "exam_rubric", None)
        subject = (rubric.subject or rubric.exam_title or "") if rubric else ""
        q_meta = {str(rq.question_number): rq for rq in rubric.questions} if rubric else {}

        for student in gs.student_results:
            for q in student.results:
                if not q.attempted and not (q.transcription or "").strip():
                    continue
                if reviewed_only and not q.manually_reviewed:
                    continue
                rq = q_meta.get(str(q.question_number))
                samples.append({
                    "session_id": sid,
                    "subject": subject,
                    "student_id": student.student_name_or_id,
                    "question_number": str(q.question_number),
                    "question_type": rq.question_type.value if rq and hasattr(rq.question_type, "value") else "subjective",
                    "question_text": (rq.question_text or "") if rq else "",
                    "model_answer": (rq.model_answer or "") if rq else "",
                    "student_answer": (q.transcription or "").strip(),
                    "marks_awarded": float(q.marks_awarded),
                    "ai_marks": float(q.ai_marks if q.ai_marks is not None else q.marks_awarded),
                    "max_marks": float(q.max_marks),
                    "manually_reviewed": bool(q.manually_reviewed),
                    "feedback": q.review_note or q.step_by_step_feedback or "",
                    "criterion_results": [
                        {
                            "criterion_index": c.criterion_index,
                            "step_description": c.step_description,
                            "allocated_marks": c.allocated_marks,
                            "verdict": c.verdict,
                            "marks_awarded": c.marks_awarded,
                            "evidence": c.evidence,
                        }
                        for c in (q.criterion_results or [])
                    ],
                })

    # Include manually created calibration examples when exporting across all sessions
    if not session_id:
        for ex in list_calibration_examples(limit=200):
            if not ex.get("source_session_id"):
                samples.append({
                    "session_id": "manual",
                    "subject": ex.get("subject") or "",
                    "student_id": "Calibration Example",
                    "question_number": str(ex.get("question_number") or "1"),
                    "question_type": ex.get("question_type") or "subjective",
                    "question_text": ex.get("question_text") or "",
                    "model_answer": ex.get("model_answer") or "",
                    "student_answer": ex.get("student_answer") or "",
                    "marks_awarded": float(ex.get("teacher_marks") or 0.0),
                    "ai_marks": float(ex.get("teacher_marks") or 0.0),
                    "max_marks": float(ex.get("max_marks") or 0.0),
                    "manually_reviewed": True,
                    "feedback": ex.get("teacher_feedback") or "",
                    "criterion_results": json.loads(ex.get("criterion_verdicts_json") or "[]"),
                })

    return samples


def _sample_to_prompt_and_target(s: Dict[str, Any]) -> tuple:
    user_prompt = (
        f"Subject: {s['subject'] or 'General'}\n"
        f"Question {s['question_number']} ({s['question_type']}, max marks: {s['max_marks']:g}):\n"
        f"{s['question_text'] or '(See rubric)'}\n\n"
        f"Model Answer:\n{s['model_answer'] or '(Not specified)'}\n\n"
        f"Student Answer Transcription:\n{s['student_answer']}"
    )
    target_obj = {
        "question_number": s["question_number"],
        "marks_awarded": s["marks_awarded"],
        "max_marks": s["max_marks"],
        "criterion_verdicts": [
            {
                "criterion_index": c.get("criterion_index", idx),
                "verdict": c.get("verdict", "met"),
                "marks_awarded": c.get("marks_awarded", 0.0),
                "evidence": c.get("evidence", ""),
            }
            for idx, c in enumerate(s.get("criterion_results") or [])
        ],
        "feedback": s["feedback"],
    }
    return user_prompt, json.dumps(target_obj, ensure_ascii=False)


def export_training_jsonl(
    session_id: Optional[str] = None,
    fmt: str = "gemini",
    reviewed_only: bool = False,
) -> bytes:
    """
    Exports verified grading examples as UTF-8 JSONL bytes.
    Supported formats:
      - 'gemini': Gemini Supervised Fine-Tuning JSONL (`contents` role/parts schema)
      - 'openai_qwen': OpenAI / Qwen2.5 / Unsloth Chat SFT JSONL (`messages` schema)
    """
    samples = collect_training_samples(session_id=session_id, reviewed_only=reviewed_only)
    system_msg = (
        "You are an impartial academic examiner grading a student's answer against a rubric. "
        "Return structured JSON with marks_awarded, criterion_verdicts, and concise feedback."
    )
    lines: List[str] = []
    for s in samples:
        user_txt, target_json = _sample_to_prompt_and_target(s)
        if fmt == "openai_qwen":
            rec = {
                "messages": [
                    {"role": "system", "content": system_msg},
                    {"role": "user", "content": user_txt},
                    {"role": "assistant", "content": target_json},
                ]
            }
        else:
            rec = {
                "systemInstruction": {"parts": [{"text": system_msg}]},
                "contents": [
                    {"role": "user", "parts": [{"text": user_txt}]},
                    {"role": "model", "parts": [{"text": target_json}]},
                ],
            }
        lines.append(json.dumps(rec, ensure_ascii=False))
    return ("\n".join(lines) + ("\n" if lines else "")).encode("utf-8")


def generate_training_script() -> str:
    """Returns a standalone Python script for Colab / GPU / Gemini fine-tuning."""
    return '''"""
Answer Sheet Grader — Model Fine-Tuning Script (Google Gemini SFT or Open-Source QLoRA).

Usage:
  1. Export your `.jsonl` dataset from the "Model Training" tab in Answer Sheet Grader.
  2. Run either:
     a) Gemini Supervised Fine-Tuning (Cloud, no GPU needed):
        pip install google-genai
        export GEMINI_API_KEY="AIzaSy..."
        python train_grader_model.py --mode gemini --dataset answer_sheet_sft_gemini.jsonl

     b) Qwen2.5-7B-Instruct QLoRA Fine-Tuning (Google Colab / GPU):
        pip install torch transformers datasets peft trl bitsandbytes accelerate
        python train_grader_model.py --mode lora --dataset answer_sheet_sft_openai_qwen.jsonl --output ./grader-qwen-lora
"""
import argparse
import json
import os
import time


def run_gemini_tuning(dataset_path: str, base_model: str, suffix: str):
    from google import genai
    from google.genai import types

    api_key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise SystemExit("Set GEMINI_API_KEY environment variable first.")

    client = genai.Client(api_key=api_key)
    examples = []
    with open(dataset_path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            row = json.loads(line)
            user_text = row["contents"][0]["parts"][0]["text"]
            model_text = row["contents"][1]["parts"][0]["text"]
            examples.append(types.TuningExample(text_input=user_text, output=model_text))

    if len(examples) < 10:
        raise SystemExit(f"Need at least 10 training examples; found {len(examples)}.")

    print(f"Starting Gemini SFT job on {len(examples)} verified grading examples...")
    job = client.tunings.tune(
        base_model=base_model,
        training_dataset=types.TuningDataset(examples=examples),
        config=types.CreateTuningJobConfig(
            tuned_model_display_name=suffix,
            epoch_count=5,
            batch_size=4,
            learning_rate=0.001,
        ),
    )
    print("Job created:", job.name)
    while not job.has_ended:
        time.sleep(15)
        job = client.tunings.get(name=job.name)
        print("Status:", job.state)
    print("Done! Tuned Model ID (paste into Model Training tab):", getattr(job.tuned_model, "model", job.name))


def run_qlora_tuning(dataset_path: str, base_model: str, output_dir: str):
    import torch
    from datasets import load_dataset
    from peft import LoraConfig
    from transformers import AutoModelForCausalLM, AutoTokenizer, BitsAndBytesConfig
    from trl import SFTConfig, SFTTrainer

    dataset = load_dataset("json", data_files=dataset_path, split="train")
    tokenizer = AutoTokenizer.from_pretrained(base_model)
    if tokenizer.pad_token is None:
        tokenizer.pad_token = tokenizer.eos_token

    bnb = BitsAndBytesConfig(
        load_in_4bit=True,
        bnb_4bit_quant_type="nf4",
        bnb_4bit_compute_dtype=torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16,
    )
    model = AutoModelForCausalLM.from_pretrained(base_model, quantization_config=bnb, device_map="auto")
    lora = LoraConfig(
        r=16,
        lora_alpha=32,
        target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"],
        lora_dropout=0.05,
        task_type="CAUSAL_LM",
    )

    def format_chat(example):
        return {"text": tokenizer.apply_chat_template(example["messages"], tokenize=False)}

    formatted = dataset.map(format_chat)
    trainer = SFTTrainer(
        model=model,
        train_dataset=formatted,
        peft_config=lora,
        args=SFTConfig(
            output_dir=output_dir,
            per_device_train_batch_size=2,
            gradient_accumulation_steps=4,
            num_train_epochs=3,
            learning_rate=2e-4,
            logging_steps=5,
            save_strategy="epoch",
            dataset_text_field="text",
        ),
    )
    trainer.train()
    trainer.save_model(output_dir)
    print(f"LoRA adapter saved to {output_dir}. Serve with vLLM/OpenAI API & paste URL in Model Training tab.")


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--mode", choices=["gemini", "lora"], required=True)
    p.add_argument("--dataset", required=True)
    p.add_argument("--base-model", default="")
    p.add_argument("--output", default="./grader-lora-model")
    p.add_argument("--display-name", default="answer-sheet-grader-tuned")
    args = p.parse_args()

    if args.mode == "gemini":
        run_gemini_tuning(args.dataset, args.base_model or "models/gemini-1.5-flash-001-tuning", args.display_name)
    else:
        run_qlora_tuning(args.dataset, args.base_model or "Qwen/Qwen2.5-7B-Instruct", args.output)
'''
