"""Corpus preparation preserves the scores and row data of the bounded scorer."""
import random
import struct
import unittest

from second_brain_mcp.semantic_vectors import PackedEmbeddingRows, cosine_scores


class PackedEmbeddingTests(unittest.TestCase):
    def test_all_scores_match_across_batch_boundaries_and_zero_vectors(self):
        rng = random.Random(7346)
        dims = 128
        rows = []
        for i in range(265):
            values = [rng.uniform(-1, 1) for _ in range(dims)] if i else [0.] * dims
            rows.append(('wiki/doc.md', 'Doc', '', 'body', struct.pack(f'<{dims}f', *values), 'log', '', i))
        corpus = PackedEmbeddingRows(rows, dims)
        self.assertEqual(corpus, rows)
        for query in ([0.] * dims, [rng.uniform(-1, 1) for _ in range(dims)]):
            self.assertEqual(list(cosine_scores(corpus, query, dims)), list(cosine_scores(rows, query, dims)))
        self.assertFalse(corpus.matrix.flags.writeable)
        self.assertFalse(corpus.norms.flags.writeable)

    def test_new_metadata_can_share_vectors_and_a_reordered_subset_drops_old_storage(self):
        import numpy as np

        rows = [('p', 'title', '', 'body', struct.pack('<2f', 1, i), 'page', '', i) for i in range(5)]
        old = PackedEmbeddingRows(rows, 2)
        def project(indices):
            metadata = [('new', *rows[i][1:4], i, *rows[i][5:]) for i in indices]
            projected = PackedEmbeddingRows.from_projection(metadata, old, indices)
            expected = [('new', *rows[i][1:]) for i in indices]
            self.assertEqual(projected, expected)
            self.assertEqual(list(cosine_scores(projected, [1., 2.], 2)),
                             list(cosine_scores(expected, [1., 2.], 2)))
            self.assertFalse(projected.matrix.flags.writeable)
            self.assertFalse(projected.norms.flags.writeable)
            return projected
        same = project(list(range(5)))
        self.assertIs(same.matrix, old.matrix)
        smaller = project([3, 1])
        self.assertFalse(np.shares_memory(smaller.matrix, old.matrix))
