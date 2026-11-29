"""Unit conversion for values read from the PrISMa cloud.

A unit text is parsed into a scale to SI base units and a dimension: a count of each base
dimension (m, kg, s, K, mol) and of each currency. Two units convert when their dimensions are
equal; the factor is the ratio of their scales. A temperature in degrees Celsius is the one
affine unit: it converts to kelvin with a scale of 1 and an offset of 273.15.

Variables:
    scale: factor from the unit to SI base units (dimensionless).
    offset: additive term of an affine unit, in the SI base unit (K for degC).
    dimension: {base symbol or currency code: exponent}.

Grammar: symbols joined by ``*``, ``·``, ``.`` or a space form a product; ``/`` divides, left to
right (``kJ/kg/K`` = kJ/(kg·K)); round brackets group; an exponent follows a symbol as ``m3``,
``m^3``, ``m**3`` or ``cm^-3``; ``1`` has no dimension and ``%`` is 0.01. ``degC`` and ``°C`` are
permitted only as the whole unit. A currency is a 3-letter code in capital letters and is its own
dimension, so no two currencies convert. A year is 8,760 h.
"""

from __future__ import annotations

import re
from fractions import Fraction as F

__all__ = ["UnitError", "check", "convert", "factor"]


class UnitError(ValueError):
    """A unit text cannot be parsed, or two units do not convert."""


# Scales are exact fractions, converted to float once in ``factor``.
_PREFIXES = {"n": F(1, 10**9), "u": F(1, 10**6), "µ": F(1, 10**6), "m": F(1, 1000), "c": F(1, 100),
             "d": F(1, 10), "k": F(1000), "M": F(10**6), "G": F(10**9)}
_KG = {"kg": 1}
_S = {"s": 1}
_J = {"kg": 1, "m": 2, "s": -2}
_PA = {"kg": 1, "m": -1, "s": -2}
# Symbols that take a prefix: symbol -> (scale to SI, dimension).
_PREFIXABLE = {
    "m": (F(1), {"m": 1}),
    "g": (F(1, 1000), _KG),
    "s": (F(1), _S),
    "K": (F(1), {"K": 1}),
    "mol": (F(1), {"mol": 1}),
    "Pa": (F(1), _PA),
    "J": (F(1), _J),
    "W": (F(1), {"kg": 1, "m": 2, "s": -3}),
    "Wh": (F(3600), _J),
    "N": (F(1), {"kg": 1, "m": 1, "s": -2}),
    "L": (F(1, 1000), {"m": 3}),
    "bar": (F(10**5), _PA),
    "t": (F(1000), _KG),
}
# Symbols that take no prefix.
_PLAIN = {
    "1": (F(1), {}),
    "%": (F(1, 100), {}),
    "h": (F(3600), _S),
    "min": (F(60), _S),
    "d": (F(86400), _S),
    "atm": (F(101325), _PA),
    "ton": (F(1000), _KG),
    "tonne": (F(1000), _KG),
}
_PLAIN.update(dict.fromkeys(("yr", "y", "a"), (F(8760 * 3600), _S)))
_CELSIUS = ("degC", "°C")
# one operator or bracket, or one symbol with its exponent, after any spaces
_TOKEN = re.compile(r"\s*(?:(?P<op>[*·./()])"
                    r"|(?P<sym>[A-Za-zµ%]+|\d+)(?P<pow>\^|\*\*)?(?P<exp>-?\d+)?)")
_TOKENS = re.compile(f"(?:{_TOKEN.pattern})*")
_CURRENCY = re.compile(r"[A-Z]{3}")


# scale and dimension of one symbol
def _symbol(sym: str, text: str) -> tuple[F, dict]:
    # Corner: a closed symbol table, no general unit library; a unit outside it raises. A currency
    # is any 3 capital letters, not checked against the ISO 4217 list.
    if sym in _PLAIN:
        return _PLAIN[sym]
    if sym in _PREFIXABLE:
        return _PREFIXABLE[sym]
    if sym[0] in _PREFIXES and sym[1:] in _PREFIXABLE:
        scale, dim = _PREFIXABLE[sym[1:]]
        return _PREFIXES[sym[0]] * scale, dim
    if _CURRENCY.fullmatch(sym):
        return F(1), {sym: 1}
    raise UnitError(f"unit {text!r}: symbol {sym!r} is not known")


