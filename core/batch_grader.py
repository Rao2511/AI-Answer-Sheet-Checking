"""
Overnight Batch API Grading Pipeline (Anthropic Message Batches & Google Gemini Batch API).

Runs the exact same two-step pipeline (rubric-blind transcription -> criterion grading ->
code-computed scoring) asynchronously at ~50% lower API cost.
"""
import base64
import json
from typing import Any, Dict, List, Optional

from google import genai
from google.genai import types

from core.ai_client import _claude_client, _inline_json_refs, is_claude_key, resolve_model_name
from core.database import (
    list_batch_jobs,
    save_batch_job,
    save_entire_grading_session,
    save_or_update_session,
    save_student_evaluation,
)
from core.grading_engine import (
    GRADING_USER_PROMPT,
    PROMPT_VERSION,
    QUESTION_PAPER_CHAR_LIMIT,
    TRANSCRIPTION_PROMPT,
    _chunk_pages,
    build_grading_system_prompt,
    question_paper_is_truncated,
)
from core.models import (
    ExamRubric,
    GradingOutput,
    GradingSession,
    SheetTranscription,
    StudentGradingResult,
)
from core.pdf_processor import render_pdf_pages
from core.scoring import apply_second_pass, build_student_result, format_segments_for_prompt, merge_transcriptions


def _claude_image_blocks(images: List[bytes]) -> List[dict]:
    blocks = []
    for img_bytes in images:
        mime = "image/jpeg" if img_bytes[:2] == b"\xff\xd8" else "image/png"
        blocks.append({
            "type": "image",
            "source": {
                "type": "base64",
                "media_type": mime,
                "data": base64.b64encode(img_bytes).decode("utf-8"),
            },
        })
    return blocks


def _gemini_contents(prompt: str, images: List[bytes]) -> list:
    parts: list = [prompt]
    for img_bytes in images:
        mime = "image/jpeg" if img_bytes[:2] == b"\xff\xd8" else "image/png"
        parts.append(types.Part.from_bytes(data=img_bytes, mime_type=mime))
    return parts


def _submit_provider_batch(
    provider: str,
    model_name: str,
    api_key: str,
    workspace_id: str,
    items: List[Dict[str, Any]],
    response_schema,
    system_prompt: Optional[str] = None,
    display_name: str = "answer-sheet-batch",
) -> str:
    """
    Submits a homogeneous batch of structured requests to either Anthropic or Gemini.
    Each item has: {custom_id, prompt, images}.
    Returns the provider batch_id / job name.
    """
    if is_claude_key(api_key, provider):
        from core.ai_client import _NO_FORCED_TOOL_MODELS

        client = _claude_client(api_key, workspace_id)
        tool = {
            "name": "submit_result",
            "description": "Submit the structured result.",
            "input_schema": _inline_json_refs(response_schema.model_json_schema()),
        }
        use_forced = model_name not in _NO_FORCED_TOOL_MODELS

        def _build_requests(force: bool) -> List[Dict[str, Any]]:
            reqs = []
            for it in items:
                content_blocks = _claude_image_blocks(it.get("images") or [])
                content_blocks.append({
                    "type": "text",
                    "text": it["prompt"] + "\n\nSubmit your answer by calling the `submit_result` tool.",
                })
                params: Dict[str, Any] = {
                    "model": model_name,
                    "max_tokens": 16000,
                    "messages": [{"role": "user", "content": content_blocks}],
                    "tools": [tool],
                    "tool_choice": {"type": "tool", "name": "submit_result"} if force else {"type": "auto"},
                }
                if system_prompt:
                    params["system"] = [{
                        "type": "text",
                        "text": system_prompt,
                        "cache_control": {"type": "ephemeral"},
                    }]
                reqs.append({"custom_id": it["custom_id"], "params": params})
            return reqs

        try:
            batch = client.messages.batches.create(requests=_build_requests(use_forced))
        except Exception as e:
            low = str(e).lower()
            if use_forced and "tool_choice" in low and ("not supported" in low or "does not support" in low):
                _NO_FORCED_TOOL_MODELS.add(model_name)
                batch = client.messages.batches.create(requests=_build_requests(False))
            else:
                raise
        return batch.id

    client = genai.Client(api_key=api_key.strip())
    inlined = []
    for it in items:
        cfg_dict: Dict[str, Any] = {
            "response_mime_type": "application/json",
            "response_schema": response_schema,
            "temperature": 0.0,
            "max_output_tokens": 32000,
        }
        if system_prompt:
            cfg_dict["system_instruction"] = system_prompt
        inlined.append(
            types.InlinedRequest(
                model=model_name,
                contents=_gemini_contents(it["prompt"], it.get("images") or []),
                config=types.GenerateContentConfig(**cfg_dict),
            )
        )
    job = client.batches.create(
        model=model_name,
        src=inlined,
        config=types.CreateBatchJobConfig(display_name=display_name),
    )
    return job.name


