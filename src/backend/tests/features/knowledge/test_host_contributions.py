"""Domain seams preserve payloads, failures and concrete host authorization."""
import subprocess
import sys


def test_unconfigured_core_seams_are_standalone():
    subprocess.run([sys.executable, "-c", """
import sys
from core.foundation.harness.registry.build_governance import catalog_options
from core.foundation.harness.registry.reading import runtime_request_context
from core.foundation.harness.registry.model_credentials import prepare_request_headers
assert catalog_options('kb_spaces', object()) == []
assert runtime_request_context(['kb_one']) == ({}, {})
assert prepare_request_headers('key', 'https://model.invalid') == {
    'Content-Type': 'application/json', 'Authorization': 'Bearer key'}
assert not any(name.startswith(('features.', 'integrations.')) for name in sys.modules)
"""], check=True)






