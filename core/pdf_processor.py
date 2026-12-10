import io
from typing import List, Union

import fitz  # PyMuPDF
from core.models import PageData


def _get_document(pdf_path_or_bytes: Union[str, bytes]) -> fitz.Document:
    """Helper to open a fitz Document from path or bytes."""
    if isinstance(pdf_path_or_bytes, str):
        return fitz.open(pdf_path_or_bytes)
    elif isinstance(pdf_path_or_bytes, bytes):
        return fitz.open("pdf", pdf_path_or_bytes)
    else:
        raise TypeError("pdf_path_or_bytes must be a string (path) or bytes.")


def mask_top_header_band(image_bytes: bytes, fraction: float = 0.14) -> bytes:
    """Covers the top header strip of page 1 so student names are not sent to cloud AI APIs (DPDP)."""
    from PIL import Image, ImageDraw
    img = Image.open(io.BytesIO(image_bytes)).convert("RGB")
    w, h = img.size
    band_h = max(1, int(h * fraction))
    draw = ImageDraw.Draw(img)
    draw.rectangle([0, 0, w, band_h], fill=(255, 255, 255))
    out = io.BytesIO()
    img.save(out, format="JPEG", quality=95, optimize=True)
    return out.getvalue()


def render_pdf_pages(
    pdf_path_or_bytes: Union[str, bytes],
    dpi: int = 180,
    enhance_handwriting: bool = True,
    rotation_offset: int = 0,
    mask_header_band: bool = False,
) -> List[PageData]:
    """
    Renders each PDF page to an optimized high-clarity JPEG image at the specified DPI,
    with automatic handwriting enhancement (stroke darkening & contrast boosting).

    Args:
        pdf_path_or_bytes: File path to the PDF or raw PDF bytes.
        dpi: Target DPI for rendering. Default is 180 (optimal balance between sharpness and speed).
        enhance_handwriting: Whether to run auto-contrast and stroke-sharpening for handwritten ink.
        rotation_offset: Additional rotation in degrees (0, 90, 180, 270) if scan is oriented sideways.
        mask_header_band: If True, masks the top header strip of page 1 for DPDP name privacy.

    Returns:
        A list of PageData objects containing the enhanced JPEG bytes and metadata.
    """
    from core.handwriting_ocr import enhance_handwriting_image

    page_data_list = []
    zoom = dpi / 72.0
    matrix = fitz.Matrix(zoom, zoom)

    try:
        doc = _get_document(pdf_path_or_bytes)
        for page_num in range(len(doc)):
            page = doc[page_num]

            # Apply manual rotation offset if specified
            if rotation_offset != 0:
                page.set_rotation((page.rotation + rotation_offset) % 360)

            # Render page to pixmap
            pix = page.get_pixmap(matrix=matrix, alpha=False)
            image_bytes = pix.tobytes("jpeg")

            # Apply handwriting stroke darkening & contrast enhancement
            if enhance_handwriting:
                image_bytes = enhance_handwriting_image(image_bytes)

            if mask_header_band and page_num == 0:
                image_bytes = mask_top_header_band(image_bytes)

            # Create PageData object (page_number is 1-indexed)
            rect = page.rect
            page_data = PageData(
                page_number=page_num + 1,
                width_pts=rect.width,
                height_pts=rect.height,
                image_bytes=image_bytes
            )
            page_data_list.append(page_data)

    except Exception as e:
        raise RuntimeError(f"Error rendering PDF pages: {e}")
    finally:
        if 'doc' in locals():
            doc.close()

    return page_data_list


def get_pdf_page_count(pdf_path_or_bytes: Union[str, bytes]) -> int:
    """
    Quickly gets the number of pages in a PDF without full rendering.

    Args:
        pdf_path_or_bytes: File path to the PDF or raw PDF bytes.

    Returns:
        The total number of pages in the PDF.
    """
    try:
        doc = _get_document(pdf_path_or_bytes)
        count = len(doc)
    except Exception as e:
        raise RuntimeError(f"Error getting PDF page count: {e}")
    finally:
        if 'doc' in locals():
            doc.close()
    return count


