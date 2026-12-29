"""Use a newer fixture release even after the checkout version changes."""

from amika import __version__


def next_patch(version: str) -> str:
    prefix, patch = version.rsplit('.', 1)
    return f'{prefix}.{int(patch) + 1}'


NEXT = next_patch(__version__)
