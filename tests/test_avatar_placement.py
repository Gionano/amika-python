"""Monitor-relative placement fixtures with a real isolated on-disk store."""

import pytest

from amika.avatar.physics import _pin_cache
from amika.core.paths import AppPaths
from amika.desktop.avatar_placement import capture_placement, read_placement, restore_placement, save_placements


PRIMARY, LEFT = 'a' * 64, 'b' * 64
AREAS = {PRIMARY: (0, 40, 1200, 760), LEFT: (-1600, 0, 1600, 900)}


def test_reopen_restores_offsets_after_monitor_reordering(tmp_path):
    path = tmp_path / 'avatar-placement.json'
    center = capture_placement((135, 120, 420, 620), AREAS)
    left = capture_placement((-1400, 120, 420, 620), AREAS)
    save_placements(path, dict([center]))
    save_placements(path, dict([left]))
    saved = read_placement(path)
    assert saved == (LEFT, {PRIMARY: [135, 80, 420, 620], LEFT: [200, 120, 420, 620]})
    assert restore_placement(saved, {LEFT: (1200, 35, 1600, 800), PRIMARY: AREAS[PRIMARY]}, PRIMARY) == [
        1400, 155, 420, 620]


def test_disconnected_monitor_uses_primary_without_replacing_its_record(tmp_path):
    path = tmp_path / 'avatar-placement.json'
    save_placements(path, {PRIMARY: (35, 55, 420, 620), LEFT: (200, 120, 420, 620)})
    saved = read_placement(path)
    assert restore_placement(saved, {PRIMARY: AREAS[PRIMARY]}, PRIMARY) == [35, 95, 420, 620]
    assert restore_placement((LEFT, {LEFT: saved[1][LEFT]}), {PRIMARY: (0, 40, 900, 500)}, PRIMARY) == [
        562, 40, 338, 500]
    assert restore_placement(read_placement(path), AREAS, PRIMARY) == [-1400, 120, 420, 620]
    assert read_placement(path) == saved


def test_overlap_chooses_monitor_and_offscreen_drag_is_ignored():
    assert capture_placement((-100, 100, 420, 620), AREAS) == (PRIMARY, (-100, 60, 420, 620))
    assert capture_placement((3000, 0, 420, 620), AREAS) is None


def test_edge_crossing_placement_restores_without_snapping_inside_work_area(tmp_path):
    path = tmp_path / 'avatar-placement.json'
    captured = capture_placement((-180, 520, 420, 620), {PRIMARY: AREAS[PRIMARY]})
    assert captured == (PRIMARY, (-180, 480, 420, 620))
    save_placements(path, dict([captured]))
    assert restore_placement(read_placement(path), {PRIMARY: AREAS[PRIMARY]}, PRIMARY) == [-180, 520, 420, 620]


def test_bad_store_is_left_untouched(tmp_path):
    path = tmp_path / 'avatar-placement.json'
    assert read_placement(path) == (None, {})
    original = b'{"version":true}'
    path.write_bytes(original)
    with pytest.raises(ValueError):
        save_placements(path, {PRIMARY: (0, 0, 420, 620)})
    assert path.read_bytes() == original


def test_runtime_can_replace_placement_while_renderer_holds_cache_pins(tmp_path):
    paths = AppPaths(tmp_path)
    path = paths.avatar_placement_file
    with _pin_cache(paths.child('cache/avatar-prepared'), create=True):
        save_placements(path, {PRIMARY: (135, 80, 420, 620)})
        save_placements(path, {PRIMARY: (250, 120, 420, 620)})
        assert read_placement(path) == (PRIMARY, {PRIMARY: [250, 120, 420, 620]})
