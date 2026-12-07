"""Patch the pinned native SGLang wheel to report the document's logical prompt."""
import hashlib
import importlib.util
from pathlib import Path

CONFIG = 'srt/configs/unlimited_ocr.py'
PROCESSOR = 'srt/multimodal/processors/unlimited_ocr_v2.py'
PROTOCOL = 'srt/entrypoints/openai/protocol.py'
CHAT = 'srt/entrypoints/openai/serving_chat.py'
SOURCE_DIGESTS = {
    CONFIG: ('b01d707725b51bfeefab49c2e3bb4c3f77eed4bcfdd592aa58f52f32b0f97af0',),
    PROCESSOR: ('2ebc0fed7d87a130f01affd26451be107d8da5eff0bd2b0bea71b4fa5364bae6',),
    PROTOCOL: ('25494f3df04f4e4bf44dbf14c09dfb80032cf586deec2839f02f0c96079afea2',),
    CHAT: (
        'ab3ebb0032cca4513c88452bcb70581912a58c4c594952e40093882965f25fe4',  # Original wheel.
        'fb04303e2c2bd4f8fb30b79af7151ce62ea078136ce8eb1e02453bdd2efdca6c',  # Pilot non-streaming gate.
    ),
}


def replace_once(source, old, new):
    if source.count(old) != 1:
        raise ValueError(f'unexpected patch anchor: {old.splitlines()[0]}')
    return source.replace(old, new)


def patch_config(source):
    selection_start = source.index('    aspect_ratio = orig_width / orig_height')
    selection_end = source.index('    target_width =', selection_start)
    selection = source[selection_start:selection_end].rstrip()
    selector = ('def _select_tile_grid(orig_width, orig_height, min_num=2, max_num=16, image_size=640):\n'
                + selection + '\n    return target_aspect_ratio\n\n\n')
    source = replace_once(source, selection, '''    if target_aspect_ratio is None:
        target_aspect_ratio = _select_tile_grid(
            orig_width, orig_height, min_num, max_num, image_size
        )''')
    source = replace_once(source, 'def dynamic_preprocess(\n', selector + 'def dynamic_preprocess(\n')
    source = replace_once(
        source, '    image, min_num=2, max_num=16, image_size=640, use_thumbnail=False\n',
        '    image, min_num=2, max_num=16, image_size=640, use_thumbnail=False, *, target_aspect_ratio=None\n',
    )

    start = source.index('        img_w, img_h = get_image_size(image)', source.index('    def _preprocess_page('))
    end = source.index('        if image_size <= 640 and not cropping:', start)
    source = source[:start] + '''        img_w, img_h = get_image_size(image)
        crop_ratio = self._page_crop_grid(img_w, img_h, cropping, image_size)
        if crop_ratio != (1, 1):
            images_crop_raw, _ = dynamic_preprocess(
                image, image_size=image_size, target_aspect_ratio=crop_ratio
            )

''' + source[end:]

    anchor = '    def tokenize_with_images(\n'
    source = replace_once(source, anchor, '''    @staticmethod
    def _page_crop_grid(width, height, cropping, image_size):
        if not cropping or (width <= 640 and height <= 640):
            return (1, 1)
        return _select_tile_grid(width, height, image_size=image_size)

    def _visual_token_count(self, crop_ratio, cropping, base_size, image_size):
        columns, rows = crop_ratio
        global_size = base_size if cropping else image_size
        global_side = math.ceil(
            (global_size // self.patch_size) / self.downsample_ratio
        )
        count = global_side * (global_side + 1) + 1
        if cropping and (columns > 1 or rows > 1):
            local_side = math.ceil(
                (image_size // self.patch_size) / self.downsample_ratio
            )
            count += (local_side * columns + 1) * (local_side * rows)
        return count

    def count_logical_prompt_tokens(self, prompt, image_sizes, *, crop_mode, base_size, image_size):
        """Count the original input without building any image tensors."""
        text_parts = prompt.split(self.image_token)
        if len(text_parts) != len(image_sizes) + 1:
            raise ValueError("image placeholders do not match the images")
        # Inference keeps one BOS and removes the final EOS.
        text_tokens = 1 + sum(
            len(self.encode(part, bos=False, eos=False)) for part in text_parts
        )
        return text_tokens + sum(
            self._visual_token_count(
                self._page_crop_grid(width, height, crop_mode, image_size),
                crop_mode, base_size, image_size,
            )
            for width, height in image_sizes
        )

''' + anchor)
    start = source.index('            num_queries = math.ceil(', source.index(anchor))
    end = source.index('            tokenized_str += tokenized_image', start)
    return source[:start] + '''            tokenized_image = [self.image_token_id] * self._visual_token_count(
                crop_ratio, cropping, base_size, image_size
            )

''' + source[end:]