def get_batch_status(
    batch_id: str,
    provider: str,
    api_key: str,
    workspace_id: str = "",
) -> Dict[str, Any]:
    """Polls Anthropic or Gemini for batch completion state."""
    if is_claude_key(api_key, provider):
        client = _claude_client(api_key, workspace_id)
        b = client.messages.batches.retrieve(batch_id)
        done = getattr(b, "processing_status", "") == "ended"
        counts = getattr(b, "request_counts", None)
        return {
            "done": done,
            "failed": False,
            "raw_state": getattr(b, "processing_status", "unknown"),
            "succeeded": getattr(counts, "succeeded", 0) if counts else 0,
            "errored": getattr(counts, "errored", 0) if counts else 0,
        }

    client = genai.Client(api_key=api_key.strip())
    job = client.batches.get(name=batch_id)
    state_str = str(getattr(job, "state", "") or "")
    upper = state_str.upper()
    done = "SUCCEEDED" in upper
    failed = any(x in upper for x in ("FAILED", "CANCELLED", "EXPIRED"))
    return {
        "done": done,
        "failed": failed,
        "raw_state": state_str,
        "succeeded": 0,
        "errored": 1 if failed else 0,
    }


def _fetch_batch_outputs(
    batch_id: str,
    provider: str,
    api_key: str,
    workspace_id: str,
    ordered_custom_ids: List[str],
) -> Dict[str, str]:
    """Returns mapping custom_id -> JSON string for completed batch requests."""
    outputs: Dict[str, str] = {}
    if is_claude_key(api_key, provider):
        client = _claude_client(api_key, workspace_id)
        for entry in client.messages.batches.results(batch_id):
            cid = getattr(entry, "custom_id", None)
            res = getattr(entry, "result", None)
            if cid and res and getattr(res, "type", "") == "succeeded":
                msg = res.message
                tool_inputs = [b.input for b in msg.content if getattr(b, "type", "") == "tool_use"]
                if tool_inputs:
                    outputs[cid] = json.dumps(tool_inputs[0])
                else:
                    text_parts = [b.text for b in msg.content if getattr(b, "type", "") == "text" and getattr(b, "text", None)]
                    raw = "\n".join(text_parts).strip()
                    if "{" in raw and "}" in raw:
                        outputs[cid] = raw[raw.find("{") : raw.rfind("}") + 1]
        return outputs

    client = genai.Client(api_key=api_key.strip())
    job = client.batches.get(name=batch_id)
    dest = getattr(job, "dest", None)
    inlined_resps = getattr(dest, "inlined_responses", None) or []
    for cid, item in zip(ordered_custom_ids, inlined_resps):
        resp = getattr(item, "response", None)
        if not resp:
            continue
        text = getattr(resp, "text", None)
        if not text and getattr(resp, "candidates", None):
            cand = resp.candidates[0]
            text = "".join(p.text for p in cand.content.parts if getattr(p, "text", None))
        if text:
            clean = text.strip()
            if clean.startswith("```"):
                clean = clean.strip("`")
                clean = clean[clean.find("{"):]
            outputs[cid] = clean
    return outputs


