"""精排深度只能改变已授权前缀，其余原序不动。"""

import pytest

from tests.m61_depth import validate_prefix


def test_preserve_ranked_suffix():
    base = list(range(27))
    validate_prefix(base, [4, 2, 3, 0, 1, *base[5:]], 5, True)
    validate_prefix(base, base, 5, False)
    validate_prefix([1, 2], [2, 1], 10, True)
    for bad in [base[:-1], [4, 2, 3, 0, 0, *base[5:]], [*base[1:6], 0, *base[6:]], base[::-1]]:
        with pytest.raises(ValueError):
            validate_prefix(base, bad, 5, True)
    with pytest.raises(ValueError):
        validate_prefix(base, [4, 2, 3, 0, 1, *base[5:]], 5, False)
