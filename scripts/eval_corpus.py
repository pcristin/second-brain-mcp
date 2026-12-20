"""Isolated synthetic corpus for release gates; explicit vault roots stay explicit."""
from contextlib import contextmanager
from pathlib import Path
import shutil
import tempfile

APP_ROOT = Path(__file__).resolve().parents[1]
EVAL_ROOT = APP_ROOT / 'tests' / 'evals'


def populate_synthetic_vault(root: Path) -> None:
    """Copy hand-authored documents, never derive evidence from expected answers."""
    shutil.copytree(EVAL_ROOT / 'base_wiki' / 'wiki', Path(root) / 'wiki', dirs_exist_ok=True)


@contextmanager
def evaluation_root(explicit_root: Path | None):
    if explicit_root is not None:
        yield explicit_root.resolve()
        return
    with tempfile.TemporaryDirectory(prefix='second-brain-eval-') as temporary:
        root = Path(temporary)
        populate_synthetic_vault(root)
        yield root


def evaluation_path(root: Path, path: Path) -> Path:
    if path.is_absolute():
        return path
    candidate = root / path
    if candidate.exists():
        return candidate
    if path.exists():
        return path.resolve()
    return APP_ROOT / path
