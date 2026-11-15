"""Memory diagnostics refuse mixed commands before touching selected state."""

import pytest

from amika.__main__ import main


@pytest.mark.parametrize('arguments', [
    ['--memory-probe'],
    ['--memory-probe', '--data-dir', '.local/memory-cli-new'],
    ['--memory-probe', '--data-dir', '.local/memory-cli-new', '--report', '.local/report.json', '--doctor'],
    ['--memory-probe', '--data-dir', '.local/memory-cli-new', '--report', '.local/report.json', '--chat-probe'],
])
def test_memory_probe_requires_only_explicit_fixture_arguments(arguments):
    with pytest.raises(SystemExit) as error:
        main(arguments)
    assert error.value.code == 2
