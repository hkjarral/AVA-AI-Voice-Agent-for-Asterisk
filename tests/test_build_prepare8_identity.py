import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('identity', ROOT / 'scripts/build_prepare8_identity.py')
identity = importlib.util.module_from_spec(spec)
spec.loader.exec_module(identity)


def test_source_release_accepts_string_literal(tmp_path):
    path = tmp_path / 'admin_ui/backend/main.py'
    path.parent.mkdir(parents=True)
    path.write_text('app = FastAPI(version="7.7.6")\n')
    assert identity.source_release(tmp_path) == '7.7.6'


def test_source_release_rejects_numeric_or_missing_version(tmp_path):
    import pytest
    path = tmp_path / 'admin_ui/backend/main.py'
    path.parent.mkdir(parents=True)
    for source in ('app = FastAPI(version=7)', 'app = FastAPI()'):
        path.write_text(source)
        with pytest.raises(ValueError, match='source release version is unavailable'):
            identity.source_release(tmp_path)
