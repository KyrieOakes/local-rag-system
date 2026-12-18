"""发布副本仅替换 README 中的本机路径，保留原有 1,241 项摘要。"""

import hashlib
import json

from tests.office_source import DIGEST, OFFICE


def test_office_distribution_keeps_original_frozen_entries():
    # 原交付清单与其 README 的独立 SHA-256，供发布副本溯源。
    original_manifest = "89307cf70bc6de8d87cc99dc3192e67a5427718e5f370abbd8785ae25af08648"
    original_readme = b"1e030b4ec8d6e36526500a15f31d74aa20c2580665baa522f2bcac4fdfd27bef"
    manifest = (OFFICE / "sha256.json").read_bytes()
    assert hashlib.sha256(manifest).hexdigest() == DIGEST
    hashes = json.loads(manifest)
    assert len(hashes) == 1242
    current = hashes["README.md"].encode("ascii")
    assert hashlib.sha256((OFFICE / "README.md").read_bytes()).hexdigest() == hashes["README.md"]
    assert manifest.count(current) == 1 and current != original_readme
    restored = manifest.replace(current, original_readme)
    assert hashlib.sha256(restored).hexdigest() == original_manifest
