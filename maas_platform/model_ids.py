# Catalog IDs remain the keys used by credential bindings, capacity pools and stored tasks.
PUBLIC_MODEL_IDS = {
    'ocr.default': 'PP-OCRv4',
    'document.unlimited-ocr-2': 'Unlimited-OCR-2',
    'ocr.ovisocr3': 'OvisOCR3',
}
# Input-only names keep the canonical ID in discovery, responses and receipts.
GENERATION_ALIASES = {'Qwen4-35B-A3B-Lite': 'qwen4-35b-a3b-ud-q4-k-xl'}
CATALOG_MODEL_IDS = {public: catalog for catalog, public in PUBLIC_MODEL_IDS.items()} | GENERATION_ALIASES

# Discovery and customer documentation only. Explicit calls still require normal authorization.
UNLISTED_MODELS = frozenset({'qwen4-35b-a3b-ud-iq4-xs'})


def catalog_model_id(name: str) -> str:
    return CATALOG_MODEL_IDS.get(name, name)
