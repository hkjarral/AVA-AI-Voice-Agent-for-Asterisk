"""Release-facing documentation and the Admin documentation allowlist agree."""
from pathlib import Path
import re
from urllib.parse import unquote, urlsplit

import pytest

from tests.test_readme_documentation import anchors

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("relative", [
    "docs/INTEGRATION_BACKUPS.md",
    "docs/Provider-Catalog-Updates.md",
    "docs/baselines/golden/v7.7.0-validation-matrix.md",
    "docs/baselines/golden/v7.7.1-validation-matrix.md",
    "docs/baselines/golden/v7.7.2-validation-matrix.md",
    "docs/baselines/golden/v7.7.3-validation-matrix.md",
    "docs/baselines/golden/v7.7.5-validation-matrix.md",
    "docs/OpenAI-Compatible-Transcription.md",
    "docs/HTTP-Tool-Templates.md",
    "docs/Appointment-booking-providers.md",
])
def test_new_release_guides_have_resolvable_local_links(relative):
    source = ROOT / relative
    for target in re.findall(r'\]\(([^\s)]+)', source.read_text()):
        parsed = urlsplit(target)
        if parsed.scheme or parsed.netloc:
            continue
        path = (source.parent / unquote(parsed.path)).resolve() if parsed.path else source
        assert path.is_file(), target
        if parsed.fragment:
            assert unquote(parsed.fragment) in anchors(path.read_text()), target


def test_new_contributors_have_matching_profile_badges_and_credit():
    readme = (ROOT / "README.md").read_text()
    credits = (ROOT / "CONTRIBUTORS.md").read_text()
    for login in ("gudge25", "ishaanxgupta", "pcbeingused33", "nemesistms", "mohamed-younis-eg", "Anandb71", "phloya", "olliemaller", "lucamancusodev", "abaichuan1017", "Andrew-Engelbrecht", "jjaroztegi", "ibewackofreak", "lucivan212", "comedianhhh", "LauraGPT"):
        assert f'href="https://github.com/{login}"' in readme
        assert f'src="https://github.com/{login}.png"' in readme
        assert f"(https://github.com/{login})" in credits
    for login, refs in {
        "Anandb71": ("pull/1005", "pull/1040"),
        "phloya": ("issues/979",),
        "olliemaller": ("pull/1029", "pull/1038", "pull/1047", "pull/1048", "pull/1051",
                        "pull/1054", "pull/1055", "pull/1056", "pull/1070", "pull/976", "pull/1075",
                        "pull/1085", "pull/1086", "pull/1099", "pull/1100", "pull/1103", "issues/977"),
        "ishaanxgupta": ("pull/1050",),
        "gudge25": ("issues/1095", "pull/1097"),
        "pcbeingused33": ("pull/1039", "pull/1060", "pull/1061", "pull/1064"),
        "nemesistms": ("pull/1049", "pull/1055", "issues/995", "pull/1067"),
        "mohamed-younis-eg": ("issues/1052", "pull/1053"),
    }.items():
        entries = [line for line in credits.splitlines() if f'alt="{login}"' in line]
        assert len(entries) == 1
        assert all(f"/{ref})" in entries[0] for ref in refs)
    # The profile and PR are unavailable. Keep the original author's merged commit reachable.
    for page in (readme, credits):
        badge = next(line for line in page.splitlines() if 'alt="theluckystrike contributor badge"' in line)
        assert "Michael (theluckystrike)" in badge
        assert "/commit/9576c996f05c452a486cce1ad3e6b0f80f2e3496" in badge
    rows = re.findall(r'<td\b', readme)
    credited_rows = re.findall(r'^\| <img ', credits, flags=re.MULTILINE)
    assert len(rows) == len(credited_rows)
    contributor_table = credits.split("| Avatar |", 1)[1].split("<!-- markdownlint-restore -->", 1)[0]
    assert "\n\n|" not in contributor_table
    assert "Reports and Requirements" in credits


def test_upgrade_and_migration_keep_legacy_links_and_explicit_waiver():
    installation = (ROOT / "docs/INSTALLATION.md").read_text()
    for version in ("762", "763", "764", "770", "771", "772", "773", "774"):
        assert f"upgrade-to-v{version}-existing-checkout" in anchors(installation)
    migration = (ROOT / "docs/MIGRATION.md").read_text()
    assert "v764-to-v770" in anchors(migration)
    assert "v770-to-v771" in anchors(migration)
    assert "v771-to-v772" in anchors(migration)
    assert "v772-to-v773" in anchors(migration)
    assert "v773-to-v774" in anchors(migration)
    matrix = (ROOT / "docs/baselines/golden/v7.7.0-validation-matrix.md").read_text()
    assert "WAIVED explicitly for v7.7.0" in matrix
    assert "Merge approval | APPROVED" in matrix
    assert "Tag/date | APPROVED" in matrix
    assert "Authorization is not a claim that publication completed" in matrix
    assert "8c3369511f20e7b378a2c1a5c0ba710ada88d5b3" in matrix


def test_publication_metadata_keeps_one_security_section_and_explicit_support_transition():
    changelog = (ROOT / "CHANGELOG.md").read_text()
    release = changelog.split("## [7.7.0]", 1)[1].split("\n## [", 1)[0]
    assert release.count("### Security") == 1
    current_release = changelog.split("## [7.7.1]", 1)[1].split("\n## [", 1)[0]
    assert current_release.count("### Fixed") == 1
    security = (ROOT / "SECURITY.md").read_text()
    assert "supported trains are 7.7.x and 7.6.x" in security
    assert "7.5.x is\nunsupported" in security


def test_v771_waiver_is_release_specific_and_does_not_authorize_merge_or_tag():
    matrix = (ROOT / "docs/baselines/golden/v7.7.1-validation-matrix.md").read_text()
    assert "WAIVED explicitly for v7.7.1" in matrix
    assert "exact-revision live-call evidence" in matrix
    assert "successful-call golden-baseline requirement" in matrix
    assert "Merge approval | HOLD" in matrix
    assert "Tag/date | HOLD" in matrix
    assert "Supported trains remain 7.7.x and 7.6.x" in matrix


def test_transcription_details_live_in_guide_without_breaking_readme_anchor():
    readme = (ROOT / "README.md").read_text()
    guide = (ROOT / "docs/OpenAI-Compatible-Transcription.md").read_text()
    assert "openai-compatible-transcription" in anchors(readme)
    assert "docs/OpenAI-Compatible-Transcription.md" in readme
    assert "25 MiB" not in readme
    for variable in ("AAVA_SPEECH_API_KEY", "AAVA_SPEECH_API_USERNAME", "AAVA_SPEECH_API_PASSWORD", "AAVA_SPEECH_STT_TIMEOUT_SECONDS"):
        assert variable in guide
        assert variable in (ROOT / "docs/ENVIRONMENT_VARIABLES.md").read_text()
    assert "synthetic" in guide and "no transcription screen" in guide