def submit_transcription_batch(
    session_id: str,
    jobs: List[Dict[str, Any]],
    rubric: ExamRubric,
    api_key: str,
    model_name: str,
    provider: str,
    workspace_id: str = "",
    pages_per_request: int = 4,
    exam_total_marks: Optional[float] = None,
    grading_passes: int = 2,
    attach_images_to_grading: bool = True,
    mask_header_band: bool = False,
) -> str:
    """Renders PDFs and submits Step 1 (rubric-blind transcription) as an overnight batch."""
    pinned_model = resolve_model_name(api_key, provider, model_name)
    save_or_update_session(
        session_id=session_id,
        exam_title=rubric.exam_title or "Examination",
        subject=rubric.subject,
        total_marks=float(exam_total_marks or rubric.total_marks or 100.0),
        instructions=rubric.instructions,
        rubric=rubric,
        question_paper_text=getattr(rubric, "question_paper_text", None),
        status="batch_transcribing",
    )

    items = []
    student_meta = []
    for s_idx, job in enumerate(jobs):
        pages = render_pdf_pages(
            job["bytes"],
            dpi=180,
            enhance_handwriting=True,
            rotation_offset=job.get("rotation", 0),
            mask_header_band=mask_header_band,
        )
        chunks = _chunk_pages([p.image_bytes for p in pages], pages_per_request)
        chunk_records = []
        offset = 0
        for c_idx, chunk in enumerate(chunks):
            cid = f"tr__{s_idx}__{c_idx}"
            hint = (
                "Earlier pages exist. A block at the top of page 1 without its own label is a continuation — set its question_label to null.\n"
                if offset > 0 else ""
            )
            prompt = TRANSCRIPTION_PROMPT.format(
                first_page=offset + 1,
                last_page=offset + len(chunk),
                n_pages=len(chunk),
                continuation_hint=hint,
            )
            items.append({"custom_id": cid, "prompt": prompt, "images": chunk})
            chunk_records.append({"custom_id": cid, "page_offset": offset})
            offset += len(chunk)

        student_meta.append({
            "s_idx": s_idx,
            "label": job["label"],
            "filename": job["filename"],
            "rotation": job.get("rotation", 0),
            "n_pages": len(pages),
            "chunks": chunk_records,
        })

    batch_id = _submit_provider_batch(
        provider=provider,
        model_name=pinned_model,
        api_key=api_key,
        workspace_id=workspace_id,
        items=items,
        response_schema=SheetTranscription,
        display_name=f"transcribe-{session_id}",
    )

    save_batch_job(
        batch_id=batch_id,
        session_id=session_id,
        provider=provider,
        model_name=pinned_model,
        stage="transcribe",
        status="in_progress",
        metadata={
            "ordered_custom_ids": [it["custom_id"] for it in items],
            "students": student_meta,
            "exam_total_marks": exam_total_marks,
            "grading_passes": grading_passes,
            "attach_images_to_grading": attach_images_to_grading,
            "mask_header_band": mask_header_band,
        },
    )
    return batch_id


