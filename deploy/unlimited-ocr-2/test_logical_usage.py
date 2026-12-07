"""Exercise the patched source on CPU without starting an engine or loading model weights."""
import argparse
import ast
import asyncio
import base64
import importlib.util
from io import BytesIO
import math
from pathlib import Path
import struct
from types import SimpleNamespace
from typing import Optional
import uuid

from PIL import Image
from pydantic import BaseModel, Field, model_serializer

from patch_logical_usage import CHAT, CONFIG, PROCESSOR, PROTOCOL


def syntax(root, filename):
    return ast.parse((root / filename).read_text())


def load_nodes(nodes, env):
    exec(compile(ast.fix_missing_locations(ast.Module(body=nodes, type_ignores=[])), '<wheel>', 'exec'), env)


def definition(tree, name):
    return next(node for node in tree.body if getattr(node, 'name', None) == name)


def methods(tree, source_class, target_class, base, names):
    members = [definition(definition(tree, source_class), name) for name in names]
    return ast.ClassDef(
        name=target_class, bases=[ast.Name(id=base, ctx=ast.Load())],
        keywords=[], body=members, decorator_list=[], type_params=[],
    )


def env_for_source(root, tokenizer_file):
    env = {
        'math': math, 'Optional': Optional, 'BaseModel': BaseModel, 'Field': Field,
        'model_serializer': model_serializer, 'struct': struct, 'uuid': uuid,
        'pybase64': base64, 'asyncio': asyncio, 'get_mm': lambda: SimpleNamespace(enable_doc_limit=True),
        'doc_split': SimpleNamespace(count_images=lambda messages: len(messages[0].content) - 1, PAGE_MARKER='<PAGE>'),
    }
    env['_IMAGE_MODE_PRESETS'] = {'gundam': (1024, 640, True), 'base': (1024, 1024, False)}
    env['_DEFAULT_MODE'] = 'gundam'
    env['_CROP_MODE_ALIAS'] = {True: 'gundam', False: 'base'}
    env['logger'] = SimpleNamespace(warning=lambda *args: None)
    for name in ('Input', 'ChatCompletionResponse'):
        env[name] = type(name, (SimpleNamespace,), {})

    class BaseHandler:
        async def handle_request(self, request, raw_request):
            return self.response

    env['BaseHandler'] = BaseHandler
    config = syntax(root, CONFIG)
    protocol = syntax(root, PROTOCOL)
    processor = syntax(root, PROCESSOR)
    chat = syntax(root, CHAT)
    load_nodes([
        definition(syntax(root, 'srt/configs/deepseek_ocr.py'), 'find_closest_aspect_ratio'),
        definition(config, '_select_tile_grid'),
        methods(config, 'UnlimitedOCRHFProcessor', 'Counter', 'Input',
                ('encode', '_page_crop_grid', '_visual_token_count', 'count_logical_prompt_tokens')),
        definition(processor, '_resolve_mode_v2'),
        definition(processor, '_inline_rgb_png_size'),
        methods(processor, 'UnlimitedOCRV2Processor', 'MediaCounter', 'Input',
                ('count_logical_prompt_tokens',)),
        definition(protocol, 'PromptTokensDetails'),
        definition(protocol, 'UsageInfo'),
        methods(chat, 'OpenAIServingChat', 'ChatHandler', 'BaseHandler',
                ('handle_request', '_with_logical_prompt_usage')),
    ], env)

    if tokenizer_file is None:
        class Tokenizer:
            @staticmethod
            def encode(part, add_special_tokens):
                assert add_special_tokens is False
                return {'<PAGE>': [128827], 'Multi page parsing.': [37460, 4366, 76466, 16]}[part]
    else:
        from fastokens import Tokenizer as FastTokenizer
        native = FastTokenizer.from_file(str(tokenizer_file))

        class Tokenizer:
            @staticmethod
            def encode(part, add_special_tokens):
                return native.encode(part, add_special_tokens=add_special_tokens).ids

    counter = env['Counter'](
        tokenizer=Tokenizer(), image_token='<image>', patch_size=16, downsample_ratio=4,
    )
    return env, env['MediaCounter'](_processor=counter)


def image_url(width, height, mode='RGB', **kwargs):
    with Image.new(mode, (width, height)) as page, BytesIO() as output:
        page.save(output, format='PNG', **kwargs)
        return 'data:image/png;base64,' + base64.b64encode(output.getvalue()).decode()


