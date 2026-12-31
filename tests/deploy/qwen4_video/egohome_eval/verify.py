"""Offline tests for EgoHome integration. No service or credentials required."""
import io
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import benchmark as bench
from scoring import pairs, score, segment_counts


def window(start, label):
    seg = dict(start_image=f'IMG_{start*15:06d}', description_en=label)
    check = dict(ordered=True, schema_ok=True, bilingual=True, evidence_present=True)
    answer = dict(text=json.dumps({'segments': [seg]}), check=check)
    return dict(clip='fixture', start=start, end=start+48, count=96, answers=[answer, answer])


class Integration(unittest.TestCase):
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
