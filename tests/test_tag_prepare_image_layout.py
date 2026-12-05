"""Preparation authority must load the modules shipped in the Admin image."""
import json
from pathlib import Path
import shutil


def test_packaged_tool_identity_uses_receipt_readers_binding(tmp_path, monkeypatch):
    import importlib.util
    import sys
    import types

    root = Path(__file__).resolve().parents[1]
    backend = tmp_path / 'image' / 'app'
    shutil.copytree(root / 'admin_ui/backend/services', backend / 'services')
    # Materialize the actual single-file COPY instructions, without a checkout
    # at the fallback location used by development installations.
    for line in (root / 'admin_ui/Dockerfile').read_text().splitlines():
        fields = line.split()
        if len(fields) == 3 and fields[:1] == ['COPY'] and fields[1].startswith('cli/internal/prepare8/'):
            shutil.copyfile(root / fields[1], backend / fields[2])
    package = types.ModuleType('services')
    package.__path__ = [str(backend / 'services')]
    monkeypatch.setitem(sys.modules, 'services', package)
    for name in ('upgrade_prep_receipt', 'upgrade_prep_gate'):
        full_name = 'services.' + name
        spec = importlib.util.spec_from_file_location(full_name, backend / 'services' / (name + '.py'))
        module = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, full_name, module)
        spec.loader.exec_module(module)
        setattr(package, name, module)
    receipt = package.upgrade_prep_receipt.canonical()
    assert Path(receipt.binding.__file__) == backend / 'receipt_binding.py'
    tool = dict(release='v7.7.6', commit='a' * 40,
                modules_sha256={name: 'c' * 64 for name in receipt.binding.TOOL_FILES})
    descriptor = dict(schema_version=1, **tool)
    def read(path, limit):
        assert path == Path('/app/upgrade_prep_tool_identity.json')
        return json.dumps(descriptor).encode()
    monkeypatch.setattr(receipt.binding, '_read', read)
    assert package.upgrade_prep_gate.tool_identity() == tool