def check_counts(processor):
    gundam = {'crop_mode': True}
    page, small = image_url(1241, 1754), image_url(625, 625)
    markers = lambda n: '<PAGE><image>' * n + 'Multi page parsing.'
    for n in range(1, 11):
        assert processor.count_logical_prompt_tokens(markers(n), [page] * n, gundam) == 5 + 904 * n
    for pages in ([page, page, small, page], [page, page, page, small]):
        assert processor.count_logical_prompt_tokens(markers(4), pages, gundam) == 2991
    assert processor.count_logical_prompt_tokens(markers(1), [image_url(640, 640)], gundam) == 279
    assert processor.count_logical_prompt_tokens(markers(1), [image_url(641, 640)], gundam) > 279
    assert processor.count_logical_prompt_tokens(markers(1), [page], {'crop_mode': False}) == 279
    exif = Image.Exif()
    exif[274] = 6
    for unsupported in (image_url(625, 625, 'L'), image_url(625, 625, exif=exif), 'file:///not-read'):
        assert processor.count_logical_prompt_tokens(markers(1), [unsupported], gundam) is None
    return page


async def check_delivery(env, processor, page):
    usage_type = env['UsageInfo']
    response_type = env['ChatCompletionResponse']
    clean_usage = usage_type(prompt_tokens=12, completion_tokens=20, total_tokens=32).model_dump()
    assert 'logical_prompt_tokens' not in clean_usage
    assert '"logical_prompt_tokens"' not in usage_type().model_dump_json()

    handler = env['ChatHandler']()
    released = []
    handler.tokenizer_manager = SimpleNamespace(mm_processor=processor, release_uocr_doc=released.append)
    handler.template_manager = SimpleNamespace(chat_template_name='unlimited-ocr')
    handler.reasoning_parser = None
    handler._apply_page_cap = lambda request: None
    handler.create_error_response = lambda message: SimpleNamespace(error=message)

    async def run(plan, finish='stop', complete=True, stream=False, output_pages=4):
        prompt = '<PAGE><image>' * 4 + 'Multi page parsing.'
        images = [SimpleNamespace(type='image_url', image_url=SimpleNamespace(url=page, detail='auto'))] * 4
        request = SimpleNamespace(
            n=1, doc_split_options=None, stream=stream, input_ids=None, continue_final_message=False,
            images_config={'crop_mode': True},
            messages=[SimpleNamespace(role='user', content=[*images, SimpleNamespace(type='text', text=prompt)])],
            model_copy=lambda deep: request,
        )
        handler.response = response_type(
            choices=[SimpleNamespace(finish_reason=finish, message=SimpleNamespace(content='<PAGE>' * output_pages))],
            metadata={'doc_split_complete': complete} if plan else None,
            usage=usage_type(**clean_usage),
        )
        handler._plan_doc_split = lambda request: plan
        handler._apply_conversation_template = lambda request, is_multimodal: SimpleNamespace(prompt=prompt)

        async def split(*args, **kwargs):
            return handler.response

        handler._handle_split_document = split
        handler._handle_split_document_stream = split
        response = await handler.handle_request(request, None)
        if stream and hasattr(response, 'error'):
            assert response.error == 'M1 pilot requires stream=false'
            return None
        assert response is handler.response
        values = response.usage.model_dump()
        count = values.pop('logical_prompt_tokens', None)
        assert values == clean_usage
        return count

    for plan in (None, [(0, 4, 0)], [(0, 3, 0), (3, 4, 3)]):
        assert await run(plan) == 3621
    assert len(released) == 1
    assert await run([(0, 4, 0)], complete=False) is None
    assert await run(None, finish='length') is None
    assert await run(None, finish='abort') is None
    assert await run(None, output_pages=3) is None
    assert await run(None, stream=True) is None
    handler.template_manager.chat_template_name = 'other'
    assert await run(None) is None
    handler.template_manager.chat_template_name = 'unlimited-ocr'

    def invalid_count(*args):
        raise ValueError('test failure')

    handler.tokenizer_manager.mm_processor = SimpleNamespace(count_logical_prompt_tokens=invalid_count)
    assert await run(None) is None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-root', type=Path)
    parser.add_argument('--tokenizer', type=Path)
    args = parser.parse_args()
    if args.source_root is None:
        spec = importlib.util.find_spec('sglang')
        args.source_root = Path(next(iter(spec.submodule_search_locations)))
    env, counter = env_for_source(args.source_root, args.tokenizer)
    page = check_counts(counter)
    asyncio.run(check_delivery(env, counter, page))
    print('logical prompt usage: visual counts, three response paths, omission and legacy usage passed')


if __name__ == '__main__':
    main()