def advance_or_collect_batch(
    batch_id: str,
    rubric: ExamRubric,
    api_key: str,
    workspace_id: str = "",
    pdf_bytes_map: Optional[Dict[str, bytes]] = None,
) -> Dict[str, Any]:
    """
    Checks a batch job:
    - If Step 1 (`transcribe`) finished, merges transcriptions and submits Step 2 (`grade`).
    - If Step 2 (`grade`) finished, computes marks via `core.scoring` and saves results to DB.
    """
    jobs = [j for j in list_batch_jobs() if j["batch_id"] == batch_id]
    if not jobs:
        raise RuntimeError(f"Batch job '{batch_id}' not found in database.")
    job = jobs[0]
    provider = job["provider"]
    model_name = job["model_name"]
    session_id = job["session_id"]
    meta = job["metadata"]

    status_info = get_batch_status(batch_id, provider, api_key, workspace_id)
    if status_info["failed"]:
        save_batch_job(batch_id, session_id, provider, model_name, job["stage"], f"failed: {status_info['raw_state']}", meta)
        raise RuntimeError(f"Batch failed with state: {status_info['raw_state']}")

    if not status_info["done"]:
        return {"completed": False, "stage": job["stage"], "status": status_info["raw_state"]}

    ordered_cids = meta.get("ordered_custom_ids", [])
    outputs = _fetch_batch_outputs(batch_id, provider, api_key, workspace_id, ordered_cids)

    if job["stage"] == "transcribe":
        system_prompt = build_grading_system_prompt(rubric)
        q_nums = ", ".join(str(q.question_number) for q in rubric.questions)
        attach_cfg = bool(meta.get("attach_images_to_grading", True))
        mask_band = bool(meta.get("mask_header_band", False))
        passes = int(meta.get("grading_passes", 2))

        grade_items = []
        students_with_segs = []
        for s_info in meta["students"]:
            chunk_transcriptions = []
            for ch in s_info["chunks"]:
                raw_tr = outputs.get(ch["custom_id"])
                if not raw_tr:
                    continue
                tr = SheetTranscription.model_validate_json(raw_tr)
                chunk_transcriptions.append((ch["page_offset"], tr))

            segments, detected_name = merge_transcriptions(chunk_transcriptions)
            images: List[bytes] = []
            if attach_cfg and pdf_bytes_map and s_info["filename"] in pdf_bytes_map and s_info["n_pages"] <= 12:
                rendered = render_pdf_pages(
                    pdf_bytes_map[s_info["filename"]],
                    dpi=180,
                    enhance_handwriting=True,
                    rotation_offset=s_info.get("rotation", 0),
                    mask_header_band=mask_band,
                )
                images = [p.image_bytes for p in rendered]

            images_note = (
                f"The {len(images)} page image(s) are attached in page order for checking diagrams or doubtful readings.\n\n"
                if images else ""
            )
            prompt = GRADING_USER_PROMPT.format(
                n_pages=s_info["n_pages"],
                segments_text=format_segments_for_prompt(segments),
                images_note=images_note,
                question_numbers=q_nums,
            )

            pass_cids = []
            for p_num in range(1, passes + 1):
                cid = f"gr__{s_info['s_idx']}__p{p_num}"
                grade_items.append({"custom_id": cid, "prompt": prompt, "images": images})
                pass_cids.append(cid)

            students_with_segs.append({
                "s_idx": s_info["s_idx"],
                "label": s_info["label"],
                "filename": s_info["filename"],
                "detected_name": detected_name,
                "segments": segments,
                "pass_cids": pass_cids,
            })

        grade_batch_id = _submit_provider_batch(
            provider=provider,
            model_name=model_name,
            api_key=api_key,
            workspace_id=workspace_id,
            items=grade_items,
            response_schema=GradingOutput,
            system_prompt=system_prompt,
            display_name=f"grade-{session_id}",
        )

        # Mark transcribe batch completed and save grade batch
        save_batch_job(batch_id, session_id, provider, model_name, "transcribe", "completed", meta)
        save_batch_job(
            batch_id=grade_batch_id,
            session_id=session_id,
            provider=provider,
            model_name=model_name,
            stage="grade",
            status="in_progress",
            metadata={
                "ordered_custom_ids": [it["custom_id"] for it in grade_items],
                "students": students_with_segs,
                "exam_total_marks": meta.get("exam_total_marks"),
            },
        )
        return {
            "completed": False,
            "stage": "grade",
            "new_batch_id": grade_batch_id,
            "status": "submitted_grading_batch",
        }

    # stage == "grade": collect and score
    exam_total = meta.get("exam_total_marks")
    session = GradingSession(session_id=session_id, exam_rubric=rubric)
    for s_info in meta["students"]:
        cids = s_info["pass_cids"]
        raw1 = outputs.get(cids[0]) if cids else None
        if not raw1:
            continue
        out1 = GradingOutput.model_validate_json(raw1)
        result = build_student_result(rubric, out1, s_info["segments"], exam_total)
        if len(cids) >= 2 and outputs.get(cids[1]):
            out2 = GradingOutput.model_validate_json(outputs[cids[1]])
            result2 = build_student_result(rubric, out2, s_info["segments"], exam_total)
            result = apply_second_pass(result, result2)

        result.student_name_or_id = s_info["label"]
        result.source_filename = s_info["filename"]
        result.detected_student_name = s_info.get("detected_name")
        result.model_used = model_name
        result.prompt_version = PROMPT_VERSION
        if question_paper_is_truncated(rubric):
            result.warnings.append(
                f"Question paper text was longer than {QUESTION_PAPER_CHAR_LIMIT} characters and was truncated for the AI."
            )
        session.add_result(result)
        save_student_evaluation(session_id, result)

    save_entire_grading_session(session)
    save_batch_job(batch_id, session_id, provider, model_name, "grade", "completed", meta)
    return {"completed": True, "stage": "completed", "grading_session": session}
