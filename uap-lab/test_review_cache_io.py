import errno
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from review_cache_io import review_output, write_library_cache


class ReviewCacheTests(unittest.TestCase):
    def test_empty_and_multibatch_cache_round_trip(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'cache.json'
            for rows in ([], [{'id': i, 'tags': ['ñ', None, '[]']} for i in range(1025)]):
                write_library_cache(path, rows)
                self.assertEqual(json.loads(path.read_bytes()), {'schema': 1, 'items': rows})

    def test_full_disk_and_failed_replace_release_only_our_temporary_file(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'leases.json'
            path.write_text('{"old":true}')
            other = path.with_name('other-writer.tmp')
            other.write_text('pending')
            with self.assertRaises(OSError):
                with review_output(path) as writer:
                    writer.write('partial')
                    raise OSError(errno.ENOSPC, 'No space left')
            with patch.object(Path, 'replace', side_effect=OSError(errno.ENOSPC, 'No space left')):
                with self.assertRaises(OSError):
                    write_library_cache(path, [])
            self.assertEqual(path.read_text(), '{"old":true}')
            self.assertEqual(set(path.parent.iterdir()), {path, other})
            with review_output(path) as writer:
                writer.write('{"new":true}')
            self.assertEqual(json.loads(path.read_bytes()), {'new': True})
