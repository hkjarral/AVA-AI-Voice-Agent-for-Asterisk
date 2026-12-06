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


def write_imported_source(root, metadata='__version__ = "7.7.7"\n', main=None):
    path = root / 'admin_ui/backend/main.py'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(main or 'from src import __version__\napp = FastAPI(version=__version__)\n')
    source = root / 'src/__init__.py'
    source.parent.mkdir(exist_ok=True)
    source.write_text(metadata)


def test_source_release_resolves_only_selected_build_tree_without_execution(tmp_path, monkeypatch):
    selected = tmp_path / 'selected'
    write_imported_source(selected, '__version__ = "7.7.7"\nraise RuntimeError("must not execute metadata")\n')
    other = tmp_path / 'other'
    write_imported_source(other, '__version__ = "8.0.0"\n')
    monkeypatch.chdir(other)
    assert identity.source_release(selected) == '7.7.7'


def test_source_release_refuses_missing_imported_metadata(tmp_path):
    import pytest
    write_imported_source(tmp_path)
    (tmp_path/'src/__init__.py').unlink()
    with pytest.raises(ValueError, match='source release version is unavailable'):
        identity.source_release(tmp_path)


def test_source_release_refuses_unsupported_or_ambiguous_declarations(tmp_path):
    import pytest
    cases = [
        ('app=FastAPI(version=__version__)', '__version__="7.7.7"'),
        ('from other import __version__\napp=FastAPI(version=__version__)', '__version__="7.7.7"'),
        ('from src import __version__\n__version__="8.0.0"\napp=FastAPI(version=__version__)', '__version__="7.7.7"'),
        ('from src import __version__\napp=FastAPI(version=__version__)', '__version__=compute_version()'),
        ('from src import __version__\napp=FastAPI(version=__version__)', '__version__=7'),
        ('from src import __version__\napp=FastAPI(version=__version__)', '__version__="7.7.7"\n__version__="8.0.0"'),
        ('app=FastAPI(version="dev")', '__version__="7.7.7"'),
        ('app=FastAPI(version="7.7.7")\nother=FastAPI(version="8.0.0")', '__version__="7.7.7"'),
    ]
    for main, metadata in cases:
        write_imported_source(tmp_path, metadata, main)
        with pytest.raises(ValueError, match='source release version is unavailable'):
            identity.source_release(tmp_path)


def test_source_release_refuses_competing_or_relative_import_bindings(tmp_path):
    import pytest
    for main in (
        'from src import __version__\nfrom other import __version__\napp=FastAPI(version=__version__)',
        'from .src import __version__\napp=FastAPI(version=__version__)',
        'from src import __version__\nimport other as __version__\napp=FastAPI(version=__version__)',
        'from src import __version__\ndef __version__(): pass\napp=FastAPI(version=__version__)',
        'from src import __version__\nclass __version__: pass\napp=FastAPI(version=__version__)',
    ):
        write_imported_source(tmp_path, main=main)
        with pytest.raises(ValueError, match='source release version is unavailable'):
            identity.source_release(tmp_path)


def test_source_release_refuses_metadata_with_competing_bindings(tmp_path):
    import pytest
    for suffix in ('from other import __version__', 'import other as __version__',
                   'def __version__(): pass', 'class __version__: pass'):
        write_imported_source(tmp_path, '__version__="7.7.7"\n'+suffix+'\n')
        with pytest.raises(ValueError, match='source release version is unavailable'):
            identity.source_release(tmp_path)
