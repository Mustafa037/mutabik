"""LLM line-item extraction (methods B, C and D of the CORD benchmark) behind the API.

* ``GET  /api/v1/llm/samples`` - bundled CORD receipts that work without an API key.
* ``GET  /api/v1/llm/samples/{sample_id}/image`` - the image of one of them.
* ``POST /api/v1/llm/extract`` - run a method on a bundled sample or on an uploaded image.

Every answer goes through the item rules (:mod:`app.services.item_rules`); a failing answer is
asked once more with the violations and then marked suspicious: the model proposes, the rules
decide.

Bundled samples live in ``LLM_SAMPLES_DIR`` (default ``backend/eval/cord/fixture``: CORD test
receipts with their OCR text and cached answers, the files the CI smoke job uses). Their answers
are read from ``<LLM_SAMPLES_DIR>/llm_cache`` first, so the page works without an API key.

Privacy: an upload is sent to Google's Gemini API only when the request says ``consent=true``
(on the free tier Google may use the data to improve its products). The upload is re-encoded as
JPEG, which also drops EXIF metadata such as the GPS position, and the image itself is not stored.
Like every LLM call, the answer is cached on disk (``LLM_CACHE_DIR``) together with the prompt,
which holds the OCR text for B and D.
"""

import asyncio
import dataclasses
import json
import logging
import os
import re
import threading
from pathlib import Path
from typing import Annotated, Callable, Final, Literal, Optional

import cv2
from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse

from app.schemas.itemized import ItemizedReceipt, LLMExtractResponse, LLMSample
from app.schemas.receipt import ErrorResponse
from app.services.item_rules import IDR_ROUNDING_UNITS, Violation, check_receipt
from app.services.llm_client import (
    CacheMiss,
    LLMClient,
    LLMConfig,
    LLMError,
    LLMRequest,
    LLMResponse,
    QuotaExhausted,
    load_env,
)
from app.services.llm_extract import METHODS, ExtractionResult, extract
from app.services.ocr_engine import OCRError, OCRInitError, OCRInputError, get_ocr_engine
from app.services.preprocessor import MAX_IMAGE_BYTES, ImageDecodeError, decode_image

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/llm", tags=["llm"])

DEFAULT_SAMPLES_DIR: Final[Path] = Path(__file__).resolve().parents[2] / "eval" / "cord" / "fixture"
SAMPLE_SPLITS: Final[tuple[str, ...]] = ("validation", "test")
_SAMPLE_ID: Final[re.Pattern[str]] = re.compile(r"^(validation|test)-(\d{3})$")
JPEG_QUALITY: Final[int] = 90

_client_lock = threading.Lock()
_regular: Optional[LLMClient] = None
#: One extraction at a time: the free tier allows only a few requests per minute anyway.
_extract_lock = threading.Lock()


def samples_dir() -> Path:
    """Folder of the bundled samples (``LLM_SAMPLES_DIR``, read on every call)."""
    return Path(os.getenv("LLM_SAMPLES_DIR") or DEFAULT_SAMPLES_DIR)


def regular_client() -> LLMClient:
    """The configured client (keys from the environment or the repo-root ``.env``), created once."""
    global _regular
    with _client_lock:
        if _regular is None:
            load_env()
            _regular = LLMClient(LLMConfig.from_env())
        return _regular


class SampleClient:
    """Answers from the samples' own cache first, then from the regular client.

    The bundled cache is used read-only (offline), so a new answer is never written into it.
    """

    def __init__(self, regular: LLMClient, cache_dir: Path) -> None:
        self._regular = regular
        self._bundled = LLMClient(dataclasses.replace(regular.config, cache_dir=cache_dir, offline=True))

    def generate(self, request: LLMRequest) -> LLMResponse:
        """Bundled answer if there is one, else the regular client (cache, then API)."""
        try:
            return self._bundled.generate(request)
        except CacheMiss:
            return self._regular.generate(request)