# product of two (scale, dimension) pairs, the second raised to power n
def _mul(a: tuple[F, dict], b: tuple[F, dict], n: int) -> tuple[F, dict]:
    dim = dict(a[1])
    for k, v in b[1].items():
        dim[k] = dim.get(k, 0) + v * n
    return a[0] * b[0] ** n, {k: v for k, v in dim.items() if v}


# (scale, offset, dimension) of a unit text, folded token by token with one frame per bracket
def _parse(unit: str) -> tuple[F, F, dict]:
    text = unit.strip()
    if text in _CELSIUS:
        return F(1), F("273.15"), {"K": 1}
    if not text:
        raise UnitError(f"unit {unit!r} is empty")

    # error that names the unit text
    def err(what: str) -> UnitError:
        return UnitError(f"unit {text!r}: {what}")

    read = _TOKENS.match(text).end()
    if read < len(text):
        raise err(f"cannot read {text[read:]!r}")
    frames = [[(F(1), {}), 1]]  # frame: [product, power of the next factor]
    expect = True
    for m in _TOKEN.finditer(text):
        op, sym = m["op"], m["sym"]
        if op == "(":
            frames.append([(F(1), {}), 1])
            expect = True
            continue
        if op and expect:
            raise err(f"expected a symbol, found {op!r}")
        if sym and sym.isdigit() and sym != "1":
            raise err(f"expected a symbol, found {sym!r}")
        if op == ")":
            if len(frames) == 1:
                raise err(f"unexpected {op!r}")
            base = frames.pop()[0]
        elif op:
            frames[-1][1] = -1 if op == "/" else 1
            expect = True
            continue
        elif m["pow"] and m["exp"] is None:
            raise err("an exponent is not an integer")
        else:
            base = _mul((F(1), {}), _symbol(sym, text), int(m["exp"] or 1))
        frames[-1][0] = _mul(frames[-1][0], base, frames[-1][1])
        frames[-1][1] = 1
        expect = False
    if expect:
        raise err("expected a symbol, found 'the end'")
    if len(frames) > 1:
        raise err("a bracket is not closed")
    return frames[0][0][0], F(0), frames[0][0][1]


def check(unit: str) -> None:
    """Parse a unit text and raise if the grammar or the symbol table does not hold it.

    Args:
        unit: unit text, such as ``J/(g·K)``.

    Raises:
        UnitError: the text does not parse.
    """
    _parse(unit)


def factor(from_unit: str, to_unit: str) -> tuple[float, float]:
    """Scale and offset that convert a value: ``to = from * scale + offset``.

    Args:
        from_unit: unit of the value.
        to_unit: unit asked for.

    Returns:
        ``(scale, offset)``; ``(1.0, 0.0)`` for equal unit texts, which are not parsed.

    Raises:
        UnitError: a unit does not parse, or the two units differ in dimension.
    """
    if from_unit.strip() == to_unit.strip():
        return 1.0, 0.0
    try:
        s1, o1, d1 = _parse(from_unit)
        s2, o2, d2 = _parse(to_unit)
    except UnitError as exc:
        raise UnitError(f"unit {from_unit!r} does not convert to {to_unit!r}: {exc}") from exc
    if d1 != d2:
        raise UnitError(f"unit {from_unit!r} does not convert to {to_unit!r}: dimension {d1} vs {d2}")
    return float(s1 / s2), float((o1 - o2) / s2)


def convert(value, from_unit: str, to_unit: str):
    """Convert a number, or a (nested) list of numbers, from one unit to another.

    Args:
        value: number, (nested) list of numbers, or None.
        from_unit: unit of the value.
        to_unit: unit asked for.

    Returns:
        The converted value in the same shape; None stays None.

    Raises:
        UnitError: a unit does not parse, the units differ in dimension, or the value is not a
            number or a list of numbers.
    """
    scale, offset = factor(from_unit, to_unit)

    # one value or list, converted
    def one(v):
        if v is None:
            return None
        if isinstance(v, list):
            return [one(x) for x in v]
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            raise UnitError(f"value {v!r} is not a number: cannot convert {from_unit!r} to {to_unit!r}")
        return v * scale + offset

    return one(value)
