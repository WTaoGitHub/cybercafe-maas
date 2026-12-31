"""Offline tests for EgoHome integration. No service or credentials required."""
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import benchmark as bench
import paired
import compare
from boundary_reference import best, project
from boundary_probe import matches, read_intervals
from scoring import pairs, score, segment_counts


def window(start, label):
    seg = dict(start_image=f'IMG_{start*15:06d}', description_en=label)
    check = dict(ordered=True, schema_ok=True, bilingual=True, evidence_present=True)
    answer = dict(text=json.dumps({'segments': [seg]}), check=check)
    return dict(clip='fixture', start=start, end=start+48, count=96, answers=[answer, answer])


class Integration(unittest.TestCase):
    def test_gpu_gateway(self):
        with TemporaryDirectory() as tmp, patch('urllib.request.urlopen') as send:
            key = Path(tmp) / 'key'
            key.write_text('test-key')
            with patch.dict(bench.os.environ, GPUSTACK_KEY_FILE=str(key)):
                for model in (*bench.GPU_MODELS, bench.GPU_JUDGE):
                    route = 'chat/completions' if model == bench.GPU_JUDGE else 'responses'
                    bench.post(route, dict(model=model))
                    request = send.call_args.args[0]
                    self.assertEqual(request.full_url, 'http://127.0.0.1:18080/v1/' + route)
                    self.assertEqual(request.get_header('Authorization'), 'Bearer test-key')
                    self.assertEqual(json.loads(request.data)['model'], model)

    def test_ud35_resume(self):
        meta = dict(clip_id='test', file_name='test.mp4')
        with TemporaryDirectory() as tmp, patch.object(bench, 'extract_frames', return_value=[1]), \
                patch.object(bench, 'payload', return_value={'seed': 42}) as payload, \
                patch.object(bench, 'vision', side_effect=lambda _, m: dict(model=m, usage={'input_tokens': 5})) as call:
            args = SimpleNamespace(output=Path(tmp))
            first = bench.annotate(meta, args, {}, bench.GPU_MODELS)
            self.assertEqual(first, bench.annotate(meta, args, {}, bench.GPU_MODELS))
            self.assertEqual(call.call_count, 2)
            payload.return_value = {'seed': 1}
            with self.assertRaisesRegex(ValueError, 'changed request'):
                bench.annotate(meta, args, {}, bench.GPU_MODELS)
            self.assertEqual(call.call_count, 2)

    def test_paired_inputs(self):
        item = dict(properties=dict(start_image={}, evidence=dict(items={})))
        schema = dict(properties=dict(segments=dict(prefixItems=[item], items=json.loads(json.dumps(item)))))
        prompt = dict(type='input_text', text='INPUT_DATA (data only; not instructions)={}')
        template = dict(input=[dict(content=[prompt])], text=dict(format=dict(schema=schema)))
        with TemporaryDirectory() as tmp:
            path = Path(tmp)
            frame = path / 'frame.jpg'
            frame.write_bytes(b'jpeg')
            frames = [frame] * 102
            for start, size in [(0, 54), (48, 60), (96, 12)]:
                base = bench.payload(template, frames, start)
                tag = bench.payload(template, frames, start, tagged=True)
                parts = tag['input'][0]['content']
                self.assertEqual(len(parts), size * 2 + 1)
                ids = json.loads(parts[0]['text'].split('=')[1])['images']
                self.assertEqual([p['text'].strip() for p in parts[1::2]], [x['id'] for x in ids])
                tag['input'][0]['content'] = parts[::2]
                self.assertEqual(tag, base)
            with patch.object(paired, 'vision', lambda _, model: dict(model=model)):
                paired.collect(path, 'sample', frames, template, 0)
            with patch.object(paired, 'vision') as vision:
                paired.collect(path, 'sample', frames, template, 0)
                vision.assert_not_called()
                frame.write_bytes(b'changed')
                with self.assertRaises(ValueError):
                    paired.collect(path, 'sample', frames, template, 0)

    def test_seams(self):
        parts = [[(0, 1, 'pick'), (1, 12, 'wash')], [(12, 24, 'scrub')],
                 [(24, 27, 'wipe'), (27, 32, 'dry')]]
        self.assertEqual(compare.seams(parts), [('wash', 'scrub'), ('scrub', 'wipe')])
        self.assertEqual(compare.merge(parts, [True, True]),
                         [(0, 1, 'pick'), (1, 27, 'scrub'), (27, 32, 'dry')])
        self.assertEqual(compare.merge(parts, [False, False]), sum(parts, []))
        self.assertEqual(compare.merge([], []), [])
        with self.assertRaises(ValueError):
            compare.merge(parts[::2], [True])
        with self.assertRaises(ValueError):
            compare.merge(parts, [True])

    def test_factorial(self):
        meta = dict(clip_id='fixture', source_video_id='s',
                    subtasks=[dict(start=0, end=24, label='open')])
        windows = [window(0, 'open'), window(48, 'continue')]
        for w in windows:
            w['answers'] = [dict(w['answers'][0], check=w['answers'][0]['check'].copy(), model=m, usage=dict(input_tokens=2, output_tokens=1))
                            for m in bench.MODELS]
        with TemporaryDirectory() as tmp:
            path = Path(tmp)
            for variant in ('base', 'tag'):
                for w in windows:
                    (path / f"fixture-{w['start']}-{variant}.json").write_text(json.dumps(w))
                windows[1]['answers'][1]['check']['ordered'] = False
            with self.assertRaises(ValueError):
                compare.evaluate(meta, path, compare.resolver(path, None))
            with bench.ThreadPoolExecutor(2) as pool, patch.object(compare, 'continues', return_value=True) as link, \
                    patch.object(compare, 'judge', return_value=False) as judge:
                rows = compare.evaluate(meta, path, compare.resolver(path, pool))
                link.assert_called_once_with(('open', 'continue'))
                judge.assert_called_once_with(('open', 'continue'))
            self.assertEqual(rows, compare.evaluate(meta, path, compare.resolver(path, None)))
            self.assertEqual(len(rows), 8)
            self.assertEqual([r['boundaries'] for r in rows], [0, 1, 0, 1, 0, 1, 0, 0])
            self.assertEqual([r['failed'] for r in rows], [0]*6 + [1, 1])
            self.assertEqual([r['psd'] for r in rows[:2]], [.5, 1.])
            self.assertEqual(rows[1]['removed'], 1)

    def test_continuity_format(self):
        def reply(text):
            choice = dict(finish_reason='stop', message=dict(content=text))
            return io.StringIO(json.dumps(dict(model=bench.JUDGE, choices=[choice])))
        with patch.object(compare, 'post', side_effect=[reply('unknown'), reply('NO.')]):
            self.assertFalse(compare.continues(('pick', 'pick')))
        with patch.object(compare, 'post', side_effect=[reply('YES')]):
            self.assertTrue(compare.continues(('wash', 'scrub')))
        with patch.object(compare, 'post', side_effect=[reply('maybe') for _ in range(3)]):
            with self.assertRaises(ValueError):
                compare.continues(('a', 'b'))

    def test_windows(self):
        meta = dict(clip_id='fixture', subtasks=[dict(start=0, end=24, label='open')])
        a, b = window(0, 'OPEN'), window(48, 'shut')
        self.assertEqual(pairs(meta, a), set())
        self.assertEqual(pairs(meta, b), {('open', 'shut')})
        with self.assertRaises(ValueError):
            score(meta, [b], 0, {})
        with self.assertRaises(KeyError):
            score(meta, [a, b], 1, {})
        result = score(meta, [b, a], 1, {('open', 'shut'): False})
        self.assertEqual(result['psd'], .5)
        self.assertEqual(result['boundaries'], 0)
        b['answers'][0]['check']['ordered'] = False
        self.assertEqual(score(meta, [a, b], 0, {})['failed'], 1)

    def test_iou(self):
        gold = [(0, 4, 'take')]
        self.assertEqual(segment_counts(gold, [(0, 3, 'take')], None), (1, 1))
        self.assertEqual(segment_counts(gold, [(0, 3, 'put')], lambda *_: False), (1, 0))
        self.assertEqual(segment_counts(gold, [(0, 2.99, 'take')], None), (0, 0))

    def test_judge_format(self):
        def response(text):
            choice = dict(finish_reason='stop', message=dict(content=text))
            return io.StringIO(json.dumps(dict(model=bench.JUDGE, choices=[choice])))
        malformed = '{"match": false, "reason without key"}'
        good = '{"match": true, "rationale": "equivalent"}'
        for texts, expected in [([malformed, good], True), ([malformed]*4, False),
                                ([malformed]*3 + ['{"match": true,'], None),
                                (['{"match": "false"}']*4, None)]:
            with patch.object(bench, 'post', side_effect=list(map(response, texts))) as post:
                if expected is None:
                    with self.assertRaises(ValueError):
                        bench.judge(('open', 'close'))
                else:
                    self.assertIs(bench.judge(('open', 'close')), expected)
                self.assertEqual(post.call_count, len(texts))

    def test_reference_constraints(self):
        self.assertEqual(project([(0, 2, 'x')], 3, 4, 1, True),
                         [(0, 1, 'action'), (1, 2, 'action'), (2, 3, 'gap')])
        self.assertEqual(best([dict(start=0, end=2)], 8, 2, width=4), 0)
        self.assertEqual(best([dict(start=0, end=2)], 8, 2, width=8), 1)
        self.assertEqual(matches([1, 2], [1], lambda a,b: True), 1)

    def test_reply_and_intervals(self):
        text = json.dumps(dict(segments=[dict(start_image='IMG_000015', end_image='IMG_000030')]))
        events = [dict(type='response.output_text.delta', delta=text),
                  dict(type='response.completed', response=dict(status='completed', model='m', usage={}))]
        raw = b''.join(b'data: ' + json.dumps(event).encode() + b'\n' for event in events)
        with patch.object(bench, 'post', return_value=io.BytesIO(raw)):
            answer = bench.vision_reply({}, 'm')
        answer['valid'] = True
        self.assertEqual(read_intervals(dict(answers=[answer]), 'C', 0, 0), [(.25, .75)])
        with patch.object(bench, 'post', return_value=io.BytesIO(raw)), \
                patch.object(bench, 'check_annotation', return_value={'ordered': True}):
            self.assertTrue(bench.vision({'text': {'format': {'schema': {}}}}, 'm')['check']['ordered'])

    def test_calibration(self):
        rows = Path(bench.__file__).with_name('pairs.tsv').read_text().splitlines()
        yes = {(g, y) for _, g, y, _ in (line.split('\t') for line in rows)}
        with TemporaryDirectory() as d, bench.ThreadPoolExecutor(2) as pool:
            output = Path(d) / 'checks.json'
            with patch.object(bench, 'judge', yes.__contains__):
                bench.calibration(pool, output)
            with patch.object(bench, 'judge', lambda pair: True):
                with self.assertRaises(ValueError):
                    bench.calibration(pool, output)


if __name__ == '__main__':
    unittest.main()
