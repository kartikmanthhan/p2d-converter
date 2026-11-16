"""Justified paragraphs set inside a text box narrower than the page frame."""
from p2d.layout.untagged import _justified

LEFTS = [71.4, 71.4, 71.4, 71.4]
WIDTH = 504.6


def test_lines_ending_at_one_edge_with_short_last_line_are_justified():
    assert _justified(LEFTS, [524.8, 524.8, 524.9, 504.1], 11.04, WIDTH)


def test_first_line_indent_is_allowed():
    assert _justified([90.0, 71.4, 71.4], [524.8, 524.8, 332.6], 11.04, WIDTH)


def test_ragged_right_is_not_justified():
    assert not _justified(LEFTS, [524.8, 510.2, 518.0, 300.0], 11.04, WIDTH)


def test_hanging_indent_list_item_is_not_justified():
    assert not _justified([50.0, 71.4, 71.4], [524.8, 524.8, 332.6], 11.04, WIDTH)


def test_two_lines_or_full_last_line_or_narrow_block_are_not_justified():
    assert not _justified(LEFTS[:2], [524.8, 300.0], 11.04, WIDTH)
    assert not _justified(LEFTS[:3], [524.8, 524.8, 524.8], 11.04, WIDTH)
    assert not _justified(LEFTS[:3], [200.0, 200.0, 120.0], 11.04, WIDTH)