def patch_processor(source):
    source = replace_once(
        source, 'import logging\n',
        'import logging\nimport struct\n\nimport pybase64\n',
    )
    anchor = 'class UnlimitedOCRV2Processor(UnlimitedOCRProcessor):\n'
    source = replace_once(source, anchor, '''def _inline_rgb_png_size(url):
    prefix = "data:image/png;base64,"
    if not url.startswith(prefix):
        return None
    data = pybase64.b64decode(url[len(prefix):], validate=True)
    if not data.startswith(b"\\x89PNG\\r\\n\\x1a\\n\\x00\\x00\\x00\\x0dIHDR") or len(data) < 33:
        return None
    width, height, depth, color_type, _, _, _ = struct.unpack_from(">IIBBBBB", data, 16)
    if not width or not height or (depth, color_type) != (8, 2):
        return None

    # The normal renderer writes RGB PNG. Skip animation and metadata that
    # can cause EXIF/XMP rotation or transparency in the real image loader.
    offset = 33
    while offset + 12 <= len(data):
        length, kind = struct.unpack_from(">I4s", data, offset)
        if kind in (b"eXIf", b"tEXt", b"zTXt", b"iTXt", b"acTL", b"tRNS"):
            return None
        offset += 12 + length
        if kind == b"IEND":
            return (width, height) if length == 0 and offset == len(data) else None
    return None


''' + anchor)
    anchor = '    async def process_mm_data_async(\n'
    return replace_once(source, anchor, '''    def count_logical_prompt_tokens(self, prompt, urls, images_config):
        """Count the MaaS profile of normalized inline RGB PNG pages."""
        sizes = []
        for url in urls:
            size = _inline_rgb_png_size(url)
            if size is None:
                return None
            sizes.append(size)

        return self._processor.count_logical_prompt_tokens(
            prompt, sizes, **_resolve_mode_v2(images_config)
        )

''' + anchor)


def patch_protocol(source):
    anchor = 'class UsageInfo(BaseModel):\n'
    return replace_once(source, anchor, anchor + '''    logical_prompt_tokens: Optional[int] = Field(
        default=None, ge=0, exclude_if=lambda value: value is None
    )
''')


def patch_chat(source):
    no_split = '''            return await super().handle_request(request, raw_request)
        # Splitting always reuses'''
    source = replace_once(source, no_split, '''            response = await super().handle_request(request, raw_request)
            return await self._with_logical_prompt_usage(request, response, split=False)
        # Splitting always reuses''')
    source = replace_once(
        source, '            return await self._handle_split_document(\n',
        '            response = await self._handle_split_document(\n',
    )
    anchor = '    def _plan_doc_split(self, request):\n'
    return replace_once(source, anchor, '''        return await self._with_logical_prompt_usage(request, response, split=True)

    async def _with_logical_prompt_usage(self, request, response, *, split):
        if (
            request.stream
            or not isinstance(response, ChatCompletionResponse)
            or len(response.choices) != 1
            or response.choices[0].finish_reason != "stop"
            or (split and (response.metadata or {}).get("doc_split_complete") is not True)
            or self.template_manager.chat_template_name != "unlimited-ocr"
            or request.images_config != {"crop_mode": True}
            or request.input_ids is not None
            or request.continue_final_message
            or self.reasoning_parser
        ):
            return response

        processor = getattr(self.tokenizer_manager, "mm_processor", None)
        count_prompt = getattr(processor, "count_logical_prompt_tokens", None)
        messages = request.messages
        if not count_prompt or not isinstance(messages, list) or len(messages) != 1:
            return response
        message = messages[0]
        parts = message.content
        if message.role != "user" or not isinstance(parts, list) or len(parts) < 2:
            return response
        *images, text = parts
        if text.type != "text" or any(
            image.type != "image_url" or image.image_url.detail not in (None, "auto")
            for image in images
        ):
            return response
        if text.text != "<PAGE><image>" * len(images) + "Multi page parsing.":
            return response
        content = response.choices[0].message.content
        if not isinstance(content, str) or content.count(doc_split.PAGE_MARKER) != len(images):
            return response
        try:
            prompt = self._apply_conversation_template(request, is_multimodal=True).prompt
            response.usage.logical_prompt_tokens = await asyncio.to_thread(
                count_prompt, prompt, [image.image_url.url for image in images], request.images_config
            )
        except Exception as error:
            logger.warning("Unlimited OCR logical prompt usage omitted (%s)", type(error).__name__)
        return response

''' + anchor)


def patch(root):
    updated = {}
    for name, transform in (
        (CONFIG, patch_config), (PROCESSOR, patch_processor),
        (PROTOCOL, patch_protocol), (CHAT, patch_chat),
    ):
        path = root / name
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() not in SOURCE_DIGESTS[name]:
            raise ValueError(f'unexpected source: {name}')
        source = transform(raw.decode())
        compile(source, str(path), 'exec')
        updated[path] = source

    for path, source in updated.items():
        path.write_text(source)
        print(path.name, hashlib.sha256(source.encode()).hexdigest())


if __name__ == '__main__':
    spec = importlib.util.find_spec('sglang')
    patch(Path(next(iter(spec.submodule_search_locations))))
