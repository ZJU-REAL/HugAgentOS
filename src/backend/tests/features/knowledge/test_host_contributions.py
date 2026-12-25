"""Domain seams preserve payloads, failures and concrete host authorization."""
import subprocess
import sys


def test_unconfigured_core_seams_are_standalone():
    subprocess.run([sys.executable, "-c", """
import sys
from core.harness.registry.catalog_options import catalog_options
from core.harness.registry.retrieval_context import runtime_request_context
from core.harness.registry.model_credentials import prepare_request_headers
assert catalog_options('kb_spaces', object()) == []
assert runtime_request_context(['kb_one']) == ({}, {})
assert prepare_request_headers('key', 'https://model.invalid') == {
    'Content-Type': 'application/json', 'Authorization': 'Bearer key'}
assert not any(name.startswith(('features.', 'integrations.')) for name in sys.modules)
"""], check=True)