def cord_rules(receipt: ItemizedReceipt) -> list[Violation]:
    """The rules used for CORD receipts: the item rules plus Indonesian cash rounding."""
    return check_receipt(receipt, rounding_units=IDR_ROUNDING_UNITS)


def list_samples(root: Path) -> list[LLMSample]:
    """Samples listed in ``<root>/<split>/labels.jsonl`` whose image is present."""
    samples: list[LLMSample] = []
    for split in SAMPLE_SPLITS:
        labels = root / split / "labels.jsonl"
        if not labels.is_file():
            continue
        for line in labels.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            cord_id = str(json.loads(line)["id"])
            if (root / split / f"{cord_id}.jpg").is_file():
                samples.append(LLMSample(id=f"{split}-{cord_id}", split=split, cord_id=cord_id))
    return samples


def _sample_files(sample_id: str) -> tuple[Path, Path]:
    """Image and OCR-cache paths of ``sample_id``.

    Raises:
        HTTPException: 404 for an unknown id (the pattern also rules out path tricks).
    """
    match = _SAMPLE_ID.match(sample_id)
    root = samples_dir()
    if match is None or not (root / match.group(1) / f"{match.group(2)}.jpg").is_file():
        raise HTTPException(status_code=404, detail="Örnek fiş bulunamadı.")
    split, cord_id = match.groups()
    return root / split / f"{cord_id}.jpg", root / "ocr" / split / f"{cord_id}.json"


def _run(
    method: str,
    client: "LLMClient | SampleClient",
    image: Optional[bytes],
    ocr_text: Optional[str],
    rules: Callable[[ItemizedReceipt], list[Violation]],
) -> ExtractionResult:
    """Blocking extraction (runs in a worker thread, one at a time)."""
    with _extract_lock:
        return extract(method, client, image=image, ocr_text=ocr_text, rules=rules)


async def _read_upload(file: UploadFile, needs_text: bool) -> tuple[bytes, Optional[str]]:
    """Validate an upload: JPEG bytes without metadata, plus its OCR text when the method needs it.

    Raises:
        HTTPException: Empty / too large / not an image (4xx), OCR unavailable (503) or failed (500).
    """
    data = await file.read(MAX_IMAGE_BYTES + 1)
    if not data:
        raise HTTPException(status_code=400, detail="Yüklenen dosya boş.")
    if len(data) > MAX_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail=f"Görsel {MAX_IMAGE_BYTES // 1_048_576} MB sınırından büyük.")
    try:
        decoded = await asyncio.to_thread(decode_image, data)
    except ImageDecodeError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    ok, encoded = cv2.imencode(".jpg", decoded, [cv2.IMWRITE_JPEG_QUALITY, JPEG_QUALITY])
    if not ok:
        raise HTTPException(status_code=500, detail="Görsel JPEG'e çevrilemedi.")
    if not needs_text:
        return encoded.tobytes(), None
    try:
        engine = await asyncio.to_thread(get_ocr_engine)
        ocr = await engine.recognize_async(decoded)
    except OCRInitError as exc:
        raise HTTPException(status_code=503, detail="Metin tanıma motoru henüz hazır değil; biraz sonra tekrar deneyin.") from exc
    except OCRInputError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except OCRError as exc:
        logger.exception("OCR failed")
        raise HTTPException(status_code=500, detail="Metin tanıma başarısız oldu.") from exc
    if not ocr.lines:
        raise HTTPException(status_code=422, detail="Görselde okunabilir metin bulunamadı.")
    return encoded.tobytes(), ocr.text


@router.get("/samples", response_model=list[LLMSample], summary="Bundled CORD receipts for the LLM page")
async def get_samples() -> list[LLMSample]:
    """CORD receipts bundled with the app; their answers are cached, so no API key is needed."""
    try:
        return await asyncio.to_thread(list_samples, samples_dir())
    except (OSError, ValueError, KeyError) as exc:
        logger.exception("Could not read the LLM samples")
        raise HTTPException(status_code=500, detail="Örnek fiş listesi okunamadı.") from exc


