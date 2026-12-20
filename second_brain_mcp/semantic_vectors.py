"""Score little-endian float32 index vectors in bounded CPU batches."""
from collections.abc import Iterator


class PackedEmbeddingRows(list):
    """A versioned corpus shares immutable vector storage and row magnitudes."""

    def __init__(self, rows, dimensions):
        import numpy as np

        stride = dimensions * 4
        if any(len(row[4]) != stride for row in rows):
            raise ValueError("embedding blob does not match indexed dimensions")
        blob = b"".join(row[4] for row in rows)
        view = memoryview(blob)
        super().__init__((*row[:4], view[i*stride:(i+1)*stride], *row[5:])
                         for i, row in enumerate(rows))
        self.matrix = np.frombuffer(blob, dtype="<f4").reshape(-1, dimensions)
        self.norms = np.sqrt(np.einsum("ij,ij->i", self.matrix, self.matrix, dtype=np.float64))
        self.norms.flags.writeable = False


    @classmethod
    def from_projection(cls, rows, previous, indices):
        """Bind fresh joined text to the corresponding immutable vector rows."""
        import numpy as np

        result = cls.__new__(cls)
        if len(previous) == len(indices) and all(i == j for i, j in enumerate(indices)):
            result.matrix, result.norms = previous.matrix, previous.norms
        else:
            # Compact a subset so removing a page also releases its storage.
            result.matrix = np.take(previous.matrix, indices, axis=0)
            result.norms = np.take(previous.norms, indices)
            result.matrix.flags.writeable = result.norms.flags.writeable = False
        view = memoryview(result.matrix).cast("B")
        stride = result.matrix.shape[1] * 4
        result.extend((*row[:4], view[i*stride:(i+1)*stride], *row[5:])
                      for i, row in enumerate(rows))
        return result


def cosine_scores(rows: list[tuple], query: list[float], dimensions: int) -> Iterator[float]:
    """Use double-precision accumulation without a threaded BLAS worker pool."""
    import numpy as np

    left = np.asarray(query, dtype=np.float64)
    left_norm = np.sqrt(np.einsum("i,i->", left, left))
    if isinstance(rows, PackedEmbeddingRows):
        dot = np.einsum("ij,j->i", rows.matrix, left, dtype=np.float64)
        norms = left_norm * rows.norms
        yield from np.divide(dot, norms, out=np.zeros_like(dot), where=norms != 0).tolist()
        return

    for start in range(0, len(rows), 256):
        batch = rows[start:start + 256]
        blobs = [row[4] for row in batch]
        if any(len(blob) != dimensions * 4 for blob in blobs):
            raise ValueError("embedding blob does not match indexed dimensions")
        matrix = np.frombuffer(b"".join(blobs), dtype="<f4").reshape(-1, dimensions)
        dot = np.einsum("ij,j->i", matrix, left, dtype=np.float64)
        norms = left_norm * np.sqrt(np.einsum("ij,ij->i", matrix, matrix, dtype=np.float64))
        yield from np.divide(dot, norms, out=np.zeros_like(dot), where=norms != 0).tolist()
