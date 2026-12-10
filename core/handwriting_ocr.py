"""
Handwriting OCR & Image Enhancement Module.

Provides:
- High-contrast handwriting image preprocessing (auto-contrast, stroke darkening, sharpening)
- Specialized Handwriting Text Recognition (HTR) transcription prompts for cursive, messy, and faint student handwriting
- Formula & mathematical symbol preservation
"""
import io
import math
from typing import List, Optional, Tuple
from PIL import Image, ImageChops, ImageEnhance, ImageFilter, ImageOps
from google import genai
from google.genai import types
from core.ai_client import generate_content_with_fallback


def clean_illumination_shadows(img: Image.Image, strength: float = 0.7) -> Image.Image:
    """
    Removes uneven camera/scanner lighting and paper shadows using local
    background estimation so faint ink on phone photos stays sharp on white paper.
    """
    rgb = img.convert("RGB")
    w, h = rgb.size
    if w < 32 or h < 32:
        return rgb
    sw = max(24, w // 6)
    sh = max(24, h // 6)
    bg = (
        rgb.resize((sw, sh), Image.BILINEAR)
        .filter(ImageFilter.GaussianBlur(radius=max(6, min(sw, sh) // 8)))
        .resize((w, h), Image.BILINEAR)
    )
    flattened = ImageChops.invert(ImageChops.subtract(bg, rgb))
    if strength >= 0.99:
        return flattened
    return Image.blend(rgb, flattened, max(0.0, min(1.0, strength)))


def _estimate_skew_angle(img: Image.Image, max_angle: float = 10.0) -> float:
    """
    Estimates tilt angle (degrees) via horizontal projection variance over sampled
    ink coordinates on a downscaled luminance map. Returns 0.0 if straight or blank.
    """
    gray = ImageOps.autocontrast(img.convert("L"), cutoff=1)
    w, h = gray.size
    target_w = min(180, max(60, w))
    scale = target_w / max(1, w)
    target_h = max(40, int(h * scale))
    small = gray.resize((target_w, target_h), Image.BILINEAR)
    px = list(small.getdata())
    if not px:
        return 0.0

    # Threshold darker-than-paper pixels; downsample evenly if very dense
    threshold = min(215, max(80, int(sum(px) / len(px)) - 22))
    cx, cy = target_w / 2.0, target_h / 2.0
    ink_pts = []
    for idx, val in enumerate(px):
        if val < threshold:
            ink_pts.append((idx % target_w - cx, idx // target_w - cy))
    if len(ink_pts) < 40:
        return 0.0
    if len(ink_pts) > 1600:
        step = max(1, len(ink_pts) // 1600)
        ink_pts = ink_pts[::step]

    def score_for(deg: float) -> float:
        rad = math.radians(deg)
        s_val, c_val = math.sin(rad), math.cos(rad)
        bins = {}
        for x, y in ink_pts:
            yr = int((x * s_val + y * c_val) * 0.5)
            bins[yr] = bins.get(yr, 0) + 1
        return float(sum(c * c for c in bins.values()))

    zero_score = score_for(0.0)
    best_angle = 0.0
    best_score = zero_score

    # Coarse sweep (-10..+10 deg) then fine 0.5 deg refinement around peak
    coarse = [float(a) for a in range(-int(max_angle), int(max_angle) + 1)]
    for a in coarse:
        sc = score_for(a)
        if sc > best_score:
            best_score = sc
            best_angle = a

    peak = best_angle
    for offset in (-0.75, -0.5, -0.25, 0.25, 0.5, 0.75):
        a = peak + offset
        if abs(a) <= max_angle:
            sc = score_for(a)
            if sc > best_score:
                best_score = sc
                best_angle = a

    if abs(best_angle) < 0.8 or best_score <= zero_score * 1.03:
        return 0.0
    # Positive y_rot projection shift means rotating image by -best_angle levels lines
    return round(-best_angle, 2)


def deskew_image(img: Image.Image, max_angle: float = 10.0) -> Tuple[Image.Image, float]:
    """Automatically straightens skewed scans or tilted phone photos with white border fill."""
    angle = _estimate_skew_angle(img, max_angle=max_angle)
    if abs(angle) < 0.8:
        return img, 0.0
    rotated = img.rotate(
        angle,
        resample=Image.BICUBIC,
        expand=False,
        fillcolor=(255, 255, 255),
    )
    return rotated, angle


def enhance_handwriting_image(
    img_bytes: bytes,
    contrast_boost: float = 1.18,
    sharpness_boost: float = 1.2,
    auto_contrast_cutoff: float = 0.5,
    deskew: bool = True,
    clean_shadows: bool = True,
) -> bytes:
    """
    Preprocesses scanned sheets or phone photos:
    - Fixes EXIF camera orientation
    - Deskews tilted handwriting/text lines
    - Normalizes uneven lighting/shadows
    - Boosts ink contrast and stroke sharpness
    """
    try:
        img = Image.open(io.BytesIO(img_bytes))
        img = ImageOps.exif_transpose(img)

        if img.mode != "RGB":
            img = img.convert("RGB")

        if deskew:
            img, _ = deskew_image(img)

        if clean_shadows:
            img = clean_illumination_shadows(img, strength=0.68)

        # Dynamic range stretching (makes paper crisp white and faint ink dark)
        img = ImageOps.autocontrast(img, cutoff=auto_contrast_cutoff)

        # Contrast boost (darkens ink strokes)
        img = ImageEnhance.Contrast(img).enhance(contrast_boost)

        # Sharpness boost (clarifies cursive loops and fine math strokes)
        img = ImageEnhance.Sharpness(img).enhance(sharpness_boost)

        out = io.BytesIO()
        img.save(out, format="JPEG", quality=95, optimize=True)
        return out.getvalue()
    except Exception as e:
        from core.ai_client import _safe_log
        _safe_log(f"[HANDWRITING_ENHANCER] Error enhancing image: {e}")
        return img_bytes  # Return original if enhancement fails


def transcribe_handwritten_sheet(
    page_images: List[bytes],
    api_key: str,
    model_name: Optional[str] = None,
    workspace_id: Optional[str] = None,
    provider: Optional[str] = None,
) -> str:
    """
    Transcribes handwritten student answer sheets with specialized HTR prompting.
    Reads cursive handwriting, equations, math derivations, and MCQ selections using Claude or Gemini.
    """
    import base64
    import os
    from core.ai_client import is_claude_key

    prompt = (
        "You are an expert Handwriting Recognition (HTR) and academic transcription specialist.\n"
        "The attached images are scanned pages of a student's real handwritten exam answer sheet.\n\n"
        "### Instructions:\n"
        "1. Carefully examine all handwritten text, cursive words, numbers, and symbols on every page.\n"
        "2. Identify each question attempt (e.g., 'Q1', 'Question 1', 'Ans 1', '1.', '(a)', '(i)').\n"
        "3. Transcribe the student's handwritten answers VERBATIM, line by line.\n"
        "4. For mathematical formulas, equations, or calculations, transcribe every intermediate step in clear notation or LaTeX.\n"
        "5. For Multiple Choice Questions (MCQ), record the letter chosen (A, B, C, D) or ticked option.\n"
        "6. If handwriting is cursive, slanted, or faint, use surrounding context and stroke geometry to transcribe accurately.\n"
        "7. Note any crossed-out answers or rough work if relevant.\n"
        "8. Privacy (DPDP): do NOT extract or output personal student names; write [REDACTED_NAME] if one appears.\n\n"
        "Format your output cleanly grouped by Question Number with full transcribed text under each."
    )

    enhanced_images = [enhance_handwriting_image(img) for img in page_images]

    # 1. Anthropic Claude
    if is_claude_key(api_key, provider):
        import anthropic
        resolved_ws = (workspace_id or "").strip() or os.getenv("ANTHROPIC_WORKSPACE_ID", "").strip()
        client_kwargs = {"api_key": api_key}
        if resolved_ws:
            client_kwargs["default_headers"] = {"anthropic-workspace-id": resolved_ws}
        client = anthropic.Anthropic(**client_kwargs)
        claude_model = model_name if model_name and "claude" in model_name else "claude-sonnet-4-6"

        content_blocks = []
        for img_bytes in enhanced_images:
            b64_data = base64.b64encode(img_bytes).decode("utf-8")
            content_blocks.append({
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": "image/jpeg",
                    "data": b64_data,
                }
            })
        content_blocks.append({"type": "text", "text": prompt})

        try:
            create_kwargs = {
                "model": claude_model,
                "max_tokens": 16384,
                "messages": [{"role": "user", "content": content_blocks}],
            }
            if any(legacy in claude_model for legacy in ["claude-3-", "claude-2"]):
                create_kwargs["temperature"] = 0.1
            try:
                msg = client.messages.create(**create_kwargs)
            except Exception as call_err:
                if "temperature" in str(call_err).lower() and "deprecated" in str(call_err).lower():
                    create_kwargs.pop("temperature", None)
                    msg = client.messages.create(**create_kwargs)
                else:
                    raise call_err
            return "".join(b.text for b in msg.content if hasattr(b, "text"))
        except Exception as e:
            return f"Claude transcription error: {e}"

    # 3. Google Gemini
    else:
        client = genai.Client(api_key=api_key)
        gemini_model = model_name if model_name and "gemini" in model_name else "gemini-2.5-flash"

        contents = [prompt]
        for img_bytes in enhanced_images:
            contents.append(
                types.Part.from_bytes(data=img_bytes, mime_type="image/jpeg")
            )

        try:
            response = client.models.generate_content(
                model=gemini_model,
                contents=contents,
                config=types.GenerateContentConfig(temperature=0.1),
            )
            if response and response.text:
                return response.text
            return "No transcription could be extracted."
        except Exception as e:
            return f"Gemini transcription error: {e}"