def extract_text_from_pdf(pdf_path_or_bytes: Union[str, bytes]) -> str:
    """
    Extracts raw text from the entire PDF document. Useful for rubric PDFs.

    Args:
        pdf_path_or_bytes: File path to the PDF or raw PDF bytes.

    Returns:
        Extracted text as a single string.
    """
    text_content = []
    try:
        doc = _get_document(pdf_path_or_bytes)
        for page in doc:
            text_content.append(page.get_text())
    except Exception as e:
        raise RuntimeError(f"Error extracting text from PDF: {e}")
    finally:
        if 'doc' in locals():
            doc.close()

    return "\n".join(text_content)


_IMAGE_EXTENSIONS = (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff")


def normalize_uploaded_sheet_to_pdf(raw_bytes: bytes, filename: str) -> tuple:
    """
    Converts uploaded phone photos / camera scans into a clean single-page PDF
    (deskewed, EXIF-rotated, illumination-normalized) so grading, PDF annotation,
    and region cropping work identically for PDFs and photos.
    Returns (pdf_bytes, normalized_pdf_filename).
    """
    lower = (filename or "").strip().lower()
    if lower.endswith(".pdf") or not lower.endswith(_IMAGE_EXTENSIONS):
        return raw_bytes, filename

    from PIL import Image
    from core.handwriting_ocr import enhance_handwriting_image

    cleaned_jpg = enhance_handwriting_image(raw_bytes, deskew=True, clean_shadows=True)
    img = Image.open(io.BytesIO(cleaned_jpg)).convert("RGB")
    w_px, h_px = img.size

    # Fit onto standard 595pt-wide sheet preserving aspect ratio
    page_w = 595.0
    page_h = max(200.0, page_w * (h_px / max(1, w_px)))

    doc = fitz.open()
    try:
        page = doc.new_page(width=page_w, height=page_h)
        page.insert_image(fitz.Rect(0, 0, page_w, page_h), stream=cleaned_jpg)
        pdf_bytes = doc.tobytes(deflate=True)
    finally:
        doc.close()

    stem = filename.rsplit(".", 1)[0] if "." in filename else filename
    return pdf_bytes, f"{stem}.pdf"


def crop_question_region(
    pdf_path_or_bytes: Union[str, bytes],
    page_number: int,
    box_2d: List[int],
    dpi: int = 180,
    padding: int = 24,
) -> bytes:
    """
    Splits out and returns the cropped JPEG image of a single question block/region
    given its 1-indexed page number and normalized [ymin, xmin, ymax, xmax] box (0-1000).
    """
    from PIL import Image
    from core.handwriting_ocr import enhance_handwriting_image

    if not box_2d or len(box_2d) < 4 or all(int(v) == 0 for v in box_2d[:4]):
        raise ValueError("No bounding box available for this question region.")

    ymin, xmin, ymax, xmax = [max(0, min(1000, int(v))) for v in box_2d[:4]]
    if ymax <= ymin or xmax <= xmin:
        raise ValueError("Invalid question region bounding box.")

    zoom = dpi / 72.0
    doc = _get_document(pdf_path_or_bytes)
    try:
        idx = max(0, min(len(doc) - 1, int(page_number) - 1))
        pix = doc[idx].get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
        enhanced = enhance_handwriting_image(pix.tobytes("jpeg"), deskew=True, clean_shadows=True)
    finally:
        doc.close()

    img = Image.open(io.BytesIO(enhanced)).convert("RGB")
    w, h = img.size
    left = max(0, int((xmin / 1000.0) * w) - padding)
    top = max(0, int((ymin / 1000.0) * h) - padding)
    right = min(w, int((xmax / 1000.0) * w) + padding)
    bottom = min(h, int((ymax / 1000.0) * h) + padding)

    crop = img.crop((left, top, max(left + 10, right), max(top + 10, bottom)))
    out = io.BytesIO()
    crop.save(out, format="JPEG", quality=92, optimize=True)
    return out.getvalue()

