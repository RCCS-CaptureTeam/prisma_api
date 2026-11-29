"""prisma_api.units: unit grammar, symbol table, degC, currencies and errors."""
import pytest

from prisma_api.units import UnitError, check, convert, factor


def scale(a, b):
    s, o = factor(a, b)
    assert o == 0.0
    return s


def test_equal_strings_are_not_parsed():
    assert factor(" per row, given by units ", "per row, given by units") == (1.0, 0.0)
    assert factor("tCO2", "tCO2") == (1.0, 0.0)


@pytest.mark.parametrize("a, b, s", [
    ("kJ/kg/K", "J/(g·K)", 1.0),            # quotient left to right, brackets
    ("kJ/(kg*K)", "J/(g.K)", 1.0),          # * and . as product
    ("kg m/s", "g*m/s", 1000.0),            # space as product
    ("m3", "L", 1000.0),                    # exponent as a digit
    ("m^3", "m**3", 1.0),                   # ^ and ** exponents
    ("cm^-3", "m^-3", 1e6),                 # negative exponent with a prefix
    ("mol/(kg·Pa)", "mol/(kg·bar)", 1e5),
    ("1", "%", 100.0),                      # no dimension; % = 0.01
    ("1/s", "1/h", 3600.0),
])
def test_grammar_forms(a, b, s):
    assert scale(a, b) == pytest.approx(s)


@pytest.mark.parametrize("a, b, s", [
    ("nm", "m", 1e-9), ("um", "m", 1e-6), ("µm", "m", 1e-6), ("mm", "m", 1e-3), ("cm", "m", 1e-2),
    ("dm", "m", 1e-1), ("km", "m", 1e3), ("MJ", "J", 1e6), ("GW", "W", 1e9), ("kWh", "J", 3.6e6),
    ("MWh", "kWh", 1e3), ("kPa", "Pa", 1e3), ("mbar", "Pa", 100.0), ("kN", "N", 1e3), ("mL", "L", 1e-3),
    ("Mt", "kg", 1e9), ("mmol", "mol", 1e-3), ("ms", "s", 1e-3), ("mK", "K", 1e-3), ("kg", "g", 1e3),
])
def test_prefixes(a, b, s):
    assert scale(a, b) == pytest.approx(s)


@pytest.mark.parametrize("a, b, s", [
    ("h", "s", 3600.0), ("min", "s", 60.0), ("d", "h", 24.0), ("yr", "h", 8760.0), ("y", "h", 8760.0),
    ("a", "h", 8760.0), ("atm", "Pa", 101325.0), ("ton", "kg", 1e3), ("tonne", "t", 1.0),
    ("kg/yr", "kg/d", 1 / 365.0),
])
def test_plain_symbols(a, b, s):
    assert scale(a, b) == pytest.approx(s)


def test_degc_is_affine_and_whole_unit_only():
    assert factor("degC", "K") == (1.0, 273.15)
    assert factor("°C", "K") == (1.0, 273.15)
    assert factor("K", "degC") == (1.0, -273.15)
    assert convert(25.0, "°C", "K") == pytest.approx(298.15)
    with pytest.raises(UnitError, match="degC"):
        factor("J/degC", "J/K")
    with pytest.raises(UnitError, match="cannot read"):
        factor("J/°C", "J/K")


def test_currency_is_its_own_dimension():
    assert scale("EUR/MWh", "EUR/kWh") == pytest.approx(1e-3)
    assert scale("GBP", "GBP") == 1.0
    with pytest.raises(UnitError) as e:
        factor("GBP/MWh", "EUR/MWh")
    assert "'GBP/MWh'" in str(e.value) and "'EUR/MWh'" in str(e.value)


def test_convert_shapes():
    assert convert(None, "g/cm3", "kg/m3") is None
    assert convert(1.2, "g/cm3", "kg/m3") == pytest.approx(1200.0)
    assert convert([1, [2, None]], "km", "m") == [1000.0, [2000.0, None]]
    with pytest.raises(UnitError, match="not a number"):
        convert("abc", "km", "m")
    with pytest.raises(UnitError, match="not a number"):
        convert([True], "km", "m")


@pytest.mark.parametrize("a, b, part", [
    ("tCO2", "t", "symbol 'tCO' is not known"),
    ("kg", "m", "does not convert"),
    ("J/(g·K", "J/(g·K)", "bracket is not closed"),
    ("m^x", "m", "exponent is not an integer"),
    ("m 3", "m", "expected a symbol"),
    ("", "m", "empty"),
    ("kg/", "kg", "expected a symbol"),
    ("kg)", "kg", "unexpected"),
    ("EUR", "Eur", "symbol 'Eur' is not known"),
])
def test_errors(a, b, part):
    with pytest.raises(UnitError) as e:
        factor(a, b)
    assert part in str(e.value)


def test_scales_of_powers_of_ten_are_exact():
    assert factor("g/cm3", "kg/m3") == (1000.0, 0.0)
    assert factor("J/(g·K)", "J/(kg·K)") == (1000.0, 0.0)
    assert factor("bar", "Pa") == (100000.0, 0.0)
    assert factor("EUR/MWh", "EUR/kWh") == (0.001, 0.0)
    assert convert(1.02346, "g/cm3", "kg/m3") == 1.02346 * 1000.0


@pytest.mark.parametrize("a, b", [("kg/m3", "xyz"), ("tCO2", "t"), ("J/(g·K", "J/(g·K)")])
def test_parse_errors_name_both_units(a, b):
    with pytest.raises(UnitError) as e:
        factor(a, b)
    assert repr(a) in str(e.value) and repr(b) in str(e.value)


def test_check():
    check("J/(g·K)")
    with pytest.raises(UnitError, match="per"):
        check("per row, given by units")
