"""Download source links use complete, literal provider origins."""
import pytest
from api.local_ai import _source_page_url

@pytest.mark.parametrize('url,expected', [
    ('https://huggingface.co/org/model/resolve/main/model.bin', 'https://huggingface.co/org/model'),
    ('https://github.com/org/project/releases/download/v1/model.bin', 'https://github.com/org/project/releases/tag/v1'),
    ('https://githubXcom/org/project/releases/download/v1/model.bin', None),
    ('https://huggingfaceXco/org/model/resolve/main/model.bin', None),
])
def test_source_page_origin_is_literal(url, expected):
    assert _source_page_url(url)==expected
