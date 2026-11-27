"""方向配色：每个方向都必须有颜色，且两个方向的颜色不能相同。"""

from remote_serial_tool.core.observer import Direction
from remote_serial_tool.ui.log_view import DIRECTION_COLORS


def test_every_direction_has_a_colour():
    assert set(DIRECTION_COLORS) == set(Direction)


def test_directions_are_coloured_differently():
    colours = [DIRECTION_COLORS[d].name() for d in Direction]

    assert len(set(colours)) == len(colours)
