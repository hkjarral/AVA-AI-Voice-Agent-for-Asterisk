"""Explicit opt-in packaged-image test; CI invokes the same driver directly."""
import os
from pathlib import Path
import subprocess
import sys

import pytest


def test_packaged_admin_native_docker(tmp_path):
    image = os.environ.get('AAVA_PREP8_ADMIN_IMAGE')
    engine = os.environ.get('AAVA_PREP8_ENGINE_IMAGE')
    if not image or not engine:
        pytest.skip('requires built Admin/engine images on disposable native Linux Docker')
    subprocess.run([sys.executable,str(Path(__file__).with_name('rigs')/'prepare8_packaged.py'),
                    '--admin-image',image,'--engine-image',engine,'--output',str(tmp_path/'report.json')],
                   check=True,timeout=300)
