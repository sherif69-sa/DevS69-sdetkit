from cart import total


def test_discount():
    assert total(150) == 135


def test_rounding():
    assert total(100) == 90