@router.get(
    "/samples/{sample_id}/image",
    response_class=FileResponse,
    summary="Image of a bundled CORD receipt",
    responses={404: {"model": ErrorResponse, "description": "Unknown sample."}},
)
async def get_sample_image(sample_id: str) -> FileResponse:
    """The JPEG of one bundled sample."""
    image_path, _ = _sample_files(sample_id)
    return FileResponse(image_path, media_type="image/jpeg")


@router.post(
    "/extract",
    response_model=LLMExtractResponse,
    summary="Extract line items with an LLM and check them with the rules",
    responses={
        400: {"model": ErrorResponse, "description": "No input, two inputs, or an upload without consent."},
        404: {"model": ErrorResponse, "description": "Unknown sample."},
        413: {"model": ErrorResponse, "description": "Image larger than the upload limit."},
        422: {"model": ErrorResponse, "description": "Not an image, or no text could be read."},
        429: {"model": ErrorResponse, "description": "The free daily quota is used up."},
        503: {"model": ErrorResponse, "description": "No API key / LLM or OCR unavailable."},
    },
)
async def llm_extract(
    method: Annotated[Literal["B", "C", "D"], Form(description="B: OCR text, C: image, D: image + OCR text.")],
    sample_id: Annotated[Optional[str], Form(description="A bundled sample, e.g. test-012.")] = None,
    file: Annotated[Optional[UploadFile], File(description="Your own receipt image instead of a sample.")] = None,
    consent: Annotated[bool, Form(description="Required for uploads: the image is sent to Google Gemini.")] = False,
) -> LLMExtractResponse:
    """Run one method on a bundled sample (``sample_id``) or on an upload (``file`` + ``consent``)."""
    if (sample_id is None) == (file is None):
        raise HTTPException(status_code=400, detail="Bir örnek fiş seçin ya da bir görsel yükleyin (ikisi birden değil).")
    needs_image, needs_text = METHODS[method]
    ocr_text: Optional[str] = None
    if sample_id is not None:
        image_path, ocr_path = _sample_files(sample_id)
        image = image_path.read_bytes()
        if needs_text:
            try:
                ocr_text = json.loads(ocr_path.read_text(encoding="utf-8"))["text"]
            except (OSError, ValueError, KeyError) as exc:
                raise HTTPException(status_code=404, detail="Bu örneğin OCR metni yok.") from exc
        client: "LLMClient | SampleClient" = SampleClient(regular_client(), samples_dir() / "llm_cache")
        rules: Callable[[ItemizedReceipt], list[Violation]] = cord_rules
    else:
        if not consent:
            raise HTTPException(
                status_code=400,
                detail="Fişiniz Google Gemini API'sine gönderilecek; devam etmek için onay kutusunu işaretleyin.",
            )
        assert file is not None  # narrowed by the first check
        image, ocr_text = await _read_upload(file, needs_text)
        client = regular_client()
        rules = check_receipt

    try:
        result = await asyncio.to_thread(_run, method, client, image if needs_image else None, ocr_text, rules)
    except QuotaExhausted as exc:
        raise HTTPException(status_code=429, detail="Gemini'nin günlük ücretsiz kotası doldu; yarın tekrar deneyin.") from exc
    except CacheMiss as exc:
        raise HTTPException(status_code=503, detail="LLM_OFFLINE=1 ve bu cevap önbellekte yok.") from exc
    except LLMError as exc:
        if "is not set" in str(exc):
            detail = "GEMINI_API_KEY tanımlı değil: yalnızca önbellekteki örnek fişler çalışır."
        else:
            logger.warning("LLM call failed: %s", exc)
            detail = f"LLM isteği başarısız: {exc}"
        raise HTTPException(status_code=503, detail=detail) from exc
    record = result.to_record()
    record["receipt"] = result.receipt
    return LLMExtractResponse(source="sample" if sample_id else "upload", sample_id=sample_id, ocr_text=ocr_text, **record)
