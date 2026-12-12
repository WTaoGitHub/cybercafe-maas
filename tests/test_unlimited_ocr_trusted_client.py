import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('trusted_client', Path(__file__).resolve().parents[1] / 'deploy/unlimited-ocr-2/trusted_client.py')
client = importlib.util.module_from_spec(spec)
spec.loader.exec_module(client)


class DocumentTest(unittest.TestCase):
    def test_finished_document_preserves_multiline_text(self):
        chunks = []
        client.collect({'choices': [{'message': {'content': 'first\nsecond'}, 'finish_reason': 'stop'}]}, chunks)
        self.assertEqual(chunks, ['first\nsecond'])

    def test_invalid_document_does_not_publish_partial_text(self):
        for finish, content in [('length', 'partial'), (None, 'partial'), ('stop', ''), ('stop', None)]:
            with self.subTest(finish=finish, content=content):
                chunks = []
                with self.assertRaises(ValueError):
                    client.collect({'choices': [{'message': {'content': content}, 'finish_reason': finish}]}, chunks)
                self.assertEqual(chunks, [])


if __name__ == '__main__':
    unittest.main()
