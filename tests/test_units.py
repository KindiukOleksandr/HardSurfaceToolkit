import unittest

from hard_surface_toolkit.units import from_centimeters, parse_length


class LengthTests(unittest.TestCase):
    def test_decimal_fraction_and_unit_override(self):
        self.assertAlmostEqual(parse_length("1.5", "IN"), 3.81)
        self.assertAlmostEqual(parse_length("1 1/2 in", "mm"), 3.81)
        self.assertAlmostEqual(parse_length('1-1/2"'), 3.81)
        self.assertAlmostEqual(parse_length("-1 1/2 in"), -3.81)
        self.assertAlmostEqual(parse_length("3/8 in"), 0.9525)
        self.assertAlmostEqual(parse_length("12 mm"), 1.2)
        self.assertAlmostEqual(from_centimeters(2.54), 2.54)
        self.assertAlmostEqual(from_centimeters(2.54**2, "in", power=2), 1)

    def test_rejects_invalid_input(self):
        for value in ("", "five", "2/0 cm", "4 feet", "NaN", "1e3", "inf"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                parse_length(value)
