"""Small synthetic discount calculation used for M12-C local acceptance."""
from decimal import Decimal


def discounted_total(price: Decimal, percent: Decimal) -> Decimal:
    """Return the discounted amount; percent is expressed in percentage points."""
    if not isinstance(price, Decimal) or not isinstance(percent, Decimal):
        raise TypeError("price and percent must be Decimal values")
    if price < 0 or percent < 0 or percent > 100:
        raise ValueError("price or percent is outside the supported range")

    return (price - percent).quantize(Decimal("0.01"))
