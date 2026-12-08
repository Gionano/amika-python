"""Worker-side admission and storage for the user's selected scene JPEG."""

from concurrent.futures import CancelledError
from pathlib import Path, PureWindowsPath

from PySide6.QtGui import QImage

from amika.avatar.selection_store import _checked_node, _pin_storage_root
from amika.core.files import atomic_write
from amika.memory.store import _read, _tree
from amika.pap.storage import _writer_lease, read_selected
from amika.vision.contracts import MAX_IMAGE_BYTES
from amika.vision.image import jpeg_dimensions


def _decode(data):
    width, height = jpeg_dimensions(data)
    image = QImage.fromData(data, 'JPEG')
    if image.isNull() or (image.width(), image.height()) != (width, height):
        raise ValueError('Invalid scene image.')
    return image


def load_background(directory):
    """Look up only the managed background. An unused scene creates no files."""
    try:
        with _tree(directory):
            data = _read(directory / 'background.jpg', MAX_IMAGE_BYTES)
    except FileNotFoundError:
        return None
    return _decode(data) if data is not None else None


def import_background(directory, selection, cancelled):
    selected = Path(selection)
    if (not selected.is_absolute() or selected.drive.startswith(('\\\\?', '\\\\.'))
            or any(part == '..' or ':' in part or part.endswith(('.', ' '))
                   or PureWindowsPath(part).is_reserved() for part in selected.parts[1:])):
        raise ValueError('Select a regular JPEG file.')
    if cancelled.is_set():
        raise CancelledError()
    data = read_selected(selected, MAX_IMAGE_BYTES)
    image = _decode(data)
    target = directory / 'background.jpg'
    backup = directory / 'background.previous.jpg'
    with _pin_storage_root(directory), _writer_lease(directory / 'background.lock'):
        if cancelled.is_set():
            raise CancelledError()
        previous = _read(target, MAX_IMAGE_BYTES)
        if previous != data:
            if previous is not None:
                _checked_node(backup)
                atomic_write(backup, previous)
            atomic_write(target, data)
    return image
